"""Durable, scoped work with expiring leases and compare-and-swap completion."""

from __future__ import annotations

from dataclasses import dataclass
from sqlite3 import Connection

from . import context
from .db import Problem, digest, insert, one, uid, update, val

LEASE_SECONDS = 180
ATTEMPTS = 3


def policy_version(db: Connection) -> int:
    return val(db, "SELECT revision FROM gateway_settings WHERE singleton=1", default=0)


@dataclass(frozen=True, repr=False)
class Partial:
    job_id: str
    checkpoints: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Renewal:
    job_id: str
    lease: int


@dataclass(frozen=True, repr=False)
class GenerationState:
    binding: str | None = None
    manual: bool = False
    partial: Partial | None = None
    renewal: Renewal | None = None


def _supplement_key(primary: str) -> str:
    return digest(primary, "missing-parts-v1")


def is_supplement(task: dict) -> bool:
    if task["kind"] != "generate":
        return False
    primary = digest(
        "generate", task["message_id"], task["generation"], task["scope_revision"], task["policy"]
    )
    return task["task_key"] == _supplement_key(primary)


def generation_state(
    db: Connection, message_id: str, generation: int, scope_revision: int, policy: int
) -> GenerationState:
    """Read the frozen input and any resumable partial result in the same snapshot."""
    primary = digest("generate", message_id, generation, scope_revision, policy)
    row = one(
        db,
        """SELECT j.id,j.lease,j.state,j.attempts,j.reason,j.manual,c.result AS binding
           FROM jobs j LEFT JOIN checkpoints c
           ON c.job_id=j.id AND c.item_key='preview' WHERE j.task_key=?""",
        (primary,),
    )
    if not row:
        return GenerationState()
    if row["reason"] in {"supplemented", "duplicate"}:
        raise Problem("duplicate", 409)
    if row["reason"] in _UNKNOWN_USAGE:
        raise Problem("unknown_usage", 409)
    if row["binding"] is None:
        # Never attach an approval to unbound receipts or a job still in flight.
        if val(db, "SELECT 1 FROM checkpoints WHERE job_id=?", (row["id"],)):
            raise Problem("stale_version", 409)
        if row["state"] == "needs_review" and row["reason"] == "review_inputs_again":
            return GenerationState(renewal=Renewal(row["id"], row["lease"]))
        if (row["manual"] or row["attempts"]) and row["state"] in {"queued", "running", "retry_wait"}:
            raise Problem("stale_version", 409)
    if row["state"] != "needs_review" or row["reason"] != "partial_proposal":
        return GenerationState(row["binding"], bool(row["manual"]))
    saved = tuple(
        (key, result)
        for key, result in db.execute(
            "SELECT item_key,result FROM checkpoints WHERE job_id=? ORDER BY item_key", (row["id"],)
        )
    )
    return GenerationState(row["binding"], bool(row["manual"]), Partial(row["id"], saved))


def renew_generation(db: Connection, renewal: Renewal, at: int) -> str:
    """Reconfirm a stopped run without changing the gateway's duplicate-billing key."""
    if not db.in_transaction:
        raise Problem("stale_version", 409)
    updated = db.execute(
        """UPDATE jobs SET state='queued',manual=1,attempts=0,reason='',next_at=?,
            updated_at=?,lease=lease+1,lease_until=NULL
            WHERE id=? AND lease=? AND kind='generate' AND state='needs_review'
            AND reason='review_inputs_again' AND policy=?
            AND NOT EXISTS(SELECT 1 FROM checkpoints c WHERE c.job_id=jobs.id)
            AND EXISTS(SELECT 1 FROM visible_messages m JOIN scopes s ON s.id=m.scope_id
                WHERE m.id=jobs.message_id AND m.generation=jobs.generation
                AND s.revision=jobs.scope_revision AND s.allow_model AND NOT s.paused)""",
        (at, at, renewal.job_id, renewal.lease, policy_version(db)),
    )
    if not updated.rowcount:
        raise Problem("stale_version", 409)
    return renewal.job_id


