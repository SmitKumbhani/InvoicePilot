import csv
import hmac
import io
import json
import os
import re
import time
import uuid
from collections import Counter
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from threading import Lock
from urllib.parse import urlparse
from flask import Flask, Response, jsonify, request, stream_with_context
from flask_cors import CORS
import psycopg2
from psycopg2.extras import execute_values
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

app = Flask(__name__)
CORS(app)

invoice_number_migration_lock = Lock()
invoice_number_migration_complete = False
invoice_number_migration_last_attempt = 0.0
MIGRATION_RETRY_INTERVAL_SECONDS = 30
payment_schema_migration_complete = False
payment_schema_migration_last_attempt = 0.0
item_schema_migration_complete = False
item_schema_migration_last_attempt = 0.0

PROGRESS_INTERVAL_SECONDS = 5.0


def iter_chunks(seq, chunk_size=200):
    for start in range(0, len(seq), chunk_size):
        yield seq[start:start + chunk_size]


def stream_ndjson_events(event_generator):
    def generate():
        last_emit = None
        try:
            for event_type, payload in event_generator:
                if event_type == 'progress':
                    now = time.monotonic()
                    if last_emit is None or (now - last_emit) >= PROGRESS_INTERVAL_SECONDS:
                        last_emit = now
                        yield json.dumps({'type': 'progress', **payload}) + '\n'
                elif event_type == 'done':
                    yield json.dumps({'type': 'done', 'result': payload}) + '\n'
        except Exception as exc:
            print(exc)
            yield json.dumps({'type': 'error', 'error': str(exc)}) + '\n'

    return Response(
        stream_with_context(generate()),
        mimetype='application/x-ndjson; charset=utf-8',
        headers={
            'Cache-Control': 'no-cache, no-transform',
            'X-Accel-Buffering': 'no',
        },
    )


def consume_import_events(event_generator):
    final_result = None
    for event_type, payload in event_generator:
        if event_type == 'done':
            final_result = payload
    return final_result


def execute_in_progress_chunks(cur, sql, rows, label, processed_offset, total_work, chunk_size=500):
    processed = processed_offset
    for chunk in iter_chunks(rows, chunk_size=chunk_size):
        execute_values(cur, sql, chunk, page_size=chunk_size)
        processed += len(chunk)
        percent = min(99, int((processed * 99) / max(total_work, 1)))
        yield ('progress', {
            'processed': processed,
            'total': total_work,
            'percent': percent,
            'message': f'{label} ({processed} / {total_work})...',
        })
    return processed


@app.before_request
def verify_backend_api_secret():
    if request.method == 'OPTIONS':
        return None
    expected_secret = os.environ.get('BACKEND_API_SECRET', '').strip()
    if not expected_secret:
        return None
    provided_secret = request.headers.get('X-API-Key', '').strip()
    if not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
        return jsonify({'error': 'Unauthorized'}), 401

@app.before_request
def log_request_info():
    app.logger.info('Request: %s %s', request.method, request.path)

@app.after_request
def log_response_info(response):
    app.logger.info('Response: %s %s', response.status_code, request.path)
    return response


def extract_trailing_number(value):
    match = re.search(r'(\d+)$', value or "")
    return int(match.group(1)) if match else None


def migrate_invoice_number_prefixes(cur):
    cur.execute("SELECT id, invoice_number FROM invoices ORDER BY created_at ASC, id ASC")
    invoices = cur.fetchall()

    used_est_numbers = set()
    next_est_number = 1
    updates = []

    for invoice_id, invoice_number in invoices:
        current_number = invoice_number or ""
        normalized_number = current_number.upper()

        if normalized_number.startswith("EST-"):
            suffix = extract_trailing_number(current_number)
            if suffix is not None and suffix > 0:
                used_est_numbers.add(suffix)
                next_est_number = max(next_est_number, suffix + 1)
            continue

        if not normalized_number.startswith("INV"):
            continue

        suffix = extract_trailing_number(current_number)
        candidate = suffix if suffix is not None and suffix > 0 else next_est_number
        while candidate in used_est_numbers:
            candidate += 1

        used_est_numbers.add(candidate)
        next_est_number = max(next_est_number, candidate + 1)
        new_number = f"EST-{candidate:04d}"

        if new_number != current_number:
            updates.append((new_number, str(invoice_id)))

    if updates:
        cur.executemany(
            "UPDATE invoices SET invoice_number = %s, updated_at = NOW() WHERE id = %s",
            updates
        )

    return len(updates)


def ensure_invoice_number_migration():
    global invoice_number_migration_complete, invoice_number_migration_last_attempt

    if invoice_number_migration_complete:
        return

    now = time.monotonic()
    if now - invoice_number_migration_last_attempt < MIGRATION_RETRY_INTERVAL_SECONDS:
        return

    with invoice_number_migration_lock:
        if invoice_number_migration_complete:
            return

        now = time.monotonic()
        if now - invoice_number_migration_last_attempt < MIGRATION_RETRY_INTERVAL_SECONDS:
            return

        invoice_number_migration_last_attempt = now
        conn = None
        cur = None

        try:
            conn = get_db_connection()
            cur = conn.cursor()
            migrated_count = migrate_invoice_number_prefixes(cur)
            conn.commit()
            invoice_number_migration_complete = True
            app.logger.info("Invoice number migration complete. Updated %s record(s).", migrated_count)
        except Exception as migration_error:
            if conn:
                conn.rollback()
            app.logger.error("Invoice number migration failed: %s", migration_error)
        finally:
            if cur:
                cur.close()
            if conn:
                conn.close()


def ensure_customer_payment_schema():
    global payment_schema_migration_complete, payment_schema_migration_last_attempt

    if payment_schema_migration_complete:
        return

    now = time.monotonic()
    if now - payment_schema_migration_last_attempt < MIGRATION_RETRY_INTERVAL_SECONDS:
        return

    with invoice_number_migration_lock:
        if payment_schema_migration_complete:
            return

        now = time.monotonic()
        if now - payment_schema_migration_last_attempt < MIGRATION_RETRY_INTERVAL_SECONDS:
            return

        payment_schema_migration_last_attempt = now
        conn = None
        cur = None

        try:
            conn = get_db_connection()
            cur = conn.cursor()

            cur.execute(
                '''
                CREATE TABLE IF NOT EXISTS customer_payments (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    customer_id UUID NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
                    amount NUMERIC(10, 2) NOT NULL CHECK (amount > 0),
                    payment_date DATE NOT NULL,
                    note TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                '''
            )
            cur.execute(
                '''
                CREATE TABLE IF NOT EXISTS payment_allocations (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    payment_id UUID NOT NULL REFERENCES customer_payments(id) ON DELETE CASCADE,
                    invoice_id UUID NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
                    allocated_amount NUMERIC(10, 2) NOT NULL CHECK (allocated_amount > 0),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE (payment_id, invoice_id)
                );
                '''
            )

            cur.execute('CREATE INDEX IF NOT EXISTS idx_customer_payments_customer_id ON customer_payments(customer_id);')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_customer_payments_customer_id_payment_date ON customer_payments(customer_id, payment_date, created_at);')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_payment_allocations_payment_id ON payment_allocations(payment_id);')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_payment_allocations_invoice_id ON payment_allocations(invoice_id);')

            # Ensure line item ordering is persisted for invoice detail rendering.
            cur.execute('ALTER TABLE line_items ADD COLUMN IF NOT EXISTS line_order INTEGER;')
            cur.execute(
                '''
                WITH ordered AS (
                    SELECT
                        id,
                        ROW_NUMBER() OVER (PARTITION BY invoice_id ORDER BY ctid ASC) - 1 AS computed_order
                    FROM line_items
                )
                UPDATE line_items li
                SET line_order = ordered.computed_order
                FROM ordered
                WHERE li.id = ordered.id
                  AND (li.line_order IS NULL OR li.line_order <> ordered.computed_order);
                '''
            )
            cur.execute('ALTER TABLE line_items ALTER COLUMN line_order SET DEFAULT 0;')
            cur.execute('UPDATE line_items SET line_order = 0 WHERE line_order IS NULL;')
            cur.execute('ALTER TABLE line_items ALTER COLUMN line_order SET NOT NULL;')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_line_items_invoice_id_line_order ON line_items(invoice_id, line_order, id);')

            cur.execute("SELECT 1 FROM pg_trigger WHERE tgname = 'set_timestamp_customer_payments';")
            has_trigger = cur.fetchone() is not None
            if not has_trigger:
                cur.execute(
                    '''
                    CREATE TRIGGER set_timestamp_customer_payments
                    BEFORE UPDATE ON customer_payments
                    FOR EACH ROW
                    EXECUTE PROCEDURE trigger_set_timestamp();
                    '''
                )

            conn.commit()
            payment_schema_migration_complete = True
            app.logger.info("Customer payment schema migration complete.")
        except Exception as migration_error:
            if conn:
                conn.rollback()
            app.logger.error("Customer payment schema migration failed: %s", migration_error)
        finally:
            if cur:
                cur.close()
            if conn:
                conn.close()


