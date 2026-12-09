"""
Background poller: reads every enabled switch every poll_interval seconds (Settings page)
and stores the results in PostgreSQL.

create_app() starts it in a daemon thread (RUN_POLLER=1). Exactly ONE poller
runs per database: before each cycle it must hold the session-level advisory
lock POLLER_LOCK on a dedicated connection. A second gunicorn worker, a
second server or a test install pointed at the same database just waits
(logged once) and takes over if the holder goes away. Without that, two
pollers would each store the same error deltas and double every count.

No database transaction is ever held across SNMP: switches are polled first
(concurrently), then each switch's results are written in its own short
transaction.

Events go to the audit log (journal + syslog), once per change of state,
never once per poll:
  SWITCH_DOWN / SWITCH_UP          switch stops / starts answering SNMP
  PORT_ERRORS / PORT_ERRORS_CLEAR  a port logs new errors after being clean /
                                   has logged none for error_clear_minutes
  OPTIC_LOS / OPTIC_LOW / OPTIC_OK no light / receive level below the floor /
                                   back above the floor + optic_hysteresis_db
                                   (or the optic was removed). The floor is the
                                   module model's own (Optics page), else
                                   rx_min_dbm.
  OPTIC_INSERTED / OPTIC_REMOVED   a module appears in / leaves a port, or is
                                   swapped for another (serial changes)
Thresholds, intervals and SNMP options are app settings (Settings page),
re-read at the start of every cycle.
The alarm state lives in ports (error_alarm, optic_alarm) so a restart does
not repeat or lose an event. Events are logged after the transaction commits.
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from app import db as dbm
from app.db import DatabaseUnavailable
from app.services import settings, snmp

logger = logging.getLogger("portpatrol.poller")
audit = logging.getLogger("portpatrol.audit")

COUNTER32_MAX = 2 ** 32
POLLER_LOCK = "portpatrol:poller"
PRUNE_EVERY_S = 3600


def _delta(new, old):
    """New errors since the last poll. None if the counter went backwards in a
    way that is not a normal 32-bit wrap (reboot, counters cleared)."""
    if old is None:
        return None
    if new >= old:
        return new - old
    wrapped = new + COUNTER32_MAX - old
    return wrapped if wrapped < 1_000_000 else None


_UNSAFE = re.compile(r"[\x00-\x1f\x7f]+")


def clean(text, limit=64) -> str:
    """SNMP-reported text made safe for a one-line log field."""
    return _UNSAFE.sub(" ", str(text or "")).strip()[:limit]


def _optic_state(optic, previous, floor, hysteresis):
    """None (fine), 'los' or 'low'. Once low, it stays low until the level is
    back above floor + hysteresis, so a level sitting on the floor can't flap."""
    if optic.get("los"):
        return "los"
    rx = optic.get("rx_dbm")
    if rx is None:
        return previous if previous == "low" else None
    if rx < floor or (previous == "low" and rx < floor + hysteresis):
        return "low"
    return None


def _alarm_events(cur, switch, result, now, error_ports, cfg):
    """Update ports.error_alarm / optic_alarm for this poll. Returns the events
    (level, format, args) to log once the transaction has committed."""
    events = []
    label = clean(result["name"] or switch["name"] or switch["ip"])
    clear_after = timedelta(minutes=cfg["error_clear_minutes"])
    cur.execute("SELECT p.id, p.if_index, p.name, p.alias, p.error_alarm, p.last_new_errors_at,"
                "       p.optic_alarm, p.optic_part, m.rx_min_dbm AS model_floor"
                "  FROM ports p LEFT JOIN optic_models m ON m.id = p.optic_model_id"
                " WHERE p.switch_id = %s", (switch["id"],))
    for port in cur.fetchall():
        floor = port["model_floor"] if port["model_floor"] is not None else cfg["rx_min_dbm"]
        where = "switch=%s ip=%s port=%s alias=%r" % (
            label, switch["ip"], clean(port["name"], 32), clean(port["alias"]))
        if port["optic_part"]:
            where += " optic=%s" % clean(port["optic_part"], 32)
        error_alarm, last_new = port["error_alarm"], port["last_new_errors_at"]
        if port["id"] in error_ports:
            d_rx, d_tx = error_ports[port["id"]]
            last_new = now
            if not error_alarm:
                error_alarm = True
                events.append((logging.WARNING, "PORT_ERRORS %s rx_errors=%d tx_errors=%d",
                               (where, d_rx, d_tx)))
        elif error_alarm and (last_new is None or now - last_new >= clear_after):
            error_alarm = False
            events.append((logging.INFO, "PORT_ERRORS_CLEAR %s quiet_minutes=%d",
                           (where, cfg["error_clear_minutes"])))

        optic = result["optics"].get(port["if_index"])
        before = port["optic_alarm"]
        if optic is None:
            after = None
            if before:
                events.append((logging.INFO, "OPTIC_OK %s reason=optic_removed", (where,)))
        else:
            after = _optic_state(optic, before, floor, cfg["optic_hysteresis_db"])
            rx = "n/a" if optic.get("rx_dbm") is None else "%.2f" % optic["rx_dbm"]
            if after != before:
                if after == "los":
                    events.append((logging.WARNING, "OPTIC_LOS %s rx_dbm=%s", (where, rx)))
                elif after == "low":
                    events.append((logging.WARNING, "OPTIC_LOW %s rx_dbm=%s floor_dbm=%.2f",
                                   (where, rx, floor)))
                else:
                    events.append((logging.INFO, "OPTIC_OK %s rx_dbm=%s", (where, rx)))

        if (error_alarm, last_new, after) != (port["error_alarm"], port["last_new_errors_at"], before):
            cur.execute("UPDATE ports SET error_alarm = %s, last_new_errors_at = %s,"
                        " optic_alarm = %s WHERE id = %s", (error_alarm, last_new, after, port["id"]))
    return events


