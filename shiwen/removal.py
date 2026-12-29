"""Plan and apply changes to a library in a single caller-owned write transaction."""

from __future__ import annotations

import hashlib
from sqlite3 import Connection

from . import exclusions, knowledge_exclusion, learning, maintenance, projection, retrieval, wiki
from .db import Problem, digest, encode, one, put, rows, uid, update, val
from .knowledge import Candidate
from .privacy import redact


def _start(db: Connection) -> None:
    db.execute("CREATE TEMP TABLE rm_message(id TEXT PRIMARY KEY, mirror INTEGER NOT NULL)")
    db.execute("CREATE TEMP TABLE rm_version(id TEXT PRIMARY KEY)")
    db.execute("CREATE TEMP TABLE rm_lookup(id TEXT PRIMARY KEY)")


def _thread(db: Connection, origin: dict) -> None:
    exclusions.extend_thread(db)
    db.execute("""
        INSERT INTO rm_version
        SELECT v.id FROM versions v JOIN revisions r ON v.anchor_id=r.id
            WHERE r.message_id IN (SELECT id FROM rm_message)
        UNION
        SELECT e.version_id FROM evidence e JOIN revisions r ON e.revision_id=r.id
            WHERE r.message_id IN (SELECT id FROM rm_message)
    """)
    db.execute(
        """
        INSERT INTO rm_lookup
        SELECT id FROM lookups WHERE scope_id=? AND session_digest=?
        UNION SELECT id FROM lookups WHERE message_id IN (SELECT id FROM rm_message)
        """,
        (origin["scope_id"], digest(origin["scope_id"], origin["thread_id"])),
    )


def plan(db: Connection, kind: str, identifier: str) -> dict:
    """Build a removal preview in connection-private memory."""
    _start(db)
    if kind == "thread":
        origin = one(
            db,
            """
            SELECT m.scope_id,m.thread_id,r.text AS summary FROM visible_messages m
            JOIN revisions r ON m.head=r.id WHERE m.id=? AND m.role='user'
        """,
            (identifier,),
            required=True,
        )
        db.execute(
            "INSERT INTO rm_message SELECT id,0 FROM messages WHERE scope_id=? AND thread_id=?",
            (origin["scope_id"], origin["thread_id"]),
        )
        _thread(db, origin)
    else:
        origin = one(
            db,
            """
            SELECT v.scope_id,k.knowledge_key,v.question AS summary
            FROM active_versions v JOIN knowledge k ON v.knowledge_id=k.id WHERE k.id=?
        """,
            (identifier,),
            required=True,
        )
        db.execute("INSERT INTO rm_version SELECT id FROM versions WHERE knowledge_id=?", (identifier,))
    _dependencies(db, thread=kind == "thread")
    return origin


