"""Build a complete InvoicePilot backup bundle in one transaction.

The bundle contains everything needed to restore through the app's own
import features, plus exact copies for inspection:

- invoices.json   existing export-bundle format (invoices + payments),
                  amounts as exact decimal strings
- customers.json  customers with IDs        customers.csv  name,phone
- items.json      items with IDs            items.csv      name,group,prices
- allocations.json  payment -> invoice allocations (exact copy)
- schema.json     tables/columns snapshot from information_schema
- manifest.json   counts, sizes and SHA-256 of every file above
- README-restore.txt

All queries run inside a single REPEATABLE READ transaction so the
files describe one consistent moment, unlike triggering the three UI
exports separately.
"""
import csv
import hashlib
import io
import json
import zipfile
from datetime import datetime, timezone
from decimal import Decimal

from db import get_db_connection
from payment_schema import resolve_payment_schema


def _decimal_str(value):
    if value is None:
        return None
    return str(Decimal(str(value)).quantize(Decimal('0.01')))


def _iso(value):
    if value is None:
        return None
    return value.isoformat() if hasattr(value, 'isoformat') else str(value)


def _csv_bytes(headers, rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator='\r\n')
    writer.writerow(headers)
    writer.writerows(rows)
    # BOM so Excel opens UTF-8 correctly, matching the frontend exports.
    return ('\ufeff' + buffer.getvalue()).encode('utf-8')


def _json_bytes(payload):
    return json.dumps(payload, indent=2, ensure_ascii=False).encode('utf-8')


