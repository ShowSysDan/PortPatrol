"""Background poller: reads every enabled switch on a timer and stores the
results in Postgres. app.py starts it in a thread; it can also run alone:

    py poller.py
"""
import asyncio
import threading
import time
from datetime import datetime, timedelta, timezone

from pysnmp.hlapi.v3arch.asyncio import SnmpEngine

import config
import db
import snmp

COUNTER32_MAX = 2 ** 32


def _delta(new, old):
    """New errors since the last poll. None if the counter went backwards in a
    way that is not a normal 32-bit wrap (reboot, counters cleared)."""
    if old is None:
        return None
    if new >= old:
        return new - old
    wrapped = new + COUNTER32_MAX - old
    return wrapped if wrapped < 1_000_000 else None


def store(conn, switch, result, now):
    """Write one switch's poll result."""
    conn.execute(
        "UPDATE switches SET name = %s, description = %s, last_poll_at = %s,"
        " last_ok_at = %s, last_error = NULL WHERE id = %s",
        (result["name"] or None, result["description"] or None, now, now, switch["id"]))

    known = {row["if_index"]: row for row in conn.execute(
        "SELECT id, if_index, rx_errors, tx_errors, counters_at FROM ports WHERE switch_id = %s",
        (switch["id"],))}

    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO ports (switch_id, if_index, name, alias, link_up, rx_errors, tx_errors,"
            " counters_at, optic_part) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (switch_id, if_index) DO UPDATE SET name = EXCLUDED.name,"
            " alias = EXCLUDED.alias, link_up = EXCLUDED.link_up, rx_errors = EXCLUDED.rx_errors,"
            " tx_errors = EXCLUDED.tx_errors, counters_at = EXCLUDED.counters_at,"
            " optic_part = EXCLUDED.optic_part",
            [(switch["id"], index, p["name"], p["alias"] or None, p["link_up"],
              p["rx_errors"], p["tx_errors"], now,
              result["optics"].get(index, {}).get("part") or None)
             for index, p in result["ports"].items()])

    port_ids = {row["if_index"]: row["id"] for row in conn.execute(
        "SELECT id, if_index FROM ports WHERE switch_id = %s", (switch["id"],))}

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
                  for index, o in result["optics"].items()]

    with conn.cursor() as cur:
        if error_rows:
            cur.executemany("INSERT INTO error_samples (port_id, ts, rx_delta, tx_delta, interval_s)"
                            " VALUES (%s, %s, %s, %s, %s)", error_rows)
        if optic_rows:
            cur.executemany("INSERT INTO optic_samples (port_id, ts, rx_dbm, tx_dbm, temp_c, los)"
                            " VALUES (%s, %s, %s, %s, %s, %s)", optic_rows)


async def poll_once(engine):
    switches = db.query("SELECT id, ip, community FROM switches WHERE enabled ORDER BY id")
    results = await asyncio.gather(
        *(snmp.poll_switch(engine, s["ip"], s["community"] or config.SNMP_COMMUNITY)
          for s in switches),
        return_exceptions=True)
    now = datetime.now(timezone.utc)
    for switch, result in zip(switches, results):
        try:
            with db.connect() as conn:
                if isinstance(result, Exception):
                    conn.execute("UPDATE switches SET last_poll_at = %s, last_error = %s WHERE id = %s",
                                 (now, str(result) or type(result).__name__, switch["id"]))
                else:
                    store(conn, switch, result, now)
        except Exception as exc:          # keep polling the others
            print("[poller] %s: could not store results: %s" % (switch["ip"], exc))
    return len(switches)


def prune():
    cutoff = datetime.now(timezone.utc) - timedelta(days=config.RETENTION_DAYS)
    db.execute("DELETE FROM error_samples WHERE ts < %s", (cutoff,))
    db.execute("DELETE FROM optic_samples WHERE ts < %s", (cutoff,))


async def run_forever():
    engine = SnmpEngine()
    last_prune = 0.0
    while True:
        started = time.monotonic()
        try:
            count = await poll_once(engine)
            print("[poller] %s polled %d switches" % (datetime.now().strftime("%H:%M:%S"), count))
            if started - last_prune > 3600:
                prune()
                last_prune = started
        except Exception as exc:
            print("[poller] cycle failed: %s" % exc)
        await asyncio.sleep(max(1, config.POLL_INTERVAL - (time.monotonic() - started)))


def start_in_thread():
    thread = threading.Thread(target=lambda: asyncio.run(run_forever()),
                              name="poller", daemon=True)
    thread.start()
    return thread


if __name__ == "__main__":
    db.init()
    try:
        asyncio.run(run_forever())
    except KeyboardInterrupt:
        pass
