"""Follow only explicit user-to-answer edges in separately selected snapshots."""

from __future__ import annotations

from sqlite3 import Connection

from .db import encode, rows, val


def predecessors(db: Connection, question: dict, limit: int) -> list[dict]:
    """Resolve a unique reply and its exact question, without reading sibling text."""
    prior = []
    child = question
    for _ in range(limit):
        if not child["parent_id"] or child["branch"] != child["parent_id"]:
            break
        matches = rows(
            db,
            """SELECT q.id,q.external_id,q.branch,q.sent_at,q.precision,q.head,q.parent_id,
                     a.id AS via,
                     EXISTS(SELECT 1 FROM delivery_messages v WHERE v.id=q.id)
                     AND EXISTS(SELECT 1 FROM delivery_messages v WHERE v.id=a.id)
                     AND EXISTS(SELECT 1 FROM current_parent_edges e WHERE e.child_id=a.id AND e.parent_id=q.id)
                     AND EXISTS(SELECT 1 FROM current_parent_edges e WHERE e.child_id=? AND e.parent_id=a.id)
                        AS permitted
               FROM messages a LEFT JOIN messages q ON q.scope_id=a.scope_id
                  AND q.thread_id=a.thread_id AND q.branch=a.branch
                  AND q.external_id=a.parent_id AND q.role='user'
               WHERE a.scope_id=? AND a.thread_id=? AND a.external_id=? AND a.role='assistant'
               LIMIT 2""",
            (child["id"], question["scope_id"], question["thread_id"], child["parent_id"]),
        )
        if len(matches) != 1 or not matches[0]["id"] or matches[0]["branch"] == child["branch"]:
            break
        child = matches[0]
        prior.append(child)
        if not child["permitted"]:
            break
    return prior


def ambiguous_origins(db: Connection, replies: list[str]) -> set[str]:
    """Revisit the first path if another branch introduces the same reply ID.

    The new path may not yet have its question. Existing citations still need
    to be held immediately, including references beyond the normal fan-out.
    """
    if not replies:
        return set()
    return {
        row[0]
        for row in db.execute(
            """SELECT DISTINCT q.id FROM json_each(?) batch
               CROSS JOIN messages fresh ON fresh.id=batch.value
               CROSS JOIN messages a ON a.scope_id=fresh.scope_id AND a.thread_id=fresh.thread_id
                  AND a.external_id=fresh.external_id AND a.role='assistant' AND a.id<>fresh.id
               CROSS JOIN visible_messages q ON q.scope_id=a.scope_id AND q.thread_id=a.thread_id
                  AND q.branch=a.branch AND q.external_id=a.parent_id AND q.role='user'""",
            (encode(replies),),
        )
    }


def successors(db: Connection, question: dict, depth: int, limit: int) -> list[dict]:
    """Bound the local work caused by a missing or newly completed answer."""
    # The same parent can have multiple selected descendants. Only follow
    # the explicit edge, never a timestamp, when scheduling their rechecks.
    return rows(
        db,
        """WITH RECURSIVE chain(id,external_id,branch,n) AS (
              VALUES(?,?,?,0)
              UNION ALL
              SELECT m.id,m.external_id,m.branch,c.n+1
              FROM chain c JOIN messages a ON a.scope_id=? AND a.thread_id=?
                    AND a.branch=c.branch AND a.parent_id=c.external_id AND a.role='assistant'
              JOIN messages m ON m.scope_id=a.scope_id AND m.thread_id=a.thread_id
                    AND m.branch=a.external_id AND m.parent_id=a.external_id AND m.role='user'
              WHERE c.n<? AND EXISTS(SELECT 1 FROM delivery_messages v WHERE v.id=m.id)
                   AND EXISTS(SELECT 1 FROM delivery_messages v WHERE v.id=a.id)
              LIMIT ?
           )
           SELECT DISTINCT id,1 AS permitted FROM chain WHERE n>0 AND id<>?""",
        (
            question["id"],
            question["external_id"],
            question["branch"],
            question["scope_id"],
            question["thread_id"],
            depth,
            limit + 1,
            question["id"],
        ),
    )


_OUTSIDE_TURN = """
   FROM versions v JOIN revisions h ON h.id=v.anchor_id
   JOIN messages q ON q.id=h.message_id
   JOIN scopes s ON s.id=q.scope_id AND s.kind='snapshot' AND s.enabled
   JOIN evidence e ON e.version_id=v.id
   JOIN revisions r ON r.id=e.revision_id JOIN messages x ON x.id=r.message_id
   WHERE x.id<>q.id AND NOT (
      x.role='assistant' AND x.scope_id=q.scope_id AND x.thread_id=q.thread_id
      AND x.branch=q.branch AND x.parent_id IS q.external_id
   )"""


def unverified(db: Connection, vid: str) -> bool:
    """Current support must have a provable parent. Older quotes remain historical."""
    return bool(
        val(db, "SELECT 1 FROM detached_support WHERE version_id=?", (vid,))
    ) or _unverified_context(db, vid)


def _unverified_context(db: Connection, vid: str) -> bool:
    # Only a broken chain to an earlier turn can invalidate its context.
    # A missing direct reply has a reversible hold of its own.
    cited = rows(
        db,
        """SELECT DISTINCT q.id,q.scope_id,q.thread_id,q.parent_id,q.branch,x.id AS source"""
        + _OUTSIDE_TURN
        + " AND v.id=?",
        (vid,),
    )
    if not cited:
        return False
    allowed = set()
    for prior in predecessors(db, cited[0], 2):
        if not prior["permitted"]:
            break
        allowed.update((prior["id"], prior["via"]))
    return any(row["source"] not in allowed for row in cited)


def reconcile(
    db: Connection, at: int, *, scope_id: str | None = None, message_id: str | None = None
) -> None:
    """Hold old cross-branch inferences without deleting quotes or completed grades."""
    from . import learning, projection

    if not val(
        db,
        "SELECT 1 FROM scopes WHERE kind='snapshot' AND enabled AND (? IS NULL OR id=?) LIMIT 1",
        (scope_id, scope_id),
    ):
        return
    if message_id is None:
        # Older clients did not provide a certified parent. A pending check
        # based on a sibling's timestamp must not suspend its practice.
        db.execute(
            """DELETE FROM pending_checks WHERE message_id IN (
               SELECT q.id FROM pending_checks p JOIN messages q ON q.id=p.message_id
               JOIN scopes s ON s.id=q.scope_id AND s.kind='snapshot' AND s.enabled
               WHERE q.parent_id IS NULL AND (? IS NULL OR s.id=?))""",
            (scope_id, scope_id),
        )
    if message_id is not None:
        clause, args = " AND q.id=?", (message_id,)
    elif scope_id is not None:
        clause, args = " AND s.id=?", (scope_id,)
    else:
        clause, args = "", ()
    current = rows(
        db,
        "SELECT DISTINCT v.id,v.knowledge_id"
        + _OUTSIDE_TURN
        + clause
        + """ AND v.status NOT IN ('stale','invalid','updated')
              AND EXISTS(SELECT 1 FROM knowledge k WHERE k.id=v.knowledge_id AND k.active_id=v.id)""",
        args,
    )
    for version in current:
        if not _unverified_context(db, version["id"]):
            continue
        db.execute("UPDATE versions SET status='stale',reviewable=0 WHERE id=?", (version["id"],))
        learning.invalidate(db, at, knowledge_id=version["knowledge_id"])
        projection.index_version(db, version["knowledge_id"])
