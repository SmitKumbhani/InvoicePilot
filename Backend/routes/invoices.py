"""Sales and invoice CRUD routes."""
from flask import Blueprint, jsonify, request

from allocations import calculate_invoice_total, recompute_customer_allocations
from db import get_db_connection
from errors import internal_error
from invoice_helpers import fetch_invoice_details, generate_invoice_number, validate_line_items
from payment_schema import get_table_columns, resolve_payment_schema

bp = Blueprint('invoices', __name__)


@bp.route('/api/sales', methods=['GET'])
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

@bp.route('/api/invoices', methods=['GET'])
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

@bp.route('/api/invoices/<uuid:invoice_id>', methods=['GET'])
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


@bp.route('/api/invoices', methods=['POST'])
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

@bp.route('/api/invoices/<uuid:invoice_id>', methods=['PUT'])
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

@bp.route('/api/invoices/<uuid:invoice_id>', methods=['DELETE'])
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

@bp.route('/api/invoices/<uuid:invoice_id>/payment', methods=['PATCH'])
def update_invoice_payment(invoice_id):
    return jsonify({
        'error': 'Invoice-level payment endpoint has been removed. Use /api/customers/<customer_id>/payments.'
    }), 410
