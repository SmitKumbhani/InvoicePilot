"""Validate and restore an InvoicePilot backup zip.

Restore modes:
- replace: delete all current data, insert the backup exactly
  (original IDs, timestamps, allocations).
- merge: upsert backup rows by ID; records that exist only in the
  current database are kept. Line items and allocations belonging to
  restored invoices/payments are replaced with the backup's copies.

Everything runs in one transaction: any error rolls the whole
restore back.
"""
import hashlib
import io
import json
import uuid
import zipfile
from decimal import Decimal, InvalidOperation

from db import get_db_connection
from payment_schema import resolve_payment_schema

REQUIRED_FILES = ('customers.json', 'items.json', 'invoices.json', 'allocations.json')
MAX_ZIP_BYTES = 50 * 1024 * 1024


class RestoreError(ValueError):
    pass


def _load_json(archive, name):
    try:
        return json.loads(archive.read(name).decode('utf-8'))
    except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RestoreError(f'{name} is missing or not valid JSON') from exc


def _check_uuid(value, label):
    try:
        uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise RestoreError(f'Invalid ID for {label}: {value!r}') from exc
    return str(value)


def _check_decimal(value, label):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError) as exc:
        raise RestoreError(f'Invalid amount for {label}: {value!r}') from exc
    if not amount.is_finite():
        raise RestoreError(f'Invalid amount for {label}: {value!r}')
    return amount


def parse_backup_zip(content):
    """Validate zip bytes and return the parsed backup data."""
    if len(content) > MAX_ZIP_BYTES:
        raise RestoreError('Backup file is too large (max 50 MB)')
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise RestoreError('File is not a valid zip') from exc

    names = set(archive.namelist())
    missing = [name for name in REQUIRED_FILES if name not in names]
    if missing:
        raise RestoreError(
            f"Not an InvoicePilot backup: missing {', '.join(missing)}"
        )

    manifest = None
    if 'manifest.json' in names:
        manifest = _load_json(archive, 'manifest.json')
        for name, meta in (manifest.get('files') or {}).items():
            if name not in names:
                raise RestoreError(f'Manifest lists {name} but it is not in the zip')
            digest = hashlib.sha256(archive.read(name)).hexdigest()
            if digest != meta.get('sha256'):
                raise RestoreError(f'Checksum mismatch for {name}: file is corrupted or modified')

    customers = _load_json(archive, 'customers.json')
    items = _load_json(archive, 'items.json')
    bundle = _load_json(archive, 'invoices.json')
    allocations = _load_json(archive, 'allocations.json')
    invoices = bundle.get('invoices') if isinstance(bundle, dict) else None
    payments = bundle.get('payments') if isinstance(bundle, dict) else None
    if not all(isinstance(x, list) for x in (customers, items, invoices, payments, allocations)):
        raise RestoreError('Backup files have an unexpected structure')

    customer_ids = {_check_uuid(c.get('id'), 'customer') for c in customers}
    item_ids = {_check_uuid(i.get('id'), 'item') for i in items}
    invoice_ids = set()
    line_item_count = 0
    for invoice in invoices:
        invoice_ids.add(_check_uuid(invoice.get('id'), 'invoice'))
        if str(invoice.get('customerId')) not in customer_ids:
            raise RestoreError(
                f"Invoice {invoice.get('invoiceNumber')} references a customer not in the backup"
            )
        _check_decimal(invoice.get('total'), 'invoice total')
        for line in invoice.get('lineItems') or []:
            line_item_count += 1
            if line.get('id'):
                _check_uuid(line['id'], 'line item')
            if line.get('itemId') and str(line['itemId']) not in item_ids:
                raise RestoreError('A line item references an item not in the backup')
            _check_decimal(line.get('unitPrice'), 'line item unit price')

    payment_ids = set()
    for payment in payments:
        payment_ids.add(_check_uuid(payment.get('id'), 'payment'))
        if str(payment.get('customerId')) not in customer_ids:
            raise RestoreError('A payment references a customer not in the backup')
        _check_decimal(payment.get('amount'), 'payment amount')

    for allocation in allocations:
        _check_uuid(allocation.get('id'), 'allocation')
        if str(allocation.get('paymentId')) not in payment_ids:
            raise RestoreError('An allocation references a payment not in the backup')
        if str(allocation.get('invoiceId')) not in invoice_ids:
            raise RestoreError('An allocation references an invoice not in the backup')
        _check_decimal(allocation.get('allocatedAmount'), 'allocated amount')

    return {
        'customers': customers,
        'items': items,
        'invoices': invoices,
        'payments': payments,
        'allocations': allocations,
        'exportedAt': (manifest or {}).get('exportedAt') or bundle.get('exportedAt'),
        'counts': {
            'customers': len(customers),
            'items': len(items),
            'invoices': len(invoices),
            'lineItems': line_item_count,
            'payments': len(payments),
            'allocations': len(allocations),
        },
    }


def _ts(value):
    return value or None


