"""Resolve the customer-payments schema across historical variants."""

_schema_cache = {}


def _cache_key(cur):
    try:
        params = cur.connection.get_dsn_parameters()
    except Exception:
        return None
    return (
        params.get('host'),
        params.get('port'),
        params.get('dbname'),
        params.get('user'),
    )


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


def ensure_customer_exists(cur, customer_id):
    cur.execute('SELECT id FROM customers WHERE id = %s;', (str(customer_id),))
    return cur.fetchone() is not None

def resolve_payment_schema(cur):
    key = _cache_key(cur)
    if key is not None and key in _schema_cache:
        return _schema_cache[key], None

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

    schema = {
        'payment_amount_col': payment_amount_col,
        'payment_date_col': payment_date_col,
        'payment_note_col': payment_note_col,
        'payment_created_col': payment_created_col,
        'payment_updated_col': payment_updated_col,
        'allocation_payment_fk_col': allocation_payment_fk_col,
        'allocation_amount_col': allocation_amount_col,
        'allocation_created_col': allocation_created_col
    }
    if key is not None:
        _schema_cache[key] = schema
    return schema, None