def _model_ids(cur, modules, now):
    """Add or refresh the optic_models rows for this poll's modules.
    Returns {(vendor, part): id}."""
    ids = {}
    for key in sorted({(m["vendor"], m["part"]) for m in modules.values()}):
        kind = next((m["type"] for m in modules.values()
                     if (m["vendor"], m["part"]) == key and m["type"]), None)
        cur.execute(
            "INSERT INTO optic_models (vendor, part, type, first_seen, last_seen)"
            " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (vendor, part) DO UPDATE"
            " SET last_seen = EXCLUDED.last_seen,"
            "     type = coalesce(EXCLUDED.type, optic_models.type) RETURNING id",
            key + (kind, now, now))
        ids[key] = cur.fetchone()["id"]
    return ids


def _module_events(switch, label, known, modules, ports):
    """OPTIC_INSERTED / OPTIC_REMOVED for ports whose module changed."""
    events = []
    for index, port in ports.items():
        old = known.get(index)
        if old is None or old["counters_at"] is None:
            continue                      # first sight of this port: no event
        if old["optic_model_id"] is None and old["optic_part"]:
            continue                      # stored before inventory existed (1.13 and older)
        new = modules.get(index)
        before = (old["optic_vendor"] or "", old["optic_part"] or "", old["optic_serial"] or "")
        after = (new["vendor"], new["part"], new["serial"]) if new else ("", "", "")
        if before == after:
            continue
        where = "switch=%s ip=%s port=%s alias=%r" % (
            label, switch["ip"], clean(port["name"], 32), clean(port["alias"]))
        if any(before):
            events.append((logging.INFO, "OPTIC_REMOVED %s vendor=%r part=%r serial=%r",
                           (where, clean(before[0], 32), clean(before[1], 32),
                            clean(before[2], 32))))
        if new:
            events.append((logging.INFO, "OPTIC_INSERTED %s vendor=%r part=%r serial=%r type=%r",
                           (where, clean(new["vendor"], 32), clean(new["part"], 32),
                            clean(new["serial"], 32), clean(new["type"], 32))))
    return events


