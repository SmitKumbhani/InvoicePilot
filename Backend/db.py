"""Database connection helper.

Connections come from a small per-process pool so requests don't pay a
fresh TCP + TLS + auth handshake to Postgres every time. Callers keep
the existing pattern (``conn = get_db_connection()`` ... ``conn.close()``);
``close()`` on the pooled wrapper rolls back any open transaction and
returns the connection to the pool instead of disconnecting.

Set ``DB_POOL_SIZE=0`` to disable pooling (one fresh connection per call,
the previous behaviour).
"""
import os
import threading
from urllib.parse import urlparse

import psycopg2
from psycopg2 import pool as psycopg2_pool

CONNECT_TIMEOUT_SECONDS = 5

_pool = None
_pool_lock = threading.Lock()
_pool_key = None


def _connect_kwargs():
    """Connection arguments from the environment, as (args, kwargs)."""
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
        return (database_url,), {
            'connect_timeout': CONNECT_TIMEOUT_SECONDS,
            'keepalives': 1,
            'keepalives_idle': 30,
            'keepalives_interval': 10,
            'keepalives_count': 3,
        }

    return (), {
        'host': os.environ.get('DB_HOST', 'localhost'),
        'database': os.environ.get('DB_NAME', 'postgres'),
        'user': os.environ.get('DB_USER', 'postgres'),
        'password': os.environ.get('DB_PASSWORD'),
        'connect_timeout': CONNECT_TIMEOUT_SECONDS,
    }


def _pool_size():
    try:
        return int(os.environ.get('DB_POOL_SIZE', '5'))
    except ValueError:
        return 5


class _PooledConnection:
    """Delegates to a real psycopg2 connection; close() returns it."""

    def __init__(self, conn, owner_pool):
        object.__setattr__(self, '_conn', conn)
        object.__setattr__(self, '_pool', owner_pool)
        object.__setattr__(self, '_returned', False)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, '_conn'), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, '_conn'), name, value)

    def close(self):
        if object.__getattribute__(self, '_returned'):
            return
        object.__setattr__(self, '_returned', True)
        conn = object.__getattribute__(self, '_conn')
        owner_pool = object.__getattribute__(self, '_pool')
        try:
            # Never hand the next request someone else's open transaction.
            conn.rollback()
        except Exception:
            try:
                owner_pool.putconn(conn, close=True)
            except Exception:
                pass
            return
        try:
            owner_pool.putconn(conn)
        except Exception:
            try:
                conn.close()
            except Exception:
                pass


def get_db_connection():
    global _pool, _pool_key
    args, kwargs = _connect_kwargs()
    size = _pool_size()
    if size <= 0:
        return psycopg2.connect(*args, **kwargs)

    # Recreate the pool if the target database changed (tests, env swap).
    key = (args, tuple(sorted((k, str(v)) for k, v in kwargs.items())))
    with _pool_lock:
        if _pool is None or _pool_key != key:
            if _pool is not None:
                try:
                    _pool.closeall()
                except Exception:
                    pass
            _pool = psycopg2_pool.ThreadedConnectionPool(1, size, *args, **kwargs)
            _pool_key = key
        owner_pool = _pool

    conn = owner_pool.getconn()
    if conn.closed:
        # Stale connection (e.g. Neon closed an idle one): discard, retry once.
        owner_pool.putconn(conn, close=True)
        conn = owner_pool.getconn()
    return _PooledConnection(conn, owner_pool)
