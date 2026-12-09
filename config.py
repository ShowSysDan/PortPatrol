"""
Startup configuration, read from the environment (the systemd unit loads
.env with EnvironmentFile=; run.py loads it with python-dotenv).

PortPatrol is PostgreSQL-only. Its own tables live in DATABASE_SCHEMA
(default "portpatrol"); accounts and sign-in sessions are read from the
family's shared schema (AUTH_DB_SCHEMA, normally "shared"), which 321Theater
owns. See README.md -> "Sign-in" and the sister apps' SHARED_AUTH.md.
"""
import os
from datetime import timedelta


def _bool(name, default="0"):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def _int(name, default):
    return int(os.environ.get(name, str(default)))


def _float(name, default):
    return float(os.environ.get(name, str(default)))


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "change-me-in-production")
    MAX_CONTENT_LENGTH = 1024 * 1024              # uploads (switch CSV import)

    # ---- database -----------------------------------------------------------
    # postgresql://USER:PASSWORD@HOST:PORT/DATABASE  (the shared family database)
    DATABASE_URL = os.environ.get("DATABASE_URL", "")
    # This app's own schema. Created on first start.
    DATABASE_SCHEMA = os.environ.get("DATABASE_SCHEMA", "portpatrol")
    # Idle connections kept per process (the pool never makes a request wait).
    DB_POOL_MAX = _int("DB_POOL_MAX", 6)

    # ---- sign-in (shared with 321Theater, Leash, FetchLog, ...) -------------
    # Schema holding the shared users + app_sessions tables. Empty = no sign-in
    # at all; only for a development machine.
    AUTH_DB_SCHEMA = os.environ.get("AUTH_DB_SCHEMA", "shared")
    # Where users change / reset their password (321Theater). Shown on the
    # sign-in page and in the "must change password" banner.
    AUTH_FORGOT_PASSWORD_URL = os.environ.get("AUTH_FORGOT_PASSWORD_URL", "")

    SESSION_COOKIE_NAME = "session"            # must match every family app
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    PERMANENT_SESSION_LIFETIME = timedelta(hours=12)
    SESSION_COOKIE_DOMAIN = os.environ.get("SESSION_COOKIE_DOMAIN") or None
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE")

    # ---- SNMP polling ---------------------------------------------------------
    SNMP_COMMUNITY = os.environ.get("SNMP_COMMUNITY", "public")   # default v2c community
    SNMP_TIMEOUT = _float("SNMP_TIMEOUT", 3)       # seconds per request
    SNMP_RETRIES = _int("SNMP_RETRIES", 1)
    POLL_INTERVAL = max(10, _int("POLL_INTERVAL", 60))   # seconds between polls
    RX_MIN_DBM = _float("RX_MIN_DBM", -7)          # optics receiving below this are marked
    # OPTIC_LOW clears (OPTIC_OK) only once the level is this far above the floor.
    OPTIC_HYSTERESIS_DB = max(0.0, _float("OPTIC_HYSTERESIS_DB", 0.5))
    # PORT_ERRORS_CLEAR after this many minutes without new errors.
    ERROR_CLEAR_MINUTES = max(1, _int("ERROR_CLEAR_MINUTES", 15))
    RETENTION_DAYS = max(1, _int("RETENTION_DAYS", 30))
    # Added to an empty switches table on first start (comma-separated).
    SEED_SWITCHES = [ip.strip() for ip in os.environ.get("SEED_SWITCHES", "").split(",") if ip.strip()]
    # 0 = serve the pages only (another process / server does the polling).
    RUN_POLLER = _bool("RUN_POLLER", "1")

    # ---- syslog ---------------------------------------------------------------
    SYSLOG_ENABLED = _bool("SYSLOG_ENABLED", "1")
    SYSLOG_HOST = os.environ.get("SYSLOG_HOST", "")    # empty = local /dev/log
    SYSLOG_PORT = _int("SYSLOG_PORT", 514)
    SYSLOG_PROTOCOL = os.environ.get("SYSLOG_PROTOCOL", "udp").strip().lower()   # udp or tcp
    SYSLOG_FACILITY = os.environ.get("SYSLOG_FACILITY", "local0")


class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    DEBUG = False

    @classmethod
    def check(cls):
        if cls.SECRET_KEY in (None, "", "change-me-in-production", "change-me-to-a-random-string"):
            raise RuntimeError(
                "SECRET_KEY must be set to a long random value in production "
                "(.env). Generate one with: python3 -c \"import secrets; print(secrets.token_hex(32))\"")
        if not cls.AUTH_DB_SCHEMA.strip():
            raise RuntimeError(
                "AUTH_DB_SCHEMA is empty: production would run with no sign-in. "
                "Set it to the shared schema (normally 'shared').")


config = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "default": DevelopmentConfig,
}