def ensure_item_schema():
    global item_schema_migration_complete, item_schema_migration_last_attempt

    if item_schema_migration_complete:
        return

    now = time.monotonic()
    if now - item_schema_migration_last_attempt < MIGRATION_RETRY_INTERVAL_SECONDS:
        return

    with invoice_number_migration_lock:
        if item_schema_migration_complete:
            return

        now = time.monotonic()
        if now - item_schema_migration_last_attempt < MIGRATION_RETRY_INTERVAL_SECONDS:
            return

        item_schema_migration_last_attempt = now
        conn = None
        cur = None

        try:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute('ALTER TABLE items ADD COLUMN IF NOT EXISTS purchase_price NUMERIC(10, 2) NOT NULL DEFAULT 0.00;')
            cur.execute(
                '''
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint WHERE conname = 'items_purchase_price_check'
                    ) THEN
                        ALTER TABLE items ADD CONSTRAINT items_purchase_price_check CHECK (purchase_price >= 0);
                    END IF;
                END $$;
                '''
            )
            conn.commit()
            item_schema_migration_complete = True
            app.logger.info("Item schema migration complete.")
        except Exception as migration_error:
            if conn:
                conn.rollback()
            app.logger.error("Item schema migration failed: %s", migration_error)
        finally:
            if cur:
                cur.close()
            if conn:
                conn.close()


@app.before_request
def run_startup_migrations():
    global item_schema_migration_complete, item_schema_migration_last_attempt
    global payment_schema_migration_complete, payment_schema_migration_last_attempt
    global invoice_number_migration_complete, invoice_number_migration_last_attempt

    if (
        item_schema_migration_complete
        and payment_schema_migration_complete
        and invoice_number_migration_complete
    ):
        return

    now = time.monotonic()
    last_attempt = max(
        item_schema_migration_last_attempt,
        payment_schema_migration_last_attempt,
        invoice_number_migration_last_attempt,
    )
    if now - last_attempt < MIGRATION_RETRY_INTERVAL_SECONDS:
        return

    fast_check_needed = False
    with invoice_number_migration_lock:
        if (
            item_schema_migration_complete
            and payment_schema_migration_complete
            and invoice_number_migration_complete
        ):
            return

        conn = None
        cur = None
        try:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute(
                '''
                SELECT
                    EXISTS(
                        SELECT 1 FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = 'items' AND column_name = 'purchase_price'
                    ),
                    EXISTS(
                        SELECT 1 FROM information_schema.tables
                        WHERE table_schema = 'public' AND table_name = 'customer_payments'
                    ),
                    EXISTS(
                        SELECT 1 FROM information_schema.tables
                        WHERE table_schema = 'public' AND table_name = 'payment_allocations'
                    ),
                    EXISTS(
                        SELECT 1 FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = 'line_items' AND column_name = 'line_order'
                    ),
                    EXISTS(
                        SELECT 1 FROM information_schema.tables
                        WHERE table_schema = 'public' AND table_name = 'invoices'
                    );
                '''
            )
            has_purchase_price, has_payments, has_allocations, has_line_order, has_invoices = cur.fetchone()
            has_legacy_inv = False
            if has_invoices:
                cur.execute("SELECT EXISTS(SELECT 1 FROM invoices WHERE UPPER(invoice_number) LIKE 'INV%' LIMIT 1);")
                has_legacy_inv = bool(cur.fetchone()[0])

            if has_purchase_price:
                item_schema_migration_complete = True
            if has_payments and has_allocations and has_line_order:
                payment_schema_migration_complete = True
            if has_invoices and not has_legacy_inv:
                invoice_number_migration_complete = True

            fast_check_needed = not (
                item_schema_migration_complete
                and payment_schema_migration_complete
                and invoice_number_migration_complete
            )
            if not fast_check_needed:
                return
        except Exception as check_error:
            app.logger.error("Startup migration fast-check failed: %s", check_error)
            fast_check_needed = True
        finally:
            if cur:
                cur.close()
            if conn:
                conn.close()

    if fast_check_needed:
        ensure_item_schema()
        ensure_customer_payment_schema()
        ensure_invoice_number_migration()


# --- Database Connection ---
def get_db_connection():
    database_url = next(
        (
            os.environ.get(key, '').strip()
            for key in (
                'INVOICE_PILOT_DATABASE_URL_POOLED',
                'INVOICE_PILOT_POSTGRES_URL',
                'INVOICE_PILOT_DATABASE_URL',
                'DATABASE_URL',
                'POSTGRES_URL',
            )
            if os.environ.get(key, '').strip()
        ),
        None,
    )
    if database_url:
        parsed = urlparse(database_url)
        if 'sslmode=' not in database_url and parsed.hostname not in ('localhost', '127.0.0.1', 'database'):
            sep = '&' if '?' in database_url else '?'
            database_url = f"{database_url}{sep}sslmode=require"
        return psycopg2.connect(database_url)

    conn = psycopg2.connect(
        host=os.environ.get('DB_HOST', 'localhost'),
        database=os.environ.get('DB_NAME', 'postgres'),
        user=os.environ.get('DB_USER', 'postgres'),
        password=os.environ.get('DB_PASSWORD')
    )
    return conn

# --- Error Handling ---
@app.errorhandler(404)
def not_found(error):
    return jsonify({'error': 'Not Found'}), 404

@app.errorhandler(500)
def internal_error(error):
    app.logger.error('Server Error: %s', error)
    return jsonify({'error': 'Internal Server Error', 'message': str(error)}), 500

# --- API Endpoints ---

# -- Customer Management --

