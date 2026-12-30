-- Owner-only foreground work. These tables have no publication path and are not portable.
CREATE TABLE IF NOT EXISTS distill_batches (
    id TEXT PRIMARY KEY, singleton INTEGER NOT NULL UNIQUE DEFAULT 1 CHECK(singleton=1),
    policy INTEGER NOT NULL, language TEXT NOT NULL, protocol TEXT NOT NULL,
    created INTEGER NOT NULL, secret TEXT NOT NULL, requested INTEGER NOT NULL,
    available INTEGER NOT NULL, skipped TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'preview' CHECK(state IN ('preview','active','paused','complete')),
    owner TEXT NOT NULL DEFAULT '', cursor INTEGER NOT NULL DEFAULT 0,
    max_calls INTEGER NOT NULL DEFAULT 0, max_cost INTEGER NOT NULL DEFAULT 0,
    flight TEXT NOT NULL DEFAULT '', lease_until INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS distill_groups (
    id TEXT PRIMARY KEY, batch TEXT NOT NULL REFERENCES distill_batches(id) ON DELETE CASCADE,
    position INTEGER NOT NULL, bucket TEXT NOT NULL, stamp TEXT NOT NULL,
    anchor TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    pages INTEGER NOT NULL, messages INTEGER NOT NULL, protected INTEGER NOT NULL,
    input_bound INTEGER NOT NULL, reservation INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','done','held','stale')),
    totals TEXT NOT NULL DEFAULT '{}', review TEXT NOT NULL DEFAULT '',
    UNIQUE(batch,position), UNIQUE(batch,anchor)
);
CREATE TABLE IF NOT EXISTS distill_cache (
    stamp TEXT NOT NULL, request TEXT NOT NULL, stage TEXT NOT NULL,
    anchor TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    result TEXT NOT NULL, created INTEGER NOT NULL,
    PRIMARY KEY(stamp,request)
);
CREATE INDEX IF NOT EXISTS distill_cached_source ON distill_cache(anchor);
-- A content-free association to the ordinary gateway ledger survives discarded drafts.
CREATE TABLE IF NOT EXISTS distill_charges (
    task_key TEXT PRIMARY KEY, work TEXT NOT NULL,
    batch TEXT NOT NULL, group_id TEXT NOT NULL, stage TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS distill_charged_batch ON distill_charges(batch);
CREATE INDEX IF NOT EXISTS distill_charged_work ON distill_charges(work);

CREATE TRIGGER IF NOT EXISTS distill_revoke AFTER UPDATE OF revision,enabled,paused,allow_model ON scopes
WHEN OLD.revision<>NEW.revision OR NOT NEW.enabled OR NEW.paused OR NOT NEW.allow_model BEGIN
    DELETE FROM distill_cache WHERE anchor IN (SELECT id FROM messages WHERE scope_id=OLD.id);
    UPDATE distill_groups SET state='stale',totals='{}',review='' WHERE scope_id=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS distill_recipient AFTER INSERT ON gateway_settings BEGIN
    DELETE FROM distill_batches;
    DELETE FROM distill_cache;
END;
CREATE TRIGGER IF NOT EXISTS distill_policy AFTER UPDATE ON gateway_settings BEGIN
    DELETE FROM distill_batches;
    DELETE FROM distill_cache;
END;
CREATE TRIGGER IF NOT EXISTS distill_excluded AFTER INSERT ON exclusions
WHEN EXISTS(SELECT 1 FROM distill_cache) OR EXISTS(SELECT 1 FROM distill_groups) BEGIN
    DELETE FROM distill_cache WHERE NEW.knowledge_key GLOB 'mirror*' OR anchor IN (
        SELECT id FROM messages WHERE scope_id=NEW.scope_id AND (NEW.thread_id='' OR thread_id=NEW.thread_id));
    UPDATE distill_groups SET state='stale',totals='{}',review=''
        WHERE NEW.knowledge_key GLOB 'mirror*' OR anchor IN (
        SELECT id FROM messages WHERE scope_id=NEW.scope_id AND (NEW.thread_id='' OR thread_id=NEW.thread_id));
END;
CREATE TRIGGER IF NOT EXISTS distill_forget BEFORE DELETE ON messages
WHEN EXISTS(SELECT 1 FROM distill_cache) OR EXISTS(SELECT 1 FROM distill_groups) BEGIN
    DELETE FROM distill_cache WHERE anchor IN (SELECT id FROM messages WHERE
        scope_id=OLD.scope_id AND thread_id=OLD.thread_id AND branch=OLD.branch);
    UPDATE distill_groups SET state='stale',totals='{}',review='' WHERE anchor IN (
        SELECT id FROM messages WHERE scope_id=OLD.scope_id AND thread_id=OLD.thread_id AND branch=OLD.branch);
END;
CREATE TRIGGER IF NOT EXISTS distill_edit AFTER UPDATE OF head,generation,manual,parent_id,branch,sent_at ON messages
WHEN (NEW.head<>OLD.head OR NEW.generation<>OLD.generation OR NEW.manual<>OLD.manual
    OR NEW.parent_id IS NOT OLD.parent_id OR NEW.branch<>OLD.branch OR NEW.sent_at IS NOT OLD.sent_at)
    AND (EXISTS(SELECT 1 FROM distill_cache) OR EXISTS(SELECT 1 FROM distill_groups)) BEGIN
    DELETE FROM distill_cache WHERE anchor IN (SELECT id FROM messages WHERE
        scope_id=NEW.scope_id AND thread_id=NEW.thread_id AND branch IN (OLD.branch,NEW.branch));
    UPDATE distill_groups SET state='stale',totals='{}',review='' WHERE anchor IN (
        SELECT id FROM messages WHERE scope_id=NEW.scope_id AND thread_id=NEW.thread_id
            AND branch IN (OLD.branch,NEW.branch));
END;
CREATE TRIGGER IF NOT EXISTS distill_append AFTER INSERT ON messages
WHEN NEW.role IN ('user','assistant') AND (EXISTS(SELECT 1 FROM distill_cache) OR EXISTS(SELECT 1 FROM distill_groups)) BEGIN
    DELETE FROM distill_cache WHERE anchor IN (SELECT id FROM messages WHERE
        scope_id=NEW.scope_id AND thread_id=NEW.thread_id AND branch=NEW.branch);
    UPDATE distill_groups SET state='stale',totals='{}',review='' WHERE anchor IN (
        SELECT id FROM messages WHERE scope_id=NEW.scope_id AND thread_id=NEW.thread_id AND branch=NEW.branch);
END;
