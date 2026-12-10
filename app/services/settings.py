"""
App settings, stored in the settings table and edited by PortPatrol admins
on the Settings page. .env holds only what is needed to reach the database
(plus a few server-level items, see config.py).

    from app.services import settings
    settings.get("rx_min_dbm")          # typed value
    settings.load()                     # all of them, as a dict

Values are cached per process for CACHE_S seconds, so a change made on the
Settings page reaches every process (and the poller) within that time.
A key with no row in the table has its default.

Upgrading from a version that kept these in .env: migrate() copies any that
are set in the environment into the table once (import_from_env), so nothing
has to be entered again. After that the table wins and the .env lines can go.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass

from app import db as dbm
from app.util import valid_address

logger = logging.getLogger("portpatrol.settings")
CACHE_S = 15


@dataclass(frozen=True)
class Setting:
    key: str
    group: str
    label: str
    kind: str                      # int, float, bool, choice, host, url, community
    default: object
    help: str = ""
    lo: float | None = None
    hi: float | None = None
    choices: tuple = ()
    secret: bool = False           # never rendered, never logged
    env: str = ""                  # the old .env name, imported once on upgrade
    unit: str = ""


FACILITIES = ("local0", "local1", "local2", "local3", "local4", "local5", "local6",
              "local7", "user", "daemon")

# How the Overview's Top issues box treats each kind of problem: critical
# (red, listed first), warning (amber, after the critical ones) or off.
ISSUE_LEVELS = ("critical", "warning", "off")

SPEC: tuple[Setting, ...] = (
    Setting("snmp_community", "SNMP polling", "Default community string", "community", "public",
            "Used for switches added without their own. Leave blank to keep the current one.",
            secret=True, env="SNMP_COMMUNITY"),
    Setting("poll_interval", "SNMP polling", "Poll every", "int", 60, "", 10, 3600,
            env="POLL_INTERVAL", unit="seconds"),
    Setting("snmp_timeout", "SNMP polling", "Timeout per request", "float", 3.0, "", 0.5, 30,
            env="SNMP_TIMEOUT", unit="seconds"),
    Setting("snmp_retries", "SNMP polling", "Retries per request", "int", 1, "", 0, 5,
            env="SNMP_RETRIES"),

    Setting("rx_min_dbm", "Alarms", "Optic receive floor", "float", -7.0,
            "Optics receiving below this are marked and logged as OPTIC_LOW.", -40, 5,
            env="RX_MIN_DBM", unit="dBm"),
    Setting("optic_hysteresis_db", "Alarms", "Optic recovery margin", "float", 0.5,
            "OPTIC_OK is logged once the level is this far above the floor, so a level "
            "sitting on the floor can't flap.", 0, 5, env="OPTIC_HYSTERESIS_DB", unit="dB"),
    Setting("error_clear_minutes", "Alarms", "Port errors clear after", "int", 15,
            "PORT_ERRORS_CLEAR is logged after this long without new errors.", 1, 1440,
            env="ERROR_CLEAR_MINUTES", unit="minutes"),
    Setting("flap_threshold", "Alarms", "Link flapping after", "int", 3,
            "LINK_FLAP is logged when a port's link goes up or down this many times within "
            "the window below. A change between two polls counts once, a quick down-and-up "
            "twice.", 2, 1000, unit="changes"),
    Setting("flap_window_minutes", "Alarms", "Link flap window", "int", 15,
            "LINK_FLAP_CLEAR is logged once a whole window passes with no change.", 1, 1440,
            unit="minutes"),
    Setting("flap_scope", "Alarms", "Watch link flaps on", "choice", "modules",
            "modules = ports with an SFP module only (uplinks, fiber). all = every port, "
            "including desk ports where a PC rebooting looks like flapping.",
            choices=("modules", "all")),
    Setting("retention_days", "Alarms", "Keep history for", "int", 30,
            "Older samples are deleted every hour.", 1, 3650, env="RETENTION_DAYS", unit="days"),

    Setting("issue_no_light", "Top issues", "Optic with no light", "choice", "critical",
            "An optic reporting loss of signal: a dark or unplugged fiber. "
            "Set to off if you unplug things often.", choices=ISSUE_LEVELS),
    Setting("issue_low_optic", "Top issues", "Optic below the floor", "choice", "critical",
            "Receive level under the optic floor (above).", choices=ISSUE_LEVELS),
    Setting("issue_port_errors", "Top issues", "New port errors", "choice", "warning",
            "Errors counted on a port in the last 15 minutes.", choices=ISSUE_LEVELS),
    Setting("issue_link_flap", "Top issues", "Link flapping", "choice", "warning",
            "A port flapping by the rules above (Alarms).", choices=ISSUE_LEVELS),
    Setting("issue_switch_down", "Top issues", "Switch not responding", "choice", "off",
            "The switch did not answer SNMP. It always shows in its own section either way.",
            choices=ISSUE_LEVELS),

    Setting("syslog_enabled", "Syslog", "Send to syslog", "bool", True,
            "Events and audit lines. Everything is in the service journal either way.",
            env="SYSLOG_ENABLED"),
    Setting("syslog_host", "Syslog", "Syslog server", "host", "",
            "Empty = this server's own syslog (/dev/log).", env="SYSLOG_HOST"),
    Setting("syslog_port", "Syslog", "Port", "int", 514, "", 1, 65535, env="SYSLOG_PORT"),
    Setting("syslog_protocol", "Syslog", "Protocol", "choice", "udp",
            "TCP is newline-framed and reconnects by itself.", choices=("udp", "tcp"),
            env="SYSLOG_PROTOCOL"),
    Setting("syslog_facility", "Syslog", "Facility", "choice", "local0", choices=FACILITIES,
            env="SYSLOG_FACILITY"),
    Setting("syslog_detail", "Syslog", "Send", "choice", "events",
            "events = the event lines (SWITCH_DOWN, PORT_ERRORS, OPTIC_LOW, sign-ins, ...) "
            "plus any warning or error, such as a failed poll. everything = also the "
            "routine information lines. The service journal always has everything.",
            choices=("events", "everything")),
    Setting("syslog_format", "Syslog", "Message format", "choice", "rfc5424",
            "Header sent to a syslog server, both naming the app PortPatrol. "
            "rfc5424 = modern (APP-NAME field), rfc3164 = classic BSD (PortPatrol[pid]: tag).",
            choices=("rfc5424", "rfc3164")),

    Setting("forgot_password_url", "Sign-in", "Password page", "url", "",
            "Where people change their password (321Theater). Linked from the sign-in page.",
            env="AUTH_FORGOT_PASSWORD_URL"),
)
BY_KEY = {s.key: s for s in SPEC}
SECRET_KEY_ROW = "_flask_secret_key"      # internal, never on the page

_lock = threading.Lock()
_cache: dict = {"values": None, "at": 0.0, "fetched": 0.0}
_apply_lock = threading.Lock()
_listeners: list = []


def defaults() -> dict:
    return {s.key: s.default for s in SPEC}


def parse(spec: Setting, raw) -> object:
    """Typed value from text, or ValueError with a message for the page."""
    text = "" if raw is None else str(raw).strip()
    if spec.kind == "bool":
        if text.lower() in ("1", "true", "yes", "on"):
            return True
        if text.lower() in ("0", "false", "no", "off", ""):
            return False
        raise ValueError("must be on or off")
    if spec.kind in ("int", "float"):
        try:
            value = int(text) if spec.kind == "int" else float(text)
        except ValueError:
            raise ValueError("must be a %s" % ("whole number" if spec.kind == "int" else "number"))
        if spec.lo is not None and not spec.lo <= value <= spec.hi:
            raise ValueError("must be between %g and %g" % (spec.lo, spec.hi))
        return value
    if spec.kind == "choice":
        if text.lower() not in spec.choices:
            raise ValueError("must be one of: " + ", ".join(spec.choices))
        return text.lower()
    if spec.kind == "host":
        if text and not valid_address(text):
            raise ValueError("must be an IPv4 address or hostname, or empty")
        return text
    if spec.kind == "url":
        if text and (len(text) > 300 or not re.match(r"^https?://[^\s<>\"']+$", text)):
            raise ValueError("must be an http:// or https:// address, or empty")
        return text
    if spec.kind == "community":
        if not text or len(text) > 64 or not text.isprintable():
            raise ValueError("must be 1 to 64 printable characters")
        return text
    raise ValueError("unknown setting type")


def _store(value) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def on_change(fn) -> None:
    """fn(values) runs after every load whose values differ from the last."""
    _listeners.append(fn)


def load(force: bool = False) -> dict:
    """All settings, typed. Raises DatabaseUnavailable like any query."""
    now = time.monotonic()
    with _lock:
        if not force and _cache["values"] is not None and now - _cache["at"] < CACHE_S:
            return _cache["values"]
    fetched_at = time.monotonic()
    rows = dbm.query("SELECT key, value FROM settings WHERE key = ANY(%s)", (list(BY_KEY),))
    values = defaults()
    for row in rows:
        spec = BY_KEY[row["key"]]
        try:
            values[spec.key] = parse(spec, row["value"])
        except ValueError as exc:
            logger.warning("setting %s in the database is invalid (%s); using the default",
                           spec.key, exc)
    # One at a time from here: two threads must not run the listeners at once
    # (apply_syslog would attach two handlers), and a read that started
    # before the cached one must not put older values back.
    with _apply_lock:
        with _lock:
            if _cache["values"] is not None and fetched_at < _cache["fetched"]:
                return _cache["values"]
            changed = values != _cache["values"]
            _cache.update(values=values, at=now, fetched=fetched_at)
        if changed:
            for fn in _listeners:
                try:
                    fn(values)
                except Exception:
                    logger.exception("settings listener failed")
    return values


def for_display() -> dict:
    """For template context only: the error page for an unreachable database
    renders through the same templates, so this falls back to the last values
    loaded (or the defaults) instead of raising. Routes use load() / get()."""
    try:
        return load()
    except dbm.DatabaseUnavailable:
        return _cache["values"] or defaults()


def get(key: str):
    return load()[key]


def is_set(key: str) -> bool:
    """Whether the key has a row (for secret fields: 'set' vs 'default')."""
    return bool(dbm.query("SELECT 1 FROM settings WHERE key = %s", (key,)))


def save(form: dict, actor: str) -> tuple[list[str], dict[str, str]]:
    """Validate and store the submitted settings. Returns (changed keys,
    errors by key). Nothing is stored unless every value is valid. A secret
    left blank keeps its current value."""
    current = load(force=True)
    new, errors = {}, {}
    for spec in SPEC:
        raw = form.get(spec.key)
        if spec.secret and not (raw or "").strip():
            continue
        if spec.kind == "bool":
            raw = "1" if raw else "0"
        try:
            new[spec.key] = parse(spec, raw)
        except ValueError as exc:
            errors[spec.key] = "%s %s." % (spec.label, exc)
    if errors:
        return [], errors
    changed = [k for k, v in new.items() if v != current[k]]
    if changed:
        with dbm.get_db() as cur:
            for key in changed:
                cur.execute(
                    "INSERT INTO settings (key, value, updated_at, updated_by) VALUES (%s, %s, now(), %s)"
                    " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value,"
                    " updated_at = EXCLUDED.updated_at, updated_by = EXCLUDED.updated_by",
                    (key, _store(new[key]), actor))
        load(force=True)
    return changed, {}


def describe_change(keys) -> str:
    """For the audit line: key=value, secrets as key=(changed)."""
    values = load()
    return " ".join("%s=%s" % (k, "(changed)" if BY_KEY[k].secret else repr(values[k]))
                    for k in keys)


# ---- startup helpers (called from db.migrate / create_app) --------------------

def import_from_env(cur) -> list[str]:
    """Copy settings still set in the environment (an older .env) into the
    table, once: only keys that have no row yet. Invalid values are skipped."""
    cur.execute("SELECT key FROM settings")
    have = {row[0] for row in cur.fetchall()}
    imported = []
    for spec in SPEC:
        raw = os.environ.get(spec.env) if spec.env else None
        if spec.key in have or raw is None or raw.strip() == "":
            continue
        try:
            value = parse(spec, raw)
        except ValueError as exc:
            logger.warning("not importing %s from .env: %s", spec.env, exc)
            continue
        cur.execute("INSERT INTO settings (key, value, updated_by) VALUES (%s, %s, %s)"
                    " ON CONFLICT (key) DO NOTHING", (spec.key, _store(value), ".env"))
        imported.append(spec.env)
    return imported


def flask_secret_key() -> str:
    """The app's Flask secret, generated and stored on first use."""
    with dbm.get_db() as cur:
        cur.execute("INSERT INTO settings (key, value, updated_by) VALUES (%s, %s, 'startup')"
                    " ON CONFLICT (key) DO NOTHING", (SECRET_KEY_ROW, secrets.token_hex(32)))
        cur.execute("SELECT value FROM settings WHERE key = %s", (SECRET_KEY_ROW,))
        return cur.fetchone()["value"]
