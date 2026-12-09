"""Switchwatch web app.

    py app.py

Opens the pages on http://127.0.0.1:5000 and starts the background poller.
"""
import re
from datetime import datetime, timezone

from flask import Flask, abort, jsonify, redirect, render_template, request, url_for

import config
import db
import poller

app = Flask(__name__)

RANGES = [(1, "Last hour"), (6, "6 hours"), (24, "24 hours"), (168, "7 days")]
METER_MIN, METER_MAX = -15.0, 0.0       # dBm span drawn by the receive-level meter


# ---- formatting helpers used by the templates -------------------------------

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
def dbm(value):
    return "n/a" if value is None else "%.2f" % value


@app.template_filter("meter")
def meter(value):
    """Position of a dBm value on the meter, as a percentage."""
    if value is None:
        return 0
    span = METER_MAX - METER_MIN
    return round(max(0.0, min(1.0, (value - METER_MIN) / span)) * 100, 1)


def switch_state(s):
    """(state, label) for a switch row. state is one of ok, down, idle."""
    if not s["enabled"]:
        return "idle", "Polling paused"
    if s["last_poll_at"] is None:
        return "idle", "Waiting for first poll"
    if s["last_error"]:
        return "down", "Not responding"
    return "ok", "Responding"


def optic_state(o):
    if o["los"]:
        return "down", "No light"
    if o["rx_dbm"] is not None and o["rx_dbm"] < config.RX_MIN_DBM:
        return "down", "Below floor"
    return "ok", ""


@app.context_processor
def shared():
    return {"rx_min": config.RX_MIN_DBM, "poll_interval": config.POLL_INTERVAL,
            "switch_state": switch_state, "optic_state": optic_state,
            "meter_min": METER_MIN, "meter_max": METER_MAX}


# ---- queries ----------------------------------------------------------------

def latest_optics(switch_id=None):
    """Most recent reading for every optic seen in the last few polls."""
    return db.query(
        "SELECT DISTINCT ON (o.port_id) o.port_id, o.ts, o.rx_dbm, o.tx_dbm, o.temp_c, o.los,"
        "       p.switch_id, p.name, p.alias, p.optic_part, p.if_index"
        "  FROM optic_samples o JOIN ports p ON p.id = o.port_id"
        " WHERE o.ts > now() - make_interval(secs => %s)"
        "   AND (%s::int IS NULL OR p.switch_id = %s)"
        " ORDER BY o.port_id, o.ts DESC",
        (config.POLL_INTERVAL * 5, switch_id, switch_id))


ERROR_SUMS = (
    "SELECT port_id,"
    "       coalesce(sum(rx_delta + tx_delta) FILTER (WHERE ts > now() - interval '15 minutes'), 0) AS recent,"
    "       sum(rx_delta + tx_delta) AS day"
    "  FROM error_samples WHERE ts > now() - interval '24 hours' GROUP BY port_id")


# ---- pages ------------------------------------------------------------------

@app.route("/")
def dashboard():
    switches = db.query(
        "SELECT s.*, (SELECT count(*) FROM ports p WHERE p.switch_id = s.id) AS port_count"
        "  FROM switches s ORDER BY lower(coalesce(s.name, s.ip))")
    error_ports = db.query(
        "SELECT p.id, p.switch_id, p.name, p.alias, p.rx_errors, p.tx_errors, r.recent, r.day"
        "  FROM ports p JOIN (" + ERROR_SUMS + ") r ON r.port_id = p.id"
        " ORDER BY r.recent DESC, r.day DESC, p.if_index")
    optics = sorted(latest_optics(), key=lambda o: o["if_index"])

    by_switch = {s["id"]: {"errors": [], "optics": []} for s in switches}
    for row in error_ports:
        by_switch[row["switch_id"]]["errors"].append(row)
    for row in optics:
        by_switch[row["switch_id"]]["optics"].append(row)

    summary = {
        "switches": len(switches),
        "down": sum(1 for s in switches if switch_state(s)[0] == "down"),
        "erroring": sum(1 for row in error_ports if row["recent"] > 0),
        "low_optics": sum(1 for o in optics if optic_state(o)[0] == "down"),
    }
    return render_template("dashboard.html", switches=switches, by_switch=by_switch,
                           summary=summary)


