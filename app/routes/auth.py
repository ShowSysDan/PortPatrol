"""
Sign-in: login / logout routes and the app-wide before_request hooks.

Same model as Leash (see the sister apps' SHARED_AUTH.md):
  * Sessions are the family's shared sessions, so a session may have been
    made by another app. PortPatrol keeps its OWN verdict in the session
    under "portpatrol" and re-reads the user from the shared directory when
    it is missing, belongs to another user, or is older than 5 minutes.
    Flags written into the session by other apps are never trusted.
  * No is_app_user -> 403 page with a Sign out button; the user stays signed
    in to the other apps. A deleted account ends the session everywhere.
  * Directory unreachable -> 503 (fail closed), never "let them in".
  * Every POST carries the session's CSRF token (hidden form field, or the
    X-CSRF-Token header for fetch()).

AUTH_DB_SCHEMA empty turns all of this off (development only; the
production config refuses to start that way).
"""
from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta
from functools import wraps

from flask import (Blueprint, abort, current_app, flash, g, jsonify, redirect,
                   render_template, request, session, url_for)

from app.db import DatabaseUnavailable
from app.extensions import limiter
from app.services import settings
from app.services.auth_service import get_user_by_username, get_user_flags, password_ok
from app.services.session_service import rotate_sid, utcnow

auth_bp = Blueprint("auth", __name__)
logger = logging.getLogger("portpatrol.auth")
audit = logging.getLogger("portpatrol.audit")

_PUBLIC_ENDPOINTS = frozenset({"auth.login", "auth.login_post", "auth.logout",
                               "auth.logout_page", "static"})
_VERDICT_KEY = "portpatrol"
_RECHECK = timedelta(minutes=5)


def auth_enabled() -> bool:
    return bool((current_app.config.get("AUTH_DB_SCHEMA") or "").strip())


def _wants_json() -> bool:
    return request.is_json or request.path.startswith("/api/")


def safe_next(value: str) -> str:
    """A local path to return to after sign-in, or '' (no open redirects).
    Browsers strip tab/CR/LF, so '/<TAB>/evil.com' would become '//evil.com'."""
    v = (value or "").strip()
    if (not v.startswith("/") or v.startswith("//") or "\\" in v
            or any(ord(c) < 32 or ord(c) == 127 for c in v)):
        return ""
    return v


def csrf_token() -> str:
    tok = session.get("_csrf_token")
    if not tok:
        tok = session["_csrf_token"] = secrets.token_hex(32)
    return tok


def _verdict(user: dict) -> dict:
    return {
        "uid": user["id"],
        "at": utcnow().isoformat(),
        "allowed": bool(user.get("is_app_user")),
        "admin": bool(user.get("is_app_admin")),
        "must_change_password": bool(user.get("must_change_password")),
    }


def _current_verdict():
    """PortPatrol's verdict for the signed-in user, or None when signed out.
    Raises DatabaseUnavailable when the directory can't be read."""
    uid = session.get("user_id")
    if not uid:
        return None
    v = session.get(_VERDICT_KEY)
    if isinstance(v, dict) and v.get("uid") == uid:
        try:
            if utcnow() - datetime.fromisoformat(v.get("at", "")) < _RECHECK:
                return v
        except (TypeError, ValueError):
            pass
    info = get_user_flags(int(uid))
    if info is None:                      # account deleted: void the shared session
        session.clear()
        return None
    v = session[_VERDICT_KEY] = _verdict(info)
    session.setdefault("username", info["username"])
    session.setdefault("display_name", info["display_name"])
    return v


def _populate_session(user: dict) -> None:
    session.clear()                       # drop any pre-login state
    rotate_sid(session)                   # and never reuse the pre-login sid
    session.permanent = True
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session["display_name"] = user.get("display_name") or user["username"]
    # Keys the sister apps read (SHARED_AUTH.md): role under both names.
    session["role"] = session["user_role"] = user.get("role") or "user"
    session["is_readonly"] = bool(user.get("is_readonly"))
    session["is_app_user"] = bool(user.get("is_app_user"))
    session["is_app_admin"] = bool(user.get("is_app_admin"))
    session["must_change_password"] = bool(user.get("must_change_password"))
    session["_role_checked_at"] = utcnow().timestamp()
    session["_csrf_token"] = secrets.token_hex(32)
    session[_VERDICT_KEY] = _verdict(user)


# ---- decorators -------------------------------------------------------------------

