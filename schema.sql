-- Switchwatch schema. Safe to run repeatedly.

CREATE TABLE IF NOT EXISTS switches (
    id            SERIAL PRIMARY KEY,
    ip            TEXT NOT NULL UNIQUE,
    community     TEXT,                       -- NULL = use the default community
    name          TEXT,                       -- sysName reported by the switch
    description   TEXT,                       -- sysDescr (model and firmware)
    enabled       BOOLEAN NOT NULL DEFAULT TRUE,
    added_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_poll_at  TIMESTAMPTZ,                -- last attempt
    last_ok_at    TIMESTAMPTZ,                -- last successful poll
    last_error    TEXT                        -- NULL when the last poll worked
);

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
    optic_part   TEXT,                        -- part number of the installed optic
    UNIQUE (switch_id, if_index)
);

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
CREATE TABLE IF NOT EXISTS optic_samples (
    port_id  INTEGER NOT NULL REFERENCES ports (id) ON DELETE CASCADE,
    ts       TIMESTAMPTZ NOT NULL,
    rx_dbm   REAL,
    tx_dbm   REAL,
    temp_c   REAL,
    los      BOOLEAN
);
CREATE INDEX IF NOT EXISTS optic_samples_port_ts ON optic_samples (port_id, ts);
CREATE INDEX IF NOT EXISTS optic_samples_ts ON optic_samples (ts);
