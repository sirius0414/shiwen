-- Materialized pages are disposable. A scope is current only while its marker exists.
CREATE TABLE IF NOT EXISTS wiki_state (
    scope_id TEXT PRIMARY KEY REFERENCES scopes(id) ON DELETE CASCADE,
    generation INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS wiki_topics (
    id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    title_zh TEXT NOT NULL, title_en TEXT NOT NULL,
    summary_zh TEXT NOT NULL, summary_en TEXT NOT NULL,
    signature TEXT NOT NULL, updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS wiki_topics_by_scope ON wiki_topics(scope_id, updated_at DESC);
CREATE TABLE IF NOT EXISTS wiki_members (
    knowledge_id TEXT PRIMARY KEY REFERENCES knowledge(id) ON DELETE CASCADE,
    topic_id TEXT NOT NULL REFERENCES wiki_topics(id) ON DELETE CASCADE,
    version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    position INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS wiki_article ON wiki_members(topic_id, position DESC, knowledge_id);
CREATE INDEX IF NOT EXISTS wiki_member_version ON wiki_members(version_id);
CREATE TABLE IF NOT EXISTS wiki_facts (
    knowledge_id TEXT PRIMARY KEY REFERENCES wiki_members(knowledge_id) ON DELETE CASCADE,
    version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    generation INTEGER NOT NULL,
    note TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS wiki_fact_version ON wiki_facts(version_id);
CREATE TABLE IF NOT EXISTS wiki_suggestions (
    id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    source_id TEXT NOT NULL REFERENCES wiki_members(knowledge_id) ON DELETE CASCADE,
    target_id TEXT REFERENCES wiki_members(knowledge_id) ON DELETE CASCADE,
    body_zh TEXT NOT NULL, body_en TEXT NOT NULL,
    position INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS wiki_suggestions_scope ON wiki_suggestions(scope_id, position);
CREATE INDEX IF NOT EXISTS wiki_suggestions_source ON wiki_suggestions(source_id);
CREATE INDEX IF NOT EXISTS wiki_suggestions_target ON wiki_suggestions(target_id);

CREATE TRIGGER IF NOT EXISTS wiki_lost_topic AFTER DELETE ON wiki_topics BEGIN
    DELETE FROM wiki_state WHERE scope_id=OLD.scope_id;
END;
CREATE TRIGGER IF NOT EXISTS wiki_new_knowledge AFTER INSERT ON knowledge BEGIN
    DELETE FROM wiki_state WHERE scope_id=NEW.scope_id;
END;
CREATE TRIGGER IF NOT EXISTS wiki_changed_knowledge AFTER UPDATE OF active_id,scope_id ON knowledge
WHEN OLD.active_id<>NEW.active_id OR OLD.scope_id<>NEW.scope_id BEGIN
    DELETE FROM wiki_state WHERE scope_id IN (OLD.scope_id,NEW.scope_id);
END;
CREATE TRIGGER IF NOT EXISTS wiki_removed_knowledge BEFORE DELETE ON knowledge BEGIN
    DELETE FROM wiki_topics WHERE id=(SELECT topic_id FROM wiki_members WHERE knowledge_id=OLD.id);
END;
CREATE TRIGGER IF NOT EXISTS wiki_new_version AFTER INSERT ON versions BEGIN
    DELETE FROM wiki_state WHERE scope_id=(
        SELECT scope_id FROM knowledge WHERE id=NEW.knowledge_id AND active_id=NEW.id
    );
END;
CREATE TRIGGER IF NOT EXISTS wiki_changed_version AFTER UPDATE ON versions BEGIN
    DELETE FROM wiki_facts WHERE version_id=OLD.id;
    DELETE FROM wiki_state WHERE scope_id IN (
        SELECT scope_id FROM knowledge WHERE id IN (NEW.knowledge_id,OLD.knowledge_id) AND active_id=NEW.id
    );
END;
CREATE TRIGGER IF NOT EXISTS wiki_removed_version BEFORE DELETE ON versions BEGIN
    DELETE FROM wiki_topics WHERE id=(SELECT topic_id FROM wiki_members WHERE version_id=OLD.id);
END;
CREATE TRIGGER IF NOT EXISTS wiki_new_evidence AFTER INSERT ON evidence BEGIN
    DELETE FROM wiki_facts WHERE version_id=NEW.version_id;
    DELETE FROM wiki_state WHERE scope_id=(
        SELECT k.scope_id FROM versions v JOIN knowledge k ON k.id=v.knowledge_id
        WHERE v.id=NEW.version_id AND k.active_id=v.id
    );
END;
CREATE TRIGGER IF NOT EXISTS wiki_changed_evidence AFTER UPDATE ON evidence BEGIN
    DELETE FROM wiki_facts WHERE version_id IN (NEW.version_id,OLD.version_id);
    DELETE FROM wiki_state WHERE scope_id IN (
        SELECT k.scope_id FROM versions v JOIN knowledge k ON k.id=v.knowledge_id
        WHERE v.id IN (OLD.version_id,NEW.version_id) AND k.active_id=v.id
    );
END;
CREATE TRIGGER IF NOT EXISTS wiki_removed_evidence BEFORE DELETE ON evidence BEGIN
    DELETE FROM wiki_topics WHERE id=(SELECT topic_id FROM wiki_members WHERE version_id=OLD.version_id);
END;

-- A source can become visible or hidden when its mirror's authorization changes.
CREATE TRIGGER IF NOT EXISTS wiki_access AFTER UPDATE OF enabled ON scopes
WHEN NEW.enabled<>OLD.enabled BEGIN
    DELETE FROM wiki_state WHERE scope_id=NEW.id OR scope_id IN (
        SELECT b.scope_id FROM messages a JOIN messages b ON a.mirror_key=b.mirror_key
        WHERE a.scope_id=NEW.id AND a.mirror_key IS NOT NULL
    );
    DELETE FROM wiki_topics WHERE scope_id=NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS wiki_excluded AFTER INSERT ON exclusions BEGIN
    DELETE FROM wiki_topics WHERE scope_id=NEW.scope_id;
    DELETE FROM wiki_state WHERE scope_id=NEW.scope_id;
END;
CREATE TRIGGER IF NOT EXISTS wiki_exclusion_changed AFTER UPDATE ON exclusions BEGIN
    DELETE FROM wiki_topics WHERE scope_id IN (OLD.scope_id,NEW.scope_id);
    DELETE FROM wiki_state WHERE scope_id IN (OLD.scope_id,NEW.scope_id);
END;
CREATE TRIGGER IF NOT EXISTS wiki_included AFTER DELETE ON exclusions BEGIN
    DELETE FROM wiki_state WHERE scope_id=OLD.scope_id;
END;
-- A thread exclusion can change the visible copy in another scope. A
-- mirror exclusion can also name a copy outside the excluded thread.
CREATE TRIGGER IF NOT EXISTS wiki_mirror_exclusion_added AFTER INSERT ON exclusions BEGIN
    DELETE FROM wiki_state WHERE scope_id IN (
        SELECT scope_id FROM messages WHERE mirror_key IN (
            SELECT mirror_key FROM messages
            WHERE scope_id=NEW.scope_id AND thread_id=NEW.thread_id AND mirror_key IS NOT NULL
            UNION
            SELECT substr(NEW.knowledge_key,8) WHERE substr(NEW.knowledge_key,1,7)='mirror:'
        )
    );
END;
CREATE TRIGGER IF NOT EXISTS wiki_mirror_exclusion_changed AFTER UPDATE ON exclusions BEGIN
    DELETE FROM wiki_state WHERE scope_id IN (
        SELECT scope_id FROM messages WHERE mirror_key IN (
            SELECT mirror_key FROM messages
            WHERE scope_id=OLD.scope_id AND thread_id=OLD.thread_id AND mirror_key IS NOT NULL
            UNION
            SELECT substr(OLD.knowledge_key,8) WHERE substr(OLD.knowledge_key,1,7)='mirror:'
            UNION
            SELECT mirror_key FROM messages
            WHERE scope_id=NEW.scope_id AND thread_id=NEW.thread_id AND mirror_key IS NOT NULL
            UNION
            SELECT substr(NEW.knowledge_key,8) WHERE substr(NEW.knowledge_key,1,7)='mirror:'
        )
    );
END;
CREATE TRIGGER IF NOT EXISTS wiki_mirror_exclusion_removed AFTER DELETE ON exclusions BEGIN
    DELETE FROM wiki_state WHERE scope_id IN (
        SELECT scope_id FROM messages WHERE mirror_key IN (
            SELECT mirror_key FROM messages
            WHERE scope_id=OLD.scope_id AND thread_id=OLD.thread_id AND mirror_key IS NOT NULL
            UNION
            SELECT substr(OLD.knowledge_key,8) WHERE substr(OLD.knowledge_key,1,7)='mirror:'
        )
    );
END;
CREATE TRIGGER IF NOT EXISTS wiki_mirror_added AFTER INSERT ON messages
WHEN NEW.mirror_key IS NOT NULL BEGIN
    DELETE FROM wiki_state WHERE scope_id IN (
        SELECT scope_id FROM messages WHERE mirror_key=NEW.mirror_key AND id<>NEW.id
    );
END;
CREATE TRIGGER IF NOT EXISTS wiki_message_changed AFTER UPDATE OF mirror_key,thread_id,scope_id ON messages
WHEN OLD.mirror_key IS NOT NEW.mirror_key OR OLD.thread_id<>NEW.thread_id OR OLD.scope_id<>NEW.scope_id BEGIN
    DELETE FROM wiki_state WHERE scope_id IN (NEW.scope_id,OLD.scope_id) OR scope_id IN (
        SELECT scope_id FROM messages WHERE mirror_key IN (NEW.mirror_key,OLD.mirror_key)
    );
END;
CREATE TRIGGER IF NOT EXISTS wiki_mirror_removed BEFORE DELETE ON messages
WHEN OLD.mirror_key IS NOT NULL BEGIN
    DELETE FROM wiki_state WHERE scope_id IN (
        SELECT scope_id FROM messages WHERE mirror_key=OLD.mirror_key
    );
END;
CREATE TRIGGER IF NOT EXISTS wiki_source_moved AFTER UPDATE OF message_id ON revisions
WHEN OLD.message_id<>NEW.message_id BEGIN
    DELETE FROM wiki_state WHERE scope_id IN (
        SELECT scope_id FROM messages WHERE id IN (NEW.message_id,OLD.message_id)
    );
END;

-- Source text is normally immutable. A repair that changes a quoted
-- passage or its speaker also invalidates the derived article and links.
CREATE TRIGGER IF NOT EXISTS wiki_revision_repaired AFTER UPDATE OF text,complete,message_id ON revisions
WHEN OLD.text IS NOT NEW.text OR OLD.complete<>NEW.complete OR OLD.message_id<>NEW.message_id BEGIN
    DELETE FROM wiki_state WHERE scope_id IN (
        SELECT k.scope_id FROM evidence e JOIN versions v ON v.id=e.version_id
        JOIN knowledge k ON k.id=v.knowledge_id WHERE e.revision_id=NEW.id
    );
    DELETE FROM wiki_facts WHERE version_id IN (
        SELECT version_id FROM evidence WHERE revision_id=NEW.id
    );
END;
CREATE TRIGGER IF NOT EXISTS wiki_speaker_repaired AFTER UPDATE OF role ON messages
WHEN OLD.role<>NEW.role BEGIN
    DELETE FROM wiki_state WHERE scope_id=NEW.scope_id;
    DELETE FROM wiki_facts WHERE version_id IN (
        SELECT e.version_id FROM revisions r JOIN evidence e ON e.revision_id=r.id
        WHERE r.message_id=NEW.id
    );
END;

-- User-authored catalog operations survive projection rebuilds. Source and
-- target are logical topic IDs. Entries, authorship scopes and history use FKs.
CREATE TABLE IF NOT EXISTS topic_changes (
    id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL CHECK(ordinal>0),
    kind TEXT NOT NULL CHECK(kind IN (
        'create','rename','include','exclude','move','merge','split','confirm'
    )),
    source_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    title TEXT NOT NULL CHECK(length(title)<=96),
    created_at INTEGER NOT NULL,
    undone_at INTEGER,
    UNIQUE(scope_id,ordinal)
);
CREATE TABLE IF NOT EXISTS topic_items (
    change_id TEXT NOT NULL REFERENCES topic_changes(id) ON DELETE CASCADE,
    knowledge_id TEXT NOT NULL REFERENCES knowledge(id) ON DELETE CASCADE,
    PRIMARY KEY(change_id,knowledge_id)
);
CREATE INDEX IF NOT EXISTS topic_changes_for_knowledge ON topic_items(knowledge_id);
CREATE TRIGGER IF NOT EXISTS topic_same_scope BEFORE INSERT ON topic_items
WHEN (SELECT scope_id FROM knowledge WHERE id=NEW.knowledge_id)
  <> (SELECT scope_id FROM topic_changes WHERE id=NEW.change_id) BEGIN
    SELECT RAISE(ABORT,'topic_scope');
END;
CREATE TRIGGER IF NOT EXISTS topic_remove_empty AFTER DELETE ON topic_items
WHEN NOT EXISTS (SELECT 1 FROM topic_items WHERE change_id=OLD.change_id) BEGIN
    DELETE FROM topic_changes WHERE id=OLD.change_id;
END;
