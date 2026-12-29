CREATE TABLE IF NOT EXISTS review_attempts (
    seq INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    scope_id TEXT NOT NULL,
    knowledge_id TEXT NOT NULL,
    version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL,
    day TEXT NOT NULL,
    automatic INTEGER NOT NULL CHECK (automatic IN (0, 1)),
    offered_at INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('recall', 'explain', 'compare', 'apply', 'counterexample', 'transfer')),
    reason TEXT NOT NULL CHECK (reason IN ('manual', 'due', 'important', 'repeated', 'assisted', 'miss', 'new', 'focus', 'forgot', 'prerequisite')),
    prompt TEXT NOT NULL,
    hint TEXT NOT NULL,
    last_at INTEGER,
    verified INTEGER NOT NULL CHECK (verified IN (0, 1)),
    model TEXT NOT NULL,
    predicted REAL CHECK (predicted BETWEEN 0 AND 1),
    interval_seconds INTEGER CHECK (interval_seconds >= 0),
    hint_at INTEGER,
    revealed_at INTEGER,
    deferred_at INTEGER,
    invalidated_at INTEGER,
    grade TEXT CHECK (grade IN ('independent', 'assisted', 'miss')),
    answered_at INTEGER,
    via TEXT,
    version INTEGER NOT NULL DEFAULT 0,
    due INTEGER,
    state TEXT,
    format_reason TEXT CHECK (format_reason IN ('advance', 'retry', 'simplify', 'consolidate')),
    guidance TEXT CHECK (length(guidance) BETWEEN 1 AND 64),
    hint2_at INTEGER CHECK (hint2_at IS NULL OR (
        guidance IS NOT NULL AND hint_at IS NOT NULL AND hint2_at >= hint_at
        AND hint_at >= offered_at AND (answered_at IS NULL OR hint2_at <= answered_at)
    )),
    CHECK (
        (grade IS NULL AND answered_at IS NULL AND via IS NULL AND version = 0)
        OR (grade IS NOT NULL AND answered_at IS NOT NULL AND via IS NOT NULL AND version > 0
            AND deferred_at IS NULL AND invalidated_at IS NULL)
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS review_one_daily
    ON review_attempts(day, knowledge_id) WHERE automatic = 1;
CREATE UNIQUE INDEX IF NOT EXISTS review_pending
    ON review_attempts(day, version_id, kind) WHERE grade IS NULL AND invalidated_at IS NULL;
CREATE INDEX IF NOT EXISTS review_by_day ON review_attempts(day, knowledge_id);
CREATE INDEX IF NOT EXISTS review_by_version ON review_attempts(version_id, answered_at, seq);
CREATE INDEX IF NOT EXISTS review_by_knowledge ON review_attempts(knowledge_id, offered_at, seq);
CREATE INDEX IF NOT EXISTS review_by_date ON review_attempts(answered_at);
CREATE INDEX IF NOT EXISTS review_by_scope ON review_attempts(scope_id) WHERE grade IS NULL;

-- A pending offer can also be opened explicitly by the owner. Local only:
-- restoring a library closes pending exercises and drops all sessions.
CREATE TABLE IF NOT EXISTS review_manual_requests (
    review_id TEXT PRIMARY KEY REFERENCES review_attempts(id) ON DELETE CASCADE,
    day TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS review_changes (
    review_id TEXT NOT NULL REFERENCES review_attempts(id) ON DELETE CASCADE,
    version INTEGER NOT NULL CHECK (version > 0),
    at INTEGER NOT NULL,
    via TEXT NOT NULL,
    grade TEXT NOT NULL CHECK (grade IN ('independent', 'assisted', 'miss')),
    PRIMARY KEY (review_id, version)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS review_cards (
    version_id TEXT PRIMARY KEY REFERENCES versions(id) ON DELETE CASCADE,
    state TEXT NOT NULL,
    due INTEGER NOT NULL,
    last_review_at INTEGER NOT NULL,
    last_grade TEXT NOT NULL CHECK (last_grade IN ('independent', 'assisted', 'miss')),
    graded_days INTEGER NOT NULL CHECK (graded_days > 0)
);

CREATE INDEX IF NOT EXISTS review_due ON review_cards(due, version_id);
CREATE INDEX IF NOT EXISTS review_chronology ON review_cards(last_review_at, version_id);
CREATE INDEX IF NOT EXISTS review_unanswered ON review_attempts(offered_at)
    WHERE grade IS NULL AND invalidated_at IS NULL;

CREATE TABLE IF NOT EXISTS review_notices (
    day TEXT PRIMARY KEY,
    claimed_at INTEGER NOT NULL,
    channel TEXT NOT NULL,
    delivered_at INTEGER
);

CREATE TABLE IF NOT EXISTS review_notice_items (
    day TEXT NOT NULL REFERENCES review_notices(day) ON DELETE CASCADE,
    review_id TEXT NOT NULL REFERENCES review_attempts(id) ON DELETE CASCADE,
    PRIMARY KEY (day, review_id)
) WITHOUT ROWID;