@app.route('/api/customers', methods=['GET'])
def get_customers():
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('SELECT id, name, phone, created_at, updated_at FROM customers ORDER BY created_at DESC;')
        customers = cur.fetchall()
        cur.close()
        conn.close()

        customer_list = []
        for customer in customers:
            customer_list.append({
                "id": customer[0],
                "name": customer[1],
                "phone": customer[2],
                "created_at": customer[3],
                "updated_at": customer[4]
            })
        return jsonify(customer_list)
    except Exception as e:
        print(e)
        return internal_error(e)

@app.route('/api/customers', methods=['POST'])
def create_customer():
    try:
        data = request.get_json()
        name = data.get('name')
        phone = data.get('phone')

        if not name or not phone:
            return jsonify({'error': 'Missing name or phone'}), 400

        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('INSERT INTO customers (name, phone) VALUES (%s, %s) RETURNING id;', (name, phone))
        new_customer_id = cur.fetchone()[0]
        conn.commit()
        cur.close()
        conn.close()

        return jsonify({'id': new_customer_id, 'name': name, 'phone': phone}), 201
    except Exception as e:
        print(e)
        return internal_error(e)


@app.route('/api/customers/<uuid:customer_id>', methods=['PUT'])
def update_customer(customer_id):
    try:
        data = request.get_json()
        name = data.get('name')
        phone = data.get('phone')

        if not name or not phone:
            return jsonify({'error': 'Missing name or phone'}), 400

        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute(
            'UPDATE customers SET name = %s, phone = %s, updated_at = NOW() WHERE id = %s RETURNING id;',
            (name, phone, str(customer_id))
        )
        updated_customer_id = cur.fetchone()
        conn.commit()
        cur.close()
        conn.close()

        if updated_customer_id:
            return jsonify({'id': str(customer_id), 'name': name, 'phone': phone})
        else:
            return jsonify({'error': 'Customer not found'}), 404
    except Exception as e:
        print(e)
        return internal_error(e)

@app.route('/api/customers/<uuid:customer_id>', methods=['DELETE'])
def delete_customer(customer_id):
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('DELETE FROM customers WHERE id = %s RETURNING id;', (str(customer_id),))
        deleted_customer_id = cur.fetchone()
        conn.commit()
        cur.close()
        conn.close()

        if deleted_customer_id:
            return jsonify({'message': 'Customer deleted successfully'})
        else:
            return jsonify({'error': 'Customer not found'}), 404
    except Exception as e:
        print(e)
        return internal_error(e)


@app.route('/api/customers/search', methods=['GET'])
def search_customers():
    try:
        query = request.args.get('q', '').strip()
        conn = get_db_connection()
        cur = conn.cursor()

        if query:
            cur.execute(
                '''SELECT id, name, phone FROM customers
                   WHERE name ILIKE %s OR phone ILIKE %s
                   ORDER BY name ASC LIMIT 20;''',
                (f'%{query}%', f'%{query}%')
            )
        else:
            cur.execute('SELECT id, name, phone FROM customers ORDER BY name ASC LIMIT 20;')

        customers = cur.fetchall()
        cur.close()
        conn.close()

        return jsonify([{
            "id": c[0], "name": c[1], "phone": c[2]
        } for c in customers])
    except Exception as e:
        print(e)
        return internal_error(e)


def _run_customers_import(rows):
    conn = None
    cur = None
    try:
        total_rows = len(rows)
        yield ('progress', {
            'processed': 0,
            'total': total_rows,
            'percent': 0,
            'message': f'Preparing {total_rows} customer(s)...',
        })

        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('SELECT id, name, phone FROM customers FOR UPDATE;')
        existing_rows = cur.fetchall()

        existing_by_phone = {}
        for customer_id, existing_name, existing_phone in existing_rows:
            phone_key = (existing_phone or '').strip()
            if phone_key and phone_key not in existing_by_phone:
                existing_by_phone[phone_key] = {
                    'id': str(customer_id),
                    'name': existing_name,
                    'phone': phone_key,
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
                errors.append(f'Row {idx}: missing customer name')
                continue

            raw_phone = (
                row.get('phone')
                if 'phone' in row
                else (row.get('phone_number') if 'phone_number' in row else row.get('mobile'))
            )
            phone = str(raw_phone or '').strip()
            if not phone:
                errors.append(f'Row {idx} ({name}): missing phone')
                continue
            if len(phone) > 50:
                errors.append(f'Row {idx} ({name}): phone exceeds 50 characters')
                continue

            existing = existing_by_phone.get(phone)
            if existing:
                if (existing['name'] or '').strip() != name or existing['phone'] != phone:
                    pending_updates[existing['id']] = (existing['id'], name, phone)
                    existing['name'] = name
                    updated_count += 1
            elif phone in pending_inserts:
                if pending_inserts[phone] != (name, phone):
                    pending_inserts[phone] = (name, phone)
                    updated_count += 1
            else:
                pending_inserts[phone] = (name, phone)
                inserted_count += 1

        insert_rows = list(pending_inserts.values())
        update_rows = list(pending_updates.values())
        total_work = max(len(insert_rows) + len(update_rows), 1)
        processed = 0

        if insert_rows:
            processed = yield from execute_in_progress_chunks(
                cur,
                'INSERT INTO customers (name, phone) VALUES %s;',
                insert_rows,
                'Adding customers',
                processed,
                total_work,
            )

        if update_rows:
            processed = yield from execute_in_progress_chunks(
                cur,
                '''
                UPDATE customers AS c
                SET name = v.name::text,
                    phone = v.phone::varchar(50),
                    updated_at = NOW()
                FROM (VALUES %s) AS v(id, name, phone)
                WHERE c.id = v.id::uuid;
                ''',
                update_rows,
                'Updating customers',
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


@app.route('/api/customers/import', methods=['POST'])
def import_customers():
    try:
        payload = request.get_json()
        if isinstance(payload, dict):
            rows = payload.get('customers', [])
        elif isinstance(payload, list):
            rows = payload
        else:
            return jsonify({'error': 'Request body must be a JSON object with a "customers" array'}), 400

        if not isinstance(rows, list):
            return jsonify({'error': '"customers" must be an array'}), 400

        if request.args.get('stream') == '1':
            return stream_ndjson_events(_run_customers_import(rows))

        return jsonify(consume_import_events(_run_customers_import(rows)))
    except Exception as e:
        print(e)
        return internal_error(e)


@app.route('/api/customers/export', methods=['GET'])
def export_customers_csv():
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('SELECT name, phone FROM customers ORDER BY name ASC, phone ASC;')
        rows = cur.fetchall()
        cur.close()
        conn.close()

        output = io.StringIO()
        writer = csv.writer(output, lineterminator='\r\n')
        writer.writerow(['name', 'phone'])
        for name, phone in rows:
            writer.writerow([
                (name or '').strip(),
                (phone or '').strip(),
            ])

        csv_bytes = ('\ufeff' + output.getvalue()).encode('utf-8')
        return Response(
            csv_bytes,
            mimetype='text/csv; charset=utf-8',
            headers={'Content-Disposition': 'attachment; filename="customers_export.csv"'},
        )
    except Exception as e:
        print(e)
        return internal_error(e)


# -- Item & Price Management --

def parse_non_negative_decimal(value, field_name):
    try:
        amount = Decimal(str(value).strip())
    except (TypeError, ValueError, InvalidOperation):
        return None, f'{field_name} must be a valid number'

    if not amount.is_finite() or amount < Decimal('0'):
        return None, f'{field_name} must be 0 or greater'

    return amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), None


def normalize_item_group_key(group_name):
    cleaned = (group_name or '').strip().lower()
    if cleaned in ('', 'uncategorized'):
        return ''
    return cleaned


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


@app.route('/api/items', methods=['GET'])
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

@app.route('/api/items', methods=['POST'])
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

@app.route('/api/items/<uuid:item_id>', methods=['PUT'])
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


@app.route('/api/items/import', methods=['POST'])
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


@app.route('/api/items/export', methods=['GET'])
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


@app.route('/api/items/search', methods=['GET'])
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


@app.route('/api/items/groups', methods=['GET'])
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


# -- Invoice Management --

def determine_invoice_status(total, amount_paid, unpaid_status='pending'):
    if total <= 0:
        return 'paid'
    if amount_paid <= 0:
        return unpaid_status
    if amount_paid >= total:
        return 'paid'
    return 'partially-paid'

def calculate_invoice_total(line_items):
    total = sum((item['quantity'] * item['unitPrice'] for item in line_items), Decimal('0'))
    return total.quantize(Decimal('1'), rounding=ROUND_HALF_UP)

def parse_decimal_amount(value, field_name):
    try:
        amount = Decimal(str(value))
    except (TypeError, ValueError, InvalidOperation):
        return None, f'{field_name} must be a valid number'

    try:
        if amount <= Decimal('0'):
            return None, f'{field_name} must be greater than 0'
    except InvalidOperation:
        return None, f'{field_name} must be a valid number'

    if not amount.is_finite():
        return None, f'{field_name} must be a valid number'

    return amount, None

def get_table_columns(cur, table_name):
    cur.execute(
        '''
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = %s;
        ''',
        (table_name,)
    )
    return {row[0] for row in cur.fetchall()}

def pick_column(columns, candidates):
    for candidate in candidates:
        if candidate in columns:
            return candidate
    return None

def fetchone_as_dict(cur):
    row = cur.fetchone()
    if not row:
        return None
    return {desc[0]: row[idx] for idx, desc in enumerate(cur.description)}

def fetchall_as_dicts(cur):
    rows = cur.fetchall()
    columns = [desc[0] for desc in cur.description]
    return [{col: row[idx] for idx, col in enumerate(columns)} for row in rows]

def decimal_or_zero(value):
    if value is None:
        return Decimal('0')
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))