def start_supplement(db: Connection, previous: Partial, at: int) -> str:
    """Consume this partial result exactly once, inside the preview confirmation transaction."""
    parent = one(
        db,
        """SELECT j.* FROM jobs j JOIN visible_messages m ON m.id=j.message_id
           JOIN scopes s ON s.id=m.scope_id WHERE j.id=? AND j.kind='generate'
           AND j.state='needs_review' AND j.reason='partial_proposal'
           AND j.scope_revision=s.revision AND j.generation=m.generation AND j.policy=?
           AND s.allow_model AND NOT s.paused""",
        (previous.job_id, policy_version(db)),
    )
    if not db.in_transaction or not parent or is_supplement(parent):
        raise Problem("stale_version", 409)
    key = _supplement_key(parent["task_key"])
    if val(db, "SELECT 1 FROM jobs WHERE task_key=?", (key,)):
        raise Problem("duplicate", 409)
    jid = uid()
    insert(
        db,
        "jobs",
        id=jid,
        task_key=key,
        message_id=parent["message_id"],
        scope_id=parent["scope_id"],
        generation=parent["generation"],
        scope_revision=parent["scope_revision"],
        policy=parent["policy"],
        kind="generate",
        manual=True,
        state="queued",
        next_at=at,
        updated_at=at,
    )
    # Keep exactly one copy of each validated proposal. Cancellation and visibility changes
    # already remove all checkpoints associated with this child.
    db.execute(
        "UPDATE checkpoints SET job_id=?,item_key='prior:'||item_key WHERE job_id=?",
        (jid, previous.job_id),
    )
    update(db, "jobs", previous.job_id, state="skipped", reason="supplemented", updated_at=at)
    return jid


def enqueue(
    db: Connection,
    message_id: str,
    at: int,
    *,
    changed: bool = False,
    kind: str = "rules",
    force: bool = False,
    manual: bool = False,
    repair: str = "",
) -> str:
    packet = one(
        db,
        """SELECT m.scope_id,m.generation,m.dirty,s.revision,s.allow_model
        FROM visible_messages m JOIN scopes s ON m.scope_id=s.id WHERE m.id=? AND m.role='user'""",
        (message_id,),
        required=True,
    )
    generation = packet["generation"]
    if changed:
        generation += 1
        db.execute(
            """UPDATE jobs SET state='cancelled',reason='stale',updated_at=?,lease=lease+1
            WHERE message_id=? AND state NOT IN ('done','cancelled','skipped')""",
            (at, message_id),
        )
        db.execute(
            "DELETE FROM checkpoints WHERE job_id IN (SELECT id FROM jobs WHERE message_id=?)",
            (message_id,),
        )
        update(db, "messages", message_id, generation=generation, dirty=1, status="queued")
    if kind == "rules" and (changed or packet["dirty"]):
        context.hold(db, message_id)
    policy = policy_version(db) if kind != "rules" else 0
    if kind != "rules" and not packet["allow_model"]:
        raise Problem("scope_denied", 403)
    task_key = digest(kind, message_id, generation, packet["revision"], policy)
    if repair:
        if kind != "embed":
            raise Problem("invalid_job")
        task_key = digest(task_key, "repair", repair)
    prior = one(db, "SELECT id,state FROM jobs WHERE task_key=?", (task_key,))
    if prior:
        if force and prior["state"] not in {"queued", "running"}:
            update(
                db,
                "jobs",
                prior["id"],
                state="queued",
                manual=manual,
                attempts=0,
                next_at=at,
                updated_at=at,
                reason="",
            )
        return prior["id"]
    jid = uid()
    insert(
        db,
        "jobs",
        id=jid,
        task_key=task_key,
        message_id=message_id,
        scope_id=packet["scope_id"],
        generation=generation,
        scope_revision=packet["revision"],
        policy=policy,
        kind=kind,
        state="queued",
        manual=manual,
        next_at=at,
        updated_at=at,
    )
    return jid


def acquire(db: Connection, at: int, *, prefer_model: bool = False) -> dict | None:
    db.execute(
        """UPDATE jobs SET state=CASE WHEN attempts>=? THEN 'failed' ELSE 'retry_wait' END,
               reason='lease_expired',updated_at=?,lease_until=NULL
           WHERE state='running' AND lease_until<=?""",
        (ATTEMPTS, at, at),
    )
    task = None
    # Use the same bounded queue_next scan in either order. Generation and
    # embeddings share a FIFO, including explicitly authorised index repairs.
    for rules in (not prefer_model, prefer_model):
        task = one(
            db,
            """SELECT j.* FROM jobs j INDEXED BY queue_next
             CROSS JOIN scopes s ON s.id=j.scope_id AND s.enabled
             WHERE j.state IN ('queued','retry_wait') AND (j.kind='rules')=? AND j.next_at<=?
             ORDER BY j.next_at,j.rowid LIMIT 1""",
            (rules, at),
        )
        if task:
            break
    if not task:
        return None
    fields = {
        "lease": task["lease"] + 1,
        "lease_until": at + LEASE_SECONDS,
        "attempts": task["attempts"] + 1,
        "updated_at": at,
        "state": "running",
    }
    update(db, "jobs", task["id"], **fields)
    return {**task, **fields}


