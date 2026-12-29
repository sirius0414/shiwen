-- Local, non-authoritative model feedback. An archive carries neither
-- this cache nor the provider's usage ledger or consent to run it again.
CREATE TABLE IF NOT EXISTS answer_checks (
    version_id TEXT PRIMARY KEY NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    judgment TEXT NOT NULL CHECK(judgment IN ('yes','no','uncertain')),
    checked_at INTEGER NOT NULL CHECK(checked_at>=0)
);

-- A job saves identifiers and progress only. Projections can always be regenerated.
CREATE TABLE IF NOT EXISTS index_jobs (
    id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL UNIQUE REFERENCES scopes(id) ON DELETE CASCADE,
    generation INTEGER NOT NULL CHECK(generation>0),
    scope_revision INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('queued','running','retry_wait','failed','done','cancelled')),
    phase TEXT NOT NULL CHECK(phase IN ('check_version','check_message','versions','messages')),
    cursor TEXT NOT NULL DEFAULT '',
    processed INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    next_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS index_ready ON index_jobs(state,next_at);
CREATE INDEX IF NOT EXISTS index_message_cursor ON messages(scope_id,id) WHERE role='user';
CREATE INDEX IF NOT EXISTS source_mirrors ON messages(scope_id,mirror_key) WHERE mirror_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS source_pending ON messages(scope_id,sent_at,external_id)
    WHERE role='user' AND (dirty OR status='queued');
-- Keep the maintenance cursor out of recursive edge traversal plans.
DROP INDEX IF EXISTS index_entry_cursor;
CREATE INDEX IF NOT EXISTS index_ready_entries ON knowledge(scope_id,id) WHERE active_id<>'';
CREATE INDEX IF NOT EXISTS current_edges ON relations(from_id,to_id) WHERE confirmed AND NOT hidden;
-- Derived grants are scoped to one repair. No prompt, endpoint or credential is copied.
CREATE TABLE IF NOT EXISTS index_embeddings (
    job_id TEXT PRIMARY KEY REFERENCES index_jobs(id) ON DELETE CASCADE ON UPDATE CASCADE,
    policy INTEGER NOT NULL,
    account TEXT NOT NULL,
    space TEXT NOT NULL,
    local INTEGER NOT NULL CHECK(local IN (0,1)),
    paid INTEGER NOT NULL CHECK(paid IN (0,1))
);
CREATE TABLE IF NOT EXISTS index_embedding_tasks (
    task_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    job_id TEXT NOT NULL REFERENCES index_embeddings(job_id) ON DELETE CASCADE ON UPDATE CASCADE
);
CREATE INDEX IF NOT EXISTS index_embedding_owner ON index_embedding_tasks(job_id);
-- A change of mirror ownership is a local projection update. It never extends
-- an existing model grant to a message that just became visible.
CREATE TABLE IF NOT EXISTS index_restore_turns (
    job_id TEXT NOT NULL REFERENCES index_jobs(id) ON DELETE CASCADE ON UPDATE CASCADE,
    message_id TEXT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    pending INTEGER NOT NULL CHECK(pending IN (0,1)),
    -- NULL tracks a mirror change. Otherwise this is the generation of a
    -- previously unfinished local rule pass, in chronological insertion order.
    rules_generation INTEGER
);
CREATE INDEX IF NOT EXISTS index_restore_pending ON index_restore_turns(job_id,pending);
CREATE TABLE IF NOT EXISTS index_restores (
    job_id TEXT PRIMARY KEY REFERENCES index_jobs(id) ON DELETE CASCADE ON UPDATE CASCADE,
    mode TEXT NOT NULL CHECK(mode IN ('source','turns'))
);
-- Only a pause immediately followed by a same-policy resume may finish the
-- current day's still-unprocessed arrivals. No task payload or payment token.
CREATE TABLE IF NOT EXISTS source_pauses (
    scope_id TEXT PRIMARY KEY REFERENCES scopes(id) ON DELETE CASCADE,
    resume_revision INTEGER NOT NULL,
    policy INTEGER NOT NULL,
    day TEXT NOT NULL
);
-- A retry of cancelled maintenance can finish local work without reviving
-- the old permission to automatically process an interrupted arrival.
CREATE TRIGGER IF NOT EXISTS release_pause_snapshot AFTER UPDATE OF state ON index_jobs
WHEN NEW.state IN ('done','failed','cancelled') BEGIN
    DELETE FROM source_pauses WHERE scope_id=NEW.scope_id AND resume_revision=NEW.scope_revision;
END;
CREATE TRIGGER IF NOT EXISTS index_clear_restores AFTER UPDATE OF id,state ON index_jobs
WHEN NEW.id<>OLD.id OR NEW.state='done' OR NEW.reason='grant_changed' BEGIN
    DELETE FROM index_restore_turns WHERE job_id=NEW.id;
    DELETE FROM index_restores WHERE job_id=NEW.id;