def _dependencies(db: Connection, *, thread: bool) -> None:
    db.execute("""
        CREATE TEMP TABLE rm_entry(
            id TEXT PRIMARY KEY, active_id TEXT NOT NULL, replacement TEXT
        )
    """)
    # Keep independently evidenced versions. Prefer a still-visible confirmed answer.
    db.execute("""
        INSERT INTO rm_entry
        SELECT k.id,k.active_id,CASE WHEN k.active_id<>'' AND k.active_id NOT IN rm_version
        THEN k.active_id ELSE (
            SELECT v.id FROM versions v LEFT JOIN visible_versions vv ON vv.version_id=v.id
            WHERE v.knowledge_id=k.id AND v.id NOT IN rm_version
            ORDER BY NOT EXISTS(SELECT 1 FROM separations x WHERE x.prior_version_id=v.id) DESC,
                     vv.version_id IS NOT NULL DESC,v.status='confirmed' DESC,
                     v.created_at DESC,v.rowid DESC LIMIT 1
        ) END
        FROM knowledge k WHERE k.id IN (
            SELECT knowledge_id FROM versions WHERE id IN rm_version
            UNION SELECT knowledge_id FROM parts WHERE message_id IN (SELECT id FROM rm_message)
        )
    """)
    # History from a detached attribution may carry grades but must not become
    # another current answer. Never reactivate an already archived parent.
    db.execute("""
        UPDATE rm_entry SET replacement=''
        WHERE replacement IS NOT NULL AND (active_id='' OR
            EXISTS(SELECT 1 FROM separations x WHERE x.prior_version_id=rm_entry.replacement))
          AND NOT EXISTS(SELECT 1 FROM parts p WHERE p.knowledge_id=rm_entry.id
                AND p.message_id NOT IN (SELECT id FROM rm_message)
                AND (p.version_id IS NULL OR p.version_id NOT IN rm_version))
    """)
    db.execute("CREATE TEMP TABLE rm_source(id TEXT PRIMARY KEY)")
    db.execute("""
        INSERT INTO rm_source
        SELECT id FROM rm_message
        UNION SELECT message_id FROM parts WHERE version_id IN rm_version
            OR knowledge_id IN (SELECT id FROM rm_entry WHERE replacement IS NULL)
        UNION SELECT r.message_id FROM revisions r JOIN versions v ON v.anchor_id=r.id
            WHERE v.id IN rm_version
        UNION SELECT m.id FROM messages m JOIN messages a
            ON a.scope_id=m.scope_id AND a.thread_id=m.thread_id AND a.branch=m.branch
            AND a.parent_id=m.external_id WHERE m.role='user' AND a.id IN (SELECT id FROM rm_message)
    """)
    # An unprocessed correction may be a follow-up or a new answer in the same turn.
    # Dropping either temporary barrier must not revalidate the retained claim.
    db.execute("CREATE TEMP TABLE rm_hold(id TEXT PRIMARY KEY)")
    db.execute("""
        INSERT INTO rm_hold
        SELECT k.id FROM pending_checks c
        JOIN messages m ON m.id=c.message_id AND m.dirty
        JOIN messages q ON q.id=c.prior_id AND q.scope_id=m.scope_id
            AND q.thread_id=m.thread_id AND q.branch=m.branch
        JOIN parts p ON p.message_id=q.id
        JOIN knowledge k ON k.id=p.knowledge_id AND k.scope_id=q.scope_id
        WHERE c.message_id IN rm_source AND c.prior_id NOT IN (SELECT id FROM rm_message)
        UNION
        SELECT k.id FROM messages m JOIN parts p ON p.message_id=m.id
        JOIN knowledge k ON k.id=p.knowledge_id AND k.scope_id=m.scope_id
        WHERE m.id IN rm_source AND m.id NOT IN (SELECT id FROM rm_message) AND m.dirty
    """)
    db.execute("""
        INSERT OR IGNORE INTO rm_entry
        SELECT id,active_id,active_id FROM knowledge WHERE id IN rm_hold
    """)
    db.execute("CREATE TEMP TABLE rm_scope(id TEXT PRIMARY KEY)")
    db.execute("""
        INSERT INTO rm_scope SELECT scope_id FROM messages WHERE id IN rm_source
        UNION SELECT scope_id FROM knowledge WHERE id IN (SELECT id FROM rm_entry)
    """)
    db.execute("CREATE TEMP TABLE rm_disabled(id TEXT PRIMARY KEY)")
    db.execute("""
        INSERT INTO rm_disabled SELECT DISTINCT m.scope_id FROM messages m
        JOIN rm_message x ON x.id=m.id AND x.mirror
        JOIN scopes s ON s.id=m.scope_id WHERE NOT s.enabled
    """)
    if val(db, "SELECT 1 FROM scopes WHERE id IN rm_scope AND NOT enabled AND id NOT IN rm_disabled"):
        raise Problem("scope_denied", 403)
    # Scope fencing also stops the current repair and any model calls spawned by it.
    # A page advancing its cursor alone does not change which work would be cancelled.
    db.execute("CREATE TEMP TABLE rm_repair(id TEXT PRIMARY KEY)")
    if thread:
        db.execute("""
            INSERT INTO rm_repair SELECT id FROM index_jobs
            WHERE scope_id IN rm_scope AND scope_id NOT IN rm_disabled
            AND state NOT IN ('done','cancelled')
        """)
    db.execute("CREATE TEMP TABLE rm_job(id TEXT PRIMARY KEY)")
    db.execute("""
        INSERT INTO rm_job SELECT id FROM jobs WHERE message_id IN rm_source
        UNION SELECT j.id FROM index_embedding_tasks x JOIN jobs j ON j.id=x.task_id
        WHERE x.job_id IN rm_repair AND j.state IN ('queued','retry_wait','running')
    """)
    db.execute("CREATE TEMP TABLE rm_index(id INTEGER PRIMARY KEY)")
    db.execute("""
        INSERT INTO rm_index SELECT row_id FROM search_documents WHERE scope_id IN rm_scope AND
            ((doc_type='message' AND doc_id IN (SELECT id FROM rm_message))
             OR (doc_type='version' AND doc_id IN rm_version))
    """)
    # A detached split remains independent. Count it once even if more than one
    # pointer is cleared while removing its original entry and its history.
    db.execute("CREATE TEMP TABLE rm_split(id TEXT PRIMARY KEY, removed INTEGER NOT NULL)")
    db.execute("""
        INSERT INTO rm_split
        SELECT id,1 FROM separations WHERE message_id IN (SELECT id FROM rm_message)
        UNION SELECT id,1 FROM separations
          WHERE knowledge_id IN (SELECT id FROM rm_entry WHERE replacement IS NULL)
    """)
    db.execute(f"""
        INSERT OR IGNORE INTO rm_split
        SELECT id,0 FROM separations
          WHERE original_id IN (SELECT id FROM rm_entry WHERE replacement IS NULL)
        UNION ALL SELECT id,0 FROM separations WHERE prior_version_id IN rm_version
        UNION ALL SELECT id,0 FROM separations WHERE created_version_id IN rm_version
        UNION ALL SELECT id,0 FROM separations WHERE relation_id IN (SELECT id FROM relations WHERE {_LINKS})
        UNION ALL SELECT id,0 FROM separations WHERE match_id IN (
            SELECT id FROM matches WHERE current_id IN (SELECT id FROM rm_message)
            OR previous_id IN (SELECT id FROM rm_message))
    """)


