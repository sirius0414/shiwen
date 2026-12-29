"""Bind a child to its observed parent revision, never to arrival order."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from sqlite3 import Connection

from .contracts import Incoming, ParentVersion
from .db import Problem, encode

_Edge = tuple[str, str, str, str]


def parents(messages: list[Incoming], *, snapshot: bool) -> list[ParentVersion | None]:
    """Use explicit links across pages or one unambiguous in-batch observation.

    Infer only from the final, authorized batch. Neither a timestamp nor a
    matching revision number on a different message establishes a link.
    """
    versions: dict[_Edge, set[tuple[int, bool]]] = defaultdict(set)
    for item in messages:
        if item.role == "user":
            versions[item.thread_id, item.branch, item.role, item.message_id].add(
                (item.revision, item.complete)
            )
        elif snapshot and item.role == "assistant":
            # A direct follow-up names the reply node, not its own grandparent.
            versions[item.thread_id, "", item.role, item.message_id].add((item.revision, item.complete))
    links = []
    for item in messages:
        if item.role == "user" and not snapshot:
            if item.parent_version is not None:
                raise Problem("identity_conflict", 409)
            links.append(None)
            continue
        if item.parent_version or not item.parent_id:
            links.append(item.parent_version)
            continue
        role, branch = ("assistant", "") if item.role == "user" else ("user", item.branch)
        candidates = versions.get((item.thread_id, branch, role, item.parent_id))
        if candidates and len(candidates) == 1:
            ((revision, complete),) = candidates
            links.append(ParentVersion(revision=revision, complete=complete))
        else:
            links.append(None)
    return links


def record(db: Connection, pairs: Iterable[tuple[str, ParentVersion | None]]) -> None:
    for revision, parent in pairs:
        if not parent:
            continue
        db.execute(
            """INSERT OR IGNORE INTO revision_parents
                 (revision_id,parent_revision,parent_complete)
               SELECT r.id,?,? FROM revisions r JOIN messages m ON m.id=r.message_id
               WHERE r.id=? AND (m.role<>'user' OR m.parent_id IS NOT NULL)""",
            (parent.revision, parent.complete, revision),
        )


def active(
    db: Connection, sid: str, messages: list[Incoming], *, snapshot: bool
) -> dict[tuple[str, str], tuple[str, str]]:
    """Return only links that can change, indexed by child and parent message.

    A late parent *revision* can prove an existing reply even when neither
    head changes. Check both ends, including selected follow-up questions.
    """
    if not messages:
        return {}
    addresses = [(item.thread_id, item.branch, item.message_id) for item in messages]
    following = (
        """
        UNION ALL
        SELECT c.id FROM touched t CROSS JOIN messages c
          ON c.scope_id=t.scope_id AND c.thread_id=t.thread_id AND c.branch=t.external_id
            AND c.parent_id=t.external_id AND c.role='user'
        WHERE t.role='assistant'
    """
        if snapshot
        else ""
    )
    entries = db.execute(
        f"""WITH touched AS MATERIALIZED (
            SELECT c.id,c.scope_id,c.thread_id,c.branch,c.external_id,c.role
            FROM json_each(?) input CROSS JOIN messages c
            ON c.scope_id=? AND c.thread_id=json_extract(input.value,'$[0]')
                AND c.branch=json_extract(input.value,'$[1]')
                AND c.external_id=json_extract(input.value,'$[2]')
        ), targets(id) AS (
            SELECT id FROM touched WHERE role<>'tool'
            UNION ALL
            SELECT c.id FROM touched t CROSS JOIN messages c
              ON c.scope_id=t.scope_id AND c.thread_id=t.thread_id AND c.branch=t.branch
                AND c.parent_id=t.external_id AND c.role='assistant'
            WHERE t.role='user'
            {following}
        )
        SELECT child.id,p.parent_id,child.head,child.role
        FROM targets t CROSS JOIN messages child ON child.id=t.id
        CROSS JOIN current_parent_edges p ON p.child_id=t.id
        WHERE child.parent_id IS NOT NULL""",
        (encode(addresses), sid),
    )
    return {(cid, pid): (head, cid if role == "user" else pid) for cid, pid, head, role in entries}


def changed(
    before: dict[tuple[str, str], tuple[str, str]],
    after: dict[tuple[str, str], tuple[str, str]],
) -> set[str]:
    return {mid for _, (_, mid) in before.items() ^ after.items()}


def invalidate(db: Connection, mids: set[str], at: int) -> None:
    """Withdraw an unproven current answer, preserving its grades and quotes."""
    if not mids:
        return
    from . import learning, projection

    # The source relationship can change with neither the text nor the
    # destination version changing. Invalidate any previously cached summary.
    affected = encode(sorted(mids))
    # A message may match a query by the body of its former reply alone.
    # Refresh existing search rows in this transaction. Unindexed messages
    # still wait for their first projection in the worker.
    indexed = db.execute(
        """SELECT DISTINCT d.doc_id FROM json_each(?) ids CROSS JOIN search_documents d
             ON d.doc_type='message' AND d.doc_id=ids.value""",
        (affected,),
    ).fetchall()
    for (mid,) in indexed:
        projection.index_message(db, mid)
    db.execute(
        """DELETE FROM wiki_state WHERE scope_id IN (
        SELECT q.scope_id FROM json_each(?) ids CROSS JOIN messages q ON q.id=ids.value
        WHERE EXISTS (SELECT 1 FROM revisions r CROSS JOIN versions v ON v.anchor_id=r.id
                      WHERE r.message_id=q.id)
    )""",
        (affected,),
    )
    db.execute(
        """DELETE FROM wiki_facts WHERE version_id IN (
        SELECT v.id FROM json_each(?) ids CROSS JOIN messages q ON q.id=ids.value
        CROSS JOIN revisions r ON r.message_id=q.id
        CROSS JOIN versions v ON v.anchor_id=r.id
    )""",
        (affected,),
    )
    held = db.execute(
        """SELECT DISTINCT k.id,v.id FROM json_each(?) ids
           CROSS JOIN visible_messages q ON q.id=ids.value AND q.role='user'
           CROSS JOIN revisions r ON r.message_id=q.id
           CROSS JOIN versions v ON v.anchor_id=r.id
           CROSS JOIN knowledge k ON k.id=v.knowledge_id AND k.active_id=v.id
           WHERE v.status NOT IN ('stale','invalid','updated') AND EXISTS (
              SELECT 1 FROM detached_support x WHERE x.version_id=v.id
           )""",
        (affected,),
    ).fetchall()
    for kid, _ in held:
        learning.invalidate(db, at, knowledge_id=kid)
        projection.index_version(db, kid)


def reconcile(db: Connection, at: int, scope_id: str | None = None) -> None:
    """Repair ambiguous legacy links on upgrade or first authorization.

    These checks are local. Do not infer a revision from a device clock,
    issue another model request, or rewrite an existing review attempt.
    """
    from . import tasks

    scope = " AND q.scope_id=?" if scope_id is not None else ""
    affected = {
        mid
        for (mid,) in db.execute(
            f"""SELECT DISTINCT q.id FROM visible_messages q
                CROSS JOIN visible_messages a ON a.scope_id=q.scope_id AND a.thread_id=q.thread_id
                    AND a.branch=q.branch AND a.parent_id=q.external_id AND a.role='assistant'
                WHERE q.role='user' {scope} AND NOT EXISTS (
                    SELECT 1 FROM current_parent_edges p WHERE p.child_id=a.id AND p.parent_id=q.id
                ) AND NOT EXISTS (SELECT 1 FROM revision_parents b WHERE b.revision_id=a.head)""",
            (scope_id,) if scope_id is not None else (),
        )
    }
    # A different, unanswered occurrence can still reference a previously
    # approved version whose original question has since been rewritten.
    # Retain its decision and grades, but discard any cached current advice.
    displaced = {
        mid
        for (mid,) in db.execute(
            f"""SELECT DISTINCT q.id FROM visible_messages q
                CROSS JOIN revisions h ON h.message_id=q.id AND h.id<>q.head
                CROSS JOIN versions v ON v.anchor_id=h.id
                CROSS JOIN knowledge k ON k.id=v.knowledge_id AND k.active_id=v.id
                WHERE q.role='user' {scope} AND v.status IN ('pending','confirmed','review')
                  AND EXISTS(SELECT 1 FROM detached_support d WHERE d.version_id=v.id)""",
            (scope_id,) if scope_id is not None else (),
        )
    }
    invalidate(db, affected | displaced, at)
    for mid in sorted(affected):
        tasks.enqueue(db, mid, at, changed=True, manual=True)
