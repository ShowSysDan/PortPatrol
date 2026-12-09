"""
PostgreSQL access: one small connection pool per process, PostgreSQL only.

    with get_db() as cur:          # commits on success, rolls back on error
        cur.execute("SELECT ... WHERE id = %s", (switch_id,))
        rows = cur.fetchall()      # RealDictCursor rows: row["col"]

Every connection's search_path is this app's own schema (DATABASE_SCHEMA).
The shared sign-in tables are always referenced schema-qualified
(services/auth_service.py, services/session_service.py), never through
the search_path.

No fallback, fail loud: when PostgreSQL is unconfigured or unreachable,
get_db() raises DatabaseUnavailable. Requests turn that into a 503
(app/__init__.py); the poller logs it and skips the cycle. Never catch it
and carry on with made-up data.
"""
from __future__ import annotations

import logging
import os
import re
import threading
from contextlib import contextmanager

import psycopg2
import psycopg2.extras

logger = logging.getLogger("portpatrol.db")

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DatabaseUnavailable(RuntimeError):
    """PostgreSQL is not configured or cannot be reached."""


def ident(name: str) -> str:
    """Quote a schema name from config. Identifiers can't be bound parameters,
    so refuse anything that isn't a plain identifier."""
    if not name or not _IDENT_RE.match(name):
        raise RuntimeError("Invalid schema name in config: %r" % name)
    return '"%s"' % name


class _Pool:
    """Hands out connections; never makes a caller wait.

    Empty -> open a new connection. Full on return -> close it. A connection
    that is closed or broken is dropped instead of being reused.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._idle: list = []
        self._dsn = ""
        self._schema = ""
        self._max_idle = 4

    def configure(self, dsn: str, schema: str, max_idle: int) -> None:
        with self._lock:
            self._dsn, self._schema, self._max_idle = dsn, schema, max(0, max_idle)
            for conn in self._idle:
                _close_quietly(conn)
            self._idle = []

    def connect(self, schema_search_path: bool = True):
        """A new, unpooled connection (the poller's lock holder, migrations)."""
        if not self._dsn:
            raise DatabaseUnavailable("DATABASE_URL is not set")
        options = "-c search_path=%s" % ident(self._schema) if schema_search_path else None
        try:
            conn = psycopg2.connect(self._dsn, options=options, connect_timeout=5,
                                    application_name="portpatrol")
        except psycopg2.OperationalError as exc:
            raise DatabaseUnavailable(_brief(exc)) from exc
        return conn

    def get(self):
        with self._lock:
            while self._idle:
                conn = self._idle.pop()
                if not conn.closed:
                    return conn
        return self.connect()

    def put(self, conn, broken: bool = False) -> None:
        if broken or conn.closed:
            _close_quietly(conn)
            return
        try:
            conn.rollback()            # never hand on an open transaction
        except Exception:
            _close_quietly(conn)
            return
        with self._lock:
            if len(self._idle) < self._max_idle:
                self._idle.append(conn)
                return
        _close_quietly(conn)


def _close_quietly(conn) -> None:
    try:
        conn.close()
    except Exception:
        pass


def _brief(exc: Exception) -> str:
    """First line of a driver error (never the DSN)."""
    return (str(exc).strip().splitlines() or [type(exc).__name__])[0]


_pool = _Pool()


def init_pool(app) -> None:
    _pool.configure(app.config.get("DATABASE_URL", ""), app.config["DATABASE_SCHEMA"],
                    int(app.config.get("DB_POOL_MAX", 6)))


def raw_connect():
    """An unpooled connection with the app's search_path. Caller closes it."""
    return _pool.connect()


@contextmanager
def get_db():
    """A cursor in one transaction: commit on success, roll back on error."""
    conn = _pool.get()
    broken = False
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            yield cur
        conn.commit()
    except (psycopg2.OperationalError, psycopg2.InterfaceError) as exc:
        broken = True
        raise DatabaseUnavailable(_brief(exc)) from exc
    except Exception:
        try:
            conn.rollback()
        except Exception:
            broken = True
        raise
    finally:
        _pool.put(conn, broken=broken)


def query(sql: str, params=()) -> list:
    with get_db() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def execute(sql: str, params=()) -> int:
    with get_db() as cur:
        cur.execute(sql, params)
        return cur.rowcount


# ---- schema -------------------------------------------------------------------

_MIGRATION_LOCK = "portpatrol:migrate"


def migrate(app) -> None:
    """Create this app's schema and tables. Safe on every start: every
    statement is IF NOT EXISTS, and concurrent starts are serialized by an
    advisory lock. Copies settings an older .env still sets into the settings
    table, once (settings.import_from_env)."""
    schema = app.config["DATABASE_SCHEMA"]
    path = os.path.join(os.path.dirname(__file__), "schema.sql")
    with open(path, encoding="utf-8") as fh:
        ddl = fh.read()
    conn = _pool.connect(schema_search_path=False)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (_MIGRATION_LOCK,))
            cur.execute("CREATE SCHEMA IF NOT EXISTS %s" % ident(schema))
            cur.execute("SET LOCAL search_path TO %s" % ident(schema))
            cur.execute(ddl)
            from app.services.settings import import_from_env
            imported = import_from_env(cur)
        conn.commit()
    finally:
        conn.close()
    logger.info("schema %s ready", schema)
    if imported:
        logger.warning("SETTINGS_IMPORTED from .env: %s. They are edited on the Settings page "
                       "now, and these lines can be removed from .env.", ", ".join(imported))
