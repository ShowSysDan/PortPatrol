# Changelog — PortPatrol

All notable changes to this project are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
Versioning follows [Semantic Versioning](https://semver.org/).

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