def ensure_customer_exists(cur, customer_id):
    cur.execute('SELECT id FROM customers WHERE id = %s;', (str(customer_id),))
    return cur.fetchone() is not None

def resolve_payment_schema(cur):
    customer_payment_columns = get_table_columns(cur, 'customer_payments')
    payment_allocation_columns = get_table_columns(cur, 'payment_allocations')

    if not customer_payment_columns:
        return None, 'customer_payments table is not available'
    if not payment_allocation_columns:
        return None, 'payment_allocations table is not available'

    payment_amount_col = pick_column(customer_payment_columns, ['amount', 'payment_amount'])
    payment_date_col = pick_column(customer_payment_columns, ['payment_date', 'paymentDate', 'paymentdate', 'date'])
    payment_note_col = pick_column(customer_payment_columns, ['note', 'notes', 'remark', 'remarks', 'description'])
    payment_created_col = pick_column(customer_payment_columns, ['created_at', payment_date_col])
    payment_updated_col = pick_column(customer_payment_columns, ['updated_at'])
    allocation_payment_fk_col = pick_column(payment_allocation_columns, ['payment_id', 'customer_payment_id'])
    allocation_amount_col = pick_column(payment_allocation_columns, ['allocated_amount', 'amount_allocated', 'amount'])
    allocation_created_col = pick_column(payment_allocation_columns, ['created_at'])

    if (
        not payment_amount_col
        or not payment_date_col
        or 'customer_id' not in customer_payment_columns
    ):
        return None, 'customer_payments schema is missing required columns'

    if (
        not allocation_payment_fk_col
        or not allocation_amount_col
        or 'invoice_id' not in payment_allocation_columns
    ):
        return None, 'payment_allocations schema is missing required columns'

    return {
        'payment_amount_col': payment_amount_col,
        'payment_date_col': payment_date_col,
        'payment_note_col': payment_note_col,
        'payment_created_col': payment_created_col,
        'payment_updated_col': payment_updated_col,
        'allocation_payment_fk_col': allocation_payment_fk_col,
        'allocation_amount_col': allocation_amount_col,
        'allocation_created_col': allocation_created_col
    }, None

def recompute_customers_allocations_bulk(cur, customer_ids, schema):
    normalized_cids = list({str(cid) for cid in customer_ids if cid})
    if not normalized_cids:
        return {
            "updatedInvoices": [],
            "paymentAllocatedTotals": {},
            "paymentUnallocatedTotals": {},
            "totalUnallocatedCredit": Decimal('0'),
        }

    payment_amount_col = schema['payment_amount_col']
    payment_date_col = schema['payment_date_col']
    payment_created_col = schema['payment_created_col']
    allocation_payment_fk_col = schema['allocation_payment_fk_col']
    allocation_amount_col = schema['allocation_amount_col']

    payment_created_order = f', {payment_created_col} ASC' if payment_created_col else ''
    cur.execute(
        f'''
        SELECT id, customer_id, {payment_amount_col} AS payment_amount
        FROM customer_payments
        WHERE customer_id = ANY(%s::uuid[])
        ORDER BY customer_id ASC, {payment_date_col} ASC{payment_created_order}, id ASC
        FOR UPDATE;
        ''',
        (normalized_cids,)
    )
    payments = fetchall_as_dicts(cur)

    cur.execute(
        '''
        SELECT id, customer_id, total, amount_paid, status
        FROM invoices
        WHERE customer_id = ANY(%s::uuid[])
        ORDER BY customer_id ASC, issue_date ASC, created_at ASC, id ASC
        FOR UPDATE;
        ''',
        (normalized_cids,)
    )
    invoices = fetchall_as_dicts(cur)

    cur.execute(
        f'''
        DELETE FROM payment_allocations pa
        USING customer_payments cp
        WHERE pa.{allocation_payment_fk_col} = cp.id
          AND cp.customer_id = ANY(%s::uuid[]);
        ''',
        (normalized_cids,)
    )

    payments_by_customer = {}
    for payment in payments:
        payments_by_customer.setdefault(str(payment['customer_id']), []).append(payment)

    invoices_by_customer = {}
    for invoice in invoices:
        invoices_by_customer.setdefault(str(invoice['customer_id']), []).append(invoice)

    payment_allocated_totals = {}
    payment_unallocated_totals = {}
    allocations_to_insert = []
    updated_invoices = []
    invoices_to_update = []

    for cid in normalized_cids:
        cust_payments = payments_by_customer.get(cid, [])
        cust_invoices = invoices_by_customer.get(cid, [])

        invoice_states = [
            {
                'id': inv['id'],
                'total': decimal_or_zero(inv['total']),
                'prev_amount_paid': decimal_or_zero(inv.get('amount_paid')),
                'prev_status': inv['status'],
                'amount_paid': Decimal('0'),
                'unpaid_status': 'draft' if inv['status'] == 'draft' else 'pending',
            }
            for inv in cust_invoices
        ]

        invoice_idx = 0
        for payment in cust_payments:
            payment_id = payment['id']
            remaining_amount = decimal_or_zero(payment['payment_amount'])
            payment_allocated_totals[payment_id] = Decimal('0')

            while remaining_amount > Decimal('0') and invoice_idx < len(invoice_states):
                invoice_state = invoice_states[invoice_idx]
                amount_due = invoice_state['total'] - invoice_state['amount_paid']
                if amount_due <= Decimal('0'):
                    invoice_idx += 1
                    continue

                allocated_amount = min(remaining_amount, amount_due)
                allocations_to_insert.append((str(payment_id), str(invoice_state['id']), allocated_amount))

                invoice_state['amount_paid'] += allocated_amount
                payment_allocated_totals[payment_id] += allocated_amount
                remaining_amount -= allocated_amount

                if invoice_state['amount_paid'] >= invoice_state['total']:
                    invoice_idx += 1

            payment_unallocated_totals[payment_id] = remaining_amount

        for invoice_state in invoice_states:
            new_status = determine_invoice_status(
                invoice_state['total'],
                invoice_state['amount_paid'],
                invoice_state['unpaid_status']
            )
            if (
                invoice_state['prev_amount_paid'].quantize(Decimal('0.01'))
                != invoice_state['amount_paid'].quantize(Decimal('0.01'))
                or invoice_state['prev_status'] != new_status
            ):
                invoices_to_update.append((str(invoice_state['id']), invoice_state['amount_paid'], new_status))
            updated_invoices.append({
                "id": invoice_state['id'],
                "status": new_status,
                "amountPaid": invoice_state['amount_paid'],
                "amount_paid": invoice_state['amount_paid']
            })

    if allocations_to_insert:
        execute_values(
            cur,
            f'''
            INSERT INTO payment_allocations ({allocation_payment_fk_col}, invoice_id, {allocation_amount_col})
            VALUES %s;
            ''',
            allocations_to_insert,
            page_size=500,
        )

    if invoices_to_update:
        execute_values(
            cur,
            '''
            UPDATE invoices AS inv
            SET amount_paid = v.amount_paid::numeric(10, 2),
                status = v.status::invoice_status,
                updated_at = NOW()
            FROM (VALUES %s) AS v(id, amount_paid, status)
            WHERE inv.id = v.id::uuid;
            ''',
            invoices_to_update,
            page_size=500,
        )

    total_unallocated_credit = sum(payment_unallocated_totals.values(), Decimal('0'))
    return {
        "updatedInvoices": updated_invoices,
        "paymentAllocatedTotals": payment_allocated_totals,
        "paymentUnallocatedTotals": payment_unallocated_totals,
        "totalUnallocatedCredit": total_unallocated_credit
    }


