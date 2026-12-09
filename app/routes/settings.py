"""
Settings page: PortPatrol admins (is_app_admin) view and change the app
settings stored in the database (app/services/settings.py). Not shown to
anyone else. Secret values are never rendered.
"""
from __future__ import annotations

import logging

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from app.routes.auth import admin_required
from app.services import settings

settings_bp = Blueprint("settings", __name__)
audit = logging.getLogger("portpatrol.audit")


def _groups():
    order = []
    for spec in settings.SPEC:
        if spec.group not in order:
            order.append(spec.group)
    return [(name, [s for s in settings.SPEC if s.group == name]) for name in order]


@settings_bp.get("/settings")
@admin_required
def settings_page(errors=None, submitted=None):
    values = dict(settings.load(force=True))
    if submitted:                       # show what was typed next to the errors
        for spec in settings.SPEC:
            if not spec.secret:
                values[spec.key] = (bool(submitted.get(spec.key)) if spec.kind == "bool"
                                    else submitted.get(spec.key, ""))
    secrets_set = {s.key: settings.is_set(s.key) for s in settings.SPEC if s.secret}
    return render_template("settings.html", groups=_groups(), values=values,
                           errors=errors or {}, secrets_set=secrets_set)


@settings_bp.post("/settings")
@admin_required
def settings_save():
    actor = (g.get("current_user") or {}).get("username", "-")
    changed, errors = settings.save(request.form, actor)
    if errors:
        for message in errors.values():
            flash(message, "error")
        flash("Nothing was saved.", "error")
        return settings_page(errors=errors, submitted=request.form), 400
    if changed:
        audit.info("SETTINGS_CHANGE %s actor=%s", settings.describe_change(changed), actor)
        flash("Saved. Changes reach the poller and every page within %d seconds."
              % settings.CACHE_S, "info")
    else:
        flash("Nothing changed.", "info")
    return redirect(url_for("settings.settings_page"))


@settings_bp.post("/settings/syslog-test")
@admin_required
def syslog_test():
    values = settings.load(force=True)
    actor = (g.get("current_user") or {}).get("username", "-")
    audit.warning("SYSLOG_TEST actor=%s (a test line from the Settings page)", actor)
    if not values["syslog_enabled"]:
        flash("Syslog is turned off, so the test line only went to the service journal.", "error")
    else:
        flash("Sent a SYSLOG_TEST line to %s." % (
            "%s:%s over %s" % (values["syslog_host"], values["syslog_port"],
                               values["syslog_protocol"].upper())
            if values["syslog_host"] else "this server's own syslog"), "info")
    return redirect(url_for("settings.settings_page"))
