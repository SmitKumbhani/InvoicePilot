"""Invoice/payment bundle import/export."""
import json
import uuid
from collections import Counter
from datetime import datetime

from flask import Blueprint, Response, jsonify, request

from allocations import calculate_invoice_total, recompute_customers_allocations_bulk
from common import (
    consume_import_events,
    decimal_or_zero,
    execute_in_progress_chunks,
    normalize_item_group_key,
    parse_decimal_amount,
    parse_flexible_date,
    parse_flexible_timestamp,
    stream_ndjson_events,
    try_parse_uuid,
)
from db import get_db_connection
from errors import internal_error
from invoice_helpers import validate_line_items
from payment_schema import resolve_payment_schema

bp = Blueprint('invoice_transfer', __name__)


@bp.route('/api/invoices/export', methods=['GET'])
def export_invoices_bundle():
    conn = None
    cur = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        cur.execute(
            '''
            SELECT i.id, i.invoice_number, i.customer_id, c.name, c.phone,
                   i.issue_date, i.status, i.total, i.amount_paid, i.created_at, i.updated_at
            FROM invoices i
            JOIN customers c ON i.customer_id = c.id
            ORDER BY i.issue_date ASC, i.created_at ASC, i.id ASC;
            '''
        )
        invoice_rows = cur.fetchall()

        cur.execute(
            '''
            SELECT li.invoice_id, li.line_order, li.item_id, it.name AS item_name,
                   it.group_name AS item_group_name, li.description, li.group_name,
                   li.quantity, li.unit_price
            FROM line_items li
            LEFT JOIN items it ON li.item_id = it.id
            ORDER BY li.invoice_id ASC, li.line_order ASC, li.id ASC;
            '''
        )
        line_item_rows = cur.fetchall()

        line_items_by_invoice = {}
        for (
            inv_id,
            line_order,
            item_id,
            item_name,
            item_group_name,
            description,
            group_name,
            quantity,
            unit_price,
        ) in line_item_rows:
            inv_key = str(inv_id)
            line_items_by_invoice.setdefault(inv_key, []).append({
                'lineOrder': int(line_order or 0),
                'itemId': str(item_id) if item_id else None,
                'itemName': item_name or description or '',
                'groupName': (group_name if group_name is not None else item_group_name) or '',
                'description': description or '',
                'quantity': int(quantity or 0),
                'unitPrice': float(decimal_or_zero(unit_price)),
            })

        exported_invoices = []
        for (
            inv_id,
            invoice_number,
            customer_id,
            customer_name,
            customer_phone,
            issue_date,
            status,
            total,
            amount_paid,
            created_at,
            updated_at,
        ) in invoice_rows:
            inv_key = str(inv_id)
            exported_invoices.append({
                'id': inv_key,
                'invoiceNumber': invoice_number,
                'customerId': str(customer_id),
                'customerName': customer_name or '',
                'customerPhone': (customer_phone or '').strip(),
                'issueDate': issue_date.isoformat() if hasattr(issue_date, 'isoformat') else str(issue_date),
                'status': status,
                'total': float(decimal_or_zero(total)),
                'amountPaid': float(decimal_or_zero(amount_paid)),
                'createdAt': created_at.isoformat() if hasattr(created_at, 'isoformat') else None,
                'updatedAt': updated_at.isoformat() if hasattr(updated_at, 'isoformat') else None,
                'lineItems': line_items_by_invoice.get(inv_key, []),
            })

        payment_schema, schema_error = resolve_payment_schema(cur)
        if schema_error:
            return jsonify({'error': schema_error}), 500

        payment_amount_col = payment_schema['payment_amount_col']
        payment_date_col = payment_schema['payment_date_col']
        payment_note_col = payment_schema['payment_note_col']
        payment_created_col = payment_schema['payment_created_col']

        note_select = f'cp.{payment_note_col}' if payment_note_col else 'NULL'
        created_select = f'cp.{payment_created_col}' if payment_created_col else 'NULL'
        created_order = f', cp.{payment_created_col} ASC' if payment_created_col else ''

        cur.execute(
            f'''
            SELECT cp.id, cp.customer_id, c.name, c.phone,
                   cp.{payment_amount_col}, cp.{payment_date_col}, {note_select}, {created_select}
            FROM customer_payments cp
            JOIN customers c ON cp.customer_id = c.id
            ORDER BY cp.{payment_date_col} ASC{created_order}, cp.id ASC;
            '''
        )
        payment_rows = cur.fetchall()

        exported_payments = []
        for (
            payment_id,
            customer_id,
            customer_name,
            customer_phone,
            amount,
            payment_date,
            note,
            created_at,
        ) in payment_rows:
            exported_payments.append({
                'id': str(payment_id),
                'customerId': str(customer_id),
                'customerName': customer_name or '',
                'customerPhone': (customer_phone or '').strip(),
                'amount': float(decimal_or_zero(amount)),
                'paymentDate': payment_date.isoformat() if hasattr(payment_date, 'isoformat') else str(payment_date),
                'note': note,
                'createdAt': created_at.isoformat() if hasattr(created_at, 'isoformat') else None,
            })

        bundle = {
            'version': 1,
            'exportedAt': datetime.utcnow().isoformat() + 'Z',
            'invoices': exported_invoices,
            'payments': exported_payments,
        }
        return Response(
            json.dumps(bundle, indent=2),
            mimetype='application/json; charset=utf-8',
            headers={'Content-Disposition': 'attachment; filename="invoices_export.json"'},
        )
    except Exception as e:
        print(e)
        return internal_error(e)
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()