def restore_backup(data, mode):
    if mode not in ('replace', 'merge'):
        raise RestoreError("Mode must be 'replace' or 'merge'")

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        try:
            payment_schema, schema_error = resolve_payment_schema(cur)
            if schema_error:
                raise RestoreError(schema_error)
            amount_col = payment_schema['payment_amount_col']
            date_col = payment_schema['payment_date_col']
            note_col = payment_schema['payment_note_col']
            alloc_fk = payment_schema['allocation_payment_fk_col']
            alloc_amount = payment_schema['allocation_amount_col']

            if mode == 'replace':
                for table in (
                    'payment_allocations', 'line_items', 'customer_payments',
                    'invoices', 'items', 'customers',
                ):
                    cur.execute(f'DELETE FROM {table};')

            upsert = mode == 'merge'

            for c in data['customers']:
                sql = '''
                    INSERT INTO customers (id, name, phone, created_at, updated_at)
                    VALUES (%s, %s, %s, COALESCE(%s::timestamptz, NOW()), COALESCE(%s::timestamptz, NOW()))
                '''
                if upsert:
                    sql += ''' ON CONFLICT (id) DO UPDATE SET
                        name = EXCLUDED.name, phone = EXCLUDED.phone,
                        updated_at = EXCLUDED.updated_at'''
                cur.execute(sql, (c['id'], c.get('name') or '', c.get('phone') or '',
                                  _ts(c.get('createdAt')), _ts(c.get('updatedAt'))))

            for i in data['items']:
                sql = '''
                    INSERT INTO items (id, name, group_name, price, purchase_price, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, COALESCE(%s::timestamptz, NOW()), COALESCE(%s::timestamptz, NOW()))
                '''
                if upsert:
                    sql += ''' ON CONFLICT (id) DO UPDATE SET
                        name = EXCLUDED.name, group_name = EXCLUDED.group_name,
                        price = EXCLUDED.price, purchase_price = EXCLUDED.purchase_price,
                        updated_at = EXCLUDED.updated_at'''
                cur.execute(sql, (
                    i['id'], i.get('name') or '', i.get('groupName'),
                    _check_decimal(i.get('price'), 'item price'),
                    _check_decimal(i.get('purchasePrice') or 0, 'item purchase price'),
                    _ts(i.get('createdAt')), _ts(i.get('updatedAt')),
                ))

            for inv in data['invoices']:
                sql = '''
                    INSERT INTO invoices (id, invoice_number, customer_id, issue_date,
                        status, total, amount_paid, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s,
                        COALESCE(%s::timestamptz, NOW()), COALESCE(%s::timestamptz, NOW()))
                '''
                if upsert:
                    sql += ''' ON CONFLICT (id) DO UPDATE SET
                        invoice_number = EXCLUDED.invoice_number,
                        customer_id = EXCLUDED.customer_id,
                        issue_date = EXCLUDED.issue_date, status = EXCLUDED.status,
                        total = EXCLUDED.total, amount_paid = EXCLUDED.amount_paid,
                        updated_at = EXCLUDED.updated_at'''
                cur.execute(sql, (
                    inv['id'], inv.get('invoiceNumber'), inv.get('customerId'),
                    inv.get('issueDate'), inv.get('status') or 'pending',
                    _check_decimal(inv.get('total'), 'invoice total'),
                    _check_decimal(inv.get('amountPaid') or 0, 'invoice amount paid'),
                    _ts(inv.get('createdAt')), _ts(inv.get('updatedAt')),
                ))

            if upsert and data['invoices']:
                cur.execute(
                    'DELETE FROM line_items WHERE invoice_id = ANY(%s::uuid[]);',
                    ([inv['id'] for inv in data['invoices']],),
                )
            for inv in data['invoices']:
                for line in inv.get('lineItems') or []:
                    if line.get('id'):
                        cur.execute(
                            '''
                            INSERT INTO line_items (id, invoice_id, item_id, description,
                                group_name, quantity, unit_price, line_order)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (id) DO NOTHING
                            ''',
                            (line['id'], inv['id'], line.get('itemId'),
                             line.get('description') or line.get('itemName') or '',
                             line.get('groupName'), int(line.get('quantity') or 0),
                             _check_decimal(line.get('unitPrice'), 'unit price'),
                             int(line.get('lineOrder') or 0)),
                        )
                    else:
                        cur.execute(
                            '''
                            INSERT INTO line_items (invoice_id, item_id, description,
                                group_name, quantity, unit_price, line_order)
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                            ''',
                            (inv['id'], line.get('itemId'),
                             line.get('description') or line.get('itemName') or '',
                             line.get('groupName'), int(line.get('quantity') or 0),
                             _check_decimal(line.get('unitPrice'), 'unit price'),
                             int(line.get('lineOrder') or 0)),
                        )

            note_insert = f', {note_col}' if note_col else ''
            note_value = ', %s' if note_col else ''
            for p in data['payments']:
                sql = f'''
                    INSERT INTO customer_payments (id, customer_id, {amount_col}, {date_col}{note_insert})
                    VALUES (%s, %s, %s, %s{note_value})
                '''
                if upsert:
                    sql += f''' ON CONFLICT (id) DO UPDATE SET
                        customer_id = EXCLUDED.customer_id,
                        {amount_col} = EXCLUDED.{amount_col},
                        {date_col} = EXCLUDED.{date_col}'''
                    if note_col:
                        sql += f', {note_col} = EXCLUDED.{note_col}'
                params = [p['id'], p.get('customerId'),
                          _check_decimal(p.get('amount'), 'payment amount'),
                          p.get('paymentDate')]
                if note_col:
                    params.append(p.get('note'))
                cur.execute(sql, params)

            if upsert and data['payments']:
                cur.execute(
                    f'DELETE FROM payment_allocations WHERE {alloc_fk} = ANY(%s::uuid[]);',
                    ([p['id'] for p in data['payments']],),
                )
            for a in data['allocations']:
                cur.execute(
                    f'''
                    INSERT INTO payment_allocations (id, {alloc_fk}, invoice_id, {alloc_amount}, created_at)
                    VALUES (%s, %s, %s, %s, COALESCE(%s::timestamptz, NOW()))
                    ON CONFLICT (id) DO NOTHING
                    ''',
                    (a['id'], a.get('paymentId'), a.get('invoiceId'),
                     _check_decimal(a.get('allocatedAmount'), 'allocated amount'),
                     _ts(a.get('createdAt'))),
                )

            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()
    finally:
        conn.close()

    return data['counts']
