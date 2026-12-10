"""
Optics page: every module model (vendor + part number) the poller has found,
how many are installed and how they are receiving, and where each one is.
Each module is also followed by its serial number (optic_modules): its
service life and every port it has been in (optic_placements), on
/optics/module/<id>. Search by serial on /optics?q=.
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
    installed, shelved = [], []
    if model:
        installed = dbm.query(
            "SELECT p.id, p.name, p.alias, p.link_up, p.optic_serial, p.optic_type,"
            "       s.id AS switch_id, coalesce(s.name, s.ip) AS switch,"
            "       om.id AS module_id, om.in_service_s, om.first_seen, om.dup_seen_at,"
            "       (SELECT count(*) FROM optic_placements x WHERE x.module_id = om.id) AS stays"
            "  FROM ports p JOIN switches s ON s.id = p.switch_id"
            "  LEFT JOIN LATERAL (SELECT * FROM optic_modules WHERE port_id = p.id"
            "                      ORDER BY id LIMIT 1) om ON TRUE"
            " WHERE p.optic_model_id = %s ORDER BY lower(coalesce(s.name, s.ip)), p.if_index",
            (model["id"],))
        now = {o["port_id"]: o for o in readings.get(model["id"], [])}
        for p in installed:
            p["optic"] = now.get(p["id"])
        shelved = _modules("m.model_id = %s AND m.port_id IS NULL", (model["id"],))
    query = (request.args.get("q") or "").strip()[:64]
    found = _modules("m.serial ILIKE %s", ("%" + _like(query) + "%",)) if query else []
    return render_template("optics.html", models=models, model=model, installed=installed,
                           shelved=shelved, query=query, found=found,
                           default_floor=cfg["rx_min_dbm"],
                           floor_spec=settings.BY_KEY["rx_min_dbm"])


def _like(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


MODULE_LIST_MAX = 200


def _modules(where, args):
    """Modules (by serial) with where they are now, or were last."""
    return dbm.query(
        "SELECT m.id, m.vendor, m.part, m.serial, m.type, m.first_seen, m.last_seen,"
        "       m.in_service_s, m.port_id, m.dup_seen_at,"
        "       (SELECT count(*) FROM optic_placements x WHERE x.module_id = m.id) AS stays,"
        "       l.switch_id, l.switch_name, l.port_name,"
        "       coalesce(l.removed_at, CASE WHEN m.port_id IS NULL THEN m.last_seen END) AS removed_at"
        "  FROM optic_modules m"
        "  LEFT JOIN LATERAL (SELECT * FROM optic_placements x WHERE x.module_id = m.id"
        "                      ORDER BY installed_at DESC, id DESC LIMIT 1) l ON TRUE"
        " WHERE " + where +
        " ORDER BY m.last_seen DESC LIMIT %d" % MODULE_LIST_MAX, args)


@optics_bp.get("/optics/module/<int:module_id>")
def module_page(module_id):
    rows = _modules("m.id = %s", (module_id,))
    if not rows:
        abort(404)
    stays = dbm.query(
        "SELECT x.switch_id, x.switch_name, x.switch_ip, x.port_name, x.port_alias,"
        "       x.installed_at, x.removed_at, s.id IS NOT NULL AS switch_exists"
        "  FROM optic_placements x LEFT JOIN switches s ON s.id = x.switch_id"
        " WHERE x.module_id = %s ORDER BY x.installed_at DESC, x.id DESC", (module_id,))
    for x in stays:
        if x["removed_at"] is None and rows[0]["port_id"] is None:
            x["removed_at"] = rows[0]["last_seen"]   # its port was deleted: gone since then
    switches = len({(x["switch_id"], x["switch_ip"]) for x in stays})
    model = dbm.query("SELECT id FROM optic_models WHERE vendor = %s AND part = %s",
                      (rows[0]["vendor"], rows[0]["part"]))
    return render_template("module.html", m=rows[0], stays=stays, switches=switches,
                           model_id=model[0]["id"] if model else None)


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
