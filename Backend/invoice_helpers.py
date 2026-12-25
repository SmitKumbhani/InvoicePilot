"""Invoice validation, detail fetching and numbering."""
from decimal import Decimal, InvalidOperation

from common import extract_trailing_number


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

    # Balance due on the customer's other invoices, so callers do not need
    # a second request listing all of the customer's invoices.
    cur.execute(
        '''
        SELECT COALESCE(SUM(GREATEST(total - amount_paid, 0)), 0)
        FROM invoices
        WHERE customer_id = %s AND id <> %s;
        ''',
        (invoice[2], invoice_id)
    )
    previous_balance_due = cur.fetchone()[0]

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
        "previousBalanceDue": previous_balance_due,
        "previous_balance_due": previous_balance_due,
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
