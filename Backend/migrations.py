"""Startup schema migrations (run before requests until complete).

These keep older local/production databases compatible with the current
code. They are idempotent and stop running once everything is in place.
"""
import time
from threading import Lock

from flask import current_app

from common import extract_trailing_number
from db import get_db_connection

invoice_number_migration_lock = Lock()
invoice_number_migration_complete = False
invoice_number_migration_last_attempt = 0.0
MIGRATION_RETRY_INTERVAL_SECONDS = 30
payment_schema_migration_complete = False
payment_schema_migration_last_attempt = 0.0
item_schema_migration_complete = False
item_schema_migration_last_attempt = 0.0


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
            current_app.logger.info("Invoice number migration complete. Updated %s record(s).", migrated_count)
        except Exception as migration_error:
            if conn:
                conn.rollback()
            current_app.logger.error("Invoice number migration failed: %s", migration_error)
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
            current_app.logger.info("Customer payment schema migration complete.")
        except Exception as migration_error:
            if conn:
                conn.rollback()
            current_app.logger.error("Customer payment schema migration failed: %s", migration_error)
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
            current_app.logger.info("Item schema migration complete.")
        except Exception as migration_error:
            if conn:
                conn.rollback()
            current_app.logger.error("Item schema migration failed: %s", migration_error)
        finally:
            if cur:
                cur.close()
            if conn:
                conn.close()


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
            current_app.logger.error("Startup migration fast-check failed: %s", check_error)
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
