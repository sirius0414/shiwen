CREATE TABLE IF NOT EXISTS local_config (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    digest TEXT PRIMARY KEY,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS backup_settings (
    id INTEGER PRIMARY KEY CHECK(id=1), directory TEXT NOT NULL, secret_id TEXT NOT NULL,
    enabled INTEGER NOT NULL, interval_days INTEGER NOT NULL, keep INTEGER NOT NULL,
    last_success INTEGER, last_attempt INTEGER, error TEXT, lease_until INTEGER, lease_id TEXT
);
CREATE TABLE IF NOT EXISTS scopes (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('chat','work','codex','side','snapshot')),
    label TEXT NOT NULL, account TEXT NOT NULL, workspace TEXT NOT NULL, project TEXT NOT NULL,
    first_at INTEGER NOT NULL,
    retention TEXT NOT NULL CHECK(retention IN ('summary','body')),
    enabled INTEGER NOT NULL DEFAULT 1,
    paused INTEGER NOT NULL DEFAULT 0,
    lookup INTEGER NOT NULL DEFAULT 0,
    allow_model INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    UNIQUE(kind,account,workspace,project)
);
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    permissions TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    pairing_digest TEXT UNIQUE, expires_at INTEGER NOT NULL, token_digest TEXT UNIQUE,
    last_seen INTEGER
);
CREATE TABLE IF NOT EXISTS access_grants (
    device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    PRIMARY KEY(device_id, scope_id)
);
CREATE TABLE IF NOT EXISTS exclusions (
    id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    thread_id TEXT NOT NULL DEFAULT '',
    knowledge_key TEXT NOT NULL DEFAULT '',
    UNIQUE(scope_id, thread_id, knowledge_key)
);
CREATE INDEX IF NOT EXISTS exclusion_key ON exclusions(knowledge_key) WHERE knowledge_key<>'';
CREATE TABLE IF NOT EXISTS exclusion_receipts (
    exclusion_id TEXT PRIMARY KEY NOT NULL REFERENCES exclusions(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('thread','knowledge','part','claim')),
    created_at INTEGER NOT NULL CHECK(typeof(created_at)='integer' AND created_at BETWEEN 0 AND 253402214399)
);
CREATE TABLE IF NOT EXISTS receipts (
    device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    batch_id TEXT NOT NULL,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL,
    revision INTEGER NOT NULL,
    start INTEGER NOT NULL, stop INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    status TEXT NOT NULL, reason TEXT NOT NULL,
    accepted INTEGER NOT NULL, duplicates INTEGER NOT NULL, skipped INTEGER NOT NULL,
    complete INTEGER NOT NULL,
    PRIMARY KEY(device_id, batch_id),
    CHECK(start < stop)
);
CREATE INDEX IF NOT EXISTS receipt_times ON receipts(device_id, scope_id, created_at DESC);
CREATE TABLE IF NOT EXISTS windows (
    device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    start INTEGER NOT NULL, stop INTEGER NOT NULL,
    PRIMARY KEY(device_id, scope_id, start),
    CHECK(start < stop)
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    thread_id TEXT NOT NULL, external_id TEXT NOT NULL, branch TEXT NOT NULL,
    turn_id TEXT NOT NULL, parent_id TEXT,
    role TEXT NOT NULL CHECK(role IN ('user','assistant','tool')),
    title TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0,
    received_at INTEGER NOT NULL,
    sent_at INTEGER, precision TEXT NOT NULL, day TEXT,
    mirror_key TEXT,
    head TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'question',
    domain TEXT NOT NULL DEFAULT '', scene TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    manual TEXT NOT NULL DEFAULT '{}',
    dirty INTEGER NOT NULL DEFAULT 0, generation INTEGER NOT NULL DEFAULT 0,
    metadata_at INTEGER CHECK(metadata_at >= 0 AND metadata_at < 32503680000),
    thread_updated_at INTEGER CHECK(thread_updated_at >= 0 AND thread_updated_at < 32503680000),
    metadata_revision INTEGER CHECK(metadata_revision > 0),
    -- No affinity. CHECK must see the original numeric storage class.
    split_version NOT NULL DEFAULT 1 CHECK(typeof(split_version)='integer' AND split_version IN (1,2,3)),
    UNIQUE(scope_id, thread_id, branch, external_id)
);
CREATE INDEX IF NOT EXISTS received_by_role ON messages(role,received_at) WHERE role='user';
CREATE INDEX IF NOT EXISTS message_time ON messages(scope_id, day, role, sent_at DESC);
CREATE INDEX IF NOT EXISTS all_messages_time ON messages(role,day,sent_at DESC);
CREATE INDEX IF NOT EXISTS turn_time ON messages(scope_id,thread_id,branch,role,sent_at,external_id);
CREATE INDEX IF NOT EXISTS reply_parent ON messages(scope_id, thread_id, branch, parent_id);
CREATE INDEX IF NOT EXISTS message_origin ON messages(scope_id,thread_id,external_id,role);
CREATE INDEX IF NOT EXISTS answer_origin ON messages(scope_id,thread_id,external_id)
    WHERE role='assistant';
