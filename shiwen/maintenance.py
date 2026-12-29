"""Resumable, scope-local repair of document projections and search postings."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from sqlite3 import Connection
from time import monotonic

from . import projection, retrieval, tasks
from .db import Problem, day, encode, one, rows, uid, update, val
from .gateway import Gateway, GatewayError

_PHASES = ("check_version", "check_message", "versions", "messages")
_ATTEMPTS = 3
_POSTING_LIMIT = 32


@dataclass(frozen=True)
class Embeddings:
    policy: int
    account: str
    space: str
    local: bool
    paid: bool
    sources: frozenset[tuple[str, int]]


def embedding_plan(db: Connection, gateway: Gateway) -> Embeddings | None:
    """Resolve the route after authentication, outside the write transaction."""
    policy = val(
        db,
        """
        SELECT revision FROM gateway_settings WHERE singleton=1
          AND json_extract(settings,'$.background') AND json_extract(settings,'$.embed') IS NOT NULL
          AND json_extract(settings,'$.daily_calls')>0
    """,
    )
    if not policy:
        return None
    sources = frozenset(
        (sid, revision)
        for sid, revision in db.execute(
            "SELECT id,revision FROM scopes WHERE enabled AND NOT paused AND allow_model"
        )
    )
    if not sources:
        return None
    try:
        route = gateway.require_ready("embed", expected_revision=policy)
        space = gateway.embedding_space()
    except GatewayError:
        return None
    return (
        Embeddings(policy, route.account, space, route.kind == "local", route.paid, sources)
        if space
        else None
    )


def schedule(
    db: Connection, at: int, embeddings: Embeddings | None = None, *, scope_id: str | None = None
) -> int:
    """A second request joins existing work. No history, credentials or prompts in the queue."""
    count = 0
    if embeddings and embeddings.policy != tasks.policy_version(db):
        embeddings = None
    sql = "SELECT id,revision,allow_model AND NOT paused FROM scopes WHERE enabled"
    if scope_id is not None:
        sql += " AND id=?"
    for sid, revision, allowed in db.execute(sql, (scope_id,) if scope_id is not None else ()):
        job_id = uid()
        inserted = db.execute(
            """
            INSERT INTO index_jobs (id,scope_id,generation,scope_revision,state,phase,next_at,updated_at)
            VALUES (?,?,1,?,'queued','check_version',?,?)
            ON CONFLICT(scope_id) DO UPDATE SET
                id=excluded.id,generation=index_jobs.generation+1,scope_revision=excluded.scope_revision,
                state='queued',phase='check_version',cursor='',processed=0,attempts=0,reason='',
                next_at=excluded.next_at,updated_at=excluded.updated_at
            WHERE index_jobs.state IN ('done','cancelled','failed')
               OR index_jobs.scope_revision<>excluded.scope_revision
            """,
            (job_id, sid, revision, at, at),
        )
        count += inserted.rowcount
        if inserted.rowcount and embeddings and allowed and (sid, revision) in embeddings.sources:
            db.execute(
                """INSERT INTO index_embeddings(job_id,policy,account,space,local,paid)
                   VALUES(?,?,?,?,?,?)""",
                (
                    job_id,
                    embeddings.policy,
                    embeddings.account,
                    embeddings.space,
                    embeddings.local,
                    embeddings.paid,
                ),
            )
    return count


def jobs(db: Connection, limit: int = 100) -> list[dict]:
    return rows(
        db,
        """
        SELECT j.id,'index' AS kind,j.scope_id,j.generation,j.state,j.phase,j.processed,
               j.attempts,j.reason,j.next_at,j.updated_at,
               (j.scope_revision=s.revision AND j.state IN ('failed','cancelled','retry_wait')) AS can_retry
        FROM index_jobs j JOIN scopes s ON s.id=j.scope_id AND s.enabled
        ORDER BY (j.state IN ('done','cancelled')),j.updated_at DESC,j.id LIMIT ?
    """,
        (limit,),
    )


def action(db: Connection, job_id: str, operation: str, at: int) -> bool:
    current = one(
        db,
        """
        SELECT j.*,s.revision AS revision FROM index_jobs j
        JOIN scopes s ON s.id=j.scope_id AND s.enabled WHERE j.id=?
    """,
        (job_id,),
    )
    if not current:
        return False
    if current["scope_revision"] != current["revision"]:
        raise Problem("grant_changed", 409)
    if operation == "cancel" and current["state"] != "done":
        update(db, "index_jobs", job_id, state="cancelled", reason="cancelled", updated_at=at)
    elif operation == "retry" and current["state"] in {"failed", "cancelled", "retry_wait"}:
        update(
            db, "index_jobs", job_id, state="queued", reason="", attempts=0, next_at=at, updated_at=at
        )
    else:
        raise Problem("invalid_action", 409)
    return True


def _check(db: Connection, job: dict, limit: int) -> list[str]:
    kind = job["phase"].removeprefix("check_")
    visible = (
        "SELECT 1 FROM active_versions v WHERE v.version_id=d.doc_id AND v.scope_id=d.scope_id"
        if kind == "version"
        else "SELECT 1 FROM visible_messages m WHERE m.id=d.doc_id AND m.scope_id=d.scope_id AND m.role='user'"
    )
    selected = []
    budget = 256 * 1024
    for row in db.execute(
        f"""
        SELECT d.doc_id,d.row_id,EXISTS({visible}) AS keep,
               length(d.text)+length(d.body)+length(d.aliases)+length(d.conditions) AS size
        FROM search_documents d WHERE d.scope_id=? AND d.doc_type=? AND d.doc_id>?
        ORDER BY d.doc_id LIMIT ?
    """,
        (job["scope_id"], kind, job["cursor"], min(limit, _POSTING_LIMIT)),
    ):
        selected.append(row)
        budget -= row["size"]
        if budget <= 0:
            break
    stale = [r["row_id"] for r in selected if not r["keep"]]
    if stale:
        retrieval.delete_rows(db, stale)
    current = [r["row_id"] for r in selected if r["keep"]]
    if current:
        retrieval.refresh_rows(db, current)
    return [r["doc_id"] for r in selected]


def _grant(db: Connection, job_id: str, at: int) -> dict | None:
    # The gateway makes the authoritative, atomic reservation immediately before a call.
    # Avoid adding work already known to exceed the available allowance.
    grant = one(
        db,
        """
        SELECT e.*,json_extract(g.settings,'$.daily_calls') AS calls,
               json_extract(g.settings,'$.daily_cost_micros') AS cost
        FROM index_embeddings e JOIN gateway_settings g ON g.revision=e.policy
        WHERE e.job_id=? AND json_extract(g.settings,'$.background')
          AND NOT EXISTS (SELECT 1 FROM gateway_pauses p WHERE p.account=e.account
            AND p.revision=e.policy AND (p.until_time IS NULL OR p.until_time>?))
    """,
        (job_id, at),
    )
    if not grant:
        return None
    calls, cost = db.execute(
        """SELECT count(*),coalesce(sum(cost_micros),0) FROM gateway_attempts
           WHERE day=? AND state<>'unsent'""",
        (day(at),),
    ).fetchone()
    if calls >= grant["calls"] or grant["paid"] and cost >= grant["cost"]:
        return None
    grant["calls"] -= calls
    return grant


def restored_question(db: Connection, mid: str) -> bool:
    """A later correction can reuse an older question or answer from the archive."""
    # A reply can arrive before its question. The mirror triggers retain
    # identity changes without comparing text or reading another scope.
    return bool(
        val(
            db,
            """SELECT 1 FROM restored_messages WHERE message_id=?
               UNION ALL
               SELECT 1 FROM messages q JOIN messages a
                  ON a.scope_id=q.scope_id AND a.thread_id=q.thread_id AND a.branch=q.branch
                     AND a.parent_id=q.external_id AND a.role='assistant'
               JOIN restored_messages h ON h.message_id=a.id
               WHERE q.id=? LIMIT 1""",
            (mid, mid),
        )
    )


def allows_restored_job(db: Connection, task: dict) -> bool:
    """A late mirror can identify archived material after the rule pass."""
    if not restored_question(db, task["message_id"]):
        return True
    if task["kind"] != "embed":
        return False
    # The index cursor can finish before all child jobs. The routing marker
    # survives on that exact task until its normal checkpoint cleanup.
    return bool(
        val(
            db,
            """SELECT 1 FROM checkpoints WHERE job_id=? AND item_key='offline_repair' AND result=?""",
            (task["id"], encode([task["scope_id"], task["scope_revision"], task["policy"]])),
        )
    )


def _queue_missing(db: Connection, job: dict, mid: str, at: int, grant: dict) -> None:
    from .worker import configured_operations, vector_documents

    if grant["calls"] <= 0 or "embed" not in configured_operations(db, mid):
        return
    if not grant["local"] and restored_question(db, mid):
        return
    if val(db, "SELECT 1 FROM index_restore_turns WHERE message_id=?", (mid,)):
        return
    if val(
        db,
        """SELECT 1 FROM index_holds h JOIN messages m ON m.id=h.message_id AND m.head=h.head
        WHERE h.message_id=?""",
        (mid,),
    ):
        return
    old = rows(
        db,
        """
        SELECT j.state,j.policy FROM jobs j JOIN messages m
          ON m.id=j.message_id AND m.generation=j.generation
        WHERE m.id=? AND j.kind='embed'
    """,
        (mid,),
    )
    # Never convert a cancellation, unresolved usage or an in-flight task into a fresh call.
    if any(row["state"] != "done" for row in old):
        return
    repeat = any(row["policy"] == grant["policy"] for row in old)
    if repeat and not grant["local"]:
        return
    try:
        missing = vector_documents(db, job["scope_id"], mid, grant["space"])
    except Problem as exc:
        if exc.code == "protected":
            return
        raise
    if not missing:
        return
    repair = job["id"] if repeat else ""
    task = tasks.enqueue(db, mid, at, kind="embed", repair=repair)
    db.execute("INSERT INTO index_embedding_tasks(task_id,job_id) VALUES(?,?)", (task, job["id"]))
    if grant["local"] and restored_question(db, mid):
        db.execute(
            """INSERT INTO checkpoints(job_id,item_key,result)
               SELECT t.task_id,'offline_repair',? FROM index_embedding_tasks t
               JOIN index_embeddings e ON e.job_id=t.job_id
               JOIN index_jobs j ON j.id=t.job_id
               WHERE t.task_id=? AND e.local AND e.policy=? AND j.scope_id=? AND j.scope_revision=?""",
            (
                encode([job["scope_id"], job["scope_revision"], grant["policy"]]),
                task,
                grant["policy"],
                job["scope_id"],
                job["scope_revision"],
            ),
        )
    grant["calls"] -= 1


def _project(db: Connection, job: dict, at: int, limit: int) -> list[str]:
    entries = job["phase"] == "versions"
    grant = None if entries else _grant(db, job["id"], at)
    sql = (
        "SELECT id FROM knowledge WHERE scope_id=? AND active_id<>'' AND id>? ORDER BY id LIMIT ?"
        if entries
        else "SELECT id FROM visible_messages WHERE scope_id=? AND role='user' AND id>? ORDER BY id LIMIT ?"
    )
    started = monotonic()
    completed = []
    for (key,) in db.execute(sql, (job["scope_id"], job["cursor"], limit)):
        if entries:
            projection.index_version(db, key)
        else:
            projection.index_message(db, key)
            if grant:
                _queue_missing(db, job, key, at, grant)
        completed.append(key)
        if monotonic() - started >= 0.05:
            break
    return completed


def _local_job(db: Connection, sid: str, at: int, mode: str) -> None:
    if schedule(db, at, scope_id=sid):
        db.execute(
            "INSERT INTO index_restores SELECT id,? FROM index_jobs WHERE scope_id=?", (mode, sid)
        )


def restore_source(db: Connection, sid: str, at: int) -> None:
    _local_job(db, sid, at, "source")


def fence_source(db: Connection, sid: str, at: int) -> None:
    """Rotate a deletion grant, carrying forward only unfinished local work."""
    job = one(
        db,
        """SELECT j.id,r.mode FROM index_jobs j JOIN scopes s ON s.id=j.scope_id
           LEFT JOIN index_restores r ON r.job_id=j.id
           WHERE j.scope_id=? AND s.enabled AND j.scope_revision=s.revision
             AND j.state IN ('queued','running','retry_wait')""",
        (sid,),
    )
    if job:
        # Keep large queues in SQLite. Deleted messages have already cascaded
        # away. The old job's payment grants and cursor must not be copied.
        db.execute(
            """CREATE TEMP TABLE remaining_turns AS
               SELECT message_id,rules_generation FROM index_restore_turns
               WHERE job_id=? AND pending=1 ORDER BY rowid""",
            (job["id"],),
        )
    db.execute("DELETE FROM source_pauses WHERE scope_id=?", (sid,))
    db.execute("UPDATE scopes SET revision=revision+1 WHERE id=?", (sid,))
    if not job:
        return
    if job["mode"] == "source" or val(db, "SELECT 1 FROM remaining_turns"):
        _local_job(db, sid, at, job["mode"] or "turns")
        db.execute(
            """INSERT INTO index_restore_turns(job_id,message_id,pending,rules_generation)
               SELECT (SELECT id FROM index_jobs WHERE scope_id=?),message_id,1,rules_generation
               FROM remaining_turns ORDER BY rowid""",
            (sid,),
        )
    db.execute("DROP TABLE remaining_turns")


def unfinished(db: Connection, sid: str) -> tuple[bool, list[str]]:
    """Carry forward only unfinished local projection work across a grant revision."""
    job = one(
        db,
        """SELECT j.id,r.mode FROM index_jobs j LEFT JOIN index_restores r ON r.job_id=j.id
           WHERE j.scope_id=? AND j.state IN ('queued','running','retry_wait')""",
        (sid,),
    )
    if not job:
        return False, []
    turns = [
        mid
        for (mid,) in db.execute(
            """SELECT message_id FROM index_restore_turns
               WHERE job_id=? AND pending=1 AND rules_generation IS NULL""",
            (job["id"],),
        )
    ]
    return job["mode"] == "source", turns


def local_only(db: Connection, sid: str, mid: str, at: int) -> bool:
    """Automatic processing may continue only for an interrupted fresh arrival."""
    return not val(
        db,
        """SELECT 1 FROM source_pauses p JOIN scopes s ON s.id=p.scope_id
            JOIN gateway_settings g ON g.singleton=1 AND g.revision=p.policy
            JOIN messages m ON m.scope_id=s.id AND m.id=? AND m.day=p.day
            JOIN jobs j ON j.message_id=m.id AND j.generation=m.generation
            WHERE p.scope_id=? AND p.resume_revision=s.revision AND p.day=?
              AND s.enabled AND s.allow_model AND NOT s.paused AND j.scope_revision=s.revision-2
              AND j.kind='rules' AND NOT j.manual AND j.state='cancelled' AND j.reason='grant_changed'
              AND NOT EXISTS(SELECT 1 FROM jobs calls WHERE calls.message_id=m.id
                AND calls.generation=m.generation AND calls.kind<>'rules')""",
        (mid, sid, day(at)),
    )


def defer_rules(db: Connection, sid: str, at: int) -> bool:
    pending = """FROM visible_messages WHERE scope_id=? AND role='user'
        AND (dirty OR status='queued') ORDER BY sent_at,external_id"""
    if not val(db, "SELECT 1 " + pending + " LIMIT 1 OFFSET 64", (sid,)):
        return False
    _local_job(db, sid, at, "turns")
    db.execute(
        """INSERT OR IGNORE INTO index_restore_turns(job_id,message_id,pending,rules_generation)
           SELECT (SELECT id FROM index_jobs WHERE scope_id=?),id,1,generation """
        + pending,
        (sid, sid),
    )
    return True


def restore_mirrors(db: Connection, sid: str, ids: list[str], at: int, *, can_hide: bool) -> None:
    """Keep an existing model repair on its original set of authorized turns."""
    members = encode(ids)
    db.execute(
        """UPDATE jobs SET state='cancelled',reason='stale',lease=lease+1,lease_until=NULL,updated_at=?
           WHERE message_id IN (SELECT value FROM json_each(?)) AND state IN ('queued','retry_wait','running')""",
        (at, members),
    )
    db.execute(
        """DELETE FROM checkpoints WHERE job_id IN (SELECT id FROM jobs
           WHERE message_id IN (SELECT value FROM json_each(?)) AND state='cancelled')""",
        (members,),
    )
    deferred = len(ids) > 32
    if deferred and can_hide:
        # A newly visible earlier copy can hide an answer while leaving the
        # question visible. Remove those old body postings before commit.
        affected = db.execute(
            """SELECT d.row_id FROM json_each(?) ids
               CROSS JOIN search_documents d ON d.scope_id=? AND d.doc_type='message' AND d.doc_id=ids.value
               UNION ALL SELECT d.row_id FROM json_each(?) ids
               CROSS JOIN parts p ON p.message_id=ids.value CROSS JOIN knowledge k ON k.id=p.knowledge_id
               CROSS JOIN search_documents d ON d.scope_id=? AND d.doc_type='version' AND d.doc_id=k.active_id
               WHERE NOT EXISTS(SELECT 1 FROM active_versions v WHERE v.version_id=k.active_id)""",
            (members, sid, members, sid),
        )
        # Finish the JSON virtual-table scan before the FTS layer creates
        # its temporary deletion table on this connection.
        retrieval.delete_rows(db, [row[0] for row in affected])
    if deferred:
        _local_job(db, sid, at, "turns")
    db.execute(
        """INSERT OR REPLACE INTO index_restore_turns(job_id,message_id,pending)
           SELECT j.id,i.value,? FROM index_jobs j CROSS JOIN json_each(?) i
           WHERE j.scope_id=? AND j.state IN ('queued','running','retry_wait')""",
        (int(deferred), members, sid),
    )
    if not deferred:
        for mid in ids:
            _refresh_turn(db, mid, at)


def _refresh_turn(db: Connection, mid: str, at: int) -> None:
    """Refresh only the changed mirror's projection, without a model follow-up."""
    projection.index_message(db, mid)
    for (kid,) in db.execute(
        "SELECT DISTINCT knowledge_id FROM parts WHERE message_id=? AND knowledge_id IS NOT NULL",
        (mid,),
    ):
        projection.index_version(db, kid)
    if val(
        db,
        """SELECT 1 FROM visible_messages m JOIN scopes s ON s.id=m.scope_id
        WHERE m.id=? AND NOT s.paused""",
        (mid,),
    ):
        tasks.enqueue(db, mid, at, force=True, manual=True)


