"""
Startup configuration, read from the environment (the systemd unit loads
.env with EnvironmentFile=; run.py loads it with python-dotenv).

PortPatrol is PostgreSQL-only. Its own tables live in DATABASE_SCHEMA
(default "portpatrol"); accounts and sign-in sessions are read from the
family's shared schema (AUTH_DB_SCHEMA, normally "shared"), which 321Theater
owns. See README.md -> "Sign-in" and the sister apps' SHARED_AUTH.md.

App settings (SNMP, alarms, syslog, ...) are not here: they are in the
database, see app/services/settings.py.
"""
import os
from datetime import timedelta


def _bool(name, default="0"):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def _int(name, default):
    return int(os.environ.get(name, str(default)))


class Config:
    # Only what is needed to reach the database, plus a few server-level
    # items. Everything else (SNMP, alarms, syslog, ...) is an app setting in
    # the database, edited by admins on the Settings page.

    # Optional. Empty = generated once and kept in the database.
    _secret = os.environ.get("SECRET_KEY", "").strip()
    SECRET_KEY = None if _secret in ("", "change-me-in-production",
                                     "change-me-to-a-random-string") else _secret
    MAX_CONTENT_LENGTH = 1024 * 1024              # uploads (switch CSV import)

    # ---- database -----------------------------------------------------------
    # postgresql://USER:PASSWORD@HOST:PORT/DATABASE  (the shared family database)
    DATABASE_URL = os.environ.get("DATABASE_URL", "")
    # This app's own schema. Created on first start.
    DATABASE_SCHEMA = os.environ.get("DATABASE_SCHEMA", "portpatrol")
    # Idle connections kept per process (the pool never makes a request wait).
    DB_POOL_MAX = _int("DB_POOL_MAX", 6)
    # Schema holding the family's shared users + app_sessions tables (sign-in).
    # Empty = no sign-in at all; only for a development machine.
    AUTH_DB_SCHEMA = os.environ.get("AUTH_DB_SCHEMA", "shared")

    # ---- sign-in cookie (must match the other family apps) ------------------
    # Kept here, not on the Settings page: a wrong value would sign everyone
    # out, including the admin who would have to put it right.
    SESSION_COOKIE_NAME = "session"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    PERMANENT_SESSION_LIFETIME = timedelta(hours=12)
    SESSION_COOKIE_DOMAIN = os.environ.get("SESSION_COOKIE_DOMAIN") or None
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE")

    # 0 = serve the pages only (another process / server does the polling).
    RUN_POLLER = _bool("RUN_POLLER", "1")


class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    DEBUG = False

    @classmethod
    def check(cls):
        if not cls.AUTH_DB_SCHEMA.strip():
            raise RuntimeError(
                "AUTH_DB_SCHEMA is empty: production would run with no sign-in. "
                "Set it to the shared schema (normally 'shared').")


config = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "default": ProductionConfig,     # development only when asked for (FLASK_ENV=development)
}
