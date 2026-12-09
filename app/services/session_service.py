"""
DB-backed Flask sessions in the family's shared <AUTH_DB_SCHEMA>.app_sessions
table, so signing in to any family app (321Theater, Leash, FetchLog, ...)
signs you in here, and signing out anywhere signs you out everywhere.

The cookie ("session") carries only a 256-bit random sid; the payload lives
in PostgreSQL. Same contract as Leash's session_service.py / SHARED_AUTH.md:
  * a client-supplied sid the server doesn't know is never adopted
    (session-fixation defense); the sid is rotated on login (rotate_sid);
  * expiry 12 h (PERMANENT_SESSION_LIFETIME), written only when the session
    changed, so idle polling doesn't extend it. PortPatrol's own 5-minute
    verdict refresh is not a change for this purpose: it keeps the expiry
    the row already had, so an open live page can't keep a session alive;
  * a session nobody has signed in to (the sign-in form's CSRF token, a
    flash message) lives ANON_LIFETIME, not 12 h, and prune_expired()
    (hourly, from the poller) deletes rows past their expiry, so fetching
    the sign-in page can't fill the shared table;
  * expires_at is compared on the naive UTC clock (utcnow()), as every
    sister app writes it.

Fail closed: if the store can't be read, the request is treated as signed
out (and the auth hook answers 503 when the user directory is down).
Nothing ever falls back to unshared cookie sessions while sign-in is on.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone

import psycopg2.errors
from flask import current_app
from flask.sessions import SessionInterface, SessionMixin
from werkzeug.datastructures import CallbackDict

from app import db as dbm

logger = logging.getLogger("portpatrol.sessions")

_SID_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
ANON_LIFETIME = timedelta(hours=1)
# Keys PortPatrol refreshes on its own (routes/auth.py _current_verdict):
# rewriting only these keeps the row's expiry.
REFRESH_ONLY_KEYS = frozenset({"portpatrol", "username", "display_name"})


def utcnow() -> datetime:
    """Naive UTC, the clock every family app writes app_sessions.expires_at on."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class DBSession(CallbackDict, SessionMixin):
    def __init__(self, initial=None, sid: str | None = None, new: bool = False,
                 store_down: bool = False, expires_at: datetime | None = None):
        def _on_update(s):
            s.modified = True
        CallbackDict.__init__(self, initial, _on_update)
        self.sid = sid
        self.new = new
        self.modified = False
        # The session store could not be read: auth.py answers 503 and
        # save_session writes nothing.
        self.store_down = store_down
        # As loaded, to tell a verdict refresh from a real change.
        self.loaded = dict(initial or {})
        self.expires_at = expires_at


class DBSessionInterface(SessionInterface):
    def __init__(self, auth_schema: str):
        self._t = "%s.app_sessions" % dbm.ident(auth_schema)

    @staticmethod
    def _new_sid() -> str:
        return secrets.token_urlsafe(32)

    def _load(self, sid: str):
        try:
            with dbm.get_db() as cur:
                cur.execute("SELECT data, expires_at FROM %s WHERE sid = %%s" % self._t, (sid,))
                row = cur.fetchone()
                if not row:
                    return {}, False, None
                expires = row["expires_at"]
                if isinstance(expires, str):
                    try:
                        expires = datetime.fromisoformat(expires.split(".")[0].replace("Z", ""))
                    except ValueError:
                        expires = None
                if expires is None or expires < utcnow():
                    cur.execute("DELETE FROM %s WHERE sid = %%s" % self._t, (sid,))
                    return {}, False, None
                raw = row["data"] or "{}"
        except dbm.DatabaseUnavailable:
            raise
        except Exception:
            logger.exception("session load failed")
            return {}, False, None
        try:
            data = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (TypeError, ValueError):
            data = {}
        return (data if isinstance(data, dict) else {}), True, expires

    def open_session(self, app, request):
        sid = request.cookies.get(app.config.get("SESSION_COOKIE_NAME", "session"))
        if sid and _SID_RE.match(sid):
            try:
                data, ok, expires = self._load(sid)
            except dbm.DatabaseUnavailable:
                return DBSession(sid=sid, store_down=True)
            if ok:
                return DBSession(data, sid=sid, new=False, expires_at=expires)
        return DBSession(sid=self._new_sid(), new=True)

    def save_session(self, app, session, response):
        name = app.config.get("SESSION_COOKIE_NAME", "session")
        domain = self.get_cookie_domain(app)
        path = self.get_cookie_path(app)
        if getattr(session, "store_down", False):
            return                        # leave the cookie and the row alone

        if not session:                                  # cleared = sign out everywhere
            if session.modified:
                try:
                    dbm.execute("DELETE FROM %s WHERE sid = %%s" % self._t, (session.sid,))
                except Exception:
                    logger.exception("session delete failed")
                response.delete_cookie(name, domain=domain, path=path)
            return
        if not session.modified and not session.new:
            return
        if not session.get("user_id"):
            expires = utcnow() + ANON_LIFETIME
        elif (not session.new and session.expires_at is not None
              and {k for k in set(session) | set(session.loaded)
                   if session.get(k) != session.loaded.get(k)} <= REFRESH_ONLY_KEYS):
            expires = session.expires_at          # verdict refresh only: same expiry
        else:
            expires = utcnow() + app.permanent_session_lifetime
        try:
            payload = json.dumps(dict(session), default=str)
        except (TypeError, ValueError):
            payload = "{}"
        try:
            dbm.execute(
                "INSERT INTO %s (sid, user_id, data, last_seen, expires_at)"
                " VALUES (%%s, %%s, %%s, CURRENT_TIMESTAMP, %%s)"
                " ON CONFLICT (sid) DO UPDATE SET user_id = EXCLUDED.user_id,"
                " data = EXCLUDED.data, last_seen = CURRENT_TIMESTAMP,"
                " expires_at = EXCLUDED.expires_at" % self._t,
                (session.sid, session.get("user_id"), payload, expires))
        except Exception:
            logger.exception("session save failed")
            return
        response.set_cookie(
            name, session.sid, expires=expires,
            httponly=self.get_cookie_httponly(app), domain=domain, path=path,
            secure=self.get_cookie_secure(app), samesite=self.get_cookie_samesite(app))