# These predicates cover both deleted rows and retained rows whose references change.
# Every statement has a fixed ordering so equivalent snapshots have the same fingerprint.
_IMPACT = (
    ("scopes", "id IN rm_scope", "id"),
    ("exclusions", "scope_id IN rm_scope", "id"),
    ("messages", "id IN rm_source", "id"),
    ("revisions", "message_id IN rm_source", "id"),
    (
        "observations",
        "revision_id IN (SELECT id FROM revisions WHERE message_id IN (SELECT id FROM rm_message))",
        "revision_id,device_id",
    ),
    ("knowledge", "id IN (SELECT id FROM rm_entry)", "id"),
    ("versions", "knowledge_id IN (SELECT id FROM rm_entry)", "id"),
    (
        "evidence",
        "version_id IN (SELECT id FROM versions WHERE knowledge_id IN (SELECT id FROM rm_entry))",
        "version_id,revision_id,start,end,usage",
    ),
    ("parts", "message_id IN rm_source OR knowledge_id IN (SELECT id FROM rm_entry)", "id"),
    ("rm_split", "1", "id"),
    (
        "separations",
        """id IN (SELECT id FROM rm_split) OR original_id IN (SELECT id FROM rm_entry)
        OR knowledge_id IN (SELECT id FROM rm_entry)""",
        "id",
    ),
    (
        "matches",
        "current_id IN (SELECT id FROM rm_message) OR previous_id IN (SELECT id FROM rm_message)",
        "id",
    ),
    ("lookups", "id IN rm_lookup", "id"),
    ("relations", "from_id IN (SELECT id FROM rm_entry) OR to_id IN (SELECT id FROM rm_entry)", "id"),
    (
        "relation_revisions",
        """relation_id IN (SELECT id FROM relations
        WHERE from_id IN (SELECT id FROM rm_entry) OR to_id IN (SELECT id FROM rm_entry))""",
        "relation_id",
    ),
    (
        "relation_reviews",
        """relation_id IN (SELECT id FROM relations
        WHERE from_id IN (SELECT id FROM rm_entry) OR to_id IN (SELECT id FROM rm_entry))""",
        "relation_id",
    ),
    ("comparison_drafts", "from_version_id IN rm_version OR to_version_id IN rm_version", "id"),
    ("comparison_slots", "from_version_id IN rm_version OR to_version_id IN rm_version", "input_key"),
    ("gap_decisions", "knowledge_id IN (SELECT id FROM rm_entry)", "id"),
    ("review_attempts", "knowledge_id IN (SELECT id FROM rm_entry)", "id"),
    (
        "review_changes",
        "review_id IN (SELECT id FROM review_attempts WHERE knowledge_id IN (SELECT id FROM rm_entry))",
        "review_id,version",
    ),
    ("review_cards", "version_id IN rm_version", "version_id"),
    (
        "review_notice_items",
        "review_id IN (SELECT id FROM review_attempts WHERE version_id IN rm_version)",
        "day,review_id",
    ),
    ("rm_repair", "1", "id"),
    ("rm_hold", "1", "id"),
    ("pending_checks", "message_id IN rm_source OR prior_id IN rm_source", "message_id,prior_id"),
    ("job_context", "job_id IN rm_job", "job_id"),
    ("index_holds", "message_id IN rm_source", "message_id"),
    ("restored_messages", "message_id IN rm_source", "message_id"),
    ("restored_mirrors", "message_id IN rm_source", "message_id,mirror_key"),
    ("prior_mirrors", "message_id IN rm_source", "message_id,mirror_key"),
    ("index_embeddings", "job_id IN rm_repair", "job_id"),
    ("index_restores", "job_id IN rm_repair", "job_id"),
    ("index_restore_turns", "message_id IN rm_source", "message_id"),
    ("jobs", "id IN rm_job", "id"),
    ("checkpoints", "job_id IN (SELECT id FROM jobs WHERE message_id IN rm_source)", "job_id,item_key"),
    ("search_documents", "row_id IN rm_index", "row_id"),
    ("search_vectors", "document IN rm_index", "document,model"),
    ("wiki_members", "knowledge_id IN (SELECT id FROM rm_entry)", "knowledge_id"),
    ("wiki_facts", "knowledge_id IN (SELECT id FROM rm_entry)", "knowledge_id"),
    (
        "topic_changes",
        "id IN (SELECT change_id FROM topic_items WHERE knowledge_id IN (SELECT id FROM rm_entry))",
        "id",
    ),
    (
        "topic_items",
        "change_id IN (SELECT change_id FROM topic_items WHERE knowledge_id IN (SELECT id FROM rm_entry))",
        "change_id,knowledge_id",
    ),
    (
        "wiki_topics",
        "id IN (SELECT topic_id FROM wiki_members WHERE knowledge_id IN (SELECT id FROM rm_entry))",
        "id",
    ),
    (
        "wiki_suggestions",
        "source_id IN (SELECT id FROM rm_entry) OR target_id IN (SELECT id FROM rm_entry)",
        "id",
    ),
    ("rm_entry", "1", "id"),
)