def recompute_customer_allocations(cur, customer_id, schema):
    return recompute_customers_allocations_bulk(cur, [customer_id], schema)

def fetch_customer_payments_payload(cur, customer_id, schema):
    payment_amount_col = schema['payment_amount_col']
    payment_date_col = schema['payment_date_col']
    payment_note_col = schema['payment_note_col']
    payment_created_col = schema['payment_created_col']
    payment_updated_col = schema['payment_updated_col']
    allocation_payment_fk_col = schema['allocation_payment_fk_col']
    allocation_amount_col = schema['allocation_amount_col']
    allocation_created_col = schema['allocation_created_col']

    note_select = f'cp.{payment_note_col} AS payment_note,' if payment_note_col else 'NULL AS payment_note,'
    payment_created_select = f'cp.{payment_created_col} AS payment_created_at,' if payment_created_col else 'NULL AS payment_created_at,'
    payment_updated_select = f'cp.{payment_updated_col} AS payment_updated_at,' if payment_updated_col else 'NULL AS payment_updated_at,'
    allocation_created_select = f'pa.{allocation_created_col} AS allocation_created_at,' if allocation_created_col else 'NULL AS allocation_created_at,'
    payment_created_order = f', cp.{payment_created_col} DESC' if payment_created_col else ''
    allocation_order = 'allocation_created_at ASC NULLS LAST, pa.id ASC NULLS LAST' if allocation_created_col else 'pa.id ASC NULLS LAST'

    cur.execute(
        f'''
        SELECT
            cp.id AS payment_id,
            cp.customer_id,
            cp.{payment_amount_col} AS payment_amount,
            cp.{payment_date_col} AS payment_date,
            {note_select}
            {payment_created_select}
            {payment_updated_select}
            pa.id AS allocation_id,
            pa.invoice_id,
            pa.{allocation_amount_col} AS allocation_amount,
            {allocation_created_select}
            inv.invoice_number,
            inv.status AS invoice_status
        FROM customer_payments cp
        LEFT JOIN payment_allocations pa ON pa.{allocation_payment_fk_col} = cp.id
        LEFT JOIN invoices inv ON inv.id = pa.invoice_id
        WHERE cp.customer_id = %s
        ORDER BY cp.{payment_date_col} DESC{payment_created_order}, {allocation_order};
        ''',
        (str(customer_id),)
    )
    rows = fetchall_as_dicts(cur)

    payment_map = {}
    ordered_ids = []
    for row in rows:
        payment_id = row['payment_id']
        if payment_id not in payment_map:
            payment_map[payment_id] = {
                "id": payment_id,
                "customerId": row['customer_id'],
                "customer_id": row['customer_id'],
                "amount": row['payment_amount'],
                "paymentDate": row['payment_date'],
                "payment_date": row['payment_date'],
                "note": row['payment_note'],
                "createdAt": row['payment_created_at'],
                "created_at": row['payment_created_at'],
                "updatedAt": row['payment_updated_at'],
                "updated_at": row['payment_updated_at'],
                "allocations": []
            }
            ordered_ids.append(payment_id)

        if row['allocation_id'] is not None:
            payment_map[payment_id]["allocations"].append({
                "id": row['allocation_id'],
                "paymentId": payment_id,
                "payment_id": payment_id,
                "invoiceId": row['invoice_id'],
                "invoice_id": row['invoice_id'],
                "allocatedAmount": row['allocation_amount'],
                "allocated_amount": row['allocation_amount'],
                "invoiceNumber": row['invoice_number'],
                "invoice_number": row['invoice_number'],
                "invoiceStatus": row['invoice_status'],
                "invoice_status": row['invoice_status'],
                "createdAt": row['allocation_created_at'],
                "created_at": row['allocation_created_at']
            })

    payments = []
    total_unallocated_credit = Decimal('0')
    for payment_id in ordered_ids:
        payment = payment_map[payment_id]
        allocated_total = sum(
            (decimal_or_zero(allocation['allocatedAmount']) for allocation in payment['allocations']),
            Decimal('0')
        )
        unallocated_amount = decimal_or_zero(payment['amount']) - allocated_total
        if unallocated_amount < Decimal('0'):
            unallocated_amount = Decimal('0')

        payment['allocatedAmountTotal'] = allocated_total
        payment['allocated_amount_total'] = allocated_total
        payment['unallocatedAmount'] = unallocated_amount
        payment['unallocated_amount'] = unallocated_amount

        total_unallocated_credit += unallocated_amount
        payments.append(payment)

    customer_credit = {
        "totalUnallocated": total_unallocated_credit,
        "total_unallocated": total_unallocated_credit
    }
    return {
        "customerId": str(customer_id),
        "customer_id": str(customer_id),
        "payments": payments,
        "customerCredit": customer_credit,
        "customer_credit": customer_credit
    }