END;
-- A retained source may outlive its task ledger. Repair must not infer fresh consent.
CREATE TABLE IF NOT EXISTS index_holds (
    message_id TEXT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    head TEXT NOT NULL
);
-- A portable archive has no record of previous provider consent or charges.
-- Keep imported questions and replies local, independently of deletion holds.
CREATE TABLE IF NOT EXISTS restored_messages (
    message_id TEXT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE
);
-- A strong mirror can acquire or lose its identity after sync. Keep only
-- the identifiers already associated with imported messages on this host.
CREATE TABLE IF NOT EXISTS restored_mirrors (
    mirror_key TEXT NOT NULL,
    message_id TEXT NOT NULL REFERENCES restored_messages(message_id) ON DELETE CASCADE,
    PRIMARY KEY(mirror_key,message_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS restored_origin ON restored_mirrors(message_id);
-- A revision can replace a strong identity even before the first migration.
-- Remember that identity for a future transfer without changing the local grant.
CREATE TABLE IF NOT EXISTS prior_mirrors (
    mirror_key TEXT NOT NULL,
    message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    PRIMARY KEY(mirror_key,message_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS prior_origin ON prior_mirrors(message_id);
CREATE TRIGGER IF NOT EXISTS prior_identity BEFORE UPDATE OF mirror_key ON messages
WHEN OLD.mirror_key IS NOT NULL AND NEW.mirror_key IS NOT OLD.mirror_key
 AND OLD.role IN ('user','assistant')
 AND NOT EXISTS(SELECT 1 FROM restored_messages WHERE message_id=OLD.id)
BEGIN
    INSERT OR IGNORE INTO prior_mirrors VALUES(OLD.mirror_key,OLD.id);
END;
CREATE TRIGGER IF NOT EXISTS restored_prior AFTER INSERT ON restored_messages
WHEN EXISTS(SELECT 1 FROM prior_mirrors WHERE message_id=NEW.message_id)
BEGIN
    INSERT OR IGNORE INTO restored_mirrors
        SELECT mirror_key,message_id FROM prior_mirrors WHERE message_id=NEW.message_id;
    DELETE FROM prior_mirrors WHERE message_id=NEW.message_id;
END;
CREATE TRIGGER IF NOT EXISTS restored_copy AFTER INSERT ON messages
WHEN NEW.mirror_key IS NOT NULL
 AND EXISTS(SELECT 1 FROM restored_mirrors WHERE mirror_key=NEW.mirror_key)
BEGIN
    INSERT OR IGNORE INTO restored_messages VALUES(NEW.id);
    INSERT OR IGNORE INTO restored_mirrors VALUES(NEW.mirror_key,NEW.id);
END;
CREATE TRIGGER IF NOT EXISTS restored_identity AFTER UPDATE OF mirror_key ON messages
WHEN NEW.mirror_key IS NOT NULL AND NEW.mirror_key IS NOT OLD.mirror_key AND (
    EXISTS(SELECT 1 FROM restored_messages WHERE message_id=NEW.id)
    OR EXISTS(SELECT 1 FROM restored_mirrors WHERE mirror_key=NEW.mirror_key)
)
BEGIN
    INSERT OR IGNORE INTO restored_messages SELECT id FROM messages WHERE mirror_key=NEW.mirror_key;
    INSERT OR IGNORE INTO restored_mirrors
        SELECT mirror_key,id FROM messages WHERE mirror_key=NEW.mirror_key;
END;
CREATE TRIGGER IF NOT EXISTS index_release AFTER UPDATE OF id,state ON index_jobs
WHEN NEW.id<>OLD.id OR NEW.state IN ('done','cancelled','failed') BEGIN
    UPDATE jobs SET state='cancelled',reason='cancelled',lease=lease+1,lease_until=NULL,
        updated_at=NEW.updated_at
        WHERE NEW.state<>'done' AND state IN ('queued','retry_wait','running')
          AND id IN (SELECT task_id FROM index_embedding_tasks WHERE job_id=NEW.id);
    DELETE FROM index_embeddings WHERE job_id=NEW.id;
END;
DROP TRIGGER IF EXISTS index_grant_change;
DROP TRIGGER IF EXISTS index_revoke;
CREATE TRIGGER IF NOT EXISTS index_grant_revoked AFTER UPDATE OF revision,enabled ON scopes
WHEN NEW.revision<>OLD.revision OR NOT NEW.enabled BEGIN
    UPDATE index_jobs SET state='cancelled',reason='grant_changed',cursor=''
    WHERE scope_id=NEW.id AND state<>'done';
END;

CREATE INDEX IF NOT EXISTS queue_next ON jobs((kind='rules') DESC,next_at)
    WHERE state IN ('queued','retry_wait');
CREATE INDEX IF NOT EXISTS queue_expiry ON jobs(lease_until) WHERE state='running';
DROP INDEX IF EXISTS queue_overview;
CREATE INDEX IF NOT EXISTS queue_pending ON jobs(updated_at) WHERE state NOT IN ('done','skipped','cancelled');
CREATE INDEX IF NOT EXISTS queue_history ON jobs(updated_at) WHERE state IN ('done','skipped','cancelled');
CREATE INDEX IF NOT EXISTS last_success ON receipts(device_id,scope_id,created_at) WHERE complete;
-- A covered side window also depends on the parent grant used during collection.
CREATE TABLE IF NOT EXISTS side_receipts(
    device_id TEXT NOT NULL, batch_id TEXT NOT NULL,
    parent_scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    parent_revision INTEGER NOT NULL CHECK(parent_revision > 0),
    PRIMARY KEY(device_id,batch_id),
    FOREIGN KEY(device_id,batch_id) REFERENCES receipts(device_id,batch_id) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS side_receipts_parent ON side_receipts(parent_scope_id);
CREATE TABLE IF NOT EXISTS backfills(
    device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    start INTEGER NOT NULL,stop INTEGER NOT NULL,requested_at INTEGER NOT NULL,
    request_id TEXT NOT NULL,
    PRIMARY KEY(device_id,scope_id,start),
    CHECK(start < stop)
);
CREATE TRIGGER IF NOT EXISTS clear_device_backfills AFTER UPDATE OF enabled ON devices
WHEN NOT NEW.enabled BEGIN
    DELETE FROM backfills WHERE device_id=NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS clear_source_backfills AFTER UPDATE OF enabled,first_at ON scopes
WHEN NOT NEW.enabled OR NEW.first_at<>OLD.first_at BEGIN
    DELETE FROM backfills WHERE scope_id=NEW.id;
END;

-- Local to a paired device. This is a scheduling hint, never proof of coverage.
CREATE TABLE IF NOT EXISTS history_sweeps(
    device_id TEXT NOT NULL, scope_id TEXT NOT NULL,
    checked_at INTEGER NOT NULL, recent INTEGER NOT NULL CHECK(recent IN (0,1)),
    boundary INTEGER NOT NULL,
    PRIMARY KEY(device_id,scope_id),
    FOREIGN KEY(device_id,scope_id) REFERENCES access_grants(device_id,scope_id) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS clear_device_sweeps AFTER UPDATE OF enabled ON devices
WHEN NOT NEW.enabled BEGIN
    DELETE FROM history_sweeps WHERE device_id=NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS clear_source_sweeps AFTER UPDATE OF enabled,first_at ON scopes
WHEN NOT NEW.enabled OR NEW.first_at<>OLD.first_at BEGIN
    DELETE FROM history_sweeps WHERE scope_id=NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS reset_side_windows AFTER UPDATE OF enabled,first_at ON scopes
WHEN NEW.kind='codex' AND (NOT NEW.enabled OR NEW.first_at<>OLD.first_at) BEGIN
    DELETE FROM history_sweeps WHERE scope_id IN (
        SELECT id FROM scopes WHERE kind='side' AND account=NEW.account
            AND workspace=NEW.workspace AND project=NEW.project
    );
    DELETE FROM backfills WHERE scope_id IN (
        SELECT id FROM scopes WHERE kind='side' AND account=NEW.account
            AND workspace=NEW.workspace AND project=NEW.project
    );
END;

CREATE INDEX IF NOT EXISTS matches_corrections ON matches(decision,previous_id,current_id)
    WHERE decision IN ('wrong','mute','scenario');
CREATE INDEX IF NOT EXISTS version_evidence_origin ON versions(knowledge_id,anchor_id);

CREATE INDEX IF NOT EXISTS separated_prior ON separations(prior_version_id);
CREATE INDEX IF NOT EXISTS separated_created ON separations(created_version_id);
CREATE INDEX IF NOT EXISTS separated_link ON separations(relation_id);

-- Split previews are temporary. Undo must not revive an earlier confirmation.
CREATE TABLE IF NOT EXISTS separation_epochs (
    knowledge_id TEXT PRIMARY KEY REFERENCES knowledge(id) ON DELETE CASCADE,
    nonce TEXT NOT NULL
);

-- Distinct from user-requested date scans and from the original receipts.
-- A NULL remainder remembers a closed replay without reopening it on retries.
CREATE TABLE IF NOT EXISTS history_refresh(
    device_id TEXT NOT NULL, batch_id TEXT NOT NULL, scope_id TEXT NOT NULL,
    parent_id TEXT REFERENCES scopes(id) ON DELETE CASCADE,
    observed INTEGER NOT NULL, opened INTEGER NOT NULL, remaining TEXT,
    PRIMARY KEY(device_id,batch_id),
    FOREIGN KEY(device_id,batch_id) REFERENCES receipts(device_id,batch_id) ON DELETE CASCADE,
    FOREIGN KEY(device_id,scope_id) REFERENCES access_grants(device_id,scope_id) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS refresh_active ON history_refresh(device_id,scope_id)
    WHERE remaining IS NOT NULL;
CREATE TRIGGER IF NOT EXISTS forget_refresh_after_revocation AFTER UPDATE OF enabled ON devices
WHEN NOT NEW.enabled BEGIN
    DELETE FROM history_refresh WHERE device_id=NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS forget_refresh_after_revision AFTER UPDATE OF enabled,revision ON scopes
WHEN NOT NEW.enabled OR NEW.revision<>OLD.revision BEGIN
    DELETE FROM history_refresh WHERE scope_id=NEW.id OR parent_id=NEW.id;
END;