# A disabled mirror grants permission only to delete its exact local copy. Bind the
# identities of its immutable revisions, never load its text, derivatives or owner labels.
_METADATA = {
    "scopes": ("id", "id,revision,enabled"),
    "messages": ("scope_id", "id,scope_id,head,mirror_key,generation,role"),
    "revisions": (
        "(SELECT scope_id FROM messages WHERE id=revisions.message_id)",
        "id,message_id,revision,complete",
    ),
    "observations": (
        (
            "(SELECT m.scope_id FROM messages m JOIN revisions r ON m.id=r.message_id "
            "WHERE r.id=observations.revision_id)"
        ),
        "revision_id,device_id,seen_at",
    ),
    "knowledge": ("scope_id", "id,scope_id,active_id"),
    "versions": (
        "(SELECT scope_id FROM knowledge WHERE id=versions.knowledge_id)",
        "id,knowledge_id,anchor_id,status,manual,supersedes",
    ),
    "parts": (
        "(SELECT scope_id FROM messages WHERE id=parts.message_id)",
        "id,message_id,knowledge_id,version_id",
    ),
    "relations": (
        "(SELECT scope_id FROM knowledge WHERE id=relations.from_id)",
        "id,from_id,to_id,kind",
    ),
    "comparison_drafts": ("scope_id", "id,from_version_id,to_version_id,created_at"),
    "comparison_slots": ("scope_id", "input_key,preview_id,from_version_id,to_version_id"),
    "review_attempts": ("scope_id", "id,knowledge_id,version_id,version,grade,invalidated_at"),
    "checkpoints": ("(SELECT scope_id FROM jobs WHERE id=checkpoints.job_id)", "job_id,item_key"),
    "search_documents": ("scope_id", "row_id,doc_id,revision"),
    "search_vectors": (
        "(SELECT scope_id FROM search_documents WHERE row_id=search_vectors.document)",
        "document,model,revision",
    ),
    "wiki_facts": (
        "(SELECT scope_id FROM knowledge WHERE id=wiki_facts.knowledge_id)",
        "knowledge_id,version_id,generation",
    ),
    "topic_changes": ("scope_id", "id,ordinal,created_at,undone_at"),
    "wiki_topics": ("scope_id", "id,signature,updated_at"),
    "wiki_suggestions": ("scope_id", "id,source_id,target_id"),
}


