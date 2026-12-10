# PortPatrol — switch port errors and optics

Flask/Python app that polls NETGEAR M4250 / M4350 switches over SNMP v2c
(read-only), stores port error counts and optical levels in PostgreSQL, and
shows them in the browser, organized by each switch's hostname.

Part of the same family as 321Theater, Leash and FetchLog: one shared
PostgreSQL database, one shared sign-in.

Current version: **1.15.0**

---

## What it shows

| Page | Summary |
|---|---|
| **Overview** | A dashboard, using the full window width (up to 1800 px). Four tiles across the top: switches responding, ports with new errors (with a 24-hour error trend), optics below the floor and dark optics. Then the *Top issues* box (the problems you set to critical or warning in Settings, critical first, up to 10). Then a card per switch, link problems first (optic trouble, then new port errors, then fine, then paused, then switches not answering SNMP, which are shown in grey: switch uptime is watched by other tools): status, errors in 24 h, ports erroring now, optics low / dark, an hourly error trend and its three weakest optics on a meter. Click a switch for its charts and full tables |
| **Switch page** | Optics now (with each port's module: part number, vendor, type, serial, time in service and its receive floor; the LLDP neighbor and, when both ends are polled, the link loss), optical level history and new-errors-over-time charts for the last hour, 6 hours, 24 hours or 7 days, plus a port table with each port's module, LLDP neighbor (linked when PortPatrol polls it) and link flaps in 24 hours |
| **Optics** | Every SFP / SFP+ module model found (vendor + part number, e.g. NETGEAR AXM762 10GBase-LR): how many are installed, weakest and median receive level, how many are below the floor or dark. Click a model for where each one is installed. Admins give a model its own receive floor (an LR optic's floor is not an SR's), or forget a model no longer installed. Search modules by serial number; each module has its own page: time in service and every switch and port it has been in |
| **Switches** | The polled switches, sortable by name, address or status (click the column heading). Admins add (one at a time or many from a CSV file), pause or remove them |
| **Settings** | Admins only: SNMP community and timing, alarm thresholds, history retention, syslog server |

Charts are hand-drawn SVG with no outside libraries, so the pages work on a
network with no internet access.

Overview, Switches and the switch pages **update themselves**: every 10
seconds the page asks `/api/changes` whether anything changed (a poll
finished, a switch was added, paused or removed) and, if so, redraws its
tables, status and charts in place, without a reload. A half-typed form, an
open panel or a button you have focused is left alone. The footer shows
*Live, updated <time>*, or *Live updates paused* while the server or database
can't be reached. A tab in the background stops checking until you return to it.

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
│   │   ├── main.py              # Pages, /api/changes, /api/switch/<id>/history, switch list changes + CSV import
│   │   ├── optics.py            # /optics: module models, per-model receive floor (admins), modules by serial
│   │   └── settings.py          # /settings (admins): app settings, syslog test line
│   ├── services/
│   │   ├── session_service.py   # Shared DB-backed sessions (shared.app_sessions)
│   │   ├── auth_service.py      # Read-only lookups in shared.users
│   │   ├── settings.py          # App settings stored in the database (defaults, validation, cache)
│   │   ├── poller.py            # Background SNMP poller (one per database)
│   │   ├── snmp.py              # The SNMP reads (pure, no DB)
│   │   └── syslog_service.py    # Journal + syslog logging
│   ├── util.py                  # Address validation
│   ├── templates/
│   └── static/css, static/js, static/img/logo.svg
├── config.py                    # .env: database connection + server-level items only
├── run.py                       # gunicorn entry point (run:app) and dev server
├── install.sh                   # venv, .env (asks on first run), systemd service
├── portpatrol.service           # Reference copy of the unit install.sh writes
├── .env.example
├── CHANGELOG.md
└── README.md
```

---

## Install (Debian / Ubuntu server)

You need: sudo on the PortPatrol server, a PostgreSQL superuser on the
family database server, and a 321Theater account with **both** `is_app_user`
and `is_app_admin` ticked for PortPatrol (321Theater → Settings → Users →
Edit) to sign in and finish setup.

### 1. Database role (on the PostgreSQL server)

PortPatrol uses the family's shared database. Its own tables go in the
`portpatrol` schema, which it creates on first start. As a PostgreSQL
superuser, in the family database:

```sql
CREATE ROLE portpatrol LOGIN PASSWORD 'choose-one';
GRANT CONNECT, CREATE ON DATABASE <family_db> TO portpatrol;   -- CREATE: its own schema
GRANT USAGE ON SCHEMA shared TO portpatrol;
GRANT SELECT ON shared.users TO portpatrol;
GRANT SELECT, INSERT, UPDATE, DELETE ON shared.app_sessions TO portpatrol;
```

`shared.users` and `shared.app_sessions` are created by 321Theater, so it
must have run at least once. If the PortPatrol server is a different machine
from the database server, allow it in `pg_hba.conf` like the other family
apps (e.g. `host <family_db> portpatrol <portpatrol-server-ip>/32 scram-sha-256`)
and reload PostgreSQL.

On start PortPatrol checks these rights and refuses to start, naming the
missing GRANT, if any is not there.

### 2. Install (on the PortPatrol server)

```bash
sudo apt install -y git python3 python3-venv
cd ~
git clone https://github.com/ShowSysDan/PortPatrol.git
cd PortPatrol
sudo bash install.sh
```

Run `install.sh` with `sudo` from your own account, not from a root shell:
the service runs as the account that ran `sudo`. It:

1. creates `venv/` and installs the Python packages (as you, not root);
2. the first time, with no `.env` yet, asks for the **database** host, port,
   name, user and password, the shared sign-in schema (`shared`) and the
   listen address (`0.0.0.0:5070`), and writes `.env` (chmod 600). That is
   all `.env` holds;
3. writes, enables and starts the `portpatrol` systemd service and shows
   its status.

Run it again any time (after changing the listen address, for example): an
existing `.env` is never changed.

If the status shows the service failing, `sudo journalctl -u portpatrol -n 50`
says why, usually the database connection or a missing GRANT from step 1.
Fix `.env` or the grants, then `sudo systemctl restart portpatrol`.

Without a terminal (run from a script) it writes `.env` with placeholders
and stops; fill in `DATABASE_URL` and run it again. You can also write
`.env` yourself first: `cp .env.example .env`, edit, `chmod 600 .env`.

### 3. Firewall

If the server runs `ufw`:

```bash
sudo ufw allow 5070/tcp
```

PortPatrol also needs to reach the switches on UDP 161 (SNMP) and the
syslog server (UDP or TCP 514), outbound.

### 4. Sign in and finish setup

Open `http://<server>:5070` and sign in with your 321Theater account. Then,
as an admin:

1. **Settings**: set the default SNMP community (it starts as `public`),
   the syslog server (empty = this server's own syslog), and check the poll
   interval and optic floor. Save, then *Send a test line to syslog* and
   check that it arrives. Changes apply within 15 seconds, no restart.
2. **Switches**: add switches one at a time, or many at once from a CSV
   file (below).

The first poll reads each switch's name and ports; error rates appear from
the second poll on.

### Adding many switches

Switches → *Add many from a CSV file* takes one switch per line,
`ip,community` (community optional, header row optional, at most 2,000
lines, 1 MB). Bad lines are listed by line number and nothing is imported
unless *Import the good lines* is ticked. Switches already on the list are
left alone unless *Replace the community string* is ticked. The page links a
template.

### Update

```bash
cd ~/PortPatrol && git pull && sudo systemctl restart portpatrol
```

Every start of the service first installs `requirements.txt` into the venv
(`ExecStartPre`), so new or changed packages come in with the restart. When
nothing changed it takes under a second and needs no network. If pip fails
(PyPI unreachable), the error is in the journal and PortPatrol starts with
the packages it has. Schema changes apply on start. Logs: `sudo journalctl -u portpatrol -f`.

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
  lets it add, pause and remove switches and use the Settings page. Both are set in 321Theater
  (Settings → Users → Edit) and are independent, so an admin needs both.
- PortPatrol re-reads the account every 5 minutes; a session made by
  another app is checked the same way. An account without `is_app_user`
  gets a "no access" page and stays signed in to the other apps.
- If the directory or database can't be reached, pages answer 503: nobody
  is let in on a guess.
- Signing out is a button (a POST with the form token). Opening `/logout`
  asks first, so a link on another site can't sign you out of every app.
- A session lasts 12 hours from its last real change. PortPatrol's
  5-minute re-check doesn't extend it, so a wall screen left on the
  Overview signs out on time. A session nobody signed in to (the sign-in
  form) lasts 1 hour, and the poller deletes expired rows from
  `shared.app_sessions` every hour.
- Cross-subdomain setups set the same `SESSION_COOKIE_DOMAIN` in every app;
  HTTPS setups set `SESSION_COOKIE_SECURE=1`.

---

## Settings

### On the Settings page (admins)

Stored in `portpatrol.settings`, read by every process within 15 seconds of
a change. Changes are logged as `SETTINGS_CHANGE` (the community string as
`(changed)`, never its value).

| Setting | Default | Meaning |
|---|---|---|
| Default community string | `public` | For switches added without their own. Never shown on the page |
| Poll every | 60 s | Seconds between polls (10 – 3600) |
| Timeout / retries per request | 3 s / 1 | SNMP |
| Optic receive floor | -7 dBm | Optics below this are marked and logged (`OPTIC_LOW`) |
| Optic recovery margin | 0.5 dB | How far above the floor before `OPTIC_OK` |
| Port errors clear after | 15 min | Quiet time before `PORT_ERRORS_CLEAR` |
| Link flapping after / Link flap window | 3 changes / 15 min | `LINK_FLAP` when a port's link goes up or down this many times within the window, `LINK_FLAP_CLEAR` after a whole window with none |
| Watch link flaps on | modules | `modules`: ports with an SFP module only (uplinks, fiber). `all`: every port, desk ports included (a PC rebooting looks like a flap) |
| Keep history for | 30 days | Older samples are deleted hourly |
| Top issues: optic with no light | critical | Each kind of problem is *critical* (red, listed first), *warning* (amber, after) or *off* (not in the Overview's Top issues box). Set no light to off if you unplug fibers often |
| Top issues: optic below the floor | critical | |
| Top issues: new port errors | warning | |
| Top issues: link flapping | warning | |
| Top issues: switch not responding | off | It still shows in the switch's own section |
| Send to syslog | on | Off = service journal only |
| Syslog server / port / protocol / facility | this server / 514 / udp / local0 | Where events go |
| Send (syslog) | events | `events`: only the event lines (one per change of state, see Events) plus any warning or error, such as a failed poll. `everything`: also routine information lines. The journal always has everything |
| Message format | rfc5424 | Header sent to a syslog server: `rfc5424` (APP-NAME field) or `rfc3164` (`PortPatrol[pid]:` tag). Both name the app PortPatrol |
| Password page | — | 321Theater's password page, linked from the sign-in page |

### In `.env` (server only)

| Setting | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | — | `postgresql://user:password@host:5432/db` (password URL-encoded) |
| `DATABASE_SCHEMA` | `portpatrol` | PortPatrol's own schema |
| `AUTH_DB_SCHEMA` | `shared` | Schema with the shared users / sessions (empty = no sign-in, dev only) |
| `DB_POOL_MAX` | `6` | Idle connections kept per process |
| `FLASK_ENV` | `production` | `production` refuses to start without sign-in. `development` (debug, sign-in may be off) only for local work |
| `PORTPATROL_BIND` | `0.0.0.0:5070` | gunicorn listen address (read by `install.sh`; re-run it after a change) |
| `SESSION_COOKIE_DOMAIN` / `_SECURE` | unset / `0` | Must match the other family apps |
| `RUN_POLLER` | `1` | `0` serves the pages only |
| `SECRET_KEY` | generated | Optional; by default generated once and kept in the database |

The sign-in cookie settings stay in `.env` on purpose: a wrong value would
sign everyone out, including the admin who would have to fix it.

Upgrading from 1.2 or older, where the app settings were in `.env`: on the
first start they are copied into the database once (logged as
`SETTINGS_IMPORTED`). From then on the Settings page wins and those `.env`
lines can be deleted. `SEED_SWITCHES` is gone; use the CSV import.

---

## Polling

- Every *Poll every* seconds (Settings) the poller reads all enabled switches at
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
| Switch uptime | `sysUpTime` `1.3.6.1.2.1.1.3.0` |
| Port name / description / link / last link change | `ifName`, `ifAlias`, `ifOperStatus`, `ifLastChange` |
| Receive / transmit errors | `ifInErrors`, `ifOutErrors` |
| Optics temperature, tx, rx, loss of signal | `1.3.6.1.4.1.4526.10.43.1.18.1` columns 2, 5, 6, 8 |
| Module vendor, serial, part number, type | `1.3.6.1.4.1.4526.10.43.1.19.1` columns 2, 5, 6, 9 |

| LLDP: own chassis id, neighbors | LLDP-MIB `1.0.8802.1.1.2.1.3.1-2.0`, `lldpLocPortTable` `.3.7.1` columns 3-4, `lldpRemTable` `.4.1.1` columns 4-10 |

The module table (`boxServicesFiberPortsOpticsInfoTable` in
NETGEAR-BOXSERVICES-PRIVATE-MIB) is read from each SFP's ID EEPROM, so it
also lists modules without diagnostics (copper SFPs).

LLDP has to be on for the switch (it is by default). A switch without
LLDP-MIB simply shows no neighbors. LLDP numbers ports its own way: each is
matched to an interface by its LLDP port id or description (the interface
name), else the number is taken as the ifIndex.

### Modules by serial number

Each module is known by vendor + part number + serial number. PortPatrol
records every stay in a port (switch, port, from, to) and adds up the time a
poll saw it installed (*in service*: shelf time does not count, and time
before PortPatrol first saw it is unknown). When a module turns up in another
port than its last one, `OPTIC_MOVED` is logged with both places. Two ports
reporting the same serial at once (cloned optics) are noted on the module's
page and not treated as moves. Module history is kept for good: it is not
pruned with the samples.

### Link flaps

Each poll compares a port's link status and `ifLastChange` with the last
poll: a different status is one change, the same status with a newer
`ifLastChange` is two (it went down and came back in between). A poll can't
see more than that, so very fast flapping is under-counted, never
over-counted. Polls after a switch restart (uptime went backwards, also every
497 days when it wraps) count nothing. Changes are kept with the other
history (*Keep history for*).

### Link loss

When a port's LLDP neighbor is a switch PortPatrol polls (matched by its LLDP
chassis id, else by name) and the far port is found (by the name it
advertises, else by the far switch's own LLDP table pointing back), the
optics table shows the far end and the loss: far end transmit minus this end
receive, from the latest poll of each.

### Optic thresholds per module model

Each vendor + part number is one *model*, kept in the database (Optics page)
from the first poll that sees it. A model may have its own receive floor;
without one it uses *Optic receive floor* (Settings). The floor is used for
`OPTIC_LOW` / `OPTIC_OK`, the meters, the charts' floor line, the Overview
and Top issues. *Optic recovery margin* stays global.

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

Everything goes to the journal; with *Send to syslog* on (Settings) also to
syslog: this server's own syslog, or the syslog server over UDP or TCP
(newline-framed; TCP reconnects by itself if the server restarts). Every
line names the app `PortPatrol` in the syslog header, where the receiver
reads the app name from:

```
rfc5424 (default)  <132>1 2026-12-09T14:03:07.123Z host PortPatrol 1234 - - WARNING portpatrol.audit: SYSLOG_TEST ...
rfc3164            <132>Dec  9 14:03:07 host PortPatrol[1234]: WARNING portpatrol.audit: SYSLOG_TEST ...
this server        <132>PortPatrol[1234]: WARNING portpatrol.audit: SYSLOG_TEST ...
```
 Point it at the family syslog server (FetchLog) to collect and
alert on PortPatrol's events there. *Send a test line to syslog* on the
Settings page sends a `SYSLOG_TEST` line.

### Events

Logged once when the state changes, never once per poll. The state is kept
in the database, so a restart neither repeats nor loses an event. Problems
are `WARNING`, recoveries `INFO`.

| Event | When |
|---|---|
| `SWITCH_DOWN` / `SWITCH_UP` | A switch stops / starts answering SNMP |
| `PORT_ERRORS` | A clean port logs new receive / transmit errors |
| `PORT_ERRORS_CLEAR` | That port has logged none for *Port errors clear after* (15 min) |
| `OPTIC_LOS` | An optic reports loss of signal (no light) |
| `OPTIC_LOW` | An optic receives below its floor: its model's own (Optics page), else the *Optic receive floor* (-7 dBm) |
| `OPTIC_OK` | Back above the floor + *Optic recovery margin* (0.5 dB), or the optic was removed |
| `OPTIC_INSERTED` / `OPTIC_REMOVED` | A module appears in / leaves a port; a swap (new serial) logs both. `INFO` |
| `OPTIC_MOVED` | A module (by serial) turns up in another port or switch than where it was last seen: `from_switch` / `from_port` and `to_switch` / `to_port`. `INFO` |
| `LINK_FLAP` | A port's link changed *Link flapping after* (3) times within the *Link flap window* (15 min) |
| `LINK_FLAP_CLEAR` | A whole window without a change (or the port is no longer watched) |

Every event line names the switch, IP, port and port description, e.g.

```
PortPatrol: WARNING portpatrol.audit: OPTIC_LOW switch=sw-core-1 ip=10.201.1.5 port=1/0/49 alias='Uplink to core' optic=AXM761 rx_dbm=-8.12 floor_dbm=-7.00
```

Text reported by the switch is cut to one line. On the first poll after an
upgrade, problems that already exist are logged once.

Other audit lines: `LOGIN`, `LOGIN_FAIL`, `LOGIN_DENIED`, `LOGOUT`,
`SWITCH_ADD`, `SWITCH_IMPORT`, `SWITCH_PAUSE`, `SWITCH_RESUME`,
`SWITCH_REMOVE`, `OPTIC_MODEL_CHANGE`, `OPTIC_MODEL_FORGET`, `SETTINGS_CHANGE`, `SETTINGS_IMPORTED`, `SYSLOG_TEST`,
`DENIED`, `PRUNE`, `DB_UNAVAILABLE`. Passwords, community
strings, session ids and the database URL are never logged.

---

## Limits

- **SNMP v2c only**, which sends the community string unencrypted.
  Community strings are stored as plain text in `portpatrol.switches` and
  `portpatrol.settings`.
- Switches are polled on UDP port 161 over IPv4.
- Alerting is done by the syslog server: PortPatrol only logs the events.
