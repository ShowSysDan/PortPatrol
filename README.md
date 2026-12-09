# PortPatrol — switch port errors and optics

Flask/Python app that polls NETGEAR M4250 / M4350 switches over SNMP v2c
(read-only), stores port error counts and optical levels in PostgreSQL, and
shows them in the browser, organized by each switch's hostname.

Part of the same family as 321Theater, Leash and FetchLog: one shared
PostgreSQL database, one shared sign-in.

Current version: **1.2.0**

---

## What it shows

| Page | Summary |
|---|---|
| **Overview** | Every switch by name, whether it is responding, its optics (receive / transmit dBm, temperature) and the ports that logged new errors in the last 24 hours |
| **Switch page** | Optical level history and new-errors-over-time charts for the last hour, 6 hours, 24 hours or 7 days, plus a port table |
| **Switches** | The polled switches. Admins add (one at a time or many from a CSV file), pause or remove them |

Charts are hand-drawn SVG with no outside libraries, so the pages work on a
network with no internet access.

---

## Project structure

```
PortPatrol/
├── app/
│   ├── __init__.py              # App factory: config, logging, DB, sessions, auth, poller
│   ├── __version__.py           # Version string (shown in the footer)
│   ├── db.py                    # psycopg2 pool, get_db(), schema migration, DatabaseUnavailable
│   ├── schema.sql               # Tables (CREATE ... IF NOT EXISTS, runs on every start)
│   ├── extensions.py            # Flask-Limiter
│   ├── routes/
│   │   ├── auth.py              # /login, /logout, sign-in + CSRF hooks, admin_required
│   │   └── main.py              # Pages, /api/switch/<id>/history, switch list changes + CSV import
│   ├── services/
│   │   ├── session_service.py   # Shared DB-backed sessions (shared.app_sessions)
│   │   ├── auth_service.py      # Read-only lookups in shared.users
│   │   ├── poller.py            # Background SNMP poller (one per database)
│   │   ├── snmp.py              # The SNMP reads (pure, no DB)
│   │   └── syslog_service.py    # Journal + syslog logging
│   ├── templates/
│   └── static/css, static/js
├── config.py                    # Settings from the environment / .env
├── run.py                       # gunicorn entry point (run:app) and dev server
├── install.sh                   # venv, .env (asks on first run), systemd service
├── portpatrol.service           # Reference copy of the unit install.sh writes
├── .env.example
├── CHANGELOG.md
└── README.md
```

---

## Install (Debian / Ubuntu server)

### 1. Database

PortPatrol uses the family's shared PostgreSQL database. Its own tables go in
the `portpatrol` schema, created on first start. As a PostgreSQL superuser:

```sql
CREATE ROLE portpatrol LOGIN PASSWORD 'choose-one';
GRANT CONNECT, CREATE ON DATABASE <family_db> TO portpatrol;   -- CREATE: its own schema
GRANT USAGE ON SCHEMA shared TO portpatrol;
GRANT SELECT ON shared.users TO portpatrol;
GRANT SELECT, INSERT, UPDATE, DELETE ON shared.app_sessions TO portpatrol;
```

`shared.users` and `shared.app_sessions` are created by 321Theater.
PortPatrol checks these rights on start and refuses to start, with the
missing GRANT in the message, if they are not there.

### 2. Code, settings and service

```bash
sudo apt install -y python3 python3-venv
cd ~
git clone https://github.com/ShowSysDan/PortPatrol.git
cd PortPatrol
sudo bash install.sh
```

`install.sh` creates `venv/` and installs the packages (as you, not root).
The first time, with no `.env` yet, it asks for the database host / name /
user / password, the shared sign-in schema, the default SNMP community, any
switches to start with and the listen address, generates `SECRET_KEY`, and
writes `.env` (chmod 600). Then it writes, enables and starts the systemd
service. Run it again any time: an existing `.env` is never changed.

Without a terminal (e.g. run from a script) it writes `.env` from
`.env.example` with a fresh `SECRET_KEY` and stops; fill in `DATABASE_URL`
and run it again. To write `.env` yourself instead, `cp .env.example .env`
before running it.

Then open `http://<server>:5070` and sign in with your 321Theater account.
Error rates appear from the second poll on.

### Adding many switches

Switches → *Add many from a CSV file* takes one switch per line,
`ip,community` (community optional, header row optional, at most 2,000
lines, 1 MB). Bad lines are listed by line number and nothing is imported
unless *Import the good lines* is ticked. Switches already on the list are
left alone unless *Replace the community string* is ticked. The page links a
template.

### Update

```bash
cd ~/PortPatrol && git pull && venv/bin/pip install -r requirements.txt && sudo systemctl restart portpatrol
```

Schema changes apply on start. Logs: `sudo journalctl -u portpatrol -f`.

### Development

`FLASK_ENV=development` and `python3 run.py` (on Windows: `py run.py`) serve
on `http://127.0.0.1:5070`. With `AUTH_DB_SCHEMA=` (empty) there is no
sign-in at all; the production config refuses to start that way.

---

## Sign-in

PortPatrol follows the family's shared-session scheme (see `SHARED_AUTH.md`
in FetchLog / the Leash `session_service.py`):

- Accounts are read from `shared.users` (owned by 321Theater; PortPatrol
  never writes it). Passwords are Werkzeug scrypt hashes.
- Sessions live in `shared.app_sessions`; the `session` cookie holds only a
  random id. Signing in to any family app signs you in here, and **signing
  out of any of them signs you out of all of them**.
- **`is_app_user`** lets an account use PortPatrol. **`is_app_admin`** also
  lets it add, pause and remove switches. Both are set in 321Theater
  (Settings → Users → Edit) and are independent, so an admin needs both.
