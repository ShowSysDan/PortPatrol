# Changelog — PortPatrol

All notable changes to this project are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
Versioning follows [Semantic Versioning](https://semver.org/).

---

## [1.15.1] — 2026-12-10

### Fixed
- Switch page error (500) when the far end of a link transmits exactly
  0.0 dBm.
- A module moved to a switch that is stored before its old one in the same
  poll is followed at once (`OPTIC_MOVED`), not first taken for a cloned
  serial. The cloned-serial note clears once the clone is gone.
- Removing a switch (or pruning a port) ends its modules' stays at their
  last poll, instead of leaving them "still there" for ever.
- A flap alarm left on a paused or not-responding switch no longer shows in
  Top issues or on its Overview card.
- LLDP neighbors and link loss only use neighbors seen in the last few
  polls, not rows a failed LLDP read left behind.
- A switch sending odd digits in an LLDP or uptime value no longer fails
  the whole poll.

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`.

---

## [1.15.0] — 2026-12-10

### Added
- **Modules followed by serial number.** Each module (vendor + part +
  serial) has a page: time in service (time a poll saw it installed),
  first / last seen, and every switch and port it has been in, with dates.
  Serial numbers link to it from the switch and Optics pages, and the
  Optics page has a serial search and, per model, the modules seen before
  but not installed now. A module turning up in another port or switch logs
  `OPTIC_MOVED` (from / to). Cloned serials (two ports at once) are noted,
  not counted as moves.
- **Link flap detection.** Each poll reads `ifLastChange` and `sysUpTime`
  as well as the link status, so a port that went down and came back between
  two polls is caught. `LINK_FLAP` / `LINK_FLAP_CLEAR` events, a *Flaps*
  column (24 h) on the switch page, a *flapping* line on Overview cards and
  a new Top issues kind. Settings → Alarms: *Link flapping after* (3
  changes), *Link flap window* (15 min), *Watch link flaps on* (`modules`
  = ports with an SFP module, the default, or `all`); Top issues → *Link
  flapping* (warning).
- **LLDP neighbors.** Each poll reads LLDP-MIB. The switch page shows every
  port's neighbor (linked when PortPatrol polls it), and on optics whose far
  end is also polled, the far end and the **link loss** (far transmit minus
  near receive).

### Changed
- Schema: new tables `optic_modules`, `optic_placements`, `link_changes`,
  `lldp_neighbors`; new columns `switches.uptime_ticks`,
  `switches.lldp_chassis`, `ports.last_change`, `ports.flap_alarm` (added on
  start).
- Each poll makes a few more SNMP requests (LLDP, `ifLastChange`).

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`.

---

## [1.14.0] — 2026-12-09

### Added
- **SFP module inventory.** Every poll reads each port's module from the
  switch (vendor, part number, serial, type such as 10GBase-LR, from
  `1.3.6.1.4.1.4526.10.43.1.19.1`), including modules without diagnostics.
  The switch page shows it in the optics and port tables.
- **Optics page** (new menu item): every module model found (vendor + part
  number), how many are installed, weakest / median receive level, how many
  are below the floor or dark, and where each one is (click a model).
- **Receive floor per module model.** Admins set it on the Optics page
  (blank = the global *Optic receive floor*). Used by `OPTIC_LOW` /
  `OPTIC_OK`, the meters, the charts' floor line, the Overview and Top
  issues. Changes are audited (`OPTIC_MODEL_CHANGE`); a model no longer
  installed can be forgotten (`OPTIC_MODEL_FORGET`).
- **`OPTIC_INSERTED` / `OPTIC_REMOVED` events** (INFO) when a module appears,
  leaves or is swapped for another (serial changes). Not logged for modules
  already installed when upgrading. `OPTIC_` event lines now carry
  `optic=<part number>`.

### Changed
- Schema: new table `optic_models`, new `ports` columns `optic_vendor`,
  `optic_serial`, `optic_type`, `optic_model_id` (added on start).

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`.

---

## [1.13.0] — 2026-12-09

### Changed
- **Overview uses the window's width** (up to 1800 px instead of 1180 px), so
  more switch cards fit across. Other pages keep the narrower width.
- **Switches not answering SNMP go to the bottom of the Overview** and are
  shown in grey, not red: switch uptime is watched by other tools, this page
  is about links. Card order: optic trouble (red), new port errors (amber),
  fine (green), paused, not responding. The *Switches responding* tile is
  grey, not red, when some don't answer.

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`.

---

## [1.12.0] — 2026-12-09

### Changed
- **Syslog carries events, not routine poll chatter.** The per-poll
  `switch=... ports_with_new_errors=N` line (one per switch, every poll) is
  now debug only. A new setting, Settings → Syslog → *Send*, picks what goes
  to syslog. The default, `events`, sends only the event lines (SWITCH_DOWN /
  UP, PORT_ERRORS / CLEAR, OPTIC_LOS / LOW / OK, sign-ins, settings
  changes, SYSLOG_TEST) and any warning or error, so failed polls and
  database trouble still show. `everything` also sends the routine
  information lines (startup, pruning). The service journal always has
  everything.

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`.

---

## [1.11.0] — 2026-12-09

### Changed
- **The Overview is a dashboard.**
  - Four tiles across the top: switches responding (with how many are
    down / paused), ports with new errors in the last 15 minutes (with the
    24-hour total and an hourly error trend for all switches), optics below
    the floor, and dark optics. Each says its state in words with an icon.
  - Top issues below them, as before.
  - One card per switch instead of the long per-switch tables, problems
    first (not responding, then optic trouble, then new errors, then fine,
    then paused): status, errors in 24 h, ports erroring now, optics low /
    dark, a 24-hour hourly error trend (hover a bar for its hour), and its
    three weakest optics on the receive-level meter. The switch's own page
    still has the full optics and ports tables and charts.
  - Two tiles a row on phones. Updates live like before. Light and dark mode.

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`.

---

## [1.10.0] — 2026-12-09

Security and robustness fixes from a full audit of the code.

### Fixed
- **A hostile or broken switch could stall all polling and exhaust memory.**
  SNMP table walks had no limit. A device that kept answering with more rows
  stopped every switch's poll (no events, no data) and grew the process
  until it was killed. Now each column stops at 4096 rows (the switch's poll
  fails, the others carry on). Only well-formed `<column>.<ifIndex>` rows are
  kept, text values (sysName, sysDescr, port names / descriptions, optic
  part) are cut to 255 characters, and one switch's whole poll may take at
  most the poll interval (minimum 60 s).
- **Ports a switch stopped reporting are deleted** after the history
  retention period, so the ports table can't grow without bound.
- **Opening the sign-in page no longer leaves a 12-hour row** in the shared
  `app_sessions` table: a session nobody signed in to lasts 1 hour, the
  poller deletes expired rows every hour, and GET /login is limited to 60
  per minute per address.
- **An open page no longer keeps a session alive forever.** PortPatrol's
  5-minute access re-check rewrote the session with a fresh 12-hour expiry.
  It now keeps the expiry the session had.
- **Cross-site sign-out**: GET /logout signed you out of every family app,
  so any link or image on another site could. Signing out is now POST-only
  with the form token. Opening /logout shows a *Sign out* button.
- A request path with a line break could forge an extra line in the journal
  when the database was down. It is now logged quoted.
- Syslog: on Python 3.11+ a server with no local syslog socket printed a
  traceback for every log line instead of falling back to the journal only.
- The chart data API accepted any range up to the full retention. It now
  takes only the page's ranges (1 h, 6 h, 24 h, 7 days).
- CSV import answered 500 for a field over 128 KB. It now reports the line.
- Settings: two threads reloading at once could attach a second syslog
  handler or briefly put older values back.
- Switch hostnames are re-resolved every 10 minutes (were cached until
  restart), and removed switches' SNMP targets are dropped.
- The poller lock is per schema, so a test install in another schema of the
  same database no longer stops the real one from polling.

### Changed
- **Without `FLASK_ENV` the app now runs the production config** (sign-in
  required). Development must be asked for with `FLASK_ENV=development`.
- Werkzeug 3.0.3 → 3.0.6 and gunicorn 22.0.0 → 23.0.0 (security fixes),
  psycopg2-binary capped below 3.
- The systemd unit is sandboxed: NoNewPrivileges, PrivateTmp,
  ProtectSystem=full, kernel / cgroup protection, no SUID/SGID, no realtime.
  The app folder stays writable for pip.

Deploy: PortPatrol server — the unit file changes, so this once:
`cd ~/PortPatrol && git pull && sudo bash install.sh`
(installs the new Werkzeug / gunicorn, rewrites the unit, restarts). Then
`sudo systemctl status portpatrol` should show it running. Check the sign-in
and that switches are polled. Other family apps that link to `/logout` now
get a confirm button there.

---

## [1.9.0] — 2026-12-09

### Added
- **Choose what Top issues treats as critical** (Settings → Top issues).
  Each kind of problem is *critical* (red, listed first), *warning* (amber,
  listed after) or *off* (left out of the box): optic with no light
  (default critical; set it to off if you unplug fibers often), optic below
  the floor (critical), new port errors (warning), switch not responding
  (off, the 1.8.1 behaviour). The box's color follows the worst issue in it,
  and the all-clear line says what it is watching for. Only the box
  changes. Syslog events, the summary line and the switch sections are as
  before.

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`.
The new settings start at their defaults, so nothing changes until an admin
picks otherwise.

---

## [1.8.1] — 2026-12-09

### Changed
- **Top issues lists only link and fiber problems**: optics with no light,
  optics below the floor and ports with new errors. A switch not answering
  SNMP is no longer listed there (it still shows *Not responding* in its own
  section and in the summary line).

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`.

---

## [1.8.0] — 2026-12-09

### Changed
- **Restarting the service installs the Python requirements.** The systemd
  unit runs `venv/bin/pip install -r requirements.txt` before gunicorn
  (`ExecStartPre`), so an update is just `git pull` and
  `sudo systemctl restart portpatrol`. With nothing new to install it takes
  under a second and needs no network. If pip fails (PyPI unreachable) the
  error goes to the journal and PortPatrol starts with the packages it has
  (start timeout raised to 5 minutes for big downloads).

Deploy: PortPatrol server — this once, because the unit file changes:
`cd ~/PortPatrol && git pull && sudo bash install.sh` (keeps `.env`, rewrites
the unit, installs requirements, restarts). After that every update is
`git pull` + `sudo systemctl restart portpatrol`.

---

## [1.7.0] — 2026-12-09

### Added
- **Top issues box** at the top of the Overview: what needs looking at now,
  worst first: switches not responding (with the error and when they last
  answered), optics with no light, optics below the floor (furthest below
  first, with how many dB under), then ports with new errors in the last
  15 minutes (most first, with the 24-hour total). Up to 10, with a count
  and "and N more below". Each links to its switch page. Shows *Nothing
  needs attention* when all is well. Updates live with the rest of the page.

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`.

---

## [1.6.0] — 2026-12-09

### Added
- **Pages update themselves.** Overview, Switches and the switch pages
  check `/api/changes` (a fingerprint of the switch list, which every
  committed poll and every add / pause / remove changes) every 10 seconds
  and, when it moves, redraw their status, tables and charts in place: no
  reload, no flicker. Forms, open panels, flash messages and the time range
  are left alone. A region holding the keyboard focus is updated once
  you've moved on. Open "Show as table" panels under the charts stay open.
- Footer status: *Live, updated <time>*, or *Live updates paused: the
  database is unreachable / the server is not reachable* while it can't
  check (it keeps retrying and recovers by itself). Background tabs stop
  checking until shown again. An expired sign-in sends the page to the
  sign-in screen.

### Changed
- The Overview no longer reloads the whole page every poll interval
  (`meta refresh`). The live update replaces it.
- The switch page's chart script reads its data URL from a `data-` attribute
  instead of an inline script, and no longer adds a resize handler per load.

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`.
Open pages pick it up on their next reload (Ctrl+F5 if the browser cached the old script).

---

## [1.5.0] — 2026-12-09

### Added
- **Sort the Switches page** by name, address or status: click a column
  heading, click again to reverse. Addresses sort numerically
  (10.0.0.9 before 10.0.0.10), hostnames after the IPs. Status sorts
  problems first: not responding, waiting for first poll, paused,
  responding; switches with the same status stay A–Z by name. The order is
  in the URL, so it can be bookmarked, and Pause / Resume / Remove return
  to the same order.

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`.

---

## [1.4.0] — 2026-12-09

### Fixed
- **Syslog lines now carry the app name.** Lines went out as
  `<PRI>PortPatrol: ...` with no syslog header, so a syslog server had no
  app-name field to read and filed them under whatever it guessed (often
  the first word, or blank). Every line now has a proper header naming
  `PortPatrol`, plus a timestamp and this server's hostname:
  RFC 5424 `<PRI>1 <time> <host> PortPatrol <pid> - - ...` by default, or
  RFC 3164 `<PRI><time> <host> PortPatrol[<pid>]: ...`. The local
  `/dev/log` socket gets `PortPatrol[<pid>]:` (the local daemon adds time
  and host).
- UDP syslog no longer appends a trailing NUL byte to each line.

### Added
- **Message format** setting (Settings → Syslog): `rfc5424` (default) or
  `rfc3164`, for syslog servers that only parse the classic format.

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`.
Then *Send a test line to syslog* and check the line shows app PortPatrol
on the syslog server.

---

## [1.3.0] — 2026-12-09

### Added
- **Settings page** (`/settings`, PortPatrol admins only): default SNMP
  community (write-only, never shown), poll interval, SNMP timeout /
  retries, optic floor and recovery margin, port-error clear time, history
  retention, syslog on/off / server / port / udp-tcp / facility, and the
  321Theater password-page link. Stored in the new `settings` table,
  validated, applied within 15 seconds in every process with no restart
  (syslog is re-pointed live), logged as `SETTINGS_CHANGE`.
- *Send a test line to syslog* button (`SYSLOG_TEST`).

### Changed
- **`.env` holds only the database connection** (plus listen address,
  sign-in cookie settings and `RUN_POLLER`). `install.sh` asks only for
  those. The Flask secret is generated and kept in the database unless
  `SECRET_KEY` is set.
- Upgrading: app settings still in `.env` are copied into the database once
  on the first start (`SETTINGS_IMPORTED`); after that the Settings page
  wins and the lines can be removed.

### Removed
- `SEED_SWITCHES` (use the CSV import).

### Fixed
- `install.sh` rejected every listen address, the default `0.0.0.0:5070`
  included (malformed bracket expression in the host:port check), so it
  stopped before writing the service. It now accepts `host:port` and
  `[ipv6]:port`.
- `.env` written by `install.sh` gets the run user's group as well as owner.

Schema: new `settings` table (created automatically on start).

Deploy: first install — follow README → Install.

---

## [1.2.0] — 2026-12-09

### Added
- **Port and optic events to syslog**, once per change of state:
  `PORT_ERRORS` / `PORT_ERRORS_CLEAR` (new errors on a clean port / none for
  `ERROR_CLEAR_MINUTES`, default 15), `OPTIC_LOS`, `OPTIC_LOW` (below
  `RX_MIN_DBM`) and `OPTIC_OK` (back above the floor plus
  `OPTIC_HYSTERESIS_DB`, default 0.5 dB, or optic removed). Alongside the
  existing `SWITCH_DOWN` / `SWITCH_UP`. Alarm state is stored on `ports`, so
  restarts don't repeat or drop events, and events are logged only after the
  poll's transaction commits.
- **`SYSLOG_PROTOCOL=tcp`**: newline-framed TCP syslog with 3 s timeouts
  that survives the server being down and reconnects on its own.
- `install.sh` asks for the syslog server (host, port, udp / tcp) on the
  first run.

### Changed
- Switch / port names and descriptions reported over SNMP are cut to one
  line before they go into a log line.

Schema: three new columns on `ports` (added automatically on start).

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`.
To send events to the syslog server, add `SYSLOG_HOST` (and `SYSLOG_PORT`,
`SYSLOG_PROTOCOL`) to `.env` first.

---

## [1.1.0] — 2026-12-09

### Added
- **Import switches from a CSV file** (Switches → *Add many from a CSV
  file*, admins only): `ip,community` per line, community optional, header
  row and Excel's BOM accepted. Bad lines are reported by line number (never
  echoing a community string) and block the import unless *Import the good
  lines* is ticked; switches already listed are skipped unless *Replace the
  community string* is ticked. Template download, 2,000-line / 1 MB limit,
  `SWITCH_IMPORT` audit line.
- **`install.sh` sets everything up**: creates `venv/` and installs the
  packages as the run user, and on the first run asks for the database,
  sign-in schema, SNMP community, starting switches and listen address,
  generates `SECRET_KEY` and writes `.env` (chmod 600). Passwords are
  URL-encoded into `DATABASE_URL`; an existing `.env` is never touched.
- **Logo**: a police-dog badge (`static/img/logo.svg`) in the masthead, on
  the sign-in page and as the favicon.

### Fixed
- Production now refuses the `.env.example` placeholder `SECRET_KEY`
  (`change-me-to-a-random-string`), not only the built-in default.

Deploy: PortPatrol server — `git pull`, then `sudo systemctl restart portpatrol`
(no new packages, no schema change).

---

## [1.0.0] — 2026-12-09

First release, onboarded from the "Switchwatch" concept build (kept as the
first commit) and brought onto the family's Flask / PostgreSQL / sign-in
standard (Leash, 321Theater, FetchLog).

### Added
- **Shared sign-in.** Accounts come from the family's `shared.users`
  directory and sessions live in `shared.app_sessions`, so signing in to any
  sister app signs you in here and signing out anywhere signs you out
  everywhere. `is_app_user` = may use PortPatrol, `is_app_admin` = may add,
  pause and remove switches. Access is re-read from the directory every
  5 minutes; flags written by other apps are never trusted. Login is
  rate-limited (15/min) with a dummy hash for unknown users.
- **CSRF token** on every form; security headers on every response.
- **Syslog / audit lines**: LOGIN, LOGIN_FAIL, LOGOUT, SWITCH_ADD,
  SWITCH_PAUSE / RESUME / REMOVE, SWITCH_DOWN / SWITCH_UP (on change only),
  PRUNE, DB_UNAVAILABLE.
- `install.sh` (gunicorn systemd service), `.env.example`, version in the
  page footer.

### Changed (from Switchwatch)
- App factory layout (`app/`, `routes/`, `services/`), config from `.env`.
- psycopg2 (the family driver) instead of psycopg 3, with a per-process
  connection pool; tables live in their own `portpatrol` schema.
- Optics columns are `DOUBLE PRECISION` (were `REAL`, 32-bit in PostgreSQL).
- Only one poller runs per database (PostgreSQL advisory lock), so extra
  workers or a second server can't double-count error deltas.
- No database transaction is held while switches are being polled.
- Fail closed: if PostgreSQL is unreachable, pages answer 503 instead of
  letting anyone in or showing stale data.
- Switch addresses must be an IPv4 address or a DNS name; community strings
  are never shown or logged.

### Fixed
- The Remove confirmation built a JavaScript string from the switch's SNMP
  name inside an `onsubmit` attribute, so a crafted `sysName` could run
  script in an admin's browser. It is now an escaped `data-confirm`
  attribute read by `app.js`.

Deploy: new install on the PortPatrol server (see README → Install).