def fingerprint(db: Connection) -> str:
    state = hashlib.sha256()
    has_disabled = val(db, "SELECT 1 FROM rm_disabled")
    for table, where, order in _IMPACT:
        state.update(table.encode("ascii") + b"\0")
        if has_disabled and table in _METADATA:
            scope, columns = _METADATA[table]
            statement = f"SELECT {columns} FROM {table} WHERE ({where}) AND {scope} IN rm_disabled"
            for metadata in db.execute(f"{statement} ORDER BY {order}"):
                state.update(encode(tuple(metadata)).encode("utf-8") + b"\n")
            where = f"({where}) AND {scope} NOT IN rm_disabled"
        for row in db.execute(f"SELECT * FROM {table} WHERE {where} ORDER BY {order}"):
            fields = [hashlib.sha256(v).hexdigest() if isinstance(v, bytes) else v for v in row]
            state.update(encode(fields).encode("utf-8") + b"\n")
    return state.hexdigest()


_CHANGED = "SELECT id FROM rm_entry WHERE active_id IS NOT replacement"
_LINKS = f"""from_id IN ({_CHANGED}) OR to_id IN ({_CHANGED}) OR id IN (
    SELECT relation_id FROM relation_reviews WHERE from_version_id IN rm_version OR to_version_id IN rm_version
)"""


def counts(db: Connection) -> dict:
    return one(
        db,
        f"""
        SELECT
          (SELECT count(*) FROM rm_message) AS messages,
          (SELECT count(*) FROM rm_message WHERE mirror) AS mirrors,
          (SELECT count(*) FROM rm_message x JOIN messages m ON x.id=m.id
           WHERE x.mirror AND m.scope_id IN rm_disabled) AS disabled_mirrors,
          (SELECT count(*) FROM rm_entry WHERE replacement IS NULL) AS knowledge,
          (SELECT count(*) FROM rm_entry WHERE replacement IS NOT NULL) AS preserved,
          (SELECT count(*) FROM rm_split WHERE removed) AS separations,
          (SELECT count(*) FROM rm_split WHERE NOT removed) AS detached_separations,
          (SELECT count(*) FROM rm_version) AS versions,
          (SELECT count(*) FROM evidence WHERE version_id IN rm_version) AS evidence,
          (SELECT count(*) FROM review_attempts WHERE version_id IN rm_version) AS reviews,
          (SELECT count(*) FROM relations WHERE {_LINKS}) AS relations,
          ((SELECT count(*) FROM rm_job)+(SELECT count(*) FROM rm_repair)) AS jobs,
          (SELECT count(*) FROM rm_index) AS indexes,
          (SELECT count(DISTINCT day) FROM (
             SELECT day FROM messages WHERE id IN rm_source
             UNION SELECT day FROM review_attempts WHERE version_id IN rm_version
          )) AS days
    """,
    )


def fence(db: Connection, sid: str, at: int) -> None:
    # Reject outstanding device batches. Unrelated jobs keep their authorization and deduplication key.
    db.execute(
        """
        UPDATE jobs SET scope_revision=scope_revision+1 WHERE scope_id=?
        AND scope_revision=(SELECT revision FROM scopes WHERE id=?)
        AND state NOT IN ('done','skipped','cancelled')
    """,
        (sid, sid),
    )
    maintenance.fence_source(db, sid, at)


