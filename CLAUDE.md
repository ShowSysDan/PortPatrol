# PortPatrol — notes for Claude

SNMP port-error / optics monitor for NETGEAR M4250 / M4350 switches. Flask
app factory in `app/`, same family conventions as Leash (layout, `.env`,
`install.sh`, gunicorn + systemd, CHANGELOG) and 321Theater (PostgreSQL only,
shared sign-in). Read README.md first.

## Every change: bump the version + CHANGELOG
Before committing any code / template / config change (docs-only exempt):
bump `app/__version__.py` (bug fix → PATCH, feature → MINOR, breaking schema
or config → MAJOR), update the **Current version** line in README.md, and
add a CHANGELOG.md entry at the top in the existing style, ending with what
needs redeploying. Same commit as the change.

## Database — PostgreSQL only, psycopg2, fail loud
- `app/db.py`: `with get_db() as cur:` (RealDictCursor; commit on success,
  rollback on error), `query()` / `execute()`. Placeholders `%s`. New ids via
  `RETURNING id`. Connection search_path = `DATABASE_SCHEMA` (portpatrol).
- No fallback: unconfigured / unreachable PG raises `DatabaseUnavailable` →
  503 (errorhandler in `app/__init__.py`). Never catch it and carry on.
- Schema = `app/schema.sql`, run on every start under an advisory lock.
  Every statement `IF NOT EXISTS`; a new column goes in the CREATE TABLE AND
  an `ALTER TABLE … ADD COLUMN IF NOT EXISTS` line. Never `REAL` (float4) —
  use `DOUBLE PRECISION`. No `;` inside comments or strings in schema.sql.
- Timestamps here are `TIMESTAMPTZ` compared with `now()`; Python stamps use
  `datetime.now(timezone.utc)`.

## Settings: database, not .env
- `.env` / `config.py` = the DB connection + server-level items only
  (bind, cookie, RUN_POLLER). Every other knob is a `Setting` in
  `services/settings.py` (SPEC), edited on `/settings` (admin_required),
  read with `settings.get()` / `load()` (15 s cache). Templates use
  `settings.for_display()` so the 503 page renders with the DB down.
- A new setting: add it to SPEC (with `env=` only if it used to be an env var).

## Sign-in — the family's shared sessions (keep every rule)
- Accounts: `<AUTH_DB_SCHEMA>.users`, READ ONLY (321Theater owns it).
  Sessions: `<AUTH_DB_SCHEMA>.app_sessions` via `services/session_service.py`
  (cookie `session` = opaque sid; expires_at on naive UTC `utcnow()`).
  Always schema-qualify these two tables (`dbm.ident()`), never rely on
  search_path.
- Gate: `is_app_user` to use the app, `is_app_admin` for switch-list writes
  (`admin_required`). Independent flags. PortPatrol's own verdict lives in
  `session["portpatrol"]`, re-read every 5 min; never trust flags another
  app wrote into the session.
- Login sets both `role` and `user_role` (+ the other family keys) and
  rotates the sid; `rotate_sid()` deletes the old row (also on logout, so a
  flash message can't re-save the signed-out session under the old sid).
- Fail closed: session store or directory unreachable → 503, never
  "signed out" or "let in" (`DBSession.store_down`).
- Every POST carries `csrf_token` (form field or `X-CSRF-Token`). Logout is
  POST-only (GET /logout renders a confirm button).
- The verdict refresh keeps the row's expires_at (REFRESH_ONLY_KEYS);
  anonymous rows live ANON_LIFETIME (1 h); the poller prunes expired rows.
- `AUTH_DB_SCHEMA` empty = no sign-in (dev only); ProductionConfig refuses.

## Poller
- `services/poller.py`, a daemon thread started by `create_app` when
  `RUN_POLLER`. Exactly one poller per database: session advisory lock
  `portpatrol:poller` on a dedicated connection. Never hold a DB transaction
  across SNMP. `services/snmp.py` stays pure (no DB, no Flask).
- Logs `SWITCH_DOWN` / `SWITCH_UP` only on state change.
- SNMP replies are untrusted: walks are capped (snmp.MAX_ROWS, strict
  single-sub-id indexes, text cut to MAX_TEXT) and each switch's poll has a
  time budget (poller.poll_budget), so one device can't stall or bloat the poller.

## Templates / security
- SNMP-reported text (sysName, ifAlias, sysDescr, errors) is untrusted: Jinja
  autoescape only, `textContent` in JS, never inside inline JS / event
  attributes (use `data-*` + `static/js/app.js`, like `data-confirm`).
- Never render or log community strings, passwords, sids or DATABASE_URL.

## Deploy
One target: the PortPatrol server.
`cd ~/PortPatrol && git pull && sudo systemctl restart portpatrol`
(the unit's `ExecStartPre` pip-installs requirements.txt on every start;
`sudo bash install.sh` again only when the unit / bind address changes).
