"""Bounded local reads for ambiguous turns. No search, tools or model access here."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from time import monotonic

from . import knowledge, snapshot_context
from .db import Problem, encode, one, rows, val
from .knowledge import Analysis, ContextTurn, Message
from .knowledge.policy import CORRECTION

MAX_TURNS = 2
MAX_MESSAGES = 8
MAX_BYTES = 64 * 1024
MAX_SECONDS = 0.15
ORDERED = {"turn", "message"}


@dataclass(frozen=True, slots=True)
class Supplement:
    triggers: tuple[str, ...]
    outcome: str
    history: tuple[ContextTurn, ...] = ()
    total_bytes: int = 0

    def record(self, db: sqlite3.Connection, job_id: str) -> None:
        # Store counters only. Quotes remain anchored in the regular evidence table.
        db.execute(
            """INSERT OR REPLACE INTO job_context(job_id,triggers,outcome,turns,total_bytes)
                VALUES (?,?,?,?,?)""",
            (job_id, encode(self.triggers), self.outcome, len(self.history), self.total_bytes),
        )

    def revisions(self) -> tuple[str, ...]:
        return tuple(message.ref for turn in self.history for message in (turn.question, *turn.answers))


def target(q: dict) -> tuple[str, str, str]:
    return q["scope_id"], q["thread_id"], q["branch"]


def _current(db: sqlite3.Connection, mid: str) -> dict:
    return one(
        db,
        """SELECT id,scope_id,thread_id,branch,external_id,parent_id,sent_at,precision,head,
              EXISTS(SELECT 1 FROM scopes s WHERE s.id=m.scope_id AND s.kind='snapshot') AS snapshot
           FROM visible_messages m WHERE id=? AND role='user'""",
        (mid,),
        required=True,
    )


def _neighbours(db: sqlite3.Connection, q: dict, *, before: bool) -> list[dict]:
    if q["snapshot"]:
        if before:
            return snapshot_context.predecessors(db, q, MAX_TURNS)
        return snapshot_context.successors(db, q, MAX_TURNS, MAX_MESSAGES)
    # Never skip a hidden turn to manufacture adjacency with an older one.
    comparison, order = ("<", "DESC") if before else (">", "ASC")
    return rows(
        db,
        f"""SELECT m.id,m.external_id,m.sent_at,m.precision,m.head,m.parent_id,
                  EXISTS(SELECT 1 FROM delivery_messages v WHERE v.id=m.id) AS permitted
                FROM messages m WHERE m.scope_id=? AND m.thread_id=? AND m.branch=?
                 AND m.role='user' AND m.sent_at{comparison}? ORDER BY m.sent_at {order} LIMIT ?""",
        (*target(q), q["sent_at"], MAX_TURNS + 1),
    )


def _turn(db: sqlite3.Connection, q: dict, prior: dict, limit: int) -> list[dict]:
    # Only the exact parent answer on a selected snapshot path can provide
    # context. Other answers to that question may be from independent paths.
    if q["snapshot"]:
        ids = "?,?"
        args = (prior["id"], prior["via"])
    else:
        # Combining the indexed parent and reply predicates with OR scans
        # every message in a long branch.
        ids = """SELECT ? UNION ALL SELECT a.id FROM messages a
               WHERE a.scope_id=? AND a.thread_id=? AND a.branch=? AND a.parent_id=?
               AND a.role='assistant' AND EXISTS (SELECT 1 FROM current_parent_edges x WHERE x.child_id=a.id) LIMIT ?"""
        args = (prior["id"], *target(q), prior["external_id"], limit + 1)
    return rows(
        db,
        f"""SELECT m.id,m.external_id,m.sent_at,m.precision,m.head,m.role,m.split_version,r.complete,
                   length(CAST(r.text AS BLOB)) AS size,
                   EXISTS(SELECT 1 FROM delivery_messages v WHERE v.id=m.id) AS permitted
            FROM messages m JOIN revisions r ON r.id=m.head
            WHERE m.id IN ({ids})
            ORDER BY m.role='assistant',m.sent_at,m.external_id""",
        args,
    )


def read(db: sqlite3.Connection, mid: str, triggers: tuple[str, ...]) -> Supplement:
    """Read up to two strictly earlier intact turns, nearest first, from the same branch."""
    if not triggers:
        return Supplement((), "insufficient")
    expires = monotonic() + MAX_SECONDS
    q = _current(db, mid)
    if (
        q["sent_at"] is None
        or q["precision"] not in ORDERED
        or not q["snapshot"]
        and val(
            db,
            """SELECT 1 FROM messages WHERE scope_id=? AND thread_id=? AND branch=? AND role='user'
                AND sent_at IS NULL
                UNION ALL SELECT 1 FROM messages WHERE scope_id=? AND thread_id=? AND branch=?
                    AND role='user' AND sent_at=? AND id<>? LIMIT 1""",
            (*target(q), *target(q), q["sent_at"], mid),
        )
    ):
        return Supplement(triggers, "ambiguous")
    candidates = _neighbours(db, q, before=True)
    if not candidates:
        return Supplement(triggers, "insufficient")
    turns = []
    total = used = 0
    link = q
    for n, prior in enumerate(candidates[:MAX_TURNS]):
        if monotonic() >= expires:
            return Supplement(triggers, "timeout")
        if (
            not prior["permitted"]
            or prior["precision"] not in ORDERED
            or n + 1 < len(candidates)
            and prior["sent_at"] == candidates[n + 1]["sent_at"]
        ):
            return Supplement(triggers, "ambiguous")
        meta = _turn(db, q, prior, MAX_MESSAGES - used)
        if (
            not meta
            or meta[0]["id"] != prior["id"]
            or any(not r["complete"] or not r["permitted"] for r in meta)
        ):
            return Supplement(triggers, "incomplete")
        if (link["parent_id"] and link["parent_id"] not in {r["external_id"] for r in meta}) or any(
            r["precision"] not in ORDERED
            or r["sent_at"] is None
            or not prior["sent_at"] <= r["sent_at"] < link["sent_at"]
            for r in meta
        ):
            return Supplement(triggers, "ambiguous")
        total += sum(r["size"] for r in meta)
        used += len(meta)
        if total > MAX_BYTES or used > MAX_MESSAGES:
            return Supplement(triggers, "over_budget")
        if monotonic() >= expires:
            return Supplement(triggers, "timeout")
        messages = [
            Message(
                ref=r["head"],
                role=r["role"],
                split_version=r["split_version"] if r["role"] == "user" else 1,
                text=val(db, "SELECT text FROM revisions WHERE id=?", (r["head"],)),
            )
            for r in meta
        ]
        turns.append(ContextTurn(messages[0], tuple(messages[1:])))
        if monotonic() >= expires:
            return Supplement(triggers, "timeout")
        # A single explicit standalone premise needs no further lookback.
        if (
            not knowledge.may_refer(messages[0].text)
            and knowledge.classify(messages[0].text) == "question"
        ):
            break
        link = prior
    return Supplement(triggers, "used", tuple(turns), total)


def resolve(
    question: Message, answers: tuple[Message, ...], result: Analysis, locale: str, local: Supplement
) -> Analysis:
    if not local.triggers:
        return result
    return knowledge.resolve_context(question, answers, result, history=local.history, locale=locale)


def _possible_reference(db: sqlite3.Connection, mid: str) -> bool:
    # This pass only considers the current turn. It never borrows more text from neighbours.
    for role, text in db.execute(
        """SELECT m.role,r.text FROM visible_messages m JOIN revisions r ON r.id=m.head WHERE m.id=?
          UNION ALL
          SELECT m.role,r.text FROM messages q JOIN turn_replies m ON m.scope_id=q.scope_id
             AND m.thread_id=q.thread_id AND m.branch=q.branch AND m.parent_id=q.external_id
          JOIN revisions r ON r.id=m.head WHERE q.id=? AND m.role='assistant'""",
        (mid, mid),
    ):
        if knowledge.may_refer(text) if role == "user" else CORRECTION.search(text):
            return True
    return False


def successors(db: sqlite3.Connection, mid: str) -> set[str]:
    """Reconcile previously processed references after out-of-order arrival or replacement."""
    q = _current(db, mid)
    result = set()
    if q["sent_at"] is not None:
        for item in _neighbours(db, q, before=False):
            if not item["permitted"]:
                break
            if _possible_reference(db, item["id"]):
                result.add(item["id"])
    # Late evidence or an earlier insert can push a cited premise out of the window.
    for (successor,) in db.execute(
        """WITH affected(id) AS (
               SELECT ? UNION ALL SELECT m.id FROM messages m WHERE
                   m.scope_id=? AND m.thread_id=? AND m.branch=? AND m.parent_id=?
                   AND m.role='assistant')
        SELECT DISTINCT source.id FROM affected
        CROSS JOIN revisions r ON r.message_id=affected.id CROSS JOIN evidence e ON e.revision_id=r.id
        CROSS JOIN versions v ON v.id=e.version_id CROSS JOIN revisions a ON a.id=v.anchor_id
        CROSS JOIN visible_messages source ON source.id=a.message_id
        WHERE source.id<>? AND source.scope_id=? AND source.thread_id=? AND (source.branch=? OR ?)
           AND source.role='user' AND source.sent_at>?""",
        (mid, *target(q), q["external_id"], mid, *target(q), q["snapshot"], q["sent_at"]),
    ):
        result.add(successor)
    return result


def hold(db: sqlite3.Connection, mid: str) -> None:
    """Suspend the targets of pending corrections in the same transaction as ingestion."""
    db.execute("DELETE FROM pending_checks WHERE message_id=?", (mid,))
    if not _possible_reference(db, mid):
        return
    q = _current(db, mid)
    for previous in _neighbours(db, q, before=True)[:MAX_TURNS]:
        if not previous["permitted"]:
            break
        db.execute("INSERT OR IGNORE INTO pending_checks VALUES (?,?)", (mid, previous["id"]))
        if (
            not _possible_reference(db, previous["id"])
            and val(db, "SELECT kind FROM messages WHERE id=?", (previous["id"],)) == "question"
        ):
            break


def ensure_current(db: sqlite3.Connection, mid: str, local: Supplement) -> None:
    if not local.triggers:
        return
    current = read(db, mid, local.triggers)
    if current.revisions() != local.revisions():
        raise Problem("stale", 409)
