import atexit
import logging
import os
import threading
import psycopg2
import psycopg2.extras
import psycopg2.pool
from config import Config

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Threaded connection pool (lazy singleton for sync services / Celery workers)
# ---------------------------------------------------------------------------

_pool_lock = threading.Lock()
_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_POOL_MIN_CONN = int(os.getenv("DB_SYNC_POOL_MIN", "1"))
_POOL_MAX_CONN = int(os.getenv("DB_SYNC_POOL_MAX", "16"))


def get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """Return the lazily initialized ThreadedConnectionPool for sync DB paths."""
    global _pool
    if _pool is not None and not getattr(_pool, "closed", False):
        return _pool
    with _pool_lock:
        if _pool is None or getattr(_pool, "closed", False):
            _pool = psycopg2.pool.ThreadedConnectionPool(
                minconn=_POOL_MIN_CONN,
                maxconn=_POOL_MAX_CONN,
                dsn=Config.DATABASE_URL,
                cursor_factory=psycopg2.extras.RealDictCursor,
            )
            log.info(
                "[database] Initialized ThreadedConnectionPool (min=%d, max=%d)",
                _POOL_MIN_CONN,
                _POOL_MAX_CONN,
            )
        return _pool


def close_pool() -> None:
    """Close all connections in the sync ThreadedConnectionPool."""
    global _pool
    with _pool_lock:
        if _pool is not None:
            try:
                _pool.closeall()
            except Exception as exc:
                log.debug("[database] close_pool warning: %s", exc)
            _pool = None


atexit.register(close_pool)


# ---------------------------------------------------------------------------
# Connection factory
# ---------------------------------------------------------------------------

def get_connection():
    """Return a pooled psycopg2 connection with RealDictCursor as the default cursor.

    Behaviour intentionally mirrors the old SQLite helper so every call-site
    that uses ``with get_connection() as conn:`` continues to work:
    - Entering the context manager returns the connection itself.
    - Exiting commits on success, rolls back on exception, and returns the
      connection to the ThreadedConnectionPool (discarding broken sockets).
    - ``conn.execute(sql, params)`` returns a cursor whose rows support
      both index access (row[0]) and key access (row['col']), matching
      the old sqlite3.Row factory behaviour.
    """
    pool = get_pool()
    conn = pool.getconn()
    # Replace stale/closed pooled connections transparently
    if getattr(conn, "closed", 0) != 0:
        try:
            pool.putconn(conn, close=True)
        except Exception:
            pass
        conn = pool.getconn()
    conn.autocommit = False
    return _ConnectionWrapper(conn, pool=pool)


class _ConnectionWrapper:
    """Thin wrapper that adds ``.execute()`` directly on the connection object,
    matching the sqlite3 ``conn.execute()`` shortcut, while returning pooled
    connections cleanly on exit/close."""

    def __init__(self, conn, pool: psycopg2.pool.ThreadedConnectionPool | None = None):
        self._conn = conn
        self._pool = pool
        self._released = False

    # ---- context-manager protocol ----------------------------------------

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        broken = False
        try:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        except Exception:
            broken = True
            raise
        finally:
            self._release(close_broken=broken or getattr(self._conn, "closed", 0) != 0)
        return False   # do not suppress exceptions

    def _release(self, *, close_broken: bool = False) -> None:
        if self._released:
            return
        self._released = True
        if self._pool is not None and not getattr(self._pool, "closed", False):
            try:
                self._pool.putconn(self._conn, close=close_broken)
                return
            except Exception as exc:
                log.debug("[database] putconn failed, closing directly: %s", exc)
        try:
            self._conn.close()
        except Exception:
            pass

    # ---- forwarded helpers ------------------------------------------------

    def execute(self, sql: str, params=None):
        cur = self._conn.cursor()
        if params is not None:
            cur.execute(sql, params)
        else:
            cur.execute(sql)
        return cur

    def cursor(self):
        return self._conn.cursor()

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._release(close_broken=getattr(self._conn, "closed", 0) != 0)


# ---------------------------------------------------------------------------
# Schema initialisation
# ---------------------------------------------------------------------------

def init_db() -> None:
    """Apply schema.sql on startup (idempotent — uses CREATE IF NOT EXISTS equivalents)."""
    schema_path = os.path.join(os.path.dirname(__file__), 'models', 'schema.sql')
    with open(schema_path, 'r') as f:
        schema = f.read()

    # Apply Schwab schema (modular approach)
    schwab_schema_path = os.path.join(os.path.dirname(__file__), '..', 'momentum_screener', 'db', 'schema_schwab.sql')
    if os.path.exists(schwab_schema_path):
        with open(schwab_schema_path, 'r') as f:
            schema += "\n" + f.read()

    # Apply Alert Config migration (modular approach)
    config_migration_path = os.path.join(os.path.dirname(__file__), 'sql', 'migrate_alert_config.sql')
    if os.path.exists(config_migration_path):
        with open(config_migration_path, 'r') as f:
            schema += "\n" + f.read()

    # Split on semicolons so each statement runs individually
    # (psycopg2 does not support executescript)
    statements = [s.strip() for s in schema.split(';') if s.strip()]
    with get_connection() as conn:
        for stmt in statements:
            conn.execute(stmt)


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

def get_db_status() -> bool:
    """Health-check: returns True if DB is reachable."""
    try:
        with get_connection() as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False
