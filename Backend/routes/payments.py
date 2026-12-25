"""Customer payment routes (create/update/delete/list)."""
from datetime import date

from flask import Blueprint, jsonify, request

from allocations import fetch_customer_payments_payload, recompute_customer_allocations
from common import parse_decimal_amount
from db import get_db_connection
from errors import internal_error
from payment_schema import ensure_customer_exists, resolve_payment_schema

bp = Blueprint('payments', __name__)


@bp.route('/api/customers/<uuid:customer_id>/payments', methods=['POST'])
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

@bp.route('/api/customers/<uuid:customer_id>/payments/<uuid:payment_id>', methods=['PUT'])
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

@bp.route('/api/customers/<uuid:customer_id>/payments/<uuid:payment_id>', methods=['DELETE'])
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

@bp.route('/api/customers/<uuid:customer_id>/payments', methods=['GET'])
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