def exclude(db: Connection, origin: dict, at: int) -> list[dict]:
    sid = origin["scope_id"]
    thread = origin.get("thread_id", "")
    if thread:
        exclusions.exclude_mirrors(db, sid, thread)
        keys = {"": "thread"}
    else:
        keys = exclusions.removal_keys(db, origin["knowledge_key"])
    # The receipt contains only the random handle, never the matching key, source or topic.
    label = val(db, "SELECT label FROM scopes WHERE id=? AND enabled", (sid,))
    if label is None:
        raise Problem("stale_preview", 409)
    receipts = []
    for key, kind in sorted(keys.items()):
        identifier = uid()
        db.execute(
            "INSERT INTO exclusions(id,scope_id,thread_id,knowledge_key) VALUES(?,?,?,?)",
            (identifier, sid, thread, key),
        )
        db.execute(
            "INSERT INTO exclusion_receipts(exclusion_id,kind,created_at) VALUES(?,?,?)",
            (identifier, kind, at),
        )
        if not thread:
            knowledge_exclusion.bind(db, sid, identifier, key, kind)
        receipts.append(
            {"id": identifier, "kind": kind, "created_at": at, "scope_label": redact(label)}
        )
    return receipts


def apply(db: Connection, origin: dict, at: int, *, late: bool = False) -> None:
    retrieval.delete_rows(db, (r[0] for r in db.execute("SELECT id FROM rm_index")))
    # Forget the job payloads and outcomes. A surviving question must not be sent
    # again automatically if the original call was cancelled or usage is unknown.
    db.execute("""
        INSERT OR REPLACE INTO index_holds(message_id,head)
        SELECT m.id,m.head FROM messages m WHERE m.id IN rm_source
          AND m.id NOT IN (SELECT id FROM rm_message) AND m.role='user'
          AND EXISTS(SELECT 1 FROM jobs j WHERE j.message_id=m.id AND j.kind='embed')
    """)
    # Removal of a source invalidates any in-flight proposal, including partial model checkpoints.
    db.execute("DELETE FROM jobs WHERE message_id IN rm_source")
    db.execute("UPDATE index_restore_turns SET pending=0 WHERE message_id IN rm_source")
    db.execute("DELETE FROM pending_checks WHERE message_id IN rm_source")
    db.execute("DELETE FROM lookups WHERE id IN rm_lookup")
    db.execute("""
        UPDATE messages SET dirty=0,status='needs_review',generation=generation+1
        WHERE id IN rm_source AND id NOT IN (SELECT id FROM rm_message)
          AND (dirty OR status IN ('queued','running'))
    """)
    db.execute(f"DELETE FROM relations WHERE {_LINKS}")
    db.execute(f"DELETE FROM gap_decisions WHERE knowledge_id IN ({_CHANGED})")
    db.execute(
        "DELETE FROM parts WHERE version_id IN rm_version OR knowledge_id IN "
        "(SELECT id FROM rm_entry WHERE replacement IS NULL)"
    )
    db.execute("UPDATE versions SET supersedes=NULL WHERE supersedes IN rm_version")
    for entry in rows(db, "SELECT * FROM rm_entry WHERE replacement<>active_id"):
        kid, vid = entry["id"], entry["replacement"]
        learning.invalidate(db, at, knowledge_id=kid)
        if not vid:
            update(db, "knowledge", kid, active_id="", subject="", pinned=0)
            db.execute(
                "UPDATE versions SET status='updated',reviewable=0"
                " WHERE knowledge_id=? AND id NOT IN rm_version",
                (kid,),
            )
            continue
        previous = one(
            db,
            """SELECT v.status,v.manual,k.pinned,k.scope_id IN rm_disabled AS disabled
                   FROM versions v JOIN knowledge k ON v.knowledge_id=k.id WHERE v.id=?""",
            (vid,),
            required=True,
        )
        identifiers = {"subject": ""}
        keep_pin = bool(previous["disabled"] and previous["pinned"])
        if not previous["disabled"]:
            candidate = Candidate.model_validate_json(
                val(db, "SELECT candidate FROM versions WHERE id=?", (vid,))
            )
            identifiers = {"subject": candidate.subject}
            if not val(db, "SELECT 1 FROM separations WHERE knowledge_id=?", (kid,)):
                # Replacing a lost source does not decide which scenario the
                # surviving evidence belongs to. Keep that decision pending.
                if previous["pinned"] and exclusions.unassigned_key(
                    db, kid, val(db, "SELECT knowledge_key FROM knowledge WHERE id=?", (kid,))
                ):
                    identifiers["knowledge_key"] = exclusions.pending_key(kid)
                    keep_pin = True
                else:
                    identifiers["knowledge_key"] = candidate.knowledge_key
        # Do not turn an obsolete or conflicting conclusion into a verified answer.
        if previous["status"] not in {"confirmed", "invalid", "stale", "missing"}:
            update(db, "versions", vid, status="review", reviewable=0)
        update(
            db,
            "knowledge",
            kid,
            active_id=vid,
            pinned=int(keep_pin or previous["manual"] or previous["status"] == "confirmed"),
            **identifiers,
        )
    db.execute("DELETE FROM knowledge WHERE id IN (SELECT id FROM rm_entry WHERE replacement IS NULL)")
    db.execute("DELETE FROM versions WHERE id IN rm_version")
    db.execute("DELETE FROM messages WHERE id IN (SELECT id FROM rm_message)")
    for (kid,) in db.execute("SELECT id FROM knowledge WHERE id IN rm_hold"):
        learning.invalidate(db, at, knowledge_id=kid)
        db.execute(
            """
            UPDATE versions SET status='review',reviewable=0
            WHERE id=(SELECT active_id FROM knowledge WHERE id=?)
              AND status IN ('confirmed','pending','updated')
        """,
            (kid,),
        )
    for (mid,) in db.execute("SELECT id FROM visible_messages WHERE id IN rm_source AND role='user'"):
        projection.index_message(db, mid)
    for (kid,) in db.execute("""SELECT k.id FROM rm_entry x JOIN knowledge k ON k.id=x.id
                             WHERE x.replacement<>'' AND k.scope_id NOT IN rm_disabled"""):
        projection.index_version(db, kid)
    scopes = [r[0] for r in db.execute("SELECT id FROM rm_scope WHERE id NOT IN rm_disabled")]
    if origin.get("thread_id") and not late:
        for sid in scopes:
            fence(db, sid, at)
    else:
        # An entry-only removal preserves the scope grant. If the removed identifier
        # was a bookmark, resume immediately after its nearest surviving predecessor.
        db.execute(
            """
            UPDATE index_jobs AS j SET cursor=coalesce(CASE phase
              WHEN 'check_version' THEN (
                SELECT max(d.doc_id) FROM search_documents d
                WHERE d.scope_id=j.scope_id AND d.doc_type='version' AND d.doc_id<j.cursor)
              WHEN 'versions' THEN (
                SELECT max(k.id) FROM knowledge k
                WHERE k.scope_id=j.scope_id AND k.active_id<>'' AND k.id<j.cursor)
              WHEN 'check_message' THEN (
                SELECT max(d.doc_id) FROM search_documents d
                WHERE d.scope_id=j.scope_id AND d.doc_type='message' AND d.doc_id<j.cursor)
              WHEN 'messages' THEN (
                SELECT max(m.id) FROM messages m
                WHERE m.scope_id=j.scope_id AND m.role='user' AND m.id<j.cursor)
            END,'')
            WHERE scope_id IN rm_scope AND (
              (phase='check_version' AND cursor IN rm_version)
              OR (phase='versions' AND cursor IN (SELECT id FROM rm_entry WHERE replacement IS NULL))
              OR (phase IN ('messages','check_message') AND cursor IN (SELECT id FROM rm_message)))
            """,
        )
    wiki.refresh(db, scopes, at=at)


