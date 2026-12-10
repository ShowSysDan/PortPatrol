-- PortPatrol schema, in DATABASE_SCHEMA (search_path is set to it by db.migrate).
-- Runs on every start: every statement must stay IF NOT EXISTS.
-- New column on an existing table: add it to the CREATE TABLE *and* an
-- "ALTER TABLE ... ADD COLUMN IF NOT EXISTS" line below it, so fresh installs
-- and upgrades end up identical.
-- No semicolons inside comments or string literals.

CREATE TABLE IF NOT EXISTS switches (
    id            SERIAL PRIMARY KEY,
    ip            TEXT NOT NULL UNIQUE,
    community     TEXT,                       -- NULL = use SNMP_COMMUNITY
    name          TEXT,                       -- sysName reported by the switch
    description   TEXT,                       -- sysDescr (model and firmware)
    enabled       BOOLEAN NOT NULL DEFAULT TRUE,
    added_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_poll_at  TIMESTAMPTZ,                -- last attempt
    last_ok_at    TIMESTAMPTZ,                -- last successful poll
    last_error    TEXT,                       -- NULL when the last poll worked
    uptime_ticks  BIGINT,                     -- sysUpTime at the last poll (1/100 s)
    lldp_chassis  TEXT                        -- this switch's own LLDP chassis id
);
ALTER TABLE switches ADD COLUMN IF NOT EXISTS uptime_ticks BIGINT;
ALTER TABLE switches ADD COLUMN IF NOT EXISTS lldp_chassis TEXT;

-- Optic module models seen on any switch, one row per vendor and part number.
-- Kept until an admin forgets it, since it holds that model's thresholds.
-- rx_min_dbm NULL = the global Optic receive floor (Settings).
CREATE TABLE IF NOT EXISTS optic_models (
    id          SERIAL PRIMARY KEY,
    vendor      TEXT NOT NULL DEFAULT '',
    part        TEXT NOT NULL DEFAULT '',
    type        TEXT,                         -- compliance code last reported, e.g. 10GBase-SR
    first_seen  TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen   TIMESTAMPTZ NOT NULL DEFAULT now(),
    rx_min_dbm  DOUBLE PRECISION,
    UNIQUE (vendor, part)
);
ALTER TABLE optic_models ADD COLUMN IF NOT EXISTS rx_min_dbm DOUBLE PRECISION;

CREATE TABLE IF NOT EXISTS ports (
    id           SERIAL PRIMARY KEY,
    switch_id    INTEGER NOT NULL REFERENCES switches (id) ON DELETE CASCADE,
    if_index     INTEGER NOT NULL,
    name         TEXT NOT NULL,               -- ifName, e.g. 1/0/51
    alias        TEXT,                        -- port description set on the switch
    link_up      BOOLEAN,
    rx_errors    BIGINT,                      -- lifetime counters at the last poll
    tx_errors    BIGINT,
    counters_at  TIMESTAMPTZ,
    optic_part   TEXT,                        -- part number of the installed module
    optic_vendor TEXT,                        -- vendor of the installed module
    optic_serial TEXT,
    optic_type   TEXT,                        -- compliance code, e.g. 10GBase-LR
    optic_model_id INTEGER REFERENCES optic_models (id) ON DELETE SET NULL,
    last_change  BIGINT,                      -- ifLastChange at the last poll (1/100 s)
    flap_alarm   BOOLEAN NOT NULL DEFAULT FALSE,  -- LINK_FLAP sent, LINK_FLAP_CLEAR not yet
    error_alarm  BOOLEAN NOT NULL DEFAULT FALSE,  -- PORT_ERRORS sent, PORT_ERRORS_CLEAR not yet
    last_new_errors_at TIMESTAMPTZ,           -- last poll that saw new errors
    optic_alarm  TEXT,                        -- NULL, low or los: the last OPTIC_ event sent
    UNIQUE (switch_id, if_index)
);
ALTER TABLE ports ADD COLUMN IF NOT EXISTS error_alarm BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE ports ADD COLUMN IF NOT EXISTS last_new_errors_at TIMESTAMPTZ;
ALTER TABLE ports ADD COLUMN IF NOT EXISTS optic_alarm TEXT;
ALTER TABLE ports ADD COLUMN IF NOT EXISTS optic_vendor TEXT;
ALTER TABLE ports ADD COLUMN IF NOT EXISTS optic_serial TEXT;
ALTER TABLE ports ADD COLUMN IF NOT EXISTS optic_type TEXT;
ALTER TABLE ports ADD COLUMN IF NOT EXISTS optic_model_id INTEGER REFERENCES optic_models (id) ON DELETE SET NULL;
ALTER TABLE ports ADD COLUMN IF NOT EXISTS last_change BIGINT;
ALTER TABLE ports ADD COLUMN IF NOT EXISTS flap_alarm BOOLEAN NOT NULL DEFAULT FALSE;

