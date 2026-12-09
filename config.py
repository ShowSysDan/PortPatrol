"""Settings. Edit the defaults here, or override any of them with an
environment variable of the same name."""
import os


def _get(name, default):
    return os.environ.get(name, default)


# Postgres connection: postgresql://USER:PASSWORD@HOST:PORT/DATABASE
DATABASE_URL = _get("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/switchwatch")

# SNMP v2c community used for any switch that does not have its own.
SNMP_COMMUNITY = _get("SNMP_COMMUNITY", "public")
SNMP_TIMEOUT = float(_get("SNMP_TIMEOUT", "3"))     # seconds per request
SNMP_RETRIES = int(_get("SNMP_RETRIES", "1"))

# Seconds between polls of every enabled switch.
POLL_INTERVAL = int(_get("POLL_INTERVAL", "60"))

# Optics receiving below this level (dBm) are marked on the pages.
RX_MIN_DBM = float(_get("RX_MIN_DBM", "-7"))

# Samples older than this many days are deleted.
RETENTION_DAYS = int(_get("RETENTION_DAYS", "30"))

# Switches added automatically the first time the app starts with an empty
# database. After that, add and remove switches on the Switches page.
SEED_SWITCHES = [ip for ip in _get("SEED_SWITCHES", "10.201.1.5,10.201.1.6,10.201.1.33").split(",") if ip.strip()]

# Web server. 127.0.0.1 = this computer only. Use 0.0.0.0 to let other
# computers on the network open the pages (there is no login).
WEB_HOST = _get("WEB_HOST", "127.0.0.1")
WEB_PORT = int(_get("WEB_PORT", "5000"))

# Set to "0" to run the web pages without the built-in poller
# (for example when poller.py runs as its own process).
RUN_POLLER = _get("RUN_POLLER", "1") == "1"