@app.route("/switch/<int:switch_id>")
def switch_page(switch_id):
    rows = db.query("SELECT * FROM switches WHERE id = %s", (switch_id,))
    if not rows:
        abort(404)
    hours = request.args.get("hours", 24, type=int)
    if hours not in [h for h, _label in RANGES]:
        hours = 24
    show_all = request.args.get("all") == "1"
    ports = db.query(
        "SELECT p.*, coalesce(r.recent, 0) AS recent, coalesce(r.day, 0) AS day"
        "  FROM ports p LEFT JOIN (" + ERROR_SUMS + ") r ON r.port_id = p.id"
        " WHERE p.switch_id = %s ORDER BY p.if_index", (switch_id,))
    optics = sorted(latest_optics(switch_id), key=lambda o: o["if_index"])
    optic_ports = {o["port_id"] for o in optics}
    shown = ports if show_all else [
        p for p in ports
        if (p["rx_errors"] or 0) + (p["tx_errors"] or 0) > 0 or p["id"] in optic_ports]
    return render_template("switch.html", s=rows[0], ports=shown, port_total=len(ports),
                           optics=optics, hours=hours, ranges=RANGES, show_all=show_all)


@app.route("/api/switch/<int:switch_id>/history")
def history(switch_id):
    """Chart data for one switch, averaged or summed into at most ~120 time buckets."""
    hours = min(max(request.args.get("hours", 24, type=int), 1), 24 * config.RETENTION_DAYS)
    bucket = max(config.POLL_INTERVAL, hours * 3600 // 120)

    optic_rows = db.query(
        "SELECT p.id, p.name, p.alias, p.optic_part, p.if_index,"
        "       floor(extract(epoch FROM o.ts) / %s) * %s AS t,"
        "       avg(o.rx_dbm) AS rx, avg(o.tx_dbm) AS tx, avg(o.temp_c) AS temp"
        "  FROM optic_samples o JOIN ports p ON p.id = o.port_id"
        " WHERE p.switch_id = %s AND o.ts > now() - make_interval(hours => %s)"
        " GROUP BY p.id, t ORDER BY p.if_index, t",
        (bucket, bucket, switch_id, hours))
    error_rows = db.query(
        "SELECT p.id, p.name, p.alias, p.if_index,"
        "       floor(extract(epoch FROM e.ts) / %s) * %s AS t,"
        "       sum(e.rx_delta) AS rx, sum(e.tx_delta) AS tx"
        "  FROM error_samples e JOIN ports p ON p.id = e.port_id"
        " WHERE p.switch_id = %s AND e.ts > now() - make_interval(hours => %s)"
        " GROUP BY p.id, t ORDER BY p.if_index, t",
        (bucket, bucket, switch_id, hours))

    def group(rows, point):
        out = {}
        for r in rows:
            entry = out.setdefault(r["id"], {"port": r["name"], "alias": r["alias"] or "",
                                             "part": r.get("optic_part") or "", "points": []})
            entry["points"].append(point(r))
        return list(out.values())

    def rounded(value, digits):
        return None if value is None else round(float(value), digits)

    optics = group(optic_rows, lambda r: [int(r["t"]) * 1000, rounded(r["rx"], 3),
                                          rounded(r["tx"], 3), rounded(r["temp"], 1)])
    errors = group(error_rows, lambda r: [int(r["t"]) * 1000, int(r["rx"]), int(r["tx"])])
    errors.sort(key=lambda e: -sum(p[1] + p[2] for p in e["points"]))

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    return jsonify({"from": now_ms - hours * 3600 * 1000, "to": now_ms,
                    "bucket_ms": bucket * 1000, "rx_min": config.RX_MIN_DBM,
                    "optics": optics, "errors": errors[:6], "error_ports": len(errors)})


# ---- managing the list of switches ------------------------------------------

@app.route("/switches")
def switches_page():
    switches = db.query("SELECT * FROM switches ORDER BY lower(coalesce(name, ip))")
    return render_template("switches.html", switches=switches,
                           problem=request.args.get("problem"))


@app.post("/switches/add")
def switch_add():
    ip = request.form.get("ip", "").strip()
    community = request.form.get("community", "").strip() or None
    if not re.fullmatch(r"[A-Za-z0-9.\-:]{1,253}", ip):
        return redirect(url_for("switches_page", problem="Enter an IP address or hostname."))
    db.execute("INSERT INTO switches (ip, community) VALUES (%s, %s) ON CONFLICT (ip) DO NOTHING",
               (ip, community))
    return redirect(url_for("switches_page"))


@app.post("/switches/<int:switch_id>/toggle")
def switch_toggle(switch_id):
    db.execute("UPDATE switches SET enabled = NOT enabled WHERE id = %s", (switch_id,))
    return redirect(url_for("switches_page"))


@app.post("/switches/<int:switch_id>/remove")
def switch_remove(switch_id):
    db.execute("DELETE FROM switches WHERE id = %s", (switch_id,))
    return redirect(url_for("switches_page"))


if __name__ == "__main__":
    db.init()
    if config.RUN_POLLER:
        poller.start_in_thread()
    print("Switchwatch is running on http://%s:%d" % (config.WEB_HOST, config.WEB_PORT))
    app.run(host=config.WEB_HOST, port=config.WEB_PORT, debug=False, threaded=True)