def valid(db: Connection, task: dict, at: int) -> bool:
    if task["kind"] != "rules" and policy_version(db) != task["policy"]:
        return False
    return bool(
        val(
            db,
            """SELECT 1 FROM jobs j JOIN visible_messages m ON m.id=j.message_id
        JOIN scopes s ON s.id=m.scope_id WHERE j.id=? AND j.state='running' AND j.lease=?
        AND j.lease_until>? AND j.scope_revision=s.revision AND j.generation=m.generation
        AND (j.kind='rules' OR (s.allow_model=1 AND NOT s.paused))""",
            (task["id"], task["lease"], at),
        )
    )


def complete(
    db: Connection,
    task: dict,
    at: int,
    state: str = "done",
    reason: str = "",
    retry_after: int | None = None,
) -> bool:
    if retry_after is not None:
        state = "retry_wait" if task["attempts"] < ATTEMPTS else "failed"
    cursor = db.execute(
        """UPDATE jobs SET state=?,reason=?,updated_at=?,lease_until=NULL,next_at=?
        WHERE id=? AND state='running' AND lease=? AND lease_until>?""",
        (state, reason, at, at + max(0, retry_after or 0), task["id"], task["lease"], at),
    )
    if cursor.rowcount and (
        state in {"done", "cancelled", "skipped"} or reason == "review_inputs_again"
    ):
        db.execute("DELETE FROM checkpoints WHERE job_id=?", (task["id"],))
    return bool(cursor.rowcount)


_UNKNOWN_USAGE = frozenset({"unknown_usage", "timeout", "provider"})
_MODEL_RETRY = frozenset(
    {"budget", "credential_busy", "offline", "rate_limit", "storage", "lease_expired"}
)


def _retry_error(task: dict, policy: int) -> str | None:
    if task["state"] in {"done", "running", "queued"}:
        return "invalid_action"
    if (
        not task["enabled"]
        or task["scope_revision"] != task["current_revision"]
        or task["generation"] != task["current_generation"]
    ):
        return "grant_changed"
    if task["kind"] == "rules":
        return (
            None
            if task["state"] in {"failed", "retry_wait", "cancelled", "blocked"}
            else "invalid_action"
        )
    if task["policy"] != policy:
        return "stale_config"
    if task["paused"] or not task["allow_model"]:
        return "scope_denied"
    if task["reason"] in _UNKNOWN_USAGE:
        return "unknown_usage"
    if task["reason"] not in _MODEL_RETRY:
        return "duplicate"
    if task["state"] not in {"retry_wait", "failed", "blocked"}:
        return "invalid_action"
    if (task["manual"] or task["kind"] == "generate") and not task["has_preview"]:
        return "duplicate"
    return None


def can_retry(task: dict, policy: int) -> bool:
    """Use the same permission and receipt rules in the job list and retry transaction."""
    return _retry_error(task, policy) is None


def action(db: Connection, job_id: str, operation: str, at: int) -> None:
    task = one(
        db,
        """
        SELECT j.*,s.revision AS current_revision,s.enabled,s.paused,s.allow_model,
               m.generation AS current_generation,
               EXISTS(SELECT 1 FROM checkpoints cp WHERE cp.job_id=j.id AND cp.item_key='preview') AS has_preview
        FROM jobs j JOIN visible_messages m ON m.id=j.message_id JOIN scopes s ON s.id=m.scope_id
        WHERE j.id=? AND m.generation=j.generation
    """,
        (job_id,),
        required=True,
    )
    if operation == "cancel" and task["state"] not in {"done", "skipped"}:
        reason = task["reason"]
        keep = task["kind"] != "rules" and reason and reason not in _MODEL_RETRY
        update(
            db,
            "jobs",
            job_id,
            state="cancelled",
            reason=reason if keep else "cancelled",
            updated_at=at,
            lease=task["lease"] + 1,
        )
        db.execute("DELETE FROM checkpoints WHERE job_id=?", (job_id,))
        return
    if operation != "retry":
        raise Problem("invalid_action", 409)
    error = _retry_error(task, policy_version(db))
    if error:
        raise Problem(error, 409)
    if task["kind"] == "rules":
        enqueue(db, task["message_id"], at, force=True, manual=bool(task["manual"]))
        return
    if is_supplement(task) and (
        not task["manual"]
        or not val(
            db, "SELECT 1 FROM checkpoints WHERE job_id=? AND item_key='prior:preview'", (task["id"],)
        )
        or not val(
            db,
            """SELECT 1 FROM checkpoints WHERE job_id=? AND item_key LIKE 'prior:%'
               AND item_key<>'prior:preview'""",
            (task["id"],),
        )
    ):
        raise Problem("duplicate", 409)
    # A supplement or index repair has its own identity. Never redirect its retry
    # to the already completed full request for this generation.
    update(db, "jobs", task["id"], state="queued", attempts=0, next_at=at, updated_at=at, reason="")
