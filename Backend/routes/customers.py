"""Customer routes, including bulk credit lookup and CSV import/export."""
import csv
import io

from flask import Blueprint, Response, jsonify, request

from common import consume_import_events, execute_in_progress_chunks, stream_ndjson_events
from db import get_db_connection
from errors import internal_error
from payment_schema import resolve_payment_schema

bp = Blueprint('customers', __name__)


@bp.route('/api/customers', methods=['GET'])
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

@bp.route('/api/customers/credits', methods=['GET'])
def get_customer_credits():
    """Bulk credit lookup: one query for every customer.

    Replaces the frontend fetching each customer's payments individually
    just to compute unallocated credit. Credit per payment is
    max(amount - allocated, 0), summed per customer — identical to the
    per-customer payments payload calculation.
    """
    conn = None
    cur = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        schema, schema_error = resolve_payment_schema(cur)
        if schema_error:
            return jsonify({'error': schema_error}), 500

        payment_amount_col = schema['payment_amount_col']
        allocation_payment_fk_col = schema['allocation_payment_fk_col']
        allocation_amount_col = schema['allocation_amount_col']

        cur.execute(
            f'''
            SELECT
                c.id,
                COALESCE(SUM(GREATEST(cp.{payment_amount_col} - COALESCE(alloc.allocated_total, 0), 0)), 0) AS customer_credit
            FROM customers c
            LEFT JOIN customer_payments cp ON cp.customer_id = c.id
            LEFT JOIN (
                SELECT {allocation_payment_fk_col} AS payment_id,
                       SUM({allocation_amount_col}) AS allocated_total
                FROM payment_allocations
                GROUP BY {allocation_payment_fk_col}
            ) alloc ON alloc.payment_id = cp.id
            GROUP BY c.id;
            '''
        )
        rows = cur.fetchall()

        return jsonify([
            {
                "customerId": row[0],
                "customer_id": row[0],
                "customerCredit": row[1],
                "customer_credit": row[1],
            }
            for row in rows
        ])
    except Exception as e:
        print(e)
        return internal_error(e)
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()

@bp.route('/api/customers', methods=['POST'])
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


@bp.route('/api/customers/<uuid:customer_id>', methods=['PUT'])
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

@bp.route('/api/customers/<uuid:customer_id>', methods=['DELETE'])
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


@bp.route('/api/customers/search', methods=['GET'])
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


@bp.route('/api/customers/import', methods=['POST'])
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


@bp.route('/api/customers/export', methods=['GET'])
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