def store(cur, switch, result, now, cfg):
    """Write one switch's poll result (inside the caller's transaction).
    Returns (ports with new errors, events to log after commit)."""
    cur.execute(
        "UPDATE switches SET name = %s, description = %s, last_poll_at = %s,"
        " last_ok_at = %s, last_error = NULL WHERE id = %s",
        (result["name"] or None, result["description"] or None, now, now, switch["id"]))

    cur.execute("SELECT id, if_index, rx_errors, tx_errors, counters_at, optic_vendor,"
                "       optic_part, optic_serial, optic_type, optic_model_id"
                "  FROM ports WHERE switch_id = %s", (switch["id"],))
    known = {row["if_index"]: row for row in cur.fetchall()}

    rows = [(switch["id"], index, p["name"], p["alias"] or None, p["link_up"],
             p["rx_errors"], p["tx_errors"], now)
            for index, p in result["ports"].items()]
    if rows:
        cur.executemany(
            "INSERT INTO ports (switch_id, if_index, name, alias, link_up, rx_errors, tx_errors,"
            " counters_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (switch_id, if_index) DO UPDATE SET name = EXCLUDED.name,"
            " alias = EXCLUDED.alias, link_up = EXCLUDED.link_up, rx_errors = EXCLUDED.rx_errors,"
            " tx_errors = EXCLUDED.tx_errors, counters_at = EXCLUDED.counters_at", rows)

    cur.execute("SELECT id, if_index FROM ports WHERE switch_id = %s", (switch["id"],))
    port_ids = {row["if_index"]: row["id"] for row in cur.fetchall()}

    # Module inventory. None = not readable this poll: keep what is stored.
    module_events = []
    modules = result.get("modules")
    if modules is not None:
        model_ids = _model_ids(cur, modules, now)
        updates = []
        for index in result["ports"]:
            m = modules.get(index)
            new = ((m["vendor"] or None, m["part"] or None, m["serial"] or None,
                    m["type"] or None, model_ids[(m["vendor"], m["part"])])
                   if m else (None, None, None, None, None))
            old = known.get(index)
            if old is None or new != (old["optic_vendor"], old["optic_part"], old["optic_serial"],
                                      old["optic_type"], old["optic_model_id"]):
                updates.append(new + (port_ids[index],))
        if updates:
            cur.executemany("UPDATE ports SET optic_vendor = %s, optic_part = %s,"
                            " optic_serial = %s, optic_type = %s, optic_model_id = %s"
                            " WHERE id = %s", updates)
        module_events = _module_events(
            switch, clean(result["name"] or switch["name"] or switch["ip"]),
            known, modules, result["ports"])

    error_rows = []
    for index, p in result["ports"].items():
        old = known.get(index)
        if not old or old["counters_at"] is None:
            continue                      # first sight of this port: baseline only
        d_rx = _delta(p["rx_errors"], old["rx_errors"])
        d_tx = _delta(p["tx_errors"], old["tx_errors"])
        if d_rx is None or d_tx is None or (d_rx == 0 and d_tx == 0):
            continue
        seconds = max(1, int((now - old["counters_at"]).total_seconds()))
        error_rows.append((port_ids[index], now, d_rx, d_tx, seconds))

    optic_rows = [(port_ids[index], now, o["rx_dbm"], o["tx_dbm"], o["temp_c"], o["los"])
                  for index, o in result["optics"].items() if index in port_ids]
    if error_rows:
        cur.executemany("INSERT INTO error_samples (port_id, ts, rx_delta, tx_delta, interval_s)"
                        " VALUES (%s, %s, %s, %s, %s)", error_rows)
    if optic_rows:
        cur.executemany("INSERT INTO optic_samples (port_id, ts, rx_dbm, tx_dbm, temp_c, los)"
                        " VALUES (%s, %s, %s, %s, %s, %s)", optic_rows)
    events = module_events + _alarm_events(cur, switch, result, now,
                                           {r[0]: (r[2], r[3]) for r in error_rows}, cfg)
    return len(error_rows), events


def _short_error(exc: BaseException) -> str:
    text = (str(exc).strip().splitlines() or [""])[0]
    return (text or type(exc).__name__)[:300]


def poll_budget(cfg) -> float:
    """Most seconds one switch's poll may take, all requests together. A switch
    that answers slowly or never stops answering fails its poll at this point
    instead of holding up every other switch."""
    return max(60.0, float(cfg["poll_interval"]))


async def _poll_switch(engine, switch, cfg):
    try:
        return await asyncio.wait_for(
            snmp.poll_switch(engine, switch["ip"], switch["community"] or cfg["snmp_community"],
                             cfg["snmp_timeout"], cfg["snmp_retries"]),
            timeout=poll_budget(cfg))
    except asyncio.TimeoutError:
        raise RuntimeError("poll took longer than %d s" % poll_budget(cfg)) from None