def validate_line_items(line_items):
    if not isinstance(line_items, list) or len(line_items) == 0:
        return None, 'At least one line item is required'

    normalized_items = []
    for item in line_items:
        description = item.get('description')
        quantity = item.get('quantity')
        unit_price = item.get('unitPrice')

        if not description or quantity is None or unit_price is None:
            return None, 'Each line item must include description, quantity, and unitPrice'

        try:
            quantity_value = int(quantity)
            unit_price_value = Decimal(str(unit_price))
        except (TypeError, ValueError, InvalidOperation):
            return None, 'Line item quantity and unitPrice must be valid numbers'

        if quantity_value <= 0:
            return None, 'Line item quantity must be greater than 0'
        if unit_price_value < Decimal('0'):
            return None, 'Line item unitPrice must be 0 or greater'

        normalized_items.append({
            "itemId": item.get('itemId') or item.get('item_id'),
            "description": description,
            "group_name": item.get('group_name'),
            "quantity": quantity_value,
            "unitPrice": unit_price_value
        })

    return normalized_items, None

def fetch_invoice_details(cur, invoice_id):
    cur.execute(
        '''
        SELECT i.id, i.invoice_number, i.customer_id, c.name as customer_name, c.phone as customer_phone,
               i.issue_date, i.status, i.total, i.amount_paid, i.created_at, i.updated_at
        FROM invoices i
        JOIN customers c ON i.customer_id = c.id
        WHERE i.id = %s;
        ''',
        (invoice_id,)
    )
    invoice = cur.fetchone()
    if not invoice:
        return None

    cur.execute(
        '''
        SELECT li.id, li.item_id, li.description, li.group_name, li.quantity, li.unit_price, i.name, li.line_order
        FROM line_items li
        LEFT JOIN items i ON li.item_id = i.id
        WHERE li.invoice_id = %s
        ORDER BY li.line_order ASC, li.id ASC;
        ''',
        (invoice_id,)
    )
    line_items = cur.fetchall()

    return {
        "id": invoice[0],
        "invoiceNumber": invoice[1],
        "invoice_number": invoice[1],
        "customer": {
            "id": invoice[2],
            "name": invoice[3],
            "phone": invoice[4]
        },
        "customerId": invoice[2],
        "issueDate": invoice[5],
        "issue_date": invoice[5],
        "status": invoice[6],
        "total": invoice[7],
        "amountPaid": invoice[8],
        "amount_paid": invoice[8],
        "createdAt": invoice[9],
        "created_at": invoice[9],
        "updatedAt": invoice[10],
        "updated_at": invoice[10],
        "lineItems": [{
            "id": li[0],
            "itemId": li[1],
            "item_id": li[1],
            "description": li[2],
            "group_name": li[3],
            "quantity": li[4],
            "unitPrice": li[5],
            "unit_price": li[5],
            "itemName": li[6],
            "item_name": li[6],
            "lineOrder": li[7],
            "line_order": li[7]
        } for li in line_items]
    }

@app.route('/api/sales', methods=['GET'])
def get_sales():
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        
        query = '''
            SELECT
                li.id,
                i.issue_date,
                i.status,
                c.id as customer_id,
                c.name as customer_name,
                li.item_id,
                it.name as item_name,
                li.group_name,
                li.description,
                li.quantity,
                li.unit_price,
                (li.quantity * li.unit_price) as total_amount,
                i.id as invoice_id,
                i.invoice_number
            FROM line_items li
            JOIN invoices i ON li.invoice_id = i.id
            JOIN customers c ON i.customer_id = c.id
            LEFT JOIN items it ON li.item_id = it.id
            ORDER BY i.issue_date DESC, i.id DESC;
        '''
        
        cur.execute(query)
        sales = cur.fetchall()
        cur.close()
        conn.close()

        sales_list = []
        for row in sales:
            sales_list.append({
                "id": row[0],
                "issueDate": row[1],
                "status": row[2],
                "customerId": row[3],
                "customerName": row[4],
                "itemId": row[5],
                "itemName": row[6] or row[8], # fallback to description if item_name is null
                "groupName": row[7],
                "description": row[8],
                "quantity": row[9],
                "unitPrice": row[10],
                "totalAmount": row[11],
                "invoiceId": row[12],
                "invoiceNumber": row[13]
            })
            
        return jsonify(sales_list)
    except Exception as e:
        print(e)
        return internal_error(e)

@app.route('/api/invoices', methods=['GET'])
def get_invoices():
    try:
        customer_id = request.args.get('customerId')
        conn = get_db_connection()
        cur = conn.cursor()
        
        query = '''
            SELECT
                i.id,
                i.invoice_number,
                i.customer_id,
                c.name as customer_name,
                c.phone as customer_phone,
                i.issue_date,
                i.status,
                i.total,
                i.amount_paid,
                i.created_at,
                i.updated_at
            FROM invoices i
            JOIN customers c ON i.customer_id = c.id
        '''
        params = []
        if customer_id:
            query += ' WHERE i.customer_id = %s'
            params.append(customer_id)
            
        query += ' ORDER BY i.created_at DESC, i.issue_date DESC, i.id DESC;'
        
        cur.execute(query, tuple(params))
        invoices = cur.fetchall()
        cur.close()
        conn.close()

        invoice_list = []
        for inv in invoices:
            invoice_list.append({
                "id": inv[0],
                "invoiceNumber": inv[1],
                "customer": {
                    "id": inv[2],
                    "name": inv[3],
                    "phone": inv[4]
                },
                "customerId": inv[2],
                "issueDate": inv[5],
                "status": inv[6],
                "total": inv[7],
                "amountPaid": inv[8],
                "createdAt": inv[9],
                "created_at": inv[9],
                "updatedAt": inv[10],
                "updated_at": inv[10]
            })
        print("Invoice List before jsonify:", invoice_list)
        return jsonify(invoice_list)
    except Exception as e:
        print(e)
        return internal_error(e)

@app.route('/api/invoices/<uuid:invoice_id>', methods=['GET'])
def get_invoice_by_id(invoice_id):
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        invoice_details = fetch_invoice_details(cur, str(invoice_id))
        cur.close()
        conn.close()

        if not invoice_details:
            return jsonify({'error': 'Invoice not found'}), 404

        return jsonify(invoice_details)
    except Exception as e:
        print(e)
        return internal_error(e)

def generate_invoice_number(cur):
    cur.execute("SELECT invoice_number FROM invoices;")
    max_number = 0
    for (inv_num,) in cur.fetchall():
        normalized = (inv_num or '').strip().upper()
        if not normalized.startswith('EST-'):
            continue
        suffix = extract_trailing_number(normalized)
        if suffix is not None and suffix > max_number:
            max_number = suffix
    return f'EST-{max_number + 1:04d}'


def parse_flexible_date(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10]) if re.match(r'^\d{4}-\d{2}-\d{2}', raw) else date.fromisoformat(raw)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(raw.replace('Z', '+00:00')).date()
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(raw).date()
    except (TypeError, ValueError):
        return None


def parse_flexible_timestamp(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace('Z', '+00:00'))
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None


def try_parse_uuid(value):
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return str(uuid.UUID(raw))
    except (ValueError, AttributeError):
        return None


@app.route('/api/invoices/export', methods=['GET'])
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


@app.route('/api/invoices/import', methods=['POST'])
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

