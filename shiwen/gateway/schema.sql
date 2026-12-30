CREATE TABLE IF NOT EXISTS gateway_settings (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    revision INTEGER NOT NULL CHECK (revision > 0),
    settings TEXT NOT NULL,
    bindings TEXT NOT NULL
);

-- Browser-managed metadata is local to this installation and contains no bearer credentials.
CREATE TABLE IF NOT EXISTS gateway_connections (
    id TEXT PRIMARY KEY, definition TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gateway_attempts (
    id INTEGER PRIMARY KEY,
    task_key TEXT NOT NULL,
    route_id TEXT NOT NULL,
    operation TEXT NOT NULL CHECK (operation IN ('generate','verify','embed')),
    revision INTEGER NOT NULL,
    started_at INTEGER NOT NULL,
    day TEXT NOT NULL,
    elapsed_ms INTEGER,
    state TEXT NOT NULL CHECK (state IN ('reserved','complete','failed','uncertain','unsent')),
    code TEXT NOT NULL,
    cost_micros INTEGER NOT NULL CHECK (cost_micros >= 0),
    metered INTEGER NOT NULL DEFAULT 0 CHECK (metered IN (0,1)),
    input_tokens INTEGER,
    output_tokens INTEGER
);
CREATE INDEX IF NOT EXISTS gateway_by_day ON gateway_attempts(day);
CREATE TABLE IF NOT EXISTS gateway_unpriced (
    attempt_id INTEGER PRIMARY KEY REFERENCES gateway_attempts(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS gateway_by_time ON gateway_attempts(started_at);
CREATE UNIQUE INDEX IF NOT EXISTS gateway_once ON gateway_attempts(task_key)
    WHERE state <> 'unsent';

CREATE TABLE IF NOT EXISTS gateway_pauses (
    account TEXT PRIMARY KEY,
    revision INTEGER NOT NULL,
    code TEXT NOT NULL,
    until_time INTEGER
);
