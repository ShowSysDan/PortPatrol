"""
Background poller: reads every enabled switch every POLL_INTERVAL seconds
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
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from app import db as dbm
from app.db import DatabaseUnavailable
from app.services import snmp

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


def store(cur, switch, result, now):
    """Write one switch's poll result (inside the caller's transaction)."""
    cur.execute(
        "UPDATE switches SET name = %s, description = %s, last_poll_at = %s,"
        " last_ok_at = %s, last_error = NULL WHERE id = %s",
        (result["name"] or None, result["description"] or None, now, now, switch["id"]))

    cur.execute("SELECT id, if_index, rx_errors, tx_errors, counters_at FROM ports"
                " WHERE switch_id = %s", (switch["id"],))
    known = {row["if_index"]: row for row in cur.fetchall()}

    rows = [(switch["id"], index, p["name"], p["alias"] or None, p["link_up"],
             p["rx_errors"], p["tx_errors"], now,
             result["optics"].get(index, {}).get("part") or None)
            for index, p in result["ports"].items()]
    if rows:
        cur.executemany(
            "INSERT INTO ports (switch_id, if_index, name, alias, link_up, rx_errors, tx_errors,"
            " counters_at, optic_part) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (switch_id, if_index) DO UPDATE SET name = EXCLUDED.name,"
            " alias = EXCLUDED.alias, link_up = EXCLUDED.link_up, rx_errors = EXCLUDED.rx_errors,"
            " tx_errors = EXCLUDED.tx_errors, counters_at = EXCLUDED.counters_at,"
            " optic_part = EXCLUDED.optic_part", rows)

    cur.execute("SELECT id, if_index FROM ports WHERE switch_id = %s", (switch["id"],))
    port_ids = {row["if_index"]: row["id"] for row in cur.fetchall()}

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
    return len(error_rows)


def _short_error(exc: BaseException) -> str:
    text = (str(exc).strip().splitlines() or [""])[0]
    return (text or type(exc).__name__)[:300]


async def poll_once(engine, cfg):
    switches = dbm.query("SELECT id, ip, community, name, last_error, last_ok_at"
                         " FROM switches WHERE enabled ORDER BY id")
    results = await asyncio.gather(
        *(snmp.poll_switch(engine, s["ip"], s["community"] or cfg["SNMP_COMMUNITY"],
                           cfg["SNMP_TIMEOUT"], cfg["SNMP_RETRIES"]) for s in switches),
        return_exceptions=True)
    now = datetime.now(timezone.utc)
    for switch, result in zip(switches, results):
        label = switch["name"] or switch["ip"]
        try:
            with dbm.get_db() as cur:
                if isinstance(result, BaseException):
                    err = _short_error(result)
                    cur.execute("UPDATE switches SET last_poll_at = %s, last_error = %s WHERE id = %s",
                                (now, err, switch["id"]))
                    if not switch["last_error"]:
                        audit.warning("SWITCH_DOWN switch=%s ip=%s error=%r", label, switch["ip"], err)
                else:
                    new_errors = store(cur, switch, result, now)
                    if switch["last_error"]:
                        audit.info("SWITCH_UP switch=%s ip=%s", result["name"] or label, switch["ip"])
                    if new_errors:
                        logger.info("switch=%s ports_with_new_errors=%d", result["name"] or label, new_errors)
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
    if e or o:
        logger.info("PRUNE error_samples=%d optic_samples=%d older_than_days=%d", e, o, days)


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
                cur.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (POLLER_LOCK,))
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


async def run_forever(cfg):
    from pysnmp.hlapi.v3arch.asyncio import SnmpEngine

    engine = SnmpEngine()
    lock = _LeaderLock()
    last_prune = 0.0
    db_down_logged = False
    while True:
        started = time.monotonic()
        try:
            if lock.held():
                count = await poll_once(engine, cfg)
                logger.debug("polled %d switches in %.1fs", count, time.monotonic() - started)
                if started - last_prune > PRUNE_EVERY_S:
                    prune(cfg["RETENTION_DAYS"])
                    last_prune = started
            db_down_logged = False
        except DatabaseUnavailable as exc:
            if not db_down_logged:
                logger.error("DB_UNAVAILABLE poll skipped: %s", exc)
                db_down_logged = True
        except Exception:
            logger.exception("poll cycle failed")
        await asyncio.sleep(max(1, cfg["POLL_INTERVAL"] - (time.monotonic() - started)))


def start_in_thread(app):
    keys = ("SNMP_COMMUNITY", "SNMP_TIMEOUT", "SNMP_RETRIES", "POLL_INTERVAL", "RETENTION_DAYS")
    cfg = {k: app.config[k] for k in keys}
    thread = threading.Thread(target=lambda: asyncio.run(run_forever(cfg)),
                              name="portpatrol-poller", daemon=True)
    thread.start()
    return thread