def enforce_thread(db: Connection, sid: str, thread: str, mids: set[str], at: int) -> None:
    """Apply a standing thread exclusion to copies identified after the owner's preview.

    Only the matched messages and their replies are seeds. Other turns in a
    newly recognized copy's conversation are not covered by this exclusion.
    """
    if not mids:
        return
    origin = {"scope_id": sid, "thread_id": thread}
    _start(db)
    db.execute(
        """INSERT INTO rm_message SELECT m.id,1 FROM json_each(?) k
           CROSS JOIN messages m ON m.id=k.value""",
        (encode(sorted(mids)),),
    )
    _thread(db, origin)
    _dependencies(db, thread=False)
    exclusions.exclude_mirrors(db, sid, thread)
    # All affected jobs and evidence are invalidated by apply. The source's
    # grant stays unchanged, so unrelated data in the same batch can commit.
    apply(db, origin, at, late=True)
    put(db, "export_epoch", uid())
    for name in (
        "rm_message",
        "rm_related",
        "rm_version",
        "rm_lookup",
        "rm_entry",
        "rm_source",
        "rm_hold",
        "rm_scope",
        "rm_disabled",
        "rm_repair",
        "rm_job",
        "rm_index",
        "rm_split",
    ):
        db.execute(f"DROP TABLE temp.{name}")
