"""Database connection helper."""
import os
from urllib.parse import urlparse

import psycopg2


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