CREATE INDEX IF NOT EXISTS by_mirror ON messages(mirror_key) WHERE mirror_key IS NOT NULL;
-- Only exceptions to the oldest permitted copy need a local projection.
-- Reconstruct these on enablement. They convey no grant and are never portable.
CREATE TABLE IF NOT EXISTS mirror_owners (
    mirror_key TEXT PRIMARY KEY,
    message_id TEXT NOT NULL UNIQUE REFERENCES messages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS revisions (
    id TEXT PRIMARY KEY,
    message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK(revision > 0),
    text TEXT NOT NULL,
    complete INTEGER NOT NULL,
    received_at INTEGER NOT NULL,
    UNIQUE(message_id,revision,complete)
);
-- The parent may arrive on another page or after an offline replay. The
-- source revision and its completeness belong to this particular child
-- revision. Only the existing edge identifies the parent message.
CREATE TABLE IF NOT EXISTS revision_parents (
    revision_id TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
    parent_revision INTEGER NOT NULL CHECK(parent_revision > 0),
    parent_complete INTEGER NOT NULL CHECK(parent_complete IN (0,1)),
    PRIMARY KEY(revision_id, parent_revision, parent_complete)
);
CREATE TABLE IF NOT EXISTS observations (
    revision_id TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
    device_id TEXT NOT NULL, device_label TEXT NOT NULL, seen_at INTEGER NOT NULL,
    PRIMARY KEY(revision_id,device_id)
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, task_key TEXT NOT NULL UNIQUE,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    generation INTEGER NOT NULL, scope_revision INTEGER NOT NULL,
    policy INTEGER NOT NULL, manual INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    lease INTEGER NOT NULL DEFAULT 0, lease_until INTEGER,
    next_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS jobs_by_state ON jobs(state, next_at);
CREATE INDEX IF NOT EXISTS jobs_by_message ON jobs(message_id, kind, state);
CREATE TABLE IF NOT EXISTS job_context (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    triggers TEXT NOT NULL, outcome TEXT NOT NULL, turns INTEGER NOT NULL, total_bytes INTEGER NOT NULL
);
-- A possible correction stops practice before asynchronous reconciliation can finish.
CREATE TABLE IF NOT EXISTS pending_checks (
    message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    prior_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    PRIMARY KEY (message_id,prior_id), CHECK(message_id<>prior_id)
);
CREATE INDEX IF NOT EXISTS pending_prior ON pending_checks(prior_id);
CREATE TABLE IF NOT EXISTS checkpoints (
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    item_key TEXT NOT NULL, result TEXT NOT NULL,
    PRIMARY KEY(job_id, item_key)
);
CREATE TABLE IF NOT EXISTS knowledge (
    id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    knowledge_key TEXT NOT NULL, subject TEXT NOT NULL,
    active_id TEXT NOT NULL,
    preference TEXT NOT NULL DEFAULT 'auto' CHECK(preference IN ('auto','reference','important','once')),
    note TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS by_subject ON knowledge(scope_id, subject);
CREATE INDEX IF NOT EXISTS by_key ON knowledge(scope_id, knowledge_key);
CREATE TABLE IF NOT EXISTS versions (
    id TEXT PRIMARY KEY,
    knowledge_id TEXT NOT NULL REFERENCES knowledge(id) ON DELETE CASCADE,
    anchor_id TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
    question TEXT NOT NULL, answer TEXT NOT NULL, scope TEXT NOT NULL,
    domain TEXT NOT NULL, scene TEXT NOT NULL, hint TEXT NOT NULL,
    conditions TEXT NOT NULL, exceptions TEXT NOT NULL, reason TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','confirmed','conflict','stale','invalid','updated','missing','review')),
    reviewable INTEGER NOT NULL, candidate TEXT NOT NULL, created_at INTEGER NOT NULL,
    manual INTEGER NOT NULL DEFAULT 0, supersedes TEXT
);
CREATE INDEX IF NOT EXISTS disputed ON versions(status) WHERE status='conflict';
CREATE INDEX IF NOT EXISTS version_parent ON versions(knowledge_id, created_at);
CREATE INDEX IF NOT EXISTS version_anchor ON versions(anchor_id);
-- Local work only. Reconstructed from version status on portable restore.
CREATE TABLE IF NOT EXISTS practice_checks (
    version_id TEXT PRIMARY KEY REFERENCES versions(id) ON DELETE CASCADE,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    waiting INTEGER NOT NULL DEFAULT 0 CHECK(waiting IN (0,1)),
    check_prompt INTEGER NOT NULL DEFAULT 0 CHECK(check_prompt IN (0,1))
);
CREATE INDEX IF NOT EXISTS practice_by_scope ON practice_checks(scope_id,waiting,version_id);
CREATE TABLE IF NOT EXISTS evidence (
    version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    revision_id TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
    start INTEGER NOT NULL, end INTEGER NOT NULL, usage TEXT NOT NULL,
    PRIMARY KEY(version_id, revision_id, start, end, usage),
    CHECK(start >= 0 AND end > start)
);
CREATE INDEX IF NOT EXISTS evidence_source ON evidence(revision_id);
CREATE TABLE IF NOT EXISTS parts (
    id TEXT PRIMARY KEY, message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    question TEXT NOT NULL, knowledge_id TEXT REFERENCES knowledge(id) ON DELETE SET NULL,
    version_id TEXT REFERENCES versions(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS part_message ON parts(message_id);
CREATE INDEX IF NOT EXISTS part_knowledge ON parts(knowledge_id);
CREATE TABLE IF NOT EXISTS relations (
    id TEXT PRIMARY KEY,
    from_id TEXT NOT NULL REFERENCES knowledge(id) ON DELETE CASCADE,
    to_id TEXT NOT NULL REFERENCES knowledge(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, reason TEXT NOT NULL,
    confirmed INTEGER NOT NULL DEFAULT 0, hidden INTEGER NOT NULL DEFAULT 0,
    boundary TEXT NOT NULL DEFAULT '',
    CHECK(from_id <> to_id), UNIQUE(from_id, to_id, kind)
);
CREATE INDEX IF NOT EXISTS relation_target ON relations(to_id);
CREATE TABLE IF NOT EXISTS matches (
    id TEXT PRIMARY KEY,
    current_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    previous_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    relation TEXT NOT NULL, reason TEXT NOT NULL,
    decision TEXT, decided_at INTEGER, CHECK(current_id <> previous_id),
    UNIQUE(current_id, previous_id)
);
CREATE INDEX IF NOT EXISTS matches_target ON matches(previous_id);
CREATE TABLE IF NOT EXISTS separations (
    id TEXT PRIMARY KEY,
    match_id TEXT REFERENCES matches(id) ON DELETE SET NULL,
    original_id TEXT REFERENCES knowledge(id) ON DELETE SET NULL,
    knowledge_id TEXT NOT NULL UNIQUE REFERENCES knowledge(id) ON DELETE CASCADE,
    message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    part_id TEXT NOT NULL,
    prior_version_id TEXT REFERENCES versions(id) ON DELETE SET NULL,
    created_version_id TEXT REFERENCES versions(id) ON DELETE SET NULL,
    relation_id TEXT REFERENCES relations(id) ON DELETE SET NULL,
    decision TEXT NOT NULL CHECK(decision IN ('wrong','scenario')),
    created_at INTEGER NOT NULL,
    UNIQUE(message_id,part_id)
);
CREATE INDEX IF NOT EXISTS separated_pairs ON separations(match_id);
CREATE INDEX IF NOT EXISTS separated_origin ON separations(original_id);
CREATE TABLE IF NOT EXISTS gap_decisions (
    id TEXT PRIMARY KEY,
    knowledge_id TEXT NOT NULL REFERENCES knowledge(id) ON DELETE CASCADE,
    decision TEXT NOT NULL, decided_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS lookups (
    id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    session_digest TEXT NOT NULL, message_id TEXT REFERENCES messages(id) ON DELETE CASCADE,
    at INTEGER NOT NULL, status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS lookup_session ON lookups(scope_id,session_digest,message_id);
CREATE VIEW IF NOT EXISTS permitted_messages AS
    SELECT m.* FROM messages m JOIN scopes s ON s.id=m.scope_id AND s.enabled=1
    WHERE NOT EXISTS (
        SELECT 1 FROM exclusions x WHERE x.scope_id=m.scope_id AND x.thread_id=m.thread_id
    ) AND (m.mirror_key IS NULL OR NOT EXISTS (
        SELECT 1 FROM exclusions x WHERE x.knowledge_key<>'' AND x.knowledge_key='mirror:'||m.mirror_key
    ));
CREATE VIEW IF NOT EXISTS visible_messages AS
    SELECT m.* FROM permitted_messages m
    WHERE m.mirror_key IS NULL OR m.id=coalesce(
        (SELECT message_id FROM mirror_owners WHERE mirror_key=m.mirror_key), (
        SELECT other.id FROM messages other JOIN scopes os ON os.id=other.scope_id AND os.enabled=1
        WHERE other.mirror_key=m.mirror_key AND NOT EXISTS (
            SELECT 1 FROM exclusions x WHERE x.scope_id=other.scope_id AND x.thread_id=other.thread_id
        ) ORDER BY other.rowid LIMIT 1
    ));
-- Only compare the two endpoints of one local edge. A source may number
-- answers independently of questions. The parent can be a prior answer
-- for a directly linked follow-up in an authorized snapshot.
CREATE VIEW IF NOT EXISTS current_parent_edges AS
    SELECT c.id AS child_id,p.id AS parent_id
    FROM messages c JOIN messages p ON p.scope_id=c.scope_id
        AND p.thread_id=c.thread_id AND p.external_id=c.parent_id
    JOIN revisions h ON h.id=p.head AND h.message_id=p.id
    WHERE (
        (c.role IN ('assistant','tool') AND p.role='user' AND c.branch=p.branch)
        OR (c.role='user' AND p.role='assistant' AND c.parent_id=c.branch
            AND EXISTS (SELECT 1 FROM scopes s WHERE s.id=c.scope_id AND s.kind='snapshot'))
    ) AND (
        EXISTS (SELECT 1 FROM revision_parents b WHERE b.revision_id=c.head
                AND b.parent_revision=h.revision AND b.parent_complete=h.complete)
        -- Permit identical complete evidence reissued with a new revision
        -- number. A prefix, a substring, or a similar title is not proof.
        OR (h.complete AND EXISTS (
            SELECT 1 FROM revision_parents b CROSS JOIN revisions old
              ON old.message_id=p.id AND old.revision=b.parent_revision
                AND old.complete=b.parent_complete
            WHERE b.revision_id=c.head AND b.parent_complete AND old.text=h.text
        ))
        -- A legacy single-version parent can be split over separate pages.
        -- A second different version makes that inference unsafe.
        OR (NOT EXISTS (SELECT 1 FROM scopes s WHERE s.id=c.scope_id AND s.kind='snapshot')
            AND NOT EXISTS (SELECT 1 FROM revision_parents b WHERE b.revision_id=c.head)
            AND EXISTS (SELECT 1 FROM revisions first WHERE first.message_id=p.id
                        AND first.revision=1 AND first.complete=h.complete)
            AND NOT EXISTS (SELECT 1 FROM revisions r WHERE r.message_id=p.id
                            AND r.id<>h.id AND (r.complete<>h.complete OR r.text<>h.text)))
    );
-- Non-current replies remain available as historical evidence.
CREATE VIEW IF NOT EXISTS turn_replies AS
    SELECT a.* FROM visible_messages a WHERE a.role IN ('assistant','tool')
        AND EXISTS (SELECT 1 FROM current_parent_edges x WHERE x.child_id=a.id);
-- A former owner decision still belongs to its immutable version. Project
-- a temporary hold while a direct answer has no current source connection.
CREATE VIEW IF NOT EXISTS detached_support AS
    SELECT e.version_id FROM evidence e
    JOIN revisions r ON r.id=e.revision_id
    JOIN messages a ON a.id=r.message_id
    JOIN versions v ON v.id=e.version_id
    JOIN revisions h ON h.id=v.anchor_id
    JOIN messages q ON q.id=h.message_id
    WHERE e.usage='support' AND a.role='assistant'
      AND (q.head=h.id OR EXISTS (
          SELECT 1 FROM knowledge k WHERE k.id=v.knowledge_id AND k.active_id=v.id
      ))
      AND (NOT EXISTS (
          SELECT 1 FROM current_parent_edges x WHERE x.child_id=a.id AND x.parent_id=q.id
      ) OR (q.head<>h.id AND NOT EXISTS (
          SELECT 1 FROM revisions head WHERE head.id=q.head
              AND head.text=h.text AND head.complete=h.complete
      )));
CREATE VIEW IF NOT EXISTS review_sources AS
    SELECT DISTINCT p.knowledge_id,m.id AS message_id,
        CASE WHEN m.day IS NOT NULL AND m.precision IN ('message','turn') THEN m.sent_at END AS sent_at,
        CASE WHEN m.day IS NOT NULL AND m.precision IN ('message','turn') THEN m.precision END AS precision,
        (SELECT MAX(t.decided_at) FROM matches t JOIN visible_messages c ON c.id=t.current_id AND c.scope_id=m.scope_id AND c.kind='question' WHERE t.previous_id=m.id AND t.decision='forgot') AS forgot_at
    FROM parts p JOIN visible_messages m ON m.id=p.message_id
    JOIN knowledge k ON k.id=p.knowledge_id AND k.scope_id=m.scope_id WHERE m.kind='question';
CREATE VIEW IF NOT EXISTS review_holds AS
    SELECT p.knowledge_id FROM parts p JOIN pending_checks c ON c.prior_id=p.message_id
    JOIN visible_messages cm ON cm.id=c.message_id AND cm.dirty
    WHERE p.knowledge_id IS NOT NULL;
-- An owner's confirmation can settle doubts about an answer, but cannot
-- restore a missing question premise. Keep those checks on hold until
-- the visible question and its original split have been verified locally.
CREATE VIEW IF NOT EXISTS practice_holds AS
    SELECT c.version_id FROM practice_checks c CROSS JOIN versions v ON v.id=c.version_id
    WHERE v.status='pending' OR c.check_prompt;
CREATE VIEW IF NOT EXISTS visible_versions AS
    /* practice-rules-v7 */
    SELECT k.scope_id, k.id AS knowledge_id, v.id AS version_id,
        v.question,v.answer,v.hint,v.scope,v.conditions,v.exceptions,v.domain,v.scene,
        COALESCE((SELECT min(mm.sent_at) FROM parts p JOIN visible_messages mm ON mm.id=p.message_id
            WHERE p.knowledge_id=k.id AND mm.scope_id=k.scope_id AND mm.kind='question' AND mm.day IS NOT NULL
                AND mm.precision IN ('message','turn')),
            CASE WHEN m.day IS NOT NULL AND m.precision IN ('message','turn') THEN m.sent_at END) AS first_at,
        COALESCE((SELECT max(mm.sent_at) FROM parts p JOIN visible_messages mm ON mm.id=p.message_id
            WHERE p.knowledge_id=k.id AND mm.scope_id=k.scope_id AND mm.kind='question' AND mm.day IS NOT NULL
                AND mm.precision IN ('message','turn')),
            CASE WHEN m.day IS NOT NULL AND m.precision IN ('message','turn') THEN m.sent_at END) AS last_at,
        COALESCE((SELECT count(DISTINCT mm.id) FROM parts p JOIN visible_messages mm ON mm.id=p.message_id
            WHERE p.knowledge_id=k.id AND mm.scope_id=k.scope_id AND mm.kind='question'),0) AS ask_count,
        CASE WHEN v.status='confirmed' THEN NOT EXISTS (
            SELECT 1 FROM detached_support d WHERE d.version_id=v.id
        ) ELSE 0 END AS verified,
        CASE WHEN v.id=k.active_id AND (v.status='confirmed' OR (v.reviewable AND v.status='pending'))
            AND NOT EXISTS (SELECT 1 FROM practice_holds h WHERE h.version_id=v.id)
            AND NOT EXISTS(SELECT 1 FROM review_holds h WHERE h.knowledge_id=k.id)
            AND k.preference IN ('auto','important') AND r.complete AND m.role='user'
            -- Confirmation cannot fill in missing words. Check only the
            -- exercise fields, not other sentences on the same revision.
            AND shiwen_practice_text(v.question,v.answer,v.scope,v.conditions,v.exceptions)
            AND EXISTS (SELECT 1 FROM evidence q WHERE q.version_id=v.id AND q.revision_id=r.id
                        AND q.usage='question' AND typeof(q.start)='integer' AND typeof(q.end)='integer'
                        AND shiwen_valid_excerpt(substr(r.text,q.start+1,q.end-q.start),q.end-q.start))
            AND EXISTS (SELECT 1 FROM evidence e JOIN revisions er ON er.id=e.revision_id
                        JOIN turn_replies em ON em.id=er.message_id
                        WHERE e.version_id=v.id AND er.complete AND em.role='assistant'
                          AND em.thread_id=m.thread_id AND em.branch=m.branch AND em.parent_id=m.external_id
                          AND e.usage='support' AND typeof(e.start)='integer' AND typeof(e.end)='integer'
                          AND shiwen_valid_excerpt(substr(er.text,e.start+1,e.end-e.start),e.end-e.start))
            AND NOT EXISTS (SELECT 1 FROM evidence e JOIN revisions er ON er.id=e.revision_id
                            JOIN messages em ON em.id=er.message_id
                            WHERE e.version_id=v.id AND (NOT er.complete OR em.head<>er.id
                                OR (em.role='assistant' AND NOT EXISTS (
                                    SELECT 1 FROM current_parent_edges x WHERE x.child_id=em.id
                                      AND (e.usage<>'support' OR x.parent_id=m.id)))))
            AND NOT EXISTS (SELECT 1 FROM parts p JOIN messages pm ON pm.id=p.message_id
                            WHERE p.knowledge_id=k.id AND pm.dirty)
        THEN 1 ELSE 0 END AS eligible,
        (k.preference='important') AS important,
        s.kind AS source,
        CASE WHEN m.day IS NOT NULL AND m.precision IN ('message','turn') THEN m.sent_at END AS source_at,
        CASE WHEN m.day IS NOT NULL AND m.precision IN ('message','turn') THEN m.precision END AS source_precision,
        m.thread_id,m.external_id AS message_id,
        CASE WHEN v.status IN ('confirmed','pending','review','conflict') AND EXISTS (
            SELECT 1 FROM detached_support d WHERE d.version_id=v.id
        ) THEN 'stale' ELSE v.status END AS status
    FROM versions v JOIN knowledge k ON k.id=v.knowledge_id
    JOIN scopes s ON s.id=k.scope_id AND s.enabled
    JOIN revisions r ON r.id=v.anchor_id JOIN visible_messages m ON m.id=r.message_id AND m.scope_id=k.scope_id
    WHERE NOT EXISTS (
        SELECT 1 FROM exclusions ex WHERE ex.knowledge_key<>''
          AND ex.knowledge_key>='mirror-version:'||v.id||':'
          AND ex.knowledge_key<'mirror-version:'||v.id||';'
    ) AND NOT EXISTS (
        SELECT 1 FROM evidence e JOIN revisions er ON er.id=e.revision_id
        WHERE e.version_id=v.id AND NOT EXISTS (
            SELECT 1 FROM visible_messages em WHERE em.id=er.message_id AND em.scope_id=k.scope_id
        )
    );
CREATE VIEW IF NOT EXISTS active_versions AS
    SELECT vv.* FROM visible_versions vv JOIN knowledge k
        ON vv.knowledge_id=k.id AND vv.version_id=k.active_id;

-- Previously collected text can remain in the owner's library. Sending it to a
-- client or a model requires the current date grant for every cited revision.
CREATE VIEW IF NOT EXISTS delivery_messages AS
    SELECT m.* FROM visible_messages m JOIN scopes s ON s.id=m.scope_id
    WHERE m.sent_at>=s.first_at AND m.day IS NOT NULL AND m.precision IN ('message','turn');
CREATE VIEW IF NOT EXISTS delivery_versions AS
    SELECT v.* FROM visible_versions v JOIN versions origin ON origin.id=v.version_id
    JOIN revisions ar ON ar.id=origin.anchor_id
    JOIN delivery_messages anchor ON anchor.id=ar.message_id AND anchor.head=ar.id
    JOIN scopes s ON s.id=v.scope_id
    WHERE v.first_at>=s.first_at AND NOT EXISTS (
        SELECT 1 FROM evidence e JOIN revisions r ON r.id=e.revision_id
        WHERE e.version_id=v.version_id AND NOT EXISTS (
            SELECT 1 FROM delivery_messages m WHERE m.id=r.message_id
                 AND m.scope_id=v.scope_id AND m.head=r.id
                 AND (m.role<>'assistant' OR EXISTS (
                    SELECT 1 FROM current_parent_edges x WHERE x.child_id=m.id
                        AND (e.usage<>'support' OR x.parent_id=anchor.id)))
        )
    );
