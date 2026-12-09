"""
Optics page: every module model (vendor + part number) the poller has found,
how many are installed and how they are receiving, and where each one is.
PortPatrol admins (is_app_admin) give a model its own receive floor, which
the poller's OPTIC_LOW / OPTIC_OK events and every page use instead of the
global one (Settings), or forget a model that is no longer installed.
"""
from __future__ import annotations

import logging
from statistics import median

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from app import db as dbm
from app.routes.auth import admin_required
from app.routes.main import latest_optics
from app.services import settings

optics_bp = Blueprint("optics", __name__)
audit = logging.getLogger("portpatrol.audit")


@optics_bp.get("/optics")
def optics_page():
    cfg = settings.load()
    models = dbm.query(
        "SELECT m.id, m.vendor, m.part, m.type, m.first_seen, m.last_seen, m.rx_min_dbm,"
        "       count(p.id) AS installed"
        "  FROM optic_models m LEFT JOIN ports p ON p.optic_model_id = m.id"
        " GROUP BY m.id ORDER BY count(p.id) DESC, lower(m.part), lower(m.vendor)")
    readings = {}
    for o in latest_optics():
        if o["optic_model_id"] is not None:
            readings.setdefault(o["optic_model_id"], []).append(o)
    for m in models:
        rows = readings.get(m["id"], [])
        rx = [o["rx_dbm"] for o in rows if o["rx_dbm"] is not None and not o["los"]]
        floor = m["rx_min_dbm"] if m["rx_min_dbm"] is not None else cfg["rx_min_dbm"]
        m.update(floor=floor, with_ddm=len(rows), dark=sum(1 for o in rows if o["los"]),
                 rx_low=min(rx) if rx else None, rx_mid=median(rx) if rx else None,
                 below=sum(1 for v in rx if v < floor))

    chosen = request.args.get("model", type=int)
    model = next((m for m in models if m["id"] == chosen), None)
    installed = []
    if model:
        installed = dbm.query(
            "SELECT p.id, p.name, p.alias, p.link_up, p.optic_serial, p.optic_type,"
            "       s.id AS switch_id, coalesce(s.name, s.ip) AS switch"
            "  FROM ports p JOIN switches s ON s.id = p.switch_id"
            " WHERE p.optic_model_id = %s ORDER BY lower(coalesce(s.name, s.ip)), p.if_index",
            (model["id"],))
        now = {o["port_id"]: o for o in readings.get(model["id"], [])}
        for p in installed:
            p["optic"] = now.get(p["id"])
    return render_template("optics.html", models=models, model=model, installed=installed,
                           default_floor=cfg["rx_min_dbm"],
                           floor_spec=settings.BY_KEY["rx_min_dbm"])


def _back(model_id=None):
    return redirect(url_for("optics.optics_page", model=model_id))


@optics_bp.post("/optics/<int:model_id>/floor")
@admin_required
def set_floor(model_id):
    raw = (request.form.get("rx_min_dbm") or "").strip()
    value = None
    if raw:
        try:
            value = settings.parse(settings.BY_KEY["rx_min_dbm"], raw)
        except ValueError as exc:
            flash("Receive floor %s." % exc, "error")
            return _back(model_id)
    with dbm.get_db() as cur:
        cur.execute("UPDATE optic_models SET rx_min_dbm = %s WHERE id = %s"
                    " RETURNING vendor, part", (value, model_id))
        row = cur.fetchone()
    if row is None:
        abort(404)
    actor = (g.get("current_user") or {}).get("username", "-")
    audit.info("OPTIC_MODEL_CHANGE id=%d vendor=%r part=%r rx_min_dbm=%s actor=%s",
               model_id, row["vendor"][:32], row["part"][:32],
               "default" if value is None else "%g" % value, actor)
    name = row["part"] or row["vendor"]
    flash(("%s now uses the default floor." % name) if value is None else
          ("%s now has its own floor, %g dBm. The poller uses it from the next poll." % (name, value)),
          "info")
    return _back(model_id)


@optics_bp.post("/optics/<int:model_id>/forget")
@admin_required
def forget(model_id):
    with dbm.get_db() as cur:
        cur.execute("DELETE FROM optic_models m WHERE id = %s"
                    " AND NOT EXISTS (SELECT 1 FROM ports p WHERE p.optic_model_id = m.id)"
                    " RETURNING vendor, part", (model_id,))
        row = cur.fetchone()
    if row is None:
        flash("That model is still installed somewhere (or was already forgotten).", "error")
        return _back()
    audit.info("OPTIC_MODEL_FORGET id=%d vendor=%r part=%r actor=%s", model_id,
               row["vendor"][:32], row["part"][:32],
               (g.get("current_user") or {}).get("username", "-"))
    flash("Forgot %s. It comes back by itself if one is installed again." % (
        row["part"] or row["vendor"]), "info")
    return _back()