def _run_invoices_import(invoices_input, payments_input):
    conn = None
    cur = None
    try:
        total_records = len(invoices_input) + len(payments_input)
        yield ('progress', {
            'processed': 0,
            'total': total_records,
            'percent': 0,
            'message': f'Preparing {len(invoices_input)} invoice(s) and {len(payments_input)} payment(s)...',
        })

        conn = get_db_connection()
        cur = conn.cursor()

        # Preload customers for natural-key (phone) and UUID lookup
        cur.execute('SELECT id, name, phone FROM customers;')
        customer_by_phone = {}
        customer_by_id = {}
        customer_by_name = {}
        duplicate_customer_names = set()
        for cid, cname, cphone in cur.fetchall():
            cid_str = str(cid)
            customer_by_id[cid_str] = cid_str
            phone_key = (cphone or '').strip()
            if phone_key:
                customer_by_phone[phone_key] = cid_str
            name_key = (cname or '').strip().lower()
            if name_key:
                if name_key in customer_by_name:
                    duplicate_customer_names.add(name_key)
                else:
                    customer_by_name[name_key] = cid_str
        for dup_name in duplicate_customer_names:
            customer_by_name.pop(dup_name, None)

        def resolve_customer(row):
            phone = str(row.get('customerPhone') or row.get('customer_phone') or '').strip()
            if phone and phone in customer_by_phone:
                return customer_by_phone[phone]
            cid = try_parse_uuid(row.get('customerId') or row.get('customer_id'))
            if cid and cid in customer_by_id:
                return customer_by_id[cid]
            cname = str(row.get('customerName') or row.get('customer_name') or '').strip().lower()
            if cname and cname in customer_by_name:
                return customer_by_name[cname]
            return None

        # Preload items for natural-key (group, name) and UUID lookup
        cur.execute('SELECT id, name, group_name FROM items;')
        item_by_group_and_name = {}
        item_by_name = {}
        duplicate_item_names = set()
        item_by_id = {}
        for iid, iname, igroup in cur.fetchall():
            iid_str = str(iid)
            item_by_id[iid_str] = iid_str
            name_key = (iname or '').strip().lower()
            group_key = normalize_item_group_key(igroup)
            if name_key:
                item_by_group_and_name.setdefault((group_key, name_key), iid_str)
                if name_key in item_by_name:
                    duplicate_item_names.add(name_key)
                else:
                    item_by_name[name_key] = iid_str
        for dup_item_name in duplicate_item_names:
            item_by_name.pop(dup_item_name, None)

        def resolve_item_id(li):
            raw_group = li.get('groupName') if 'groupName' in li else li.get('group_name')
            raw_name = li.get('itemName') or li.get('item_name') or li.get('description')
            name_key = str(raw_name or '').strip().lower()
            group_key = normalize_item_group_key(raw_group)
            if name_key:
                matched = item_by_group_and_name.get((group_key, name_key))
                if matched:
                    return matched
                unique_by_name = item_by_name.get(name_key)
                if unique_by_name:
                    return unique_by_name
            raw_id = try_parse_uuid(li.get('itemId') or li.get('item_id'))
            if raw_id and raw_id in item_by_id:
                return item_by_id[raw_id]
            return None

        # Lock existing invoices keyed by invoice_number
        cur.execute('SELECT id, invoice_number, customer_id, status FROM invoices FOR UPDATE;')
        existing_invoices = {}
        for inv_id, inv_num, inv_cid, inv_status in cur.fetchall():
            key = (inv_num or '').strip()
            if key:
                existing_invoices[key] = {
                    'id': str(inv_id),
                    'customer_id': str(inv_cid),
                    'status': inv_status,
                }

        invoices_inserted = 0
        invoices_updated = 0
        payments_inserted = 0
        payments_skipped = 0
        errors = []
        affected_customer_ids = set()
        pending_invoice_inserts = {}
        pending_invoice_updates = {}
        invoice_ids_to_clear_lines = set()
        pending_line_items_by_invoice = {}
        now_utc = datetime.utcnow()

        for idx, raw_inv in enumerate(invoices_input, start=1):
            if not isinstance(raw_inv, dict):
                errors.append(f'Invoice #{idx}: invalid object format')
                continue

            invoice_number = str(raw_inv.get('invoiceNumber') or raw_inv.get('invoice_number') or '').strip()
            if not invoice_number:
                errors.append(f'Invoice #{idx}: missing invoiceNumber')
                continue
            if len(invoice_number) > 255:
                errors.append(f'Invoice {invoice_number}: invoiceNumber exceeds 255 characters')
                continue

            customer_id = resolve_customer(raw_inv)
            if not customer_id:
                phone_hint = raw_inv.get('customerPhone') or raw_inv.get('customer_phone') or raw_inv.get('customerName') or ''
                errors.append(f'Invoice {invoice_number}: matching customer not found ({phone_hint})')
                continue

            issue_date_val = parse_flexible_date(raw_inv.get('issueDate') or raw_inv.get('issue_date'))
            if not issue_date_val:
                errors.append(f'Invoice {invoice_number}: invalid or missing issueDate')
                continue

            raw_line_items = raw_inv.get('lineItems') if 'lineItems' in raw_inv else raw_inv.get('line_items')
            if not isinstance(raw_line_items, list) or len(raw_line_items) == 0:
                errors.append(f'Invoice {invoice_number}: at least one line item is required')
                continue

            sorted_raw_items = sorted(
                enumerate(raw_line_items),
                key=lambda pair: int(pair[1].get('lineOrder', pair[1].get('line_order', pair[0])))
                if isinstance(pair[1], dict) and str(pair[1].get('lineOrder', pair[1].get('line_order', ''))).lstrip('-').isdigit()
                else pair[0],
            )

            prepared_items = []
            for _, raw_li in sorted_raw_items:
                if not isinstance(raw_li, dict):
                    continue
                group_val = raw_li.get('groupName') if 'groupName' in raw_li else raw_li.get('group_name')
                unit_price_val = raw_li.get('unitPrice') if 'unitPrice' in raw_li else raw_li.get('unit_price')
                desc_val = raw_li.get('description') or raw_li.get('itemName') or raw_li.get('item_name')
                prepared_items.append({
                    'itemId': resolve_item_id(raw_li),
                    'description': str(desc_val or '').strip(),
                    'group_name': str(group_val).strip() if group_val is not None and str(group_val).strip() != '' else None,
                    'quantity': raw_li.get('quantity'),
                    'unitPrice': unit_price_val,
                })

            normalized_items, li_error = validate_line_items(prepared_items)
            if li_error:
                errors.append(f'Invoice {invoice_number}: {li_error}')
                continue

            total = calculate_invoice_total(normalized_items)
            raw_status = str(raw_inv.get('status') or 'pending').strip().lower()
            base_status = 'draft' if raw_status == 'draft' else 'pending'
            created_at_val = parse_flexible_timestamp(raw_inv.get('createdAt') or raw_inv.get('created_at')) or now_utc

            existing_inv = existing_invoices.get(invoice_number)
            if existing_inv:
                invoice_id = existing_inv['id']
                previous_customer_id = existing_inv['customer_id']
                if invoice_id in pending_invoice_inserts:
                    orig_created = pending_invoice_inserts[invoice_id][6]
                    pending_invoice_inserts[invoice_id] = (
                        invoice_id,
                        invoice_number,
                        customer_id,
                        issue_date_val,
                        base_status,
                        total,
                        orig_created,
                    )
                else:
                    pending_invoice_updates[invoice_id] = (
                        invoice_id,
                        customer_id,
                        issue_date_val,
                        total,
                        base_status,
                    )
                    invoice_ids_to_clear_lines.add(invoice_id)
                affected_customer_ids.add(previous_customer_id)
                affected_customer_ids.add(customer_id)
                existing_inv['customer_id'] = customer_id
                existing_inv['status'] = base_status
                invoices_updated += 1
            else:
                invoice_id = str(uuid.uuid4())
                pending_invoice_inserts[invoice_id] = (
                    invoice_id,
                    invoice_number,
                    customer_id,
                    issue_date_val,
                    base_status,
                    total,
                    created_at_val,
                )
                existing_invoices[invoice_number] = {
                    'id': invoice_id,
                    'customer_id': customer_id,
                    'status': base_status,
                }
                affected_customer_ids.add(customer_id)
                invoices_inserted += 1

            pending_line_items_by_invoice[invoice_id] = [
                (
                    invoice_id,
                    li.get('itemId'),
                    li['description'],
                    li.get('group_name'),
                    li['quantity'],
                    li['unitPrice'],
                    li_idx,
                )
                for li_idx, li in enumerate(normalized_items)
            ]

        insert_inv_rows = list(pending_invoice_inserts.values())
        update_inv_rows = list(pending_invoice_updates.values())
        all_line_items = [
            row
            for rows in pending_line_items_by_invoice.values()
            for row in rows
        ]

        # Resolve payment schema & preload existing payments before calculating total work
        payment_schema, schema_error = resolve_payment_schema(cur)
        if schema_error:
            raise ValueError(schema_error)

        payment_amount_col = payment_schema['payment_amount_col']
        payment_date_col = payment_schema['payment_date_col']
        payment_note_col = payment_schema['payment_note_col']
        payment_created_col = payment_schema['payment_created_col']

        note_select = payment_note_col if payment_note_col else 'NULL'
        cur.execute(
            f'''
            SELECT id, customer_id, {payment_amount_col}, {payment_date_col}, {note_select}
            FROM customer_payments
            FOR UPDATE;
            '''
        )
        existing_payment_ids = set()
        existing_payment_sigs = Counter()
        for pid, pcid, pamount, pdate, pnote in cur.fetchall():
            existing_payment_ids.add(str(pid))
            date_str = pdate.isoformat() if hasattr(pdate, 'isoformat') else str(pdate)
            sig = (str(pcid), date_str, f'{decimal_or_zero(pamount):.2f}', (pnote or '').strip())
            existing_payment_sigs[sig] += 1

        payments_to_insert = []
        insert_cols = ['id', 'customer_id', payment_amount_col, payment_date_col]
        if payment_note_col:
            insert_cols.append(payment_note_col)
        include_payment_created = bool(payment_created_col and payment_created_col != payment_date_col)
        if include_payment_created:
            insert_cols.append(payment_created_col)

        for idx, raw_pay in enumerate(payments_input, start=1):
            if not isinstance(raw_pay, dict):
                errors.append(f'Payment #{idx}: invalid object format')
                continue

            customer_id = resolve_customer(raw_pay)
            if not customer_id:
                phone_hint = raw_pay.get('customerPhone') or raw_pay.get('customer_phone') or raw_pay.get('customerName') or ''
                errors.append(f'Payment #{idx}: matching customer not found ({phone_hint})')
                continue

            amount_raw = raw_pay.get('amount') if 'amount' in raw_pay else raw_pay.get('paymentAmount')
            payment_amount, amount_err = parse_decimal_amount(amount_raw, 'amount')
            if amount_err:
                errors.append(f'Payment #{idx}: {amount_err}')
                continue

            payment_date_val = parse_flexible_date(raw_pay.get('paymentDate') or raw_pay.get('payment_date'))
            if not payment_date_val:
                errors.append(f'Payment #{idx}: invalid or missing paymentDate')
                continue

            note_val = raw_pay.get('note') if 'note' in raw_pay else None
            note_clean = str(note_val).strip() if note_val is not None else ''
            source_payment_id = try_parse_uuid(raw_pay.get('id'))

            if source_payment_id and source_payment_id in existing_payment_ids:
                payments_skipped += 1
                continue

            sig = (customer_id, payment_date_val.isoformat(), f'{payment_amount:.2f}', note_clean)
            if existing_payment_sigs[sig] > 0:
                existing_payment_sigs[sig] -= 1
                payments_skipped += 1
                continue

            new_pid = source_payment_id or str(uuid.uuid4())
            row_vals = [new_pid, customer_id, payment_amount, payment_date_val]
            if payment_note_col:
                row_vals.append(note_val)
            if include_payment_created:
                created_at_val = parse_flexible_timestamp(raw_pay.get('createdAt') or raw_pay.get('created_at')) or now_utc
                row_vals.append(created_at_val)

            payments_to_insert.append(tuple(row_vals))
            existing_payment_ids.add(new_pid)
            affected_customer_ids.add(customer_id)
            payments_inserted += 1

        total_work = max(
            len(insert_inv_rows)
            + len(update_inv_rows)
            + len(all_line_items)
            + len(payments_to_insert)
            + len(affected_customer_ids),
            1,
        )
        processed = 0

        if insert_inv_rows:
            processed = yield from execute_in_progress_chunks(
                cur,
                '''
                INSERT INTO invoices (id, invoice_number, customer_id, issue_date, status, total, created_at)
                VALUES %s;
                ''',
                insert_inv_rows,
                'Adding invoices',
                processed,
                total_work,
            )

        if update_inv_rows:
            processed = yield from execute_in_progress_chunks(
                cur,
                '''
                UPDATE invoices AS inv
                SET customer_id = v.customer_id::uuid,
                    issue_date = v.issue_date::date,
                    total = v.total::numeric(10, 2),
                    status = v.status::invoice_status,
                    updated_at = NOW()
                FROM (VALUES %s) AS v(id, customer_id, issue_date, total, status)
                WHERE inv.id = v.id::uuid;
                ''',
                update_inv_rows,
                'Updating invoices',
                processed,
                total_work,
            )

        if invoice_ids_to_clear_lines:
            cur.execute(
                'DELETE FROM line_items WHERE invoice_id = ANY(%s::uuid[]);',
                (list(invoice_ids_to_clear_lines),)
            )

        if all_line_items:
            processed = yield from execute_in_progress_chunks(
                cur,
                '''
                INSERT INTO line_items (invoice_id, item_id, description, group_name, quantity, unit_price, line_order)
                VALUES %s;
                ''',
                all_line_items,
                'Saving line items',
                processed,
                total_work,
            )

        if payments_to_insert:
            processed = yield from execute_in_progress_chunks(
                cur,
                f'''
                INSERT INTO customer_payments ({", ".join(insert_cols)})
                VALUES %s;
                ''',
                payments_to_insert,
                'Saving payments',
                processed,
                total_work,
            )

        # Recompute FIFO allocations and invoice paid/status for all affected customers in bulk
        if affected_customer_ids:
            yield ('progress', {
                'processed': processed,
                'total': total_work,
                'percent': min(95, int((processed * 99) / max(total_work, 1))),
                'message': f'Reconciling balances for {len(affected_customer_ids)} customer(s)...',
            })
            recompute_customers_allocations_bulk(cur, affected_customer_ids, payment_schema)
            processed += len(affected_customer_ids)

        conn.commit()
        yield ('done', {
            'invoicesInserted': invoices_inserted,
            'invoicesUpdated': invoices_updated,
            'paymentsInserted': payments_inserted,
            'paymentsSkipped': payments_skipped,
            'skipped': len(errors),
            'errors': errors[:20],
        })
    except Exception:
        if conn:
            conn.rollback()
        raise
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()


@bp.route('/api/invoices/import', methods=['POST'])
def import_invoices_bundle():
    try:
        payload = request.get_json()
        if not isinstance(payload, dict):
            return jsonify({'error': 'Request body must be a JSON bundle object'}), 400

        invoices_input = payload.get('invoices', [])
        payments_input = payload.get('payments', [])
        if not isinstance(invoices_input, list) or not isinstance(payments_input, list):
            return jsonify({'error': '"invoices" and "payments" must be arrays'}), 400

        if request.args.get('stream') == '1':
            return stream_ndjson_events(_run_invoices_import(invoices_input, payments_input))

        return jsonify(consume_import_events(_run_invoices_import(invoices_input, payments_input)))
    except Exception as e:
        print(e)
        return internal_error(e)