def _refresh_turns(db: Connection, job: dict, at: int, limit: int) -> bool:
    # A mirror update can join a user-initiated repair. Keep the latter's
    # phase, cursor, generation and permission snapshot unchanged.
    pending = list(
        db.execute(
            """SELECT message_id,rules_generation FROM index_restore_turns
               WHERE job_id=? AND pending=1 ORDER BY rowid LIMIT ?""",
            (job["id"], limit),
        )
    )
    if not pending:
        if not val(db, "SELECT 1 FROM index_restores WHERE job_id=? AND mode='turns'", (job["id"],)):
            return False
        update(db, "index_jobs", job["id"], state="done", updated_at=at)
        return True
    started = monotonic()
    completed = 0
    for mid, generation in pending:
        if generation is None:
            _refresh_turn(db, mid, at)
        elif val(
            db,
            """SELECT 1 FROM visible_messages m JOIN scopes s ON s.id=m.scope_id
               WHERE m.id=? AND m.generation=? AND (m.dirty OR m.status='queued') AND NOT s.paused""",
            (mid, generation),
        ):
            tasks.enqueue(db, mid, at, manual=local_only(db, job["scope_id"], mid, at))
        db.execute("UPDATE index_restore_turns SET pending=0 WHERE message_id=?", (mid,))
        completed += 1
        if monotonic() - started >= 0.05:
            break
    update(
        db,
        "index_jobs",
        job["id"],
        state="running",
        processed=job["processed"] + completed,
        attempts=0,
        reason="",
        updated_at=at,
        next_at=at,
    )
    return True


