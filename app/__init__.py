"""
PortPatrol: SNMP port-error and optics monitor for NETGEAR M4250 / M4350
switches. Flask app factory.

Startup order: config -> logging -> DB pool -> schema migration -> shared
sessions -> auth hooks -> blueprints -> poller thread.
"""
import logging
from datetime import datetime, timezone

from flask import Flask, jsonify, render_template, request

from app import db as dbm
from app.__version__ import __version__
from app.extensions import limiter
from config import config

logger = logging.getLogger("portpatrol")


def create_app(config_name: str = "default") -> Flask:
    app = Flask(__name__)
    cfg = config[config_name]
    if hasattr(cfg, "check"):
        cfg.check()
    app.config.from_object(cfg)
    app.config["PORTPATROL_VERSION"] = __version__

    from app.services.syslog_service import configure_logging
    configure_logging(app)

    if not app.config.get("DATABASE_URL"):
        raise RuntimeError("DATABASE_URL is not set (.env). PortPatrol needs PostgreSQL.")
    dbm.init_pool(app)
    dbm.migrate(app)

    from app.services import settings
    from app.services.syslog_service import apply_syslog
    settings.on_change(apply_syslog)
    settings.load(force=True)              # also turns syslog on
    if not app.config.get("SECRET_KEY"):
        app.config["SECRET_KEY"] = settings.flask_secret_key()

    from app.services.session_service import init_db_sessions
    init_db_sessions(app)
    limiter.init_app(app)

    from app.routes.auth import auth_bp, init_auth
    from app.routes.main import main_bp
    from app.routes.optics import optics_bp
    from app.routes.settings import settings_bp
    init_auth(app)
    app.register_blueprint(auth_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(optics_bp)
    app.register_blueprint(settings_bp)

    _register_filters(app)
    _register_errors(app)

    @app.after_request
    def _headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        return resp

    if app.config["RUN_POLLER"]:
        from app.services.poller import start_in_thread
        start_in_thread(app.config.get("AUTH_DB_SCHEMA") or "")

    logger.info("STARTUP version=%s schema=%s auth=%s poller=%s", __version__,
                app.config["DATABASE_SCHEMA"], app.config.get("AUTH_DB_SCHEMA") or "OFF",
                "on" if app.config["RUN_POLLER"] else "off")
    return app


def _register_errors(app):
    def _json():
        return request.path.startswith("/api/") or request.is_json

    @app.errorhandler(dbm.DatabaseUnavailable)
    def _db_down(exc):
        logger.error("DB_UNAVAILABLE path=%r: %s", request.path[:200], exc)
        if _json():
            return jsonify({"error": "Database unavailable"}), 503
        return render_template("error.html", code=503, title="Database unavailable",
                               message="PortPatrol cannot reach its database right now. "
                                       "Try again in a minute."), 503

    for code, title in ((400, "Bad request"), (403, "No access"), (404, "Not found"),
                        (413, "File too large"), (429, "Too many attempts")):
        def handler(exc, code=code, title=title):
            msg = getattr(exc, "description", "") or title
            if _json():
                return jsonify({"error": msg}), code
            return render_template("error.html", code=code, title=title, message=msg), code
        app.register_error_handler(code, handler)


def _register_filters(app):
    @app.template_filter("ago")
    def ago(moment):
        if moment is None:
            return "never"
        seconds = int((datetime.now(timezone.utc) - moment).total_seconds())
        if seconds < 90:
            return "%d s ago" % max(seconds, 0)
        if seconds < 5400:
            return "%d min ago" % round(seconds / 60)
        if seconds < 129600:
            return "%d h ago" % round(seconds / 3600)
        return "%d days ago" % round(seconds / 86400)

    @app.template_filter("num")
    def num(value):
        return "{:,}".format(int(value or 0))

    @app.template_filter("dbm")
    def dbm_filter(value):
        return "n/a" if value is None else "%.2f" % value
