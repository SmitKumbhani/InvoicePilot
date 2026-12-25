"""Invoice status/totals and customer-payment allocation engine."""
from decimal import Decimal, ROUND_HALF_UP

from psycopg2.extras import execute_values

from common import decimal_or_zero, fetchall_as_dicts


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