- PortPatrol re-reads the account every 5 minutes; a session made by
  another app is checked the same way. An account without `is_app_user`
  gets a "no access" page and stays signed in to the other apps.
- If the directory or database can't be reached, pages answer 503: nobody
  is let in on a guess.
- Cross-subdomain setups set the same `SESSION_COOKIE_DOMAIN` in every app;
  HTTPS setups set `SESSION_COOKIE_SECURE=1`.

---

## Settings (`.env`)

| Setting | Default | Meaning |
|---|---|---|
| `FLASK_ENV` | `development` | `production` refuses to start without `SECRET_KEY` and sign-in |
| `SECRET_KEY` | — | Per-app Flask secret |
| `DATABASE_URL` | — | `postgresql://user:password@host:5432/db` |
| `DATABASE_SCHEMA` | `portpatrol` | PortPatrol's own schema |
| `AUTH_DB_SCHEMA` | `shared` | Schema with the shared users / sessions (empty = no sign-in, dev only) |
| `AUTH_FORGOT_PASSWORD_URL` | — | Password page linked from the sign-in page |
| `SESSION_COOKIE_DOMAIN` / `_SECURE` | unset / `0` | Must match the other family apps |
| `SNMP_COMMUNITY` | `public` | Community for switches without their own |
| `SNMP_TIMEOUT` / `SNMP_RETRIES` | `3` / `1` | Per request |
| `POLL_INTERVAL` | `60` | Seconds between polls (min 10) |
| `RX_MIN_DBM` | `-7` | Optics receiving below this are marked and logged (`OPTIC_LOW`) |
| `OPTIC_HYSTERESIS_DB` | `0.5` | How far above the floor an optic must get before `OPTIC_OK` |
| `ERROR_CLEAR_MINUTES` | `15` | Quiet minutes before `PORT_ERRORS_CLEAR` |
| `RETENTION_DAYS` | `30` | Older samples are deleted (hourly) |
| `SEED_SWITCHES` | — | Comma list added to an empty database on first start |
| `RUN_POLLER` | `1` | `0` serves the pages only |
| `SYSLOG_ENABLED` / `SYSLOG_HOST` / `SYSLOG_PORT` / `SYSLOG_PROTOCOL` / `SYSLOG_FACILITY` | `1` / local / `514` / `udp` / `local0` | Syslog target |
| `PORTPATROL_BIND` | `0.0.0.0:5070` | gunicorn listen address (read by `install.sh`) |

---

## Polling

- Every `POLL_INTERVAL` seconds the poller reads all enabled switches at
  once, then writes each switch's results in its own short transaction.
- **One poller per database.** The poller holds a PostgreSQL advisory lock;
  any other process (a second worker, a second server, a test install on
  the same database) stands by and takes over if the holder goes away.
- A switch that stops answering is logged once as `SWITCH_DOWN`, and
  `SWITCH_UP` when it answers again.

### What is read from each switch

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
`POWER_SCALE` in `app/services/snmp.py`.

### How error rates are stored

The switch reports lifetime counters. Each poll subtracts the previous value
and stores the difference, but only when it is not zero. A counter that goes
backwards (reboot, cleared counters) is skipped for that poll. If polling was
stopped for a while, the first poll afterwards records everything that built
up in the gap as one sample.

---

## Logging and events

Everything goes to the journal; with `SYSLOG_ENABLED` also to syslog
(`PortPatrol:` tag): the local syslog, or `SYSLOG_HOST:SYSLOG_PORT` over
`SYSLOG_PROTOCOL` (`udp` or `tcp`, newline-framed; TCP reconnects by
itself if the server restarts). Point it at the family syslog server
(FetchLog) to collect and alert on PortPatrol's events there.

### Events

Logged once when the state changes, never once per poll. The state is kept
in the database, so a restart neither repeats nor loses an event. Problems
are `WARNING`, recoveries `INFO`.

| Event | When |
|---|---|
| `SWITCH_DOWN` / `SWITCH_UP` | A switch stops / starts answering SNMP |
| `PORT_ERRORS` | A clean port logs new receive / transmit errors |
| `PORT_ERRORS_CLEAR` | That port has logged none for `ERROR_CLEAR_MINUTES` (15) |
| `OPTIC_LOS` | An optic reports loss of signal (no light) |
| `OPTIC_LOW` | An optic receives below `RX_MIN_DBM` (-7 dBm) |
| `OPTIC_OK` | Back above `RX_MIN_DBM` + `OPTIC_HYSTERESIS_DB` (0.5 dB), or the optic was removed |

Every event line names the switch, IP, port and port description, e.g.

```
PortPatrol: WARNING portpatrol.audit: OPTIC_LOW switch=sw-core-1 ip=10.201.1.5 port=1/0/49 alias='Uplink to core' rx_dbm=-8.12 floor_dbm=-7.00
```

Text reported by the switch is cut to one line. On the first poll after an
upgrade, problems that already exist are logged once.

Other audit lines: `LOGIN`, `LOGIN_FAIL`, `LOGIN_DENIED`, `LOGOUT`,
`SWITCH_ADD`, `SWITCH_IMPORT`, `SWITCH_PAUSE`, `SWITCH_RESUME`,
`SWITCH_REMOVE`, `DENIED`, `PRUNE`, `DB_UNAVAILABLE`. Passwords, community
strings, session ids and the database URL are never logged.

---

## Limits

- **SNMP v2c only**, which sends the community string unencrypted.
  Community strings are stored as plain text in `portpatrol.switches`.
- Switches are polled on UDP port 161 over IPv4.
- Alerting is done by the syslog server: PortPatrol only logs the events.
