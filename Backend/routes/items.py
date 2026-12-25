"""Item routes, including CSV import/export, search, groups and price history."""
import csv
import io
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from flask import Blueprint, Response, jsonify, request

from common import (
    consume_import_events,
    execute_in_progress_chunks,
    normalize_item_group_key,
    stream_ndjson_events,
)
from db import get_db_connection
from errors import internal_error

bp = Blueprint('items', __name__)


def parse_non_negative_decimal(value, field_name):
    try:
        amount = Decimal(str(value).strip())
    except (TypeError, ValueError, InvalidOperation):
        return None, f'{field_name} must be a valid number'

    if not amount.is_finite() or amount < Decimal('0'):
        return None, f'{field_name} must be 0 or greater'

    return amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), None


def serialize_item_row(row):
    purchase_price = row[4] if len(row) > 4 and row[4] is not None else Decimal('0.00')
    payload = {
        "id": row[0],
        "name": row[1],
        "group_name": row[2],
        "price": row[3],
        "purchase_price": purchase_price,
        "purchasePrice": purchase_price,
    }
    if len(row) > 5:
        payload["created_at"] = row[5]
    if len(row) > 6:
        payload["updated_at"] = row[6]
    return payload


@bp.route('/api/items', methods=['GET'])
def get_items():
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('SELECT id, name, group_name, price, purchase_price, created_at, updated_at FROM items ORDER BY created_at DESC;')
        items = cur.fetchall()
        cur.close()
        conn.close()

        return jsonify([serialize_item_row(item) for item in items])
    except Exception as e:
        print(e)
        return internal_error(e)

@bp.route('/api/items', methods=['POST'])
def create_item():
    try:
        data = request.get_json() or {}
        name = (data.get('name') or '').strip()
        group_name_raw = data.get('group_name') if 'group_name' in data else data.get('groupName')
        group_name = group_name_raw.strip() if isinstance(group_name_raw, str) and group_name_raw.strip() else None
        raw_price = data.get('price')
        raw_purchase_price = data.get('purchase_price') if 'purchase_price' in data else data.get('purchasePrice')

        if not name or raw_price is None or str(raw_price).strip() == '':
            return jsonify({'error': 'Missing name or price'}), 400

        price, price_err = parse_non_negative_decimal(raw_price, 'price')
        if price_err:
            return jsonify({'error': price_err}), 400

        if raw_purchase_price is None or str(raw_purchase_price).strip() == '':
            purchase_price = Decimal('0.00')
        else:
            purchase_price, purchase_err = parse_non_negative_decimal(raw_purchase_price, 'purchase_price')
            if purchase_err:
                return jsonify({'error': purchase_err}), 400

        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute(
            'INSERT INTO items (name, group_name, price, purchase_price) VALUES (%s, %s, %s, %s) RETURNING id;',
            (name, group_name, price, purchase_price)
        )
        new_item_id = cur.fetchone()[0]
        conn.commit()
        cur.close()
        conn.close()

        return jsonify({
            'id': new_item_id,
            'name': name,
            'group_name': group_name,
            'price': price,
            'purchase_price': purchase_price,
            'purchasePrice': purchase_price,
        }), 201
    except Exception as e:
        print(e)
        return internal_error(e)

@bp.route('/api/items/<uuid:item_id>', methods=['PUT'])
def update_item(item_id):
    try:
        data = request.get_json() or {}
        name = (data.get('name') or '').strip()
        group_name_raw = data.get('group_name') if 'group_name' in data else data.get('groupName')
        group_name = group_name_raw.strip() if isinstance(group_name_raw, str) and group_name_raw.strip() else None
        raw_price = data.get('price')
        has_purchase_price = 'purchase_price' in data or 'purchasePrice' in data
        raw_purchase_price = data.get('purchase_price') if 'purchase_price' in data else data.get('purchasePrice')

        if not name or raw_price is None or str(raw_price).strip() == '':
            return jsonify({'error': 'Missing name or price'}), 400

        price, price_err = parse_non_negative_decimal(raw_price, 'price')
        if price_err:
            return jsonify({'error': price_err}), 400

        purchase_price = None
        if has_purchase_price and raw_purchase_price is not None and str(raw_purchase_price).strip() != '':
            purchase_price, purchase_err = parse_non_negative_decimal(raw_purchase_price, 'purchase_price')
            if purchase_err:
                return jsonify({'error': purchase_err}), 400
        elif has_purchase_price and (raw_purchase_price is None or str(raw_purchase_price).strip() == ''):
            purchase_price = Decimal('0.00')

        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute(
            '''
            UPDATE items
            SET name = %s,
                group_name = %s,
                price = %s,
                purchase_price = COALESCE(%s, purchase_price),
                updated_at = NOW()
            WHERE id = %s
            RETURNING id, purchase_price;
            ''',
            (name, group_name, price, purchase_price, str(item_id))
        )
        updated_row = cur.fetchone()
        conn.commit()
        cur.close()
        conn.close()

        if updated_row:
            return jsonify({
                'id': str(item_id),
                'name': name,
                'group_name': group_name,
                'price': price,
                'purchase_price': updated_row[1],
                'purchasePrice': updated_row[1],
            })
        else:
            return jsonify({'error': 'Item not found'}), 404
    except Exception as e:
        print(e)
        return internal_error(e)


