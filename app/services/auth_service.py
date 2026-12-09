"""
Read-only lookups in the shared <AUTH_DB_SCHEMA>.users directory (owned by
321Theater; PortPatrol never writes it).

Access is gated on the two cross-app flags, exactly as Leash does:
  * is_app_user  -- may sign in to / use PortPatrol
  * is_app_admin -- may add, pause and remove switches
They are independent: an admin needs both. Passwords are Werkzeug (scrypt)
hashes; this app only ever verifies them.
"""
from __future__ import annotations

from typing import Optional

from flask import current_app
from werkzeug.security import check_password_hash, generate_password_hash

from app import db as dbm

# Unknown usernames are checked against this so a miss takes as long as a
# wrong password (no user enumeration by timing).
_DUMMY_HASH = generate_password_hash("__portpatrol_dummy_not_a_password__")

_COLS = ("id, username, password_hash, display_name, role, is_readonly,"
         " is_app_user, is_app_admin, must_change_password")


def _users() -> str:
    return "%s.users" % dbm.ident(current_app.config["AUTH_DB_SCHEMA"].strip())


def _shape(row) -> dict:
    d = dict(row)
    d["display_name"] = d.get("display_name") or d.get("username")
    for k in ("is_app_user", "is_app_admin", "must_change_password", "is_readonly"):
        d[k] = bool(d.get(k))
    return d


def get_user_by_username(username: str) -> Optional[dict]:
    """The user, or None. Raises DatabaseUnavailable when the directory is down."""
    rows = dbm.query("SELECT %s FROM %s WHERE username = %%s LIMIT 1" % (_COLS, _users()),
                     (username,))
    return _shape(rows[0]) if rows else None


def get_user_flags(user_id: int) -> Optional[dict]:
    """Fresh access flags, or None if the account no longer exists.
    Raises DatabaseUnavailable when the directory is down (fail closed)."""
    rows = dbm.query(
        "SELECT id, username, display_name, role, is_readonly, is_app_user, is_app_admin,"
        " must_change_password FROM %s WHERE id = %%s LIMIT 1" % _users(), (user_id,))
    return _shape(rows[0]) if rows else None


def password_ok(user: Optional[dict], password: str) -> bool:
    if user is None:
        check_password_hash(_DUMMY_HASH, password)
        return False
    return check_password_hash(user.get("password_hash") or _DUMMY_HASH, password)
