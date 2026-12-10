"""
Pages and the chart-data API. Every route needs a signed-in user with
is_app_user (app/routes/auth.py); changing the switch list also needs
is_app_admin.
"""
from __future__ import annotations

import csv
import io
import ipaddress
import logging
from datetime import datetime, timezone

from flask import (Blueprint, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, url_for)

from app import db as dbm
from app.routes.auth import admin_required
from app.services import settings
from app.util import valid_address

main_bp = Blueprint("main", __name__)
audit = logging.getLogger("portpatrol.audit")

RANGES = [(1, "Last hour"), (6, "6 hours"), (24, "24 hours"), (168, "7 days")]
METER_MIN, METER_MAX = -15.0, 0.0        # dBm span drawn by the receive-level meter
_COMMUNITY_MAX = 64
IMPORT_MAX_ROWS = 2000
_HEADER_WORDS = {"ip", "ip address", "address", "host", "hostname", "switch"}


# ---- template helpers ----------------------------------------------------------

def _meter(value):
    """Position of a dBm value on the meter, as a percentage."""
    if value is None:
        return 0
    return round(max(0.0, min(1.0, (value - METER_MIN) / (METER_MAX - METER_MIN))) * 100, 1)


def switch_state(s):
    """(state, label): state is ok, down or idle."""
    if not s["enabled"]:
        return "idle", "Polling paused"
    if s["last_poll_at"] is None:
        return "idle", "Waiting for first poll"
    if s["last_error"]:
        return "down", "Not responding"
    return "ok", "Responding"


def optic_state(o):
    """o needs los, rx_dbm and floor (its model's receive floor, see latest_optics)."""
    if o["los"]:
        return "down", "No light"
    if o["rx_dbm"] is not None and o["rx_dbm"] < o["floor"]:
        return "down", "Below floor"
    return "ok", ""


@main_bp.app_template_filter("meter")
def meter_filter(value):
    return _meter(value)


@main_bp.app_template_filter("stamp")
def stamp_filter(moment):
    """A date and time in the server's time zone, to the minute."""
    return "" if moment is None else moment.astimezone().strftime("%Y-%m-%d %H:%M")


@main_bp.app_template_global("now_utc")
def now_utc():
    return datetime.now(timezone.utc)