def _run_items_import(rows):
    conn = None
    cur = None
    try:
        total_rows = len(rows)
        yield ('progress', {
            'processed': 0,
            'total': total_rows,
            'percent': 0,
            'message': f'Preparing {total_rows} item(s)...',
        })

        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('SELECT id, name, group_name, price, purchase_price FROM items FOR UPDATE;')
        existing_rows = cur.fetchall()

        existing_by_key = {}
        for item_id, existing_name, existing_group, existing_price, existing_purchase_price in existing_rows:
            key = (normalize_item_group_key(existing_group), (existing_name or '').strip().lower())
            if key not in existing_by_key:
                existing_by_key[key] = {
                    'id': str(item_id),
                    'name': existing_name,
                    'group_name': existing_group,
                    'price': existing_price,
                    'purchase_price': existing_purchase_price if existing_purchase_price is not None else Decimal('0.00'),
                }

        inserted_count = 0
        updated_count = 0
        errors = []
        pending_inserts = {}
        pending_updates = {}

        for idx, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                errors.append(f'Row {idx}: invalid row format')
                continue

            name = str(row.get('name') or '').strip()
            if not name:
                errors.append(f'Row {idx}: missing item name')
                continue

            raw_group = row.get('group_name') if 'group_name' in row else row.get('groupName')
            group_name = str(raw_group).strip() if raw_group is not None else ''

            raw_selling = row.get('selling_price') if 'selling_price' in row else row.get('price')
            if raw_selling is None or str(raw_selling).strip() == '':
                errors.append(f'Row {idx} ({name}): missing selling_price')
                continue

            selling_price, selling_err = parse_non_negative_decimal(raw_selling, 'selling_price')
            if selling_err:
                errors.append(f'Row {idx} ({name}): {selling_err}')
                continue

            raw_purchase = row.get('purchase_price') if 'purchase_price' in row else row.get('purchasePrice')
            has_purchase_value = raw_purchase is not None and str(raw_purchase).strip() != ''
            parsed_purchase = None
            if has_purchase_value:
                parsed_purchase, purchase_err = parse_non_negative_decimal(raw_purchase, 'purchase_price')
                if purchase_err:
                    errors.append(f'Row {idx} ({name}): {purchase_err}')
                    continue

            match_key = (normalize_item_group_key(group_name), name.lower())
            existing = existing_by_key.get(match_key)

            if existing:
                next_group = group_name if group_name else existing['group_name']
                next_purchase = parsed_purchase if parsed_purchase is not None else existing['purchase_price']
                existing_price_norm = Decimal(str(existing['price'] or 0)).quantize(Decimal('0.01'))
                existing_purchase_norm = Decimal(str(existing['purchase_price'] or 0)).quantize(Decimal('0.01'))
                is_unchanged = (
                    (existing['name'] or '').strip() == name
                    and (existing['group_name'] or None) == (next_group or None)
                    and existing_price_norm == selling_price
                    and existing_purchase_norm == next_purchase
                )
                if not is_unchanged:
                    pending_updates[existing['id']] = (
                        existing['id'],
                        name,
                        next_group,
                        selling_price,
                        next_purchase,
                    )
                    existing['name'] = name
                    existing['group_name'] = next_group
                    existing['price'] = selling_price
                    existing['purchase_price'] = next_purchase
                    updated_count += 1
            elif match_key in pending_inserts:
                prev_insert = pending_inserts[match_key]
                next_group = group_name if group_name else prev_insert[1]
                next_purchase = parsed_purchase if parsed_purchase is not None else prev_insert[3]
                if prev_insert != (name, next_group, selling_price, next_purchase):
                    pending_inserts[match_key] = (name, next_group, selling_price, next_purchase)
                    updated_count += 1
            else:
                next_group = group_name if group_name else None
                next_purchase = parsed_purchase if parsed_purchase is not None else Decimal('0.00')
                pending_inserts[match_key] = (name, next_group, selling_price, next_purchase)
                inserted_count += 1

        insert_rows = list(pending_inserts.values())
        update_rows = list(pending_updates.values())
        total_work = max(len(insert_rows) + len(update_rows), 1)
        processed = 0

        if insert_rows:
            processed = yield from execute_in_progress_chunks(
                cur,
                'INSERT INTO items (name, group_name, price, purchase_price) VALUES %s;',
                insert_rows,
                'Adding items',
                processed,
                total_work,
            )

        if update_rows:
            processed = yield from execute_in_progress_chunks(
                cur,
                '''
                UPDATE items AS i
                SET name = v.name::text,
                    group_name = v.group_name::text,
                    price = v.price::numeric(10, 2),
                    purchase_price = v.purchase_price::numeric(10, 2),
                    updated_at = NOW()
                FROM (VALUES %s) AS v(id, name, group_name, price, purchase_price)
                WHERE i.id = v.id::uuid;
                ''',
                update_rows,
                'Updating items',
                processed,
                total_work,
            )

        conn.commit()
        yield ('done', {
            'inserted': inserted_count,
            'updated': updated_count,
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


@bp.route('/api/items/import', methods=['POST'])
def import_items():
    try:
        payload = request.get_json()
        if isinstance(payload, dict):
            rows = payload.get('items', [])
        elif isinstance(payload, list):
            rows = payload
        else:
            return jsonify({'error': 'Request body must be a JSON object with an "items" array'}), 400

        if not isinstance(rows, list):
            return jsonify({'error': '"items" must be an array'}), 400

        if request.args.get('stream') == '1':
            return stream_ndjson_events(_run_items_import(rows))

        return jsonify(consume_import_events(_run_items_import(rows)))
    except Exception as e:
        print(e)
        return internal_error(e)


@bp.route('/api/items/export', methods=['GET'])
def export_items_csv():
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('SELECT name, group_name, price, purchase_price FROM items ORDER BY group_name ASC NULLS LAST, name ASC;')
        rows = cur.fetchall()
        cur.close()
        conn.close()

        output = io.StringIO()
        writer = csv.writer(output, lineterminator='\r\n')
        writer.writerow(['name', 'group_name', 'selling_price', 'purchase_price'])
        for name, group_name, price, purchase_price in rows:
            writer.writerow([
                name or '',
                (group_name or '').strip(),
                f'{Decimal(str(price or 0)):.2f}',
                f'{Decimal(str(purchase_price or 0)):.2f}',
            ])

        csv_bytes = ('\ufeff' + output.getvalue()).encode('utf-8')
        return Response(
            csv_bytes,
            mimetype='text/csv; charset=utf-8',
            headers={'Content-Disposition': 'attachment; filename="items_export.csv"'},
        )
    except Exception as e:
        print(e)
        return internal_error(e)


@bp.route('/api/items/search', methods=['GET'])
def search_items():
    try:
        query = request.args.get('q', '').strip()
        group = request.args.get('group', '').strip()
        conn = get_db_connection()
        cur = conn.cursor()

        conditions = []
        params = []

        if query:
            conditions.append('name ILIKE %s')
            params.append(f'%{query}%')
        if group:
            if group == 'Uncategorized':
                conditions.append("(group_name IS NULL OR group_name = '')")
            else:
                conditions.append('group_name = %s')
                params.append(group)

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ''
        cur.execute(
            f'SELECT id, name, group_name, price, purchase_price FROM items {where} ORDER BY name ASC LIMIT 20;',
            tuple(params)
        )

        items = cur.fetchall()
        cur.close()
        conn.close()

        return jsonify([serialize_item_row(i) for i in items])
    except Exception as e:
        print(e)
        return internal_error(e)


@bp.route('/api/items/groups', methods=['GET'])
def get_item_groups():
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('''
            SELECT DISTINCT grp FROM (
                SELECT TRIM(group_name) AS grp FROM items WHERE group_name IS NOT NULL AND TRIM(group_name) != ''
                UNION
                SELECT TRIM(group_name) AS grp FROM line_items WHERE group_name IS NOT NULL AND TRIM(group_name) != ''
            ) u ORDER BY grp ASC;
        ''')
        groups = [row[0] for row in cur.fetchall() if row[0]]
        cur.close()
        conn.close()

        if not groups:
            groups = ['Uncategorized']
        elif 'Uncategorized' not in groups:
            groups.append('Uncategorized')

        return jsonify(groups)
    except Exception as e:
        print(e)
        return internal_error(e)


@bp.route('/api/items/<uuid:item_id>/history', methods=['GET'])
def get_item_price_history(item_id):
    customer_id = request.args.get('customerId')
    if not customer_id:
        return jsonify({'error': 'Missing customerId parameter'}), 400
        
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            SELECT li.unit_price, inv.issue_date, COALESCE(it.name, li.description) AS item_name
            FROM line_items li
            JOIN invoices inv ON li.invoice_id = inv.id
            LEFT JOIN items it ON li.item_id = it.id
            WHERE li.item_id = %s AND inv.customer_id = %s
            ORDER BY inv.issue_date DESC;
        """, (str(item_id), str(customer_id)))
        
        history = cur.fetchall()
        cur.close()
        conn.close()
        
        price_history = [{
            "unitPrice": row[0],
            "unit_price": row[0],
            "issueDate": row[1],
            "issue_date": row[1],
            "itemName": row[2],
            "item_name": row[2]
        } for row in history]
        
        return jsonify(price_history)
    except Exception as e:
        print(e)
        return internal_error(e)