def admin_required(f):
    """Needs is_app_admin (signing in already needed is_app_user)."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if auth_enabled() and not (g.get("current_user") or {}).get("is_app_admin"):
            audit.warning("DENIED action=%s actor=%s reason=not_admin",
                          request.endpoint, session.get("username", "-"))
            if _wants_json():
                return jsonify({"error": "Admin access required"}), 403
            abort(403)
        return f(*args, **kwargs)
    return wrapper


# ---- hooks ----------------------------------------------------------------------

def init_auth(app) -> None:

    @app.before_request
    def _session_store_up():
        # Fail closed: the shared session store is unreadable -> 503 for
        # every page (sign-in included), never "signed out" or "let in".
        if getattr(session, "store_down", False) and request.endpoint != "static":
            raise DatabaseUnavailable("session store unreachable")
        return None

    @app.before_request
    def _check_login():
        g.current_user = None
        if not auth_enabled():
            g.current_user = {"username": "dev", "display_name": "Development",
                              "is_app_user": True, "is_app_admin": True}
            return None
        if (request.endpoint or "") in _PUBLIC_ENDPOINTS:
            return None
        verdict = _current_verdict()      # DatabaseUnavailable -> 503 handler
        if verdict is None:
            if _wants_json():
                return jsonify({"error": "Sign-in required"}), 401
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        if not verdict["allowed"]:
            logger.warning("%r has no PortPatrol access (is_app_user not set)", session.get("username"))
            msg = "Your account does not have access to PortPatrol. Ask an administrator to enable it."
            if _wants_json():
                return jsonify({"error": msg}), 403
            return render_template("login.html", next="", denied=msg), 403
        g.current_user = {
            "id": session.get("user_id"),
            "username": session.get("username"),
            "display_name": session.get("display_name") or session.get("username"),
            "is_app_user": True,
            "is_app_admin": bool(verdict["admin"]),
            "must_change_password": bool(verdict["must_change_password"]),
        }
        return None

    @app.before_request
    def _csrf_check():
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return None
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
        expected = session.get("_csrf_token") or ""
        if expected and secrets.compare_digest(sent, expected):
            return None
        if (request.endpoint or "") == "auth.login_post":
            flash("The sign-in form expired. Please try again.", "error")
            return redirect(url_for("auth.login"))
        if (request.endpoint or "") == "auth.logout":
            # No valid token: a stale form or a cross-site post. Sign nobody out.
            return redirect(url_for("auth.login"))
        if _wants_json():
            return jsonify({"error": "Invalid or missing CSRF token"}), 400
        abort(400, "The form expired. Go back, reload the page and try again.")

    @app.context_processor
    def _inject_auth():
        return {
            "current_user": g.get("current_user") or {},
            "auth_enabled": auth_enabled(),
            "auth_forgot_url": settings.for_display()["forgot_password_url"],
            "csrf_token": csrf_token,
        }


# ---- routes ------------------------------------------------------------------------

@auth_bp.get("/login")
@limiter.limit("60 per minute")
def login():
    if not auth_enabled():
        return redirect(url_for("main.dashboard"))
    try:
        if _current_verdict():
            return redirect(url_for("main.dashboard"))
    except DatabaseUnavailable:
        pass                              # show the form; the POST will 503
    csrf_token()
    return render_template("login.html", next=safe_next(request.args.get("next", "")))


@auth_bp.post("/login")
@limiter.limit("15 per minute")
def login_post():
    if not auth_enabled():
        return redirect(url_for("main.dashboard"))
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    next_url = safe_next(request.form.get("next", ""))

    def fail(msg, code=401):
        flash(msg, "error")
        return render_template("login.html", next=next_url), code

    if not username or not password:
        return fail("Enter your username and password.", 400)
    user = get_user_by_username(username)          # DatabaseUnavailable -> 503
    if not password_ok(user, password):
        audit.warning("LOGIN_FAIL user=%r ip=%s", username[:64], request.remote_addr)
        return fail("Invalid username or password.")
    if not user.get("is_app_user"):
        audit.warning("LOGIN_DENIED user=%r ip=%s reason=no_is_app_user", username, request.remote_addr)
        return fail("Your account does not have access to PortPatrol.", 403)

    _populate_session(user)
    audit.info("LOGIN user=%r ip=%s admin=%s", username, request.remote_addr,
               bool(user.get("is_app_admin")))
    return redirect(next_url or url_for("main.dashboard"))


@auth_bp.get("/logout")
def logout_page():
    """A link to /logout asks first: signing out ends the session in every
    family app, so it must be a POST with the CSRF token, never a GET that
    another site could trigger."""
    if not auth_enabled():
        return redirect(url_for("main.dashboard"))
    try:
        signed_in = bool(session.get("user_id")) and _current_verdict() is not None
    except DatabaseUnavailable:
        signed_in = bool(session.get("user_id"))
    if not signed_in:
        return redirect(url_for("auth.login"))
    return render_template("login.html", next="", confirm_signout=True)


@auth_bp.post("/logout")
def logout():
    username = session.get("username")
    session.clear()
    rotate_sid(session)                   # deletes the shared row: signs out of every app
    if username:
        audit.info("LOGOUT user=%r", username)
    if not auth_enabled():
        return redirect(url_for("main.dashboard"))
    flash("You are signed out of PortPatrol and the other apps.", "info")
    return redirect(url_for("auth.login"))