-- One physical module, known by vendor, part number and serial number.
-- port_id is where it is now (NULL = not installed anywhere polled).
-- in_service_s adds up the time it was seen installed, so shelf time does
-- not count. dup_seen_at: the same serial was seen in two ports at once
-- (cloned serials), so moves are not tracked for it while that lasts.
CREATE TABLE IF NOT EXISTS optic_modules (
    id            SERIAL PRIMARY KEY,
    model_id      INTEGER REFERENCES optic_models (id) ON DELETE SET NULL,
    vendor        TEXT NOT NULL DEFAULT '',
    part          TEXT NOT NULL DEFAULT '',
    serial        TEXT NOT NULL,
    type          TEXT,
    first_seen    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen     TIMESTAMPTZ NOT NULL DEFAULT now(),
    in_service_s  BIGINT NOT NULL DEFAULT 0,
    port_id       INTEGER REFERENCES ports (id) ON DELETE SET NULL,
    dup_seen_at   TIMESTAMPTZ,
    UNIQUE (vendor, part, serial)
);
CREATE INDEX IF NOT EXISTS optic_modules_port ON optic_modules (port_id);
CREATE INDEX IF NOT EXISTS optic_modules_serial ON optic_modules (lower(serial));

-- Where each module has been: one row per stay in one port. Switch and port
-- names are copied in, so the history outlives a removed switch.
CREATE TABLE IF NOT EXISTS optic_placements (
    id            SERIAL PRIMARY KEY,
    module_id     INTEGER NOT NULL REFERENCES optic_modules (id) ON DELETE CASCADE,
    switch_id     INTEGER REFERENCES switches (id) ON DELETE SET NULL,
    switch_name   TEXT,
    switch_ip     TEXT,
    port_name     TEXT,
    port_alias    TEXT,
    installed_at  TIMESTAMPTZ NOT NULL,
    removed_at    TIMESTAMPTZ                 -- NULL = still there
);
CREATE INDEX IF NOT EXISTS optic_placements_module ON optic_placements (module_id, installed_at);

-- Link up / down changes seen per poll. Only polls that saw a change are
-- stored. transitions is at least 1, or 2 when the port went down and came
-- back between two polls (ifLastChange moved, status the same).
CREATE TABLE IF NOT EXISTS link_changes (
    port_id      INTEGER NOT NULL REFERENCES ports (id) ON DELETE CASCADE,
    ts           TIMESTAMPTZ NOT NULL,
    transitions  INTEGER NOT NULL,
    link_up      BOOLEAN                       -- status after the change
);
CREATE INDEX IF NOT EXISTS link_changes_port_ts ON link_changes (port_id, ts);
CREATE INDEX IF NOT EXISTS link_changes_ts ON link_changes (ts);

-- LLDP neighbors as last reported by each port. Rows a poll no longer sees
-- are deleted. All of it is what the neighbor says about itself: untrusted.
CREATE TABLE IF NOT EXISTS lldp_neighbors (
    port_id     INTEGER NOT NULL REFERENCES ports (id) ON DELETE CASCADE,
    chassis     TEXT NOT NULL,
    port        TEXT NOT NULL,
    port_desc   TEXT,
    sys_name    TEXT,
    sys_desc    TEXT,
    first_seen  TIMESTAMPTZ NOT NULL,
    last_seen   TIMESTAMPTZ NOT NULL,
    UNIQUE (port_id, chassis, port)
);
CREATE INDEX IF NOT EXISTS lldp_neighbors_chassis ON lldp_neighbors (chassis);

-- New errors per poll. Only polls that saw at least one new error are stored.
CREATE TABLE IF NOT EXISTS error_samples (
    port_id     INTEGER NOT NULL REFERENCES ports (id) ON DELETE CASCADE,
    ts          TIMESTAMPTZ NOT NULL,
    rx_delta    BIGINT NOT NULL,
    tx_delta    BIGINT NOT NULL,
    interval_s  INTEGER NOT NULL               -- seconds this sample covers
);
CREATE INDEX IF NOT EXISTS error_samples_port_ts ON error_samples (port_id, ts);
CREATE INDEX IF NOT EXISTS error_samples_ts ON error_samples (ts);

-- Optical levels, one row per optic per poll.
-- DOUBLE PRECISION, never REAL (REAL is 32-bit float4 in PostgreSQL).
CREATE TABLE IF NOT EXISTS optic_samples (
    port_id  INTEGER NOT NULL REFERENCES ports (id) ON DELETE CASCADE,
    ts       TIMESTAMPTZ NOT NULL,
    rx_dbm   DOUBLE PRECISION,
    tx_dbm   DOUBLE PRECISION,
    temp_c   DOUBLE PRECISION,
    los      BOOLEAN
);
CREATE INDEX IF NOT EXISTS optic_samples_port_ts ON optic_samples (port_id, ts);
CREATE INDEX IF NOT EXISTS optic_samples_ts ON optic_samples (ts);

-- App settings edited on the Settings page (app/services/settings.py).
-- One row per changed setting, a missing key has its default. Values are text.
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by  TEXT
);