def collect_backup_data(cur):
    """Read every table through an open cursor. Returns a dict of lists."""
    cur.execute(
        'SELECT id, name, phone, created_at, updated_at FROM customers ORDER BY created_at, id;'
    )
    customers = [
        {
            'id': str(row[0]),
            'name': row[1],
            'phone': row[2],
            'createdAt': _iso(row[3]),
            'updatedAt': _iso(row[4]),
        }
        for row in cur.fetchall()
    ]

    cur.execute(
        'SELECT id, name, group_name, price, purchase_price, created_at, updated_at '
        'FROM items ORDER BY created_at, id;'
    )
    items = [
        {
            'id': str(row[0]),
            'name': row[1],
            'groupName': row[2],
            'price': _decimal_str(row[3]),
            'purchasePrice': _decimal_str(row[4]),
            'createdAt': _iso(row[5]),
            'updatedAt': _iso(row[6]),
        }
        for row in cur.fetchall()
    ]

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
        SELECT li.id, li.invoice_id, li.line_order, li.item_id, it.name,
               it.group_name, li.description, li.group_name,
               li.quantity, li.unit_price
        FROM line_items li
        LEFT JOIN items it ON li.item_id = it.id
        ORDER BY li.invoice_id ASC, li.line_order ASC, li.id ASC;
        '''
    )
    line_items_by_invoice = {}
    line_item_count = 0
    for row in cur.fetchall():
        line_item_count += 1
        line_items_by_invoice.setdefault(str(row[1]), []).append({
            'id': str(row[0]),
            'lineOrder': int(row[2] or 0),
            'itemId': str(row[3]) if row[3] else None,
            'itemName': row[4] or row[6] or '',
            'groupName': (row[7] if row[7] is not None else row[5]) or '',
            'description': row[6] or '',
            'quantity': int(row[8] or 0),
            'unitPrice': _decimal_str(row[9]),
        })

    invoices = [
        {
            'id': str(row[0]),
            'invoiceNumber': row[1],
            'customerId': str(row[2]),
            'customerName': row[3] or '',
            'customerPhone': (row[4] or '').strip(),
            'issueDate': _iso(row[5]),
            'status': row[6],
            'total': _decimal_str(row[7]),
            'amountPaid': _decimal_str(row[8]),
            'createdAt': _iso(row[9]),
            'updatedAt': _iso(row[10]),
            'lineItems': line_items_by_invoice.get(str(row[0]), []),
        }
        for row in invoice_rows
    ]

    payment_schema, schema_error = resolve_payment_schema(cur)
    if schema_error:
        raise RuntimeError(schema_error)
    amount_col = payment_schema['payment_amount_col']
    date_col = payment_schema['payment_date_col']
    note_col = payment_schema['payment_note_col']
    created_col = payment_schema['payment_created_col']
    note_select = f'cp.{note_col}' if note_col else 'NULL'
    created_select = f'cp.{created_col}' if created_col else 'NULL'

    cur.execute(
        f'''
        SELECT cp.id, cp.customer_id, c.name, c.phone,
               cp.{amount_col}, cp.{date_col}, {note_select}, {created_select}
        FROM customer_payments cp
        JOIN customers c ON cp.customer_id = c.id
        ORDER BY cp.{date_col} ASC, cp.id ASC;
        '''
    )
    payments = [
        {
            'id': str(row[0]),
            'customerId': str(row[1]),
            'customerName': row[2] or '',
            'customerPhone': (row[3] or '').strip(),
            'amount': _decimal_str(row[4]),
            'paymentDate': _iso(row[5]),
            'note': row[6],
            'createdAt': _iso(row[7]),
        }
        for row in cur.fetchall()
    ]

    allocation_fk = payment_schema['allocation_payment_fk_col']
    allocation_amount = payment_schema['allocation_amount_col']
    cur.execute(
        f'SELECT id, {allocation_fk}, invoice_id, {allocation_amount}, created_at '
        'FROM payment_allocations ORDER BY created_at, id;'
    )
    allocations = [
        {
            'id': str(row[0]),
            'paymentId': str(row[1]),
            'invoiceId': str(row[2]),
            'allocatedAmount': _decimal_str(row[3]),
            'createdAt': _iso(row[4]),
        }
        for row in cur.fetchall()
    ]

    cur.execute(
        '''
        SELECT table_name, column_name, data_type, is_nullable, column_default
        FROM information_schema.columns
        WHERE table_schema = 'public'
        ORDER BY table_name, ordinal_position;
        '''
    )
    tables = {}
    for table_name, column_name, data_type, is_nullable, default in cur.fetchall():
        tables.setdefault(table_name, {'columns': [], 'constraints': []})['columns'].append({
            'column': column_name,
            'type': data_type,
            'nullable': is_nullable == 'YES',
            'default': default,
        })

    cur.execute(
        '''
        SELECT tc.table_name, tc.constraint_name, tc.constraint_type,
               kcu.column_name, ccu.table_name, ccu.column_name
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON tc.constraint_name = kcu.constraint_name
         AND tc.table_schema = kcu.table_schema
        LEFT JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name = ccu.constraint_name
         AND tc.table_schema = ccu.table_schema
        WHERE tc.table_schema = 'public'
          AND tc.constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY', 'UNIQUE')
        ORDER BY tc.table_name, tc.constraint_name, kcu.ordinal_position;
        '''
    )
    for table_name, name, ctype, column, ref_table, ref_column in cur.fetchall():
        entry = tables.setdefault(table_name, {'columns': [], 'constraints': []})
        constraint = next(
            (c for c in entry['constraints'] if c['name'] == name), None
        )
        if constraint is None:
            constraint = {
                'name': name,
                'type': ctype,
                'columns': [],
                'references': (
                    {'table': ref_table, 'columns': []} if ref_table else None
                ),
            }
            entry['constraints'].append(constraint)
        if column not in constraint['columns']:
            constraint['columns'].append(column)
        if ref_column and ref_column not in constraint['references']['columns']:
            constraint['references']['columns'].append(ref_column)

    schema = {'tables': tables}

    return {
        'customers': customers,
        'items': items,
        'invoices': invoices,
        'payments': payments,
        'allocations': allocations,
        'lineItemCount': line_item_count,
        'schema': schema,
    }


RESTORE_README = """InvoicePilot backup bundle
==========================

Restore into an empty InvoicePilot database through the app:
  1. Customers tab  -> Import CSV  -> customers.csv
  2. Items tab      -> Import CSV  -> items.csv
  3. Ledger tab     -> Import      -> invoices.json

customers.json / items.json carry the same data with IDs and timestamps.
allocations.json is an exact copy of payment allocations (the app
recomputes allocations during invoice import, so it is not imported
separately). schema.json snapshots the database structure at backup
time. manifest.json lists row counts and SHA-256 checksums for every
file; verify them if a restore looks wrong.
"""


def build_backup_zip(exported_at=None):
    """Return (filename, zip_bytes, manifest) for a fresh backup."""
    exported_at = exported_at or datetime.now(timezone.utc)
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        try:
            # One consistent snapshot across all tables.
            cur.execute('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;')
            data = collect_backup_data(cur)
            cur.execute('COMMIT;')
        finally:
            cur.close()
    finally:
        conn.close()

    files = {
        'invoices.json': _json_bytes({
            'version': 1,
            'exportedAt': exported_at.isoformat().replace('+00:00', 'Z'),
            'invoices': data['invoices'],
            'payments': data['payments'],
        }),
        'customers.json': _json_bytes(data['customers']),
        'customers.csv': _csv_bytes(
            ['name', 'phone'],
            [[c['name'] or '', c['phone'] or ''] for c in data['customers']],
        ),
        'items.json': _json_bytes(data['items']),
        'items.csv': _csv_bytes(
            ['name', 'group_name', 'selling_price', 'purchase_price'],
            [
                [i['name'] or '', i['groupName'] or '', i['price'], i['purchasePrice']]
                for i in data['items']
            ],
        ),
        'allocations.json': _json_bytes(data['allocations']),
        'schema.json': _json_bytes(data['schema']),
        'README-restore.txt': RESTORE_README.encode('utf-8'),
    }

    manifest = {
        'app': 'InvoicePilot',
        'backupVersion': 1,
        'exportedAt': exported_at.isoformat().replace('+00:00', 'Z'),
        'counts': {
            'customers': len(data['customers']),
            'items': len(data['items']),
            'invoices': len(data['invoices']),
            'lineItems': data['lineItemCount'],
            'payments': len(data['payments']),
            'allocations': len(data['allocations']),
        },
        'files': {
            name: {
                'bytes': len(content),
                'sha256': hashlib.sha256(content).hexdigest(),
            }
            for name, content in files.items()
        },
    }
    files['manifest.json'] = _json_bytes(manifest)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)

    filename = exported_at.strftime('invoicepilot-backup-%Y%m%d-%H%M%S.zip')
    return filename, buffer.getvalue(), manifest