@main_bp.app_template_filter("duration")
def duration_filter(seconds):
    """A rough length of time: 40 min, 5 h, 12 d, 7 mo, 2.3 y."""
    seconds = int(seconds or 0)
    if seconds < 3600:
        return "%d min" % (seconds // 60)
    if seconds < 2 * 86400:
        return "%d h" % (seconds // 3600)
    if seconds < 60 * 86400:
        return "%d d" % (seconds // 86400)
    if seconds < 365 * 86400:
        return "%d mo" % (seconds // (30 * 86400))
    return "%.1f y" % (seconds / (365.25 * 86400))


@main_bp.app_context_processor
def _shared():
    values = settings.for_display()
    return {"rx_min": values["rx_min_dbm"],
            "poll_interval": values["poll_interval"],
            "switch_state": switch_state, "optic_state": optic_state,
            "meter_min": METER_MIN, "meter_max": METER_MAX,
            "can_manage": bool((g.get("current_user") or {}).get("is_app_admin"))}


# ---- queries ----------------------------------------------------------------------

def latest_optics(switch_id=None):
    """Most recent reading for every optic seen in the last few polls, with
    its module and floor: the model's own receive floor (Optics page), else
    the global one. model_floor says whether the model has its own."""
    cfg = settings.load()
    return dbm.query(
        "SELECT DISTINCT ON (o.port_id) o.port_id, o.ts, o.rx_dbm, o.tx_dbm, o.temp_c, o.los,"
        "       p.switch_id, p.name, p.alias, p.optic_part, p.optic_vendor, p.optic_type,"
        "       p.optic_serial, p.optic_model_id, p.if_index,"
        "       m.rx_min_dbm IS NOT NULL AS model_floor,"
        "       coalesce(m.rx_min_dbm, %s) AS floor"
        "  FROM optic_samples o JOIN ports p ON p.id = o.port_id"
        "  LEFT JOIN optic_models m ON m.id = p.optic_model_id"
        " WHERE o.ts > now() - make_interval(secs => %s)"
        "   AND (%s::int IS NULL OR p.switch_id = %s)"
        " ORDER BY o.port_id, o.ts DESC",
        (cfg["rx_min_dbm"], cfg["poll_interval"] * 5, switch_id, switch_id))


def _short(name):
    return (name or "").strip().lower().split(".")[0]


def lldp_links(switch, ports):
    """LLDP neighbors of these ports: {port_id: [neighbor, ...]}. Each
    neighbor is what it advertised (chassis, port, port_desc, sys_name,
    sys_desc: untrusted text) plus, when it is a switch PortPatrol polls,
    far_switch {id, name} and far_port {id, name}, and far_tx (the far
    optic's transmit level, for the link loss).

    The far switch is matched by its own LLDP chassis id, else by an unique
    sysName. The far port by name (the neighbor's port id or description),
    else by the far switch's own LLDP table pointing back at this port."""
    names = {p["id"]: p["name"] for p in ports}
    fresh = settings.get("poll_interval") * 5    # rows a failed LLDP read left behind don't count
    rows = dbm.query(
        "SELECT port_id, chassis, port, port_desc, sys_name, sys_desc FROM lldp_neighbors"
        " WHERE port_id = ANY(%s) AND last_seen > now() - make_interval(secs => %s)"
        " ORDER BY port_id, sys_name, port", (list(names), fresh))
    if not rows:
        return {}
    switches = dbm.query("SELECT id, ip, name, lldp_chassis FROM switches")
    by_chassis, by_name = {}, {}
    for sw in switches:
        if sw["lldp_chassis"]:
            by_chassis.setdefault(sw["lldp_chassis"].lower(), []).append(sw)
        if sw["name"]:
            by_name.setdefault(_short(sw["name"]), []).append(sw)
    for row in rows:
        found = by_chassis.get(row["chassis"].lower()) or by_name.get(_short(row["sys_name"])) or []
        row["far_switch"] = found[0] if len(found) == 1 and found[0]["id"] != switch["id"] else None
        row["far_port"] = None
        row["far_tx"] = None
    far_ids = sorted({r["far_switch"]["id"] for r in rows if r["far_switch"]})
    if far_ids:
        far_ports = {}
        for fp in dbm.query("SELECT id, switch_id, name FROM ports WHERE switch_id = ANY(%s)",
                            (far_ids,)):
            far_ports.setdefault((fp["switch_id"], fp["name"]), []).append(fp)
        back = dbm.query(
            "SELECT n.port_id, n.port, n.port_desc, p.switch_id, p.name"
            "  FROM lldp_neighbors n JOIN ports p ON p.id = n.port_id"
            " WHERE p.switch_id = ANY(%s) AND lower(n.chassis) = lower(%s)"
            "   AND n.last_seen > now() - make_interval(secs => %s)",
            (far_ids, switch.get("lldp_chassis") or "", fresh))
        for row in rows:
            far = row["far_switch"]
            if not far:
                continue
            for text in (row["port"], row["port_desc"]):
                match = far_ports.get((far["id"], text)) or []
                if len(match) == 1:
                    row["far_port"] = match[0]
                    break
            if row["far_port"] is None:
                mine = names[row["port_id"]]
                match = [b for b in back if b["switch_id"] == far["id"]
                         and mine in (b["port"], b["port_desc"])]
                if len(match) == 1:
                    row["far_port"] = {"id": match[0]["port_id"], "name": match[0]["name"]}
        wanted = {r["far_port"]["id"] for r in rows if r["far_port"]}
        if wanted:
            tx = {o["port_id"]: o["tx_dbm"] for o in latest_optics() if o["port_id"] in wanted}
            for row in rows:
                if row["far_port"]:
                    row["far_tx"] = tx.get(row["far_port"]["id"])
    out = {}
    for row in rows:
        out.setdefault(row["port_id"], []).append(row)
    return out


ERROR_SUMS = (
    "SELECT port_id,"
    "       coalesce(sum(rx_delta + tx_delta) FILTER (WHERE ts > now() - interval '15 minutes'), 0) AS recent,"
    "       sum(rx_delta + tx_delta) AS day"
    "  FROM error_samples WHERE ts > now() - interval '24 hours' GROUP BY port_id")


# ---- pages ---------------------------------------------------------------------------

TOP_ISSUES = 10                         # shown in the Overview's top-issues box


# The kinds of problem Top issues can list, in the order they are listed
# within one level: (setting, name shown when the box is empty).
ISSUE_KINDS = (("issue_no_light", "dark optics"), ("issue_low_optic", "optics under the floor"),
               ("issue_port_errors", "new port errors"), ("issue_link_flap", "flapping links"),
               ("issue_switch_down", "switches not responding"))
_KIND_ORDER = {key: n for n, (key, _name) in enumerate(ISSUE_KINDS)}


def top_issues(switches, optics, error_ports, flapping=()):
    """The problems an admin marked critical or warning on the Settings page
    (Top issues group): critical first, then warning. Within a level: dark
    optics, optics below the floor (furthest below first), ports with new
    errors in the last 15 minutes (most first), flapping links (most changes
    first), switches not responding.
    Kinds set to off are left out. Same rules as the rest of the Overview,
    so the box and the switch sections agree."""
    cfg = settings.load()
    names = {s["id"]: s["name"] or s["ip"] for s in switches}
    issues = []

    def add(kind, metric, switch_id, what, detail, port=None, alias=None, down_since=None):
        level = cfg[kind]
        if level == "off":
            return
        issues.append({"level": level, "rank": (level != "critical", _KIND_ORDER[kind], metric),
                       "switch_id": switch_id, "where": names[switch_id], "port": port,
                       "alias": alias, "what": what, "detail": detail,
                       "down": kind == "issue_switch_down", "since": down_since})

    for o in optics:
        if o["switch_id"] not in names or optic_state(o)[0] != "down":
            continue
        if o["los"]:
            add("issue_no_light", 0, o["switch_id"], "No light",
                "Module %s" % o["optic_part"] if o["optic_part"] else None,
                o["name"], o["alias"])
        else:
            floor = o["floor"]
            add("issue_low_optic", o["rx_dbm"] - floor, o["switch_id"], "Optic below floor",
                "%.2f dBm, %.1f dB under the %g dBm floor%s" % (
                    o["rx_dbm"], floor - o["rx_dbm"], floor,
                    " for %s" % o["optic_part"] if o["model_floor"] and o["optic_part"] else ""),
                o["name"], o["alias"])
    for p in error_ports:
        if p["switch_id"] not in names or not p["recent"]:
            continue
        add("issue_port_errors", -p["recent"], p["switch_id"], "New port errors",
            "{:,} in the last 15 minutes, {:,} in 24 hours".format(int(p["recent"]), int(p["day"])),
            p["name"], p["alias"])
    for p in flapping:
        if p["switch_id"] not in names:
            continue
        add("issue_link_flap", -p["window"], p["switch_id"], "Link flapping",
            "{:,} up / down changes in the last {} minutes, {:,} in 24 hours".format(
                int(p["window"]), cfg["flap_window_minutes"], int(p["day"])),
            p["name"], p["alias"])
    for s in switches:
        if switch_state(s)[0] == "down":
            add("issue_switch_down", 0, s["id"], "Not responding", s["last_error"],
                down_since=s["last_ok_at"])
    issues.sort(key=lambda i: (i["rank"], i["where"].lower(), i["port"] or ""))
    return issues


def watched_issues():
    """Names of the kinds Top issues is watching, for its all-clear line."""
    cfg = settings.load()
    return [name for key, name in ISSUE_KINDS if cfg[key] != "off"]


def flapping_ports(switch_id=None):
    """Ports the poller has marked flapping (LINK_FLAP sent, not cleared),
    with their link changes in the flap window and in 24 hours. Only on
    switches polled successfully: a paused or silent switch can't clear it."""
    return dbm.query(
        "SELECT p.id, p.switch_id, p.name, p.alias,"
        "       coalesce(sum(c.transitions) FILTER (WHERE c.ts > now() - make_interval(mins => %s)),"
        "                0) AS window,"
        "       coalesce(sum(c.transitions), 0) AS day"
        "  FROM ports p JOIN switches s ON s.id = p.switch_id"
        "  LEFT JOIN link_changes c ON c.port_id = p.id AND c.ts > now() - interval '24 hours'"
        " WHERE p.flap_alarm AND (%s::int IS NULL OR p.switch_id = %s)"
        "   AND s.enabled AND s.last_poll_at IS NOT NULL AND s.last_error IS NULL"
        " GROUP BY p.id ORDER BY 5 DESC, p.if_index",
        (settings.get("flap_window_minutes"), switch_id, switch_id))


HOURS_TREND = 24                      # hourly bars in the Overview sparklines


def _spark(counts):
    """Sparkline data, oldest hour first: [{"h": hours ago, "n": errors, "pct": bar height}]."""
    top = max(counts) if counts else 0
    return {"max": top, "total": sum(counts),
            "bars": [{"ago": HOURS_TREND - 1 - i, "n": n,
                      "pct": round(n * 100 / top, 1) if top else 0}
                     for i, n in enumerate(counts)]}


@main_bp.get("/")
def dashboard():
    switches = dbm.query(
        "SELECT s.id, s.ip, s.name, s.description, s.enabled, s.last_poll_at, s.last_ok_at,"
        "       s.last_error, (SELECT count(*) FROM ports p WHERE p.switch_id = s.id) AS port_count"
        "  FROM switches s ORDER BY lower(coalesce(s.name, s.ip))")
    error_ports = dbm.query(
        "SELECT p.id, p.switch_id, p.name, p.alias, p.rx_errors, p.tx_errors, r.recent, r.day"
        "  FROM ports p JOIN (" + ERROR_SUMS + ") r ON r.port_id = p.id"
        " ORDER BY r.recent DESC, r.day DESC, p.if_index")
    optics = sorted(latest_optics(), key=lambda o: o["if_index"])
    flapping = flapping_ports()
    hourly = dbm.query(
        "SELECT p.switch_id, floor(extract(epoch FROM now() - e.ts) / 3600)::int AS ago,"
        "       sum(e.rx_delta + e.tx_delta) AS n"
        "  FROM error_samples e JOIN ports p ON p.id = e.port_id"
        " WHERE e.ts > now() - make_interval(hours => %s)"
        " GROUP BY 1, 2", (HOURS_TREND,))

    fleet = [0] * HOURS_TREND
    by_switch = {s["id"]: {"errors": [], "optics": [], "hours": [0] * HOURS_TREND, "flapping": 0}
                 for s in switches}
    for row in flapping:
        if row["switch_id"] in by_switch:
            by_switch[row["switch_id"]]["flapping"] += 1
    for row in hourly:
        slot = HOURS_TREND - 1 - min(max(row["ago"], 0), HOURS_TREND - 1)
        fleet[slot] += int(row["n"])
        if row["switch_id"] in by_switch:
            by_switch[row["switch_id"]]["hours"][slot] += int(row["n"])
    for row in error_ports:
        if row["switch_id"] in by_switch:
            by_switch[row["switch_id"]]["errors"].append(row)
    for row in optics:
        if row["switch_id"] in by_switch:
            by_switch[row["switch_id"]]["optics"].append(row)

    # One card per switch: its figures, its weakest optics, and how bad it is
    # (see rank below).
    cards = []
    for s in switches:
        d = by_switch[s["id"]]
        state = switch_state(s)[0]
        bad_optics = [o for o in d["optics"] if optic_state(o)[0] == "down"]
        dark = sum(1 for o in bad_optics if o["los"])
        recent = sum(1 for p in d["errors"] if p["recent"])
        weakest = sorted((o for o in d["optics"] if o["rx_dbm"] is not None or o["los"]),
                         key=lambda o: (not o["los"], o["rx_dbm"] if o["rx_dbm"] is not None else 0))[:3]
        # Link problems first: optic trouble, new port errors, then the fine
        # ones, then paused, and switches not answering SNMP last (switch
        # uptime is watched by other tools, this page is about links).
        rank = (4 if state == "down" else 0 if bad_optics else 1 if recent or d["flapping"] else
                3 if state == "idle" else 2)
        tone = ("idle" if state != "ok" else "down" if bad_optics else
                "warn" if recent or d["flapping"] else "ok")
        cards.append({"s": s, "rank": rank, "tone": tone, "spark": _spark(d["hours"]),
                      "optic_count": len(d["optics"]), "low_optics": len(bad_optics) - dark,
                      "dark_optics": dark, "erroring_now": recent,
                      "erroring_day": len(d["errors"]),
                      "errors_day": sum(int(p["day"]) for p in d["errors"]),
                      "weakest": weakest, "flapping": d["flapping"]})
    cards.sort(key=lambda c: (c["rank"], (c["s"]["name"] or c["s"]["ip"]).lower()))

    bad = [o for o in optics if optic_state(o)[0] == "down"]
    summary = {
        "switches": len(switches),
        "polled": sum(1 for s in switches if s["enabled"]),
        "down": sum(1 for s in switches if switch_state(s)[0] == "down"),
        "responding": sum(1 for s in switches if switch_state(s)[0] == "ok"),
        "erroring": sum(1 for row in error_ports if row["recent"] > 0),
        "errors_day": sum(int(row["day"]) for row in error_ports),
        "optics": len(optics),
        "low_optics": sum(1 for o in bad if not o["los"]),
        "dark_optics": sum(1 for o in bad if o["los"]),
        "floors": sorted({o["floor"] for o in optics}),
        "flapping": len(flapping),
    }
    issues = top_issues(switches, optics, error_ports, flapping)
    return render_template("dashboard.html", switches=switches, cards=cards,
                           summary=summary, fleet=_spark(fleet),
                           issues=issues[:TOP_ISSUES], watched=watched_issues(),
                           more_issues=max(0, len(issues) - TOP_ISSUES))


@main_bp.get("/switch/<int:switch_id>")
def switch_page(switch_id):
    rows = dbm.query("SELECT id, ip, name, description, enabled, last_poll_at, last_ok_at,"
                     " last_error, lldp_chassis FROM switches WHERE id = %s", (switch_id,))
    if not rows:
        abort(404)
    hours = request.args.get("hours", 24, type=int)
    if hours not in [h for h, _label in RANGES]:
        hours = 24
    show_all = request.args.get("all") == "1"
    ports = dbm.query(
        "SELECT p.*, coalesce(r.recent, 0) AS recent, coalesce(r.day, 0) AS day,"
        "       coalesce(f.day, 0) AS flaps_day,"
        "       om.id AS module_id, om.in_service_s, om.first_seen AS module_first_seen,"
        "       om.dup_seen_at"
        "  FROM ports p LEFT JOIN (" + ERROR_SUMS + ") r ON r.port_id = p.id"
        "  LEFT JOIN (SELECT port_id, sum(transitions) AS day FROM link_changes"
        "              WHERE ts > now() - interval '24 hours' GROUP BY port_id) f"
        "    ON f.port_id = p.id"
        "  LEFT JOIN LATERAL (SELECT id, in_service_s, first_seen, dup_seen_at FROM optic_modules"
        "                      WHERE port_id = p.id ORDER BY id LIMIT 1) om ON TRUE"
        " WHERE p.switch_id = %s ORDER BY p.if_index", (switch_id,))
    links = lldp_links(rows[0], ports)
    for p in ports:
        p["neighbors"] = links.get(p["id"], [])
    by_port = {p["id"]: p for p in ports}
    optics = sorted(latest_optics(switch_id), key=lambda o: o["if_index"])
    for o in optics:
        port = by_port.get(o["port_id"], {})
        o["module_id"] = port.get("module_id")
        o["in_service_s"] = port.get("in_service_s")
        o["neighbors"] = port.get("neighbors", [])
        far = [n for n in o["neighbors"] if n["far_tx"] is not None]
        o["far_tx"] = far[0]["far_tx"] if len(far) == 1 else None
        o["loss"] = (o["far_tx"] - o["rx_dbm"]
                     if o["far_tx"] is not None and o["rx_dbm"] is not None and not o["los"] else None)
    optic_ports = {o["port_id"] for o in optics}
    shown = ports if show_all else [
        p for p in ports
        if (p["rx_errors"] or 0) + (p["tx_errors"] or 0) > 0 or p["id"] in optic_ports
        or p["optic_part"] or p["optic_vendor"] or p["flaps_day"] or p["flap_alarm"]]
    return render_template("switch.html", s=rows[0], ports=shown, port_total=len(ports),
                           optics=optics, hours=hours, ranges=RANGES, show_all=show_all,
                           flap_window=settings.get("flap_window_minutes"))


@main_bp.get("/api/changes")
def changes():
    """A fingerprint of the switch list that changes whenever anything shown
    on the pages might have: the poller stamps last_poll_at in the same
    transaction as a switch's results, and adding, pausing or removing a
    switch changes the list. Live pages (static/js/app.js) check it and
    re-fetch themselves when it moves."""
    row = dbm.query(
        "SELECT md5(coalesce(string_agg(id || ':' || enabled || ':'"
        "   || coalesce(extract(epoch FROM last_poll_at)::text, '') || ':'"
        "   || (community IS NOT NULL) || ':' || md5(coalesce(last_error, ''))"
        "   || ':' || md5(coalesce(name, '')), ',' ORDER BY id), '')) AS token"
        "  FROM switches")
    resp = jsonify({"token": row[0]["token"]})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@main_bp.get("/api/switch/<int:switch_id>/history")
def history(switch_id):
    """Chart data for one switch, averaged or summed into at most ~120 time buckets."""
    cfg = settings.load()
    if not dbm.query("SELECT 1 FROM switches WHERE id = %s", (switch_id,)):
        abort(404)
    hours = request.args.get("hours", 24, type=int)
    if hours not in [h for h, _label in RANGES]:     # the switch page's ranges only
        hours = 24
    bucket = max(cfg["poll_interval"], hours * 3600 // 120)

    optic_rows = dbm.query(
        "SELECT p.id, p.name, p.alias, p.optic_part, p.if_index,"
        "       coalesce(m.rx_min_dbm, %s) AS floor,"
        "       floor(extract(epoch FROM o.ts) / %s) * %s AS t,"
        "       avg(o.rx_dbm) AS rx, avg(o.tx_dbm) AS tx, avg(o.temp_c) AS temp"
        "  FROM optic_samples o JOIN ports p ON p.id = o.port_id"
        "  LEFT JOIN optic_models m ON m.id = p.optic_model_id"
        " WHERE p.switch_id = %s AND o.ts > now() - make_interval(hours => %s)"
        " GROUP BY p.id, t, m.rx_min_dbm ORDER BY p.if_index, t",
        (cfg["rx_min_dbm"], bucket, bucket, switch_id, hours))
    error_rows = dbm.query(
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
            if "floor" in r:
                entry["floor"] = r["floor"]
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
                    "bucket_ms": bucket * 1000, "rx_min": cfg["rx_min_dbm"],
                    "optics": optics, "errors": errors[:6], "error_ports": len(errors)})


# ---- the list of switches ---------------------------------------------------------------

# Status order, problems first: not responding, waiting, paused, responding.
_STATUS_RANK = {"Not responding": 0, "Waiting for first poll": 1, "Polling paused": 2,
                "Responding": 3}


def _name_key(s):
    return (s["name"] or s["ip"]).lower()


def _ip_key(s):
    """IPv4 addresses in numeric order (10.0.0.9 before 10.0.0.10), hostnames after."""
    try:
        return (0, int(ipaddress.ip_address(s["ip"])), "")
    except ValueError:
        return (1, 0, s["ip"].lower())


SWITCH_SORTS = {
    "name": lambda s: _name_key(s),
    "ip": _ip_key,
    "status": lambda s: _STATUS_RANK.get(switch_state(s)[1], 9),
}


def _back_to_switches():
    """Redirect to the list, keeping the sort the form was posted from."""
    sort = request.form.get("sort")
    args = {"sort": sort} if sort in SWITCH_SORTS and sort != "name" else {}
    if request.form.get("dir") == "desc":
        args["dir"] = "desc"
    return redirect(url_for("main.switches_page", **args))


@main_bp.get("/switches")
def switches_page():
    sort = request.args.get("sort", "name")
    if sort not in SWITCH_SORTS:
        sort = "name"
    desc = request.args.get("dir") == "desc"
    switches = dbm.query(
        "SELECT id, ip, name, enabled, last_poll_at, last_ok_at, last_error,"
        "       community IS NOT NULL AS own_community"
        "  FROM switches")
    switches.sort(key=_name_key)               # ties stay A-Z by name either way
    switches.sort(key=SWITCH_SORTS[sort], reverse=desc)
    return render_template("switches.html", switches=switches, sort=sort, desc=desc)


def _community_ok(community) -> bool:
    return community is None or (len(community) <= _COMMUNITY_MAX and community.isprintable())


@main_bp.post("/switches/add")
@admin_required
def switch_add():
    ip = request.form.get("ip", "").strip()
    community = request.form.get("community", "").strip() or None
    if not valid_address(ip):
        flash("Enter an IP address or hostname.", "error")
        return redirect(url_for("main.switches_page"))
    if not _community_ok(community):
        flash("The community string must be 1 to %d printable characters." % _COMMUNITY_MAX, "error")
        return redirect(url_for("main.switches_page"))
    with dbm.get_db() as cur:
        cur.execute("INSERT INTO switches (ip, community) VALUES (%s, %s)"
                    " ON CONFLICT (ip) DO NOTHING RETURNING id", (ip, community))
        row = cur.fetchone()
    if row is None:
        flash("%s is already on the list." % ip, "error")
    else:
        audit.info("SWITCH_ADD id=%d ip=%s own_community=%s actor=%s", row["id"], ip,
                   community is not None, g.current_user.get("username"))
        flash("Added %s. It is read on the next poll." % ip, "info")
    return redirect(url_for("main.switches_page"))


@main_bp.get("/switches/import-template.csv")
@admin_required
def switch_import_template():
    body = ("ip,community\r\n"
            "10.201.1.34,\r\n"
            "core-sw-2.example.org,\r\n")
    return Response(body, mimetype="text/csv", headers={
        "Content-Disposition": "attachment; filename=portpatrol-switches.csv"})


def _parse_import(text: str):
    """(rows, problems): rows = [(line, ip, community)], problems = [(line, reason)].
    Columns: ip, community (optional). A header row, blank lines and lines
    starting with # are skipped. Community strings never go into a message."""
    rows, problems, seen = [], [], set()
    lines = csv.reader(io.StringIO(text))
    reader = enumerate(lines, start=1)
    while True:
        try:
            line_no, cells = next(reader)
        except StopIteration:
            break
        except csv.Error as exc:          # e.g. a field over the csv module's size limit
            return [], [(lines.line_num, "not readable as CSV (%s)" % str(exc)[:80])]
        cells = [c.strip() for c in cells]
        if not cells or not any(cells) or cells[0].startswith("#"):
            continue
        ip = cells[0]
        if line_no == 1 and ip.lower() in _HEADER_WORDS:
            continue
        community = (cells[1] if len(cells) > 1 else "") or None
        if not valid_address(ip):
            problems.append((line_no, "not an IP address or hostname"))
        elif not _community_ok(community):
            problems.append((line_no, "community string must be 1 to %d printable characters"
                             % _COMMUNITY_MAX))
        elif ip.lower() in seen:
            problems.append((line_no, "%s is listed twice in the file" % ip))
        else:
            seen.add(ip.lower())
            rows.append((line_no, ip, community))
        if len(rows) + len(problems) > IMPORT_MAX_ROWS:
            return [], [(line_no, "more than %d lines, split the file" % IMPORT_MAX_ROWS)]
    return rows, problems


@main_bp.post("/switches/import")
@admin_required
def switch_import():
    upload = request.files.get("file")
    raw = upload.read() if upload and upload.filename else b""
    if not raw:
        flash("Choose a CSV file to import.", "error")
        return redirect(url_for("main.switches_page"))
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("cp1252")
        except UnicodeDecodeError:
            flash("That file is not a text / CSV file.", "error")
            return redirect(url_for("main.switches_page"))
    rows, problems = _parse_import(text)
    update = request.form.get("update_existing") == "1"

    added = updated = skipped = 0
    if rows and not (problems and request.form.get("skip_bad") != "1"):
        with dbm.get_db() as cur:
            for _line, ip, community in rows:
                cur.execute("INSERT INTO switches (ip, community) VALUES (%s, %s)"
                            " ON CONFLICT (ip) DO NOTHING RETURNING id", (ip, community))
                if cur.fetchone():
                    added += 1
                elif update and community is not None:
                    cur.execute("UPDATE switches SET community = %s WHERE ip = %s"
                                " AND community IS DISTINCT FROM %s", (community, ip, community))
                    updated += cur.rowcount
                    skipped += 1 - cur.rowcount
                else:
                    skipped += 1
        audit.info("SWITCH_IMPORT added=%d updated=%d skipped=%d bad=%d actor=%s",
                   added, updated, skipped, len(problems), g.current_user.get("username"))
        parts = ["Added %d switch%s." % (added, "" if added == 1 else "es")]
        if updated:
            parts.append("Updated the community string of %d." % updated)
        if skipped:
            parts.append("%d already on the list, left as they were." % skipped)
        if problems:
            parts.append("Skipped %d bad line%s." % (len(problems), "" if len(problems) == 1 else "s"))
        flash(" ".join(parts), "info")
    elif rows:
        flash("Nothing was imported: the file has %d bad line%s. Fix %s, or tick"
              " \"Import the good lines\"." % (len(problems), "" if len(problems) == 1 else "s",
                                                "it" if len(problems) == 1 else "them"), "error")
    elif not problems:
        flash("The file has no switches in it.", "error")
    else:
        flash("Nothing was imported: no line in the file is usable.", "error")
    for line_no, reason in problems[:10]:
        flash("Line %d: %s." % (line_no, reason), "error")
    if len(problems) > 10:
        flash("... and %d more bad lines." % (len(problems) - 10), "error")
    return redirect(url_for("main.switches_page"))


@main_bp.post("/switches/<int:switch_id>/toggle")
@admin_required
def switch_toggle(switch_id):
    with dbm.get_db() as cur:
        cur.execute("UPDATE switches SET enabled = NOT enabled WHERE id = %s"
                    " RETURNING ip, enabled", (switch_id,))
        row = cur.fetchone()
    if row is None:
        abort(404)
    audit.info("%s id=%d ip=%s actor=%s", "SWITCH_RESUME" if row["enabled"] else "SWITCH_PAUSE",
               switch_id, row["ip"], g.current_user.get("username"))
    return _back_to_switches()


@main_bp.post("/switches/<int:switch_id>/remove")
@admin_required
def switch_remove(switch_id):
    from app.services.poller import close_orphan_stays
    with dbm.get_db() as cur:
        cur.execute("DELETE FROM switches WHERE id = %s RETURNING ip, name", (switch_id,))
        row = cur.fetchone()
        close_orphan_stays(cur)          # its modules' stays end at their last poll
    if row is None:
        abort(404)
    audit.info("SWITCH_REMOVE id=%d ip=%s name=%r actor=%s", switch_id, row["ip"],
               row["name"], g.current_user.get("username"))
    flash("Removed %s and its history." % (row["name"] or row["ip"]), "info")
    return _back_to_switches()