def _advance(db: Connection, job: dict, at: int, limit: int) -> None:
    if _refresh_turns(db, job, at, limit):
        return
    phase = job["phase"]
    processed = job["processed"]
    state = "running"
    if phase.startswith("check_"):
        keys = _check(db, job, limit)
    else:
        keys = _project(db, job, at, limit)
        processed += len(keys)
    cursor = keys[-1] if keys else ""
    if not keys:
        after = _PHASES.index(phase) + 1
        if after == len(_PHASES):
            state = "done"
        else:
            phase = _PHASES[after]
    changed = db.execute(
        """
        UPDATE index_jobs SET state=?,phase=?,cursor=?,processed=?,attempts=0,reason='',next_at=?,updated_at=?
        WHERE id=? AND generation=? AND scope_revision=? AND state IN ('queued','running','retry_wait')
    """,
        (state, phase, cursor, processed, at, at, job["id"], job["generation"], job["scope_revision"]),
    )
    if not changed.rowcount:
        raise Problem("grant_changed", 409)


def step(db: Connection, at: int, limit: int = 64) -> bool:
    """Commit a single bounded page and its cursor in the caller's write transaction."""
    if not db.in_transaction or not 1 <= limit <= 256:
        raise ValueError("invalid index maintenance transaction or page size")
    job = one(
        db,
        """
        SELECT j.* FROM index_jobs j JOIN scopes s
            ON s.id=j.scope_id AND s.enabled AND s.revision=j.scope_revision
        WHERE j.state IN ('queued','running','retry_wait') AND j.next_at<=?
        ORDER BY j.rowid LIMIT 1
    """,
        (at,),
    )
    if not job:
        return False
    db.execute("SAVEPOINT index_page")
    try:
        _advance(db, job, at, limit)
    except (sqlite3.Error, ValueError, TypeError, Problem) as exc:
        db.execute("ROLLBACK TO index_page")
        attempt = job["attempts"] + 1
        retry = isinstance(exc, sqlite3.OperationalError) and attempt < _ATTEMPTS
        update(
            db,
            "index_jobs",
            job["id"],
            state="retry_wait" if retry else "failed",
            attempts=attempt,
            reason="storage" if isinstance(exc, sqlite3.Error) else "invalid_input",
            updated_at=at,
            next_at=at + 2**attempt if retry else at,
        )
    finally:
        db.execute("RELEASE index_page")
    # Row order is a transient round-robin hint. Public IDs, bookmarks,
    # authorizations and retries use stable keys, even after a restart.
    db.execute(
        "UPDATE index_jobs SET rowid=(SELECT max(rowid)+1 FROM index_jobs) WHERE id=?",
        (job["id"],),
    )
    return True