@app.route('/api/invoices', methods=['POST'])
def create_invoice():
    conn = None
    cur = None
    try:
        data = request.get_json() or {}
        customer_id = data.get('customerId')
        issue_date = data.get('issueDate')
        status = data.get('status', 'pending')
        line_items = data.get('lineItems')

        if not customer_id or not issue_date or not line_items:
            return jsonify({'error': 'Missing required fields'}), 400

        normalized_line_items, validation_error = validate_line_items(line_items)
        if validation_error:
            return jsonify({'error': validation_error}), 400

        total = calculate_invoice_total(normalized_line_items)

        customer_id = str(customer_id)
        conn = get_db_connection()
        cur = conn.cursor()

        # Generate invoice number
        invoice_number = generate_invoice_number(cur)

        # Create invoice
        cur.execute(
            'INSERT INTO invoices (customer_id, issue_date, status, total, invoice_number) VALUES (%s, %s, %s, %s, %s) RETURNING id;',
            (customer_id, issue_date, status, total, invoice_number)
        )
        invoice_id = cur.fetchone()[0]

        # Create line items
        for idx, item in enumerate(normalized_line_items):
            cur.execute(
                '''
                INSERT INTO line_items (invoice_id, item_id, description, group_name, quantity, unit_price, line_order)
                VALUES (%s, %s, %s, %s, %s, %s, %s);
                ''',
                (
                    invoice_id,
                    item.get('itemId'),
                    item['description'],
                    item.get('group_name'),
                    item['quantity'],
                    item['unitPrice'],
                    idx
                )
            )

        payment_schema, schema_error = resolve_payment_schema(cur)
        if schema_error:
            return jsonify({'error': schema_error}), 500
        recompute_customer_allocations(cur, customer_id, payment_schema)

        conn.commit()
        return jsonify({'id': invoice_id, 'invoice_number': invoice_number, 'status': 'Invoice created'}), 201
    except Exception as e:
        if conn:
            conn.rollback()
        print(e)
        return internal_error(e)
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()

@app.route('/api/invoices/<uuid:invoice_id>', methods=['PUT'])
def update_invoice(invoice_id):
    conn = None
    cur = None
    try:
        data = request.get_json() or {}
        customer_id = data.get('customerId')
        issue_date = data.get('issueDate')
        line_items = data.get('lineItems')

        if not customer_id or not issue_date or not line_items:
            return jsonify({'error': 'Missing required fields'}), 400

        normalized_line_items, validation_error = validate_line_items(line_items)
        if validation_error:
            return jsonify({'error': validation_error}), 400

        total = calculate_invoice_total(normalized_line_items)
        customer_id = str(customer_id)

        conn = get_db_connection()
        cur = conn.cursor()

        cur.execute('SELECT customer_id, status FROM invoices WHERE id = %s FOR UPDATE;', (str(invoice_id),))
        existing_invoice = cur.fetchone()
        if not existing_invoice:
            return jsonify({'error': 'Invoice not found'}), 404

        previous_customer_id = str(existing_invoice[0])
        current_status = existing_invoice[1]

        cur.execute(
            '''
            UPDATE invoices
            SET customer_id = %s, issue_date = %s, total = %s, status = %s, updated_at = NOW()
            WHERE id = %s;
            ''',
            (customer_id, issue_date, total, current_status, str(invoice_id))
        )

        cur.execute('DELETE FROM line_items WHERE invoice_id = %s;', (str(invoice_id),))

        for idx, item in enumerate(normalized_line_items):
            cur.execute(
                '''
                INSERT INTO line_items (invoice_id, item_id, description, group_name, quantity, unit_price, line_order)
                VALUES (%s, %s, %s, %s, %s, %s, %s);
                ''',
                (
                    str(invoice_id),
                    item.get('itemId'),
                    item['description'],
                    item.get('group_name'),
                    item['quantity'],
                    item['unitPrice'],
                    idx
                )
            )

        payment_schema, schema_error = resolve_payment_schema(cur)
        if schema_error:
            return jsonify({'error': schema_error}), 500

        recompute_customer_allocations(cur, previous_customer_id, payment_schema)
        if previous_customer_id != customer_id:
            recompute_customer_allocations(cur, customer_id, payment_schema)

        invoice_details = fetch_invoice_details(cur, str(invoice_id))
        conn.commit()
        return jsonify({'status': 'Invoice updated', 'invoice': invoice_details})
    except Exception as e:
        if conn:
            conn.rollback()
        print(e)
        return internal_error(e)
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()

@app.route('/api/invoices/<uuid:invoice_id>', methods=['DELETE'])
def delete_invoice(invoice_id):
    conn = None
    cur = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        cur.execute('SELECT customer_id FROM invoices WHERE id = %s FOR UPDATE;', (str(invoice_id),))
        existing_invoice = cur.fetchone()
        if not existing_invoice:
            return jsonify({'error': 'Invoice not found'}), 404
        customer_id = str(existing_invoice[0])

        payment_allocation_columns = get_table_columns(cur, 'payment_allocations')
        if payment_allocation_columns and 'invoice_id' in payment_allocation_columns:
            cur.execute('DELETE FROM payment_allocations WHERE invoice_id = %s;', (str(invoice_id),))

        cur.execute('DELETE FROM invoices WHERE id = %s;', (str(invoice_id),))

        payment_schema, schema_error = resolve_payment_schema(cur)
        if schema_error:
            return jsonify({'error': schema_error}), 500
        recompute_result = recompute_customer_allocations(cur, customer_id, payment_schema)

        conn.commit()
        customer_credit = {
            "totalUnallocated": recompute_result['totalUnallocatedCredit'],
            "total_unallocated": recompute_result['totalUnallocatedCredit']
        }
        return jsonify({
            'message': 'Invoice deleted successfully',
            'customerId': customer_id,
            'customer_id': customer_id,
            'customerCredit': customer_credit,
            'customer_credit': customer_credit
        })
    except Exception as e:
        if conn:
            conn.rollback()
        print(e)
        return internal_error(e)
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()

@app.route('/api/invoices/<uuid:invoice_id>/payment', methods=['PATCH'])
def update_invoice_payment(invoice_id):
    return jsonify({
        'error': 'Invoice-level payment endpoint has been removed. Use /api/customers/<customer_id>/payments.'
    }), 410

@app.route('/api/customers/<uuid:customer_id>/payments', methods=['POST'])
def create_customer_payment(customer_id):
    conn = None
    cur = None
    try:
        data = request.get_json() or {}
        amount_raw = data.get('amount')
        if amount_raw is None and 'paymentAmount' in data:
            amount_raw = data.get('paymentAmount')
        payment_date_raw = data.get('paymentDate') or data.get('payment_date')
        note = data.get('note') if 'note' in data else None

        if amount_raw is None:
            return jsonify({'error': 'Missing amount'}), 400

        payment_amount, amount_error = parse_decimal_amount(amount_raw, 'amount')
        if amount_error:
            return jsonify({'error': amount_error}), 400

        if payment_date_raw:
            try:
                payment_date = date.fromisoformat(str(payment_date_raw))
            except ValueError:
                return jsonify({'error': 'paymentDate must be a valid date (YYYY-MM-DD)'}), 400
        else:
            payment_date = date.today()

        conn = get_db_connection()
        cur = conn.cursor()

        if not ensure_customer_exists(cur, customer_id):
            return jsonify({'error': 'Customer not found'}), 404

        payment_schema, schema_error = resolve_payment_schema(cur)
        if schema_error:
            return jsonify({'error': schema_error}), 500

        payment_amount_col = payment_schema['payment_amount_col']
        payment_date_col = payment_schema['payment_date_col']
        payment_note_col = payment_schema['payment_note_col']

        if 'note' in data and not payment_note_col:
            return jsonify({'error': 'customer_payments schema does not support note field'}), 400

        insert_columns = ['customer_id', payment_amount_col, payment_date_col]
        insert_values = [str(customer_id), payment_amount, payment_date]
        if payment_note_col and 'note' in data:
            insert_columns.append(payment_note_col)
            insert_values.append(note)

        insert_sql = f'''
            INSERT INTO customer_payments ({", ".join(insert_columns)})
            VALUES ({", ".join(["%s"] * len(insert_columns))})
            RETURNING id;
        '''
        cur.execute(insert_sql, insert_values)
        payment_id = cur.fetchone()[0]

        recompute_result = recompute_customer_allocations(cur, customer_id, payment_schema)
        payload = fetch_customer_payments_payload(cur, customer_id, payment_schema)
        payment_response = next(
            (payment for payment in payload['payments'] if str(payment['id']) == str(payment_id)),
            None
        )

        conn.commit()
        return jsonify({
            'status': 'Payment recorded',
            'payment': payment_response,
            'customerId': payload['customerId'],
            'customer_id': payload['customer_id'],
            'customerCredit': payload['customerCredit'],
            'customer_credit': payload['customer_credit'],
            'updatedInvoices': recompute_result['updatedInvoices']
        }), 201
    except Exception as e:
        if conn:
            conn.rollback()
        print(e)
        return internal_error(e)
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()