async def poll_once(engine, cfg):
    switches = dbm.query("SELECT id, ip, community, name, last_error, last_ok_at"
                         " FROM switches WHERE enabled ORDER BY id")
    snmp.forget_targets({s["ip"] for s in switches})
    results = await asyncio.gather(*(_poll_switch(engine, s, cfg) for s in switches),
                                   return_exceptions=True)
    now = datetime.now(timezone.utc)
    for switch, result in zip(switches, results):
        label = clean(switch["name"] or switch["ip"])
        events = []
        try:
            with dbm.get_db() as cur:
                if isinstance(result, BaseException):
                    err = _short_error(result)
                    cur.execute("UPDATE switches SET last_poll_at = %s, last_error = %s WHERE id = %s",
                                (now, err, switch["id"]))
                    if not switch["last_error"]:
                        events.append((logging.WARNING, "SWITCH_DOWN switch=%s ip=%s error=%r",
                                       (label, switch["ip"], clean(err, 200))))
                else:
                    new_errors, events = store(cur, switch, result, now, cfg)
                    if switch["last_error"]:
                        events.insert(0, (logging.INFO, "SWITCH_UP switch=%s ip=%s",
                                          (clean(result["name"]) or label, switch["ip"])))
                    if new_errors:
                        # Every poll, every switch: debug only. The audit
                        # events (PORT_ERRORS ...) say when something changes.
                        logger.debug("switch=%s ports_with_new_errors=%d",
                                    clean(result["name"]) or label, new_errors)
            for level, fmt, args in events:          # committed: now tell syslog
                audit.log(level, fmt, *args)
        except DatabaseUnavailable:
            raise
        except Exception:                 # keep storing the others
            logger.exception("switch=%s ip=%s: could not store results", label, switch["ip"])
    return len(switches)


def prune(days: int) -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    with dbm.get_db() as cur:
        cur.execute("DELETE FROM error_samples WHERE ts < %s", (cutoff,))
        e = cur.rowcount
        cur.execute("DELETE FROM optic_samples WHERE ts < %s", (cutoff,))
        o = cur.rowcount
        # Ports a switch stopped reporting (removed module, renumbered stack):
        # counters_at is stamped on every poll that sees the port.
        cur.execute("DELETE FROM ports WHERE counters_at < %s", (cutoff,))
        p = cur.rowcount
    if e or o or p:
        logger.info("PRUNE error_samples=%d optic_samples=%d ports=%d older_than_days=%d",
                    e, o, p, days)


def prune_sessions(schema: str) -> None:
    """Expired rows in the shared session table (sign-in on only)."""
    if not schema:
        return
    from app.services.session_service import prune_expired
    try:
        n = prune_expired(schema)
    except DatabaseUnavailable:
        raise
    except Exception:
        logger.exception("could not prune expired sessions")
        return
    if n:
        logger.info("PRUNE app_sessions=%d (expired)", n)


class _LeaderLock:
    """Session-level advisory lock on a dedicated, unpooled connection."""

    def __init__(self):
        self._conn = None
        self._waiting_logged = False

    def held(self) -> bool:
        if self._conn is not None and not self._conn.closed:
            try:
                with self._conn.cursor() as cur:
                    cur.execute("SELECT 1")
                return True
            except Exception:
                self.release()
                logger.warning("poller lock connection lost; will try to take it again")
        try:
            conn = dbm.raw_connect()
            conn.autocommit = True
            with conn.cursor() as cur:
                # Per schema: a test install in another schema of the same
                # database polls its own switch list.
                cur.execute("SELECT pg_try_advisory_lock(hashtext(%s || ':' || current_schema()))",
                            (POLLER_LOCK,))
                got = cur.fetchone()[0]
        except DatabaseUnavailable:
            return False
        if not got:
            conn.close()
            if not self._waiting_logged:
                logger.info("another PortPatrol process is polling this database; standing by")
                self._waiting_logged = True
            return False
        self._conn = conn
        self._waiting_logged = False
        logger.info("this process is the poller")
        return True

    def release(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None


async def run_forever(auth_schema: str = ""):
    from pysnmp.hlapi.v3arch.asyncio import SnmpEngine

    engine = SnmpEngine()
    lock = _LeaderLock()
    last_prune = 0.0
    db_down_logged = False
    while True:
        started = time.monotonic()
        cfg = settings.defaults()
        try:
            cfg = settings.load()          # Settings page changes apply from the next cycle
            if lock.held():
                count = await poll_once(engine, cfg)
                logger.debug("polled %d switches in %.1fs", count, time.monotonic() - started)
                if started - last_prune > PRUNE_EVERY_S:
                    prune(cfg["retention_days"])
                    prune_sessions(auth_schema)
                    last_prune = started
            db_down_logged = False
        except DatabaseUnavailable as exc:
            if not db_down_logged:
                logger.error("DB_UNAVAILABLE poll skipped: %s", exc)
                db_down_logged = True
        except Exception:
            logger.exception("poll cycle failed")
        await asyncio.sleep(max(1, cfg["poll_interval"] - (time.monotonic() - started)))


def start_in_thread(auth_schema: str = ""):
    """auth_schema: the shared sign-in schema, for pruning expired sessions
    ('' when sign-in is off)."""
    thread = threading.Thread(target=lambda: asyncio.run(run_forever(auth_schema.strip())),
                              name="portpatrol-poller", daemon=True)
    thread.start()
    return thread
