# Switchwatch

A small Flask app that polls NETGEAR M4250 / M4350 switches over SNMP v2c
(read-only), stores port error counts and optical levels in Postgres, and shows
them in a browser, organized by each switch's hostname.

This is a concept build: it works end to end, but see "Limits" before relying on it.

## What it shows

- **Overview**: every switch by name, whether it is responding, its optics
  (receive and transmit dBm, temperature) and the ports that logged new errors
  in the last 24 hours.
- **Switch page**: optical level history and new-errors-over-time charts for
  the last hour, 6 hours, 24 hours or 7 days, plus a port table.
- **Switches**: add, pause or remove switches.

## Setup on Windows

1. Install Python 3.9 or newer and PostgreSQL.
2. Create an empty database (in pgAdmin, or in `psql`):

       CREATE DATABASE switchwatch;

3. In this folder, install the Python packages:

       py -m pip install -r requirements.txt

4. Open `config.py` and set `DATABASE_URL` (user, password, host) and
   `SNMP_COMMUNITY`. The three switches in `SEED_SWITCHES` are added on first run.
5. Start it:

       py app.py

6. Open http://127.0.0.1:5000. The tables are created automatically and the
   first poll runs straight away. Error rates appear from the second poll on.

Every setting in `config.py` can also be set as an environment variable of the
same name, which wins over the file.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `postgresql://postgres:postgres@localhost:5432/switchwatch` | Postgres connection |
| `SNMP_COMMUNITY` | `public` | Community for switches without their own |
| `POLL_INTERVAL` | `60` | Seconds between polls |
| `RX_MIN_DBM` | `-7` | Optics receiving below this are marked |
| `RETENTION_DAYS` | `30` | Older samples are deleted |
| `SEED_SWITCHES` | `10.201.1.5,10.201.1.6,10.201.1.33` | Added to an empty database |
| `WEB_HOST` / `WEB_PORT` | `127.0.0.1` / `5000` | Where the pages are served |
| `RUN_POLLER` | `1` | `0` runs the pages without the built-in poller |

## Files

| File | Purpose |
|---|---|
| `app.py` | Web pages and the chart data API; starts the poller |
| `poller.py` | Polls every enabled switch on a timer and writes to Postgres |
| `snmp.py` | The SNMP reads: hostname, ports, error counters, optics |
| `db.py`, `schema.sql` | Database connection and tables |
| `templates/`, `static/` | Pages, stylesheet and charts (no outside libraries, so it works offline) |

## What is read from each switch

| Data | OID |
|---|---|
| Hostname (`sysName`) | `1.3.6.1.2.1.1.5.0` |
| Model and firmware (`sysDescr`) | `1.3.6.1.2.1.1.1.0` |
| Port name / description / link | `ifName`, `ifAlias`, `ifOperStatus` |
| Receive / transmit errors | `ifInErrors`, `ifOutErrors` |
| Optics temperature, tx, rx, loss of signal | `1.3.6.1.4.1.4526.10.43.1.18.1` columns 2, 5, 6, 8 |
| Optic part number | `1.3.6.1.4.1.4526.10.43.1.19.1.6` |

Optics values are whole numbers: temperature in tenths of a degree, power in
thousandths of a dBm. The power scale was inferred from one switch's readings;
if the pages disagree with `show fiber-ports optics` by a factor of 10, change
`POWER_SCALE` in `snmp.py`.

## How error rates are stored

The switch reports lifetime counters. Each poll subtracts the previous value
and stores the difference, but only when it is not zero. A counter that goes
backwards (reboot, cleared counters) is skipped for that poll. If the app was
stopped for a while, the first poll afterwards records everything that built up
in the gap as one sample.

## Limits

- **No login.** Anyone who can reach the page can add or remove switches. Keep
  `WEB_HOST` on `127.0.0.1`, or put it behind something that handles sign-in.
- **Flask's built-in server.** Fine for a few users on a trusted network; use
  a production server (for example `waitress`) for anything more.
- **Community strings are stored as plain text** in the `switches` table.
- **SNMP v2c only**, which sends the community string unencrypted.
- **No alerts yet.** The pages mark problems but nothing is pushed anywhere.
