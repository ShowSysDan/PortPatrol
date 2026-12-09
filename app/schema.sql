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
    last_error    TEXT                        -- NULL when the last poll worked
);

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