@app.route('/api/customers/<uuid:customer_id>/payments/<uuid:payment_id>', methods=['PUT'])
def update_customer_payment(customer_id, payment_id):
    conn = None
    cur = None
    try:
        data = request.get_json() or {}
        has_amount = 'amount' in data or 'paymentAmount' in data
        has_payment_date = 'paymentDate' in data or 'payment_date' in data
        has_note = 'note' in data

        if not has_amount and not has_payment_date and not has_note:
            return jsonify({'error': 'Provide at least one of amount, paymentDate, or note'}), 400

        payment_amount = None
        if has_amount:
            amount_input = data.get('amount')
            if amount_input is None and 'paymentAmount' in data:
                amount_input = data.get('paymentAmount')
            payment_amount, amount_error = parse_decimal_amount(amount_input, 'amount')
            if amount_error:
                return jsonify({'error': amount_error}), 400

        payment_date = None
        if has_payment_date:
            payment_date_raw = data.get('paymentDate') if 'paymentDate' in data else data.get('payment_date')
            if payment_date_raw is None:
                return jsonify({'error': 'paymentDate must be a valid date (YYYY-MM-DD)'}), 400
            try:
                payment_date = date.fromisoformat(str(payment_date_raw))
            except ValueError:
                return jsonify({'error': 'paymentDate must be a valid date (YYYY-MM-DD)'}), 400

        conn = get_db_connection()
        cur = conn.cursor()

        if not ensure_customer_exists(cur, customer_id):
            return jsonify({'error': 'Customer not found'}), 404

        payment_schema, schema_error = resolve_payment_schema(cur)
        if schema_error:
            return jsonify({'error': schema_error}), 500

        payment_note_col = payment_schema['payment_note_col']
        payment_amount_col = payment_schema['payment_amount_col']
        payment_date_col = payment_schema['payment_date_col']
        payment_updated_col = payment_schema['payment_updated_col']

        if has_note and not payment_note_col:
            return jsonify({'error': 'customer_payments schema does not support note field'}), 400

        cur.execute(
            '''
            SELECT id
            FROM customer_payments
            WHERE id = %s AND customer_id = %s
            FOR UPDATE;
            ''',
            (str(payment_id), str(customer_id))
        )
        if not cur.fetchone():
            return jsonify({'error': 'Payment not found'}), 404

        set_clauses = []
        set_values = []
        if has_amount:
            set_clauses.append(f'{payment_amount_col} = %s')
            set_values.append(payment_amount)
        if has_payment_date:
            set_clauses.append(f'{payment_date_col} = %s')
            set_values.append(payment_date)
        if has_note:
            set_clauses.append(f'{payment_note_col} = %s')
            set_values.append(data.get('note'))
        if payment_updated_col:
            set_clauses.append(f'{payment_updated_col} = NOW()')

        cur.execute(
            f'''
            UPDATE customer_payments
            SET {", ".join(set_clauses)}
            WHERE id = %s AND customer_id = %s;
            ''',
            set_values + [str(payment_id), str(customer_id)]
        )

        recompute_result = recompute_customer_allocations(cur, customer_id, payment_schema)
        payload = fetch_customer_payments_payload(cur, customer_id, payment_schema)
        payment_response = next(
            (payment for payment in payload['payments'] if str(payment['id']) == str(payment_id)),
            None
        )

        conn.commit()
        return jsonify({
            'status': 'Payment updated',
            'payment': payment_response,
            'customerId': payload['customerId'],
            'customer_id': payload['customer_id'],
            'customerCredit': payload['customerCredit'],
            'customer_credit': payload['customer_credit'],
            'updatedInvoices': recompute_result['updatedInvoices']
        })
    except Exception as e:
        if conn:
            conn.rollback()
        print(e)
        return internal_error(e)
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()

@app.route('/api/customers/<uuid:customer_id>/payments/<uuid:payment_id>', methods=['DELETE'])
def delete_customer_payment(customer_id, payment_id):
    conn = None
    cur = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        if not ensure_customer_exists(cur, customer_id):
            return jsonify({'error': 'Customer not found'}), 404

        payment_schema, schema_error = resolve_payment_schema(cur)
        if schema_error:
            return jsonify({'error': schema_error}), 500

        allocation_payment_fk_col = payment_schema['allocation_payment_fk_col']
        cur.execute(
            '''
            SELECT id
            FROM customer_payments
            WHERE id = %s AND customer_id = %s
            FOR UPDATE;
            ''',
            (str(payment_id), str(customer_id))
        )
        if not cur.fetchone():
            return jsonify({'error': 'Payment not found'}), 404

        cur.execute(
            f'DELETE FROM payment_allocations WHERE {allocation_payment_fk_col} = %s;',
            (str(payment_id),)
        )
        cur.execute(
            'DELETE FROM customer_payments WHERE id = %s AND customer_id = %s;',
            (str(payment_id), str(customer_id))
        )

        recompute_result = recompute_customer_allocations(cur, customer_id, payment_schema)
        payload = fetch_customer_payments_payload(cur, customer_id, payment_schema)

        conn.commit()
        return jsonify({
            'status': 'Payment deleted',
            'deletedPaymentId': str(payment_id),
            'deleted_payment_id': str(payment_id),
            'customerId': payload['customerId'],
            'customer_id': payload['customer_id'],
            'customerCredit': payload['customerCredit'],
            'customer_credit': payload['customer_credit'],
            'updatedInvoices': recompute_result['updatedInvoices']
        })
    except Exception as e:
        if conn:
            conn.rollback()
        print(e)
        return internal_error(e)
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()

@app.route('/api/customers/<uuid:customer_id>/payments', methods=['GET'])
def get_customer_payments(customer_id):
    conn = None
    cur = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        if not ensure_customer_exists(cur, customer_id):
            return jsonify({'error': 'Customer not found'}), 404

        payment_schema, schema_error = resolve_payment_schema(cur)
        if schema_error:
            return jsonify({'error': schema_error}), 500

        payload = fetch_customer_payments_payload(cur, customer_id, payment_schema)
        return jsonify(payload)
    except Exception as e:
        print(e)
        return internal_error(e)
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()


@app.route('/api/items/<uuid:item_id>/history', methods=['GET'])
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

if __name__ == '__main__':
    app.run(debug=True, port=5001)