def rotate_sid(session) -> None:
    """Give the session a new sid and delete the old row now.

    Login: the signed-in cookie must differ from the pre-login one.
    Logout: after session.clear(), anything written next (a flash message)
    must not re-save the signed-out session under the old sid.
    """
    if not hasattr(session, "sid"):
        return                            # sign-in off: Flask cookie sessions
    old = session.sid
    session.sid = secrets.token_urlsafe(32)
    session.new = True
    session.modified = True
    if old and isinstance(current_app.session_interface, DBSessionInterface):
        try:
            dbm.execute("DELETE FROM %s WHERE sid = %%s" % current_app.session_interface._t, (old,))
        except Exception:
            logger.exception("could not delete the previous session row")


def prune_expired(auth_schema: str) -> int:
    """Delete shared session rows past their expiry (any app's: an expired
    row is dead for every app). Returns how many."""
    with dbm.get_db() as cur:
        cur.execute("DELETE FROM %s.app_sessions WHERE expires_at < %%s" % dbm.ident(auth_schema),
                    (utcnow(),))
        return cur.rowcount


def init_db_sessions(app) -> bool:
    """Install the shared session store. Returns False (cookie sessions) only
    when sign-in is off (AUTH_DB_SCHEMA empty, development)."""
    schema = (app.config.get("AUTH_DB_SCHEMA") or "").strip()
    if not schema:
        logger.warning("AUTH_DB_SCHEMA is empty: sign-in is OFF (development only)")
        return False
    try:
        _ensure_table(schema)
    except psycopg2.errors.InsufficientPrivilege as exc:
        raise RuntimeError(
            "%s.app_sessions does not exist and this database role may not create it. "
            "Start 321Theater once (it creates the table), or GRANT CREATE ON SCHEMA %s "
            "to this role. Row rights needed afterwards: GRANT SELECT, INSERT, UPDATE, "
            "DELETE ON %s.app_sessions." % (schema, schema, schema)) from exc
    app.session_interface = DBSessionInterface(schema)
    logger.info("shared sessions on (schema=%s)", schema)
    return True


def _ensure_table(schema: str) -> None:
    """321Theater normally creates app_sessions. Check first, so a database
    role with only row rights on the shared schema is enough."""
    q = dbm.ident(schema)
    with dbm.get_db() as cur:
        cur.execute("SELECT to_regclass(%s) AS t", ("%s.app_sessions" % q,))
        if cur.fetchone()["t"]:
            cur.execute("SELECT has_table_privilege(%s, 'SELECT, INSERT, UPDATE, DELETE') AS s,"
                        " has_table_privilege(%s, 'SELECT') AS u",
                        ("%s.app_sessions" % q, "%s.users" % q))
            ok = cur.fetchone()
            if not (ok["s"] and ok["u"]):
                raise RuntimeError(
                    "This database role can't use the shared sign-in tables. Needed: "
                    "GRANT USAGE ON SCHEMA {s}; GRANT SELECT ON {s}.users; "
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON {s}.app_sessions".format(s=schema))
            return
        cur.execute("SELECT to_regclass(%s) AS t", ("%s.users" % q,))
        if not cur.fetchone()["t"]:
            raise RuntimeError(
                "%s.users does not exist. Point AUTH_DB_SCHEMA at the shared schema "
                "321Theater created (normally 'shared')." % schema)
        cur.execute(
            "CREATE TABLE IF NOT EXISTS %s.app_sessions ("
            " sid TEXT PRIMARY KEY,"
            " user_id INTEGER REFERENCES %s.users(id) ON DELETE CASCADE,"
            " data TEXT NOT NULL DEFAULT '{}',"
            " created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,"
            " last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,"
            " expires_at TIMESTAMP NOT NULL)" % (q, q))
        cur.execute("CREATE INDEX IF NOT EXISTS idx_app_sessions_expires ON %s.app_sessions(expires_at)" % q)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_app_sessions_user ON %s.app_sessions(user_id)" % q)
