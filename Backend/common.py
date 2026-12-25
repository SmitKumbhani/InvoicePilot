"""Shared helpers: streaming imports, parsing, row conversion."""
import json
import re
import time
import uuid
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime

from flask import Response, stream_with_context
from psycopg2.extras import execute_values

PROGRESS_INTERVAL_SECONDS = 5.0


def normalize_item_group_key(group_name):
    cleaned = (group_name or '').strip().lower()
    if cleaned in ('', 'uncategorized'):
        return ''
    return cleaned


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


def extract_trailing_number(value):
    match = re.search(r'(\d+)$', value or "")
    return int(match.group(1)) if match else None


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
