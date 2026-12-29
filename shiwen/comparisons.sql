-- A decision is tied to both versions the owner actually saw.
CREATE TABLE IF NOT EXISTS relation_reviews (
    relation_id TEXT PRIMARY KEY REFERENCES relations(id) ON DELETE CASCADE,
    from_version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    to_version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    origin TEXT NOT NULL CHECK(origin IN ('owner','model')),
    reviewed_at INTEGER NOT NULL,
    CHECK(from_version_id<>to_version_id)
);
CREATE INDEX IF NOT EXISTS link_first_version ON relation_reviews(from_version_id);
CREATE INDEX IF NOT EXISTS link_second_version ON relation_reviews(to_version_id);
CREATE TRIGGER IF NOT EXISTS release_relation BEFORE DELETE ON versions BEGIN
    DELETE FROM relations WHERE id IN (
        SELECT relation_id FROM relation_reviews
        WHERE from_version_id=OLD.id OR to_version_id=OLD.id
    );
END;
CREATE TRIGGER IF NOT EXISTS age_link AFTER UPDATE OF active_id ON knowledge
WHEN NEW.active_id<>OLD.active_id AND OLD.active_id<>'' BEGIN
    UPDATE relations SET confirmed=0 WHERE confirmed AND NOT hidden AND id IN (
        SELECT relation_id FROM relation_reviews
        WHERE from_version_id=OLD.active_id OR to_version_id=OLD.active_id
    );
END;
CREATE TRIGGER IF NOT EXISTS dispute_link AFTER UPDATE OF status ON versions
WHEN OLD.status<>NEW.status AND NEW.status IN ('conflict','stale','invalid','updated') BEGIN
    UPDATE relations SET confirmed=0 WHERE confirmed AND NOT hidden AND id IN (
        SELECT relation_id FROM relation_reviews
        WHERE from_version_id=OLD.id OR to_version_id=OLD.id
    );
END;

-- Unaccepted model text is disposable. Never retain a second copy of the input.
CREATE TABLE IF NOT EXISTS comparison_drafts (
    id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    from_version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    to_version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    proposal TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    CHECK(from_version_id<>to_version_id)
);
CREATE INDEX IF NOT EXISTS draft_owner ON comparison_drafts(scope_id);
CREATE INDEX IF NOT EXISTS draft_from ON comparison_drafts(from_version_id);
CREATE INDEX IF NOT EXISTS draft_to ON comparison_drafts(to_version_id);
CREATE TRIGGER IF NOT EXISTS forget_comparisons AFTER UPDATE OF revision ON scopes
WHEN NEW.revision<>OLD.revision BEGIN
    DELETE FROM comparison_drafts WHERE scope_id=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS forget_recipient AFTER UPDATE ON gateway_settings BEGIN
    DELETE FROM comparison_drafts;
END;
CREATE TRIGGER IF NOT EXISTS forget_comparison_inputs AFTER UPDATE OF active_id ON knowledge
WHEN NEW.active_id<>OLD.active_id AND OLD.active_id<>'' BEGIN
    DELETE FROM comparison_drafts WHERE from_version_id=OLD.active_id OR to_version_id=OLD.active_id;
END;
CREATE TRIGGER IF NOT EXISTS forget_new_recipient AFTER INSERT ON gateway_settings BEGIN
    DELETE FROM comparison_drafts;
END;

-- Keep a content-free reference to the last usable response. It cannot be
-- confused with an uncertain provider charge after a draft is evicted.
CREATE TABLE IF NOT EXISTS comparison_slots (
    input_key TEXT PRIMARY KEY,
    preview_id TEXT NOT NULL,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    from_version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    to_version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS slot_owner ON comparison_slots(scope_id);
CREATE INDEX IF NOT EXISTS slot_from ON comparison_slots(from_version_id);
CREATE INDEX IF NOT EXISTS slot_to ON comparison_slots(to_version_id);
CREATE TRIGGER IF NOT EXISTS forget_disputed_drafts AFTER UPDATE OF status ON versions
WHEN OLD.status<>NEW.status BEGIN
    DELETE FROM comparison_drafts WHERE from_version_id=OLD.id OR to_version_id=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS forget_comparison_slots AFTER UPDATE OF revision ON scopes
WHEN NEW.revision<>OLD.revision BEGIN
    DELETE FROM comparison_slots WHERE scope_id=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS forget_slots_on_route_update AFTER UPDATE ON gateway_settings BEGIN
    DELETE FROM comparison_slots;
END;
CREATE TRIGGER IF NOT EXISTS forget_slots_on_route_insert AFTER INSERT ON gateway_settings BEGIN
    DELETE FROM comparison_slots;
END;

-- This local change token does not migrate. A restored library has its own editors.
CREATE TABLE IF NOT EXISTS relation_revisions (
    relation_id TEXT PRIMARY KEY REFERENCES relations(id) ON DELETE CASCADE,
    nonce TEXT NOT NULL
);
INSERT OR IGNORE INTO relation_revisions
SELECT id,lower(hex(randomblob(16))) FROM relations;
CREATE TRIGGER IF NOT EXISTS relation_created AFTER INSERT ON relations BEGIN
    INSERT INTO relation_revisions VALUES(NEW.id,lower(hex(randomblob(16))));
END;
CREATE TRIGGER IF NOT EXISTS relation_changed AFTER UPDATE ON relations BEGIN
    UPDATE relation_revisions SET nonce=lower(hex(randomblob(16))) WHERE relation_id=NEW.id;
END;
