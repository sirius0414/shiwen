"""Choose whole local turns among already authorized strong copies."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter
from sqlite3 import Connection

from .db import encode

# A duplicate question must never borrow an answer from another grant,
# conversation or branch. Rank the original local turns before deduplicating
# their answers. Explicit user decisions survive changes to arrival order.
_QUESTIONS = """
    SELECT q.mirror_key, q.id,
        q.manual<>'{}' OR EXISTS (
            SELECT 1 FROM parts p JOIN knowledge k ON k.id=p.knowledge_id
            LEFT JOIN versions v ON v.id=p.version_id
            WHERE p.message_id=q.id AND (k.pinned OR k.note<>'' OR k.preference<>'auto'
                OR v.manual OR v.status='confirmed'
                OR EXISTS(SELECT 1 FROM review_attempts r
                          WHERE r.knowledge_id=k.id AND r.grade IS NOT NULL))
        ) OR EXISTS(SELECT 1 FROM matches t WHERE t.current_id=q.id AND t.decision IS NOT NULL)
           OR EXISTS(SELECT 1 FROM separations x WHERE x.message_id=q.id) AS chosen,
        coalesce((
            SELECT min(CASE WHEN NOT r.complete THEN 0
                            WHEN q.sent_at>=s.first_at AND a.sent_at>=s.first_at
                                 AND a.precision IN ('message','turn') AND a.day IS NOT NULL THEN 2
                            ELSE 1 END)
            FROM permitted_messages a JOIN revisions r ON r.id=a.head
            WHERE a.scope_id=q.scope_id AND a.thread_id=q.thread_id AND a.branch=q.branch
                AND a.parent_id=q.external_id AND a.role='assistant'
                AND EXISTS (SELECT 1 FROM current_parent_edges e WHERE e.child_id=a.id AND e.parent_id=q.id)
                AND a.id NOT IN (SELECT value FROM json_each(?))
        ),0) AS ready
    FROM json_each(?) keys CROSS JOIN messages q ON q.mirror_key=keys.value
    CROSS JOIN permitted_messages pm ON pm.id=q.id CROSS JOIN scopes s ON s.id=q.scope_id
    WHERE q.role='user'
    ORDER BY q.mirror_key,q.rowid
"""

# Only let an answer follow the elected copy of its own strong question.
# An identical answer attached to an unrelated question is not evidence
# that those questions are the same. Keep the ordinary first-copy rule.
_ANSWERS = """
    SELECT a.mirror_key,a.id,q.id,q.mirror_key
    FROM json_each(?) keys CROSS JOIN messages a ON a.mirror_key=keys.value
    CROSS JOIN permitted_messages pm ON pm.id=a.id
    LEFT JOIN messages q ON q.scope_id=a.scope_id AND q.thread_id=a.thread_id
        AND q.branch=a.branch AND q.external_id=a.parent_id AND q.role='user'
        AND EXISTS (SELECT 1 FROM current_parent_edges e WHERE e.child_id=a.id AND e.parent_id=q.id)
    WHERE a.role='assistant'
    ORDER BY a.mirror_key,a.rowid
"""


def _elect(db: Connection, keys: str) -> None:
    db.execute(
        "DELETE FROM mirror_owners WHERE mirror_key IN (SELECT value FROM json_each(?))", (keys,)
    )
    # Most histories have one local copy. Revoking one of two sources also
    # leaves no choice to make. Do not inspect any of their review history.
    repeated = [
        row[0]
        for row in db.execute(
            """SELECT k.value FROM json_each(?) k WHERE EXISTS(
                SELECT 1 FROM permitted_messages m WHERE m.mirror_key=k.value LIMIT 1 OFFSET 1)""",
            (keys,),
        )
    ]
    if not repeated:
        return
    keys = encode(repeated)
    replies = []
    unrelated = []
    outside = set()
    for key, group in groupby(db.execute(_ANSWERS, (keys,)), itemgetter(0)):
        first, *others = group
        _, _, original, identity = first
        if original:
            unrelated.extend(mid for _, mid, _, parent in others if parent != identity)
        if original is None or identity is not None:
            replies.append((key, original, identity, others))
            if identity:
                outside.add(identity)
            outside.update(parent for _, _, _, parent in others if parent)

    questions = db.execute(_QUESTIONS, (encode(unrelated), keys))
    choices = []
    winners = {}
    for key, group in groupby(questions, itemgetter(0)):
        copies = list(group)
        preferred = max(copies, key=itemgetter(2, 3))
        winners[key] = preferred[1]
        if preferred[1] != copies[0][1]:
            choices.append((key, preferred[1]))
    # An affected question can point at an answer shared with another,
    # unaffected question group. Respect that group's existing election
    # without expanding a handover transitively through the entire library.
    outside.difference_update(winners)
    if outside:
        winners.update(
            db.execute(
                """SELECT q.mirror_key,q.id FROM json_each(?) keys
                   CROSS JOIN visible_messages q ON q.mirror_key=keys.value WHERE q.role='user'""",
                (encode(sorted(outside)),),
            )
        )
    for key, original, identity, others in replies:
        if original and winners.get(identity) == original:
            continue
        for _, mid, question, parent in others:
            if parent and (original is None or identity == parent) and winners.get(parent) == question:
                choices.append((key, mid))
                break
    db.executemany("INSERT INTO mirror_owners VALUES(?,?)", choices)


def _visible(
    db: Connection, keys: str, originals: str, toggled: str | None
) -> dict[str, tuple[str, str | None, str | None]]:
    return {
        m: (scope, parent, key)
        for m, scope, parent, key in db.execute(
            """SELECT m.id,m.scope_id,
                      CASE WHEN m.role='user' THEN m.id ELSE (
                         SELECT q.id FROM messages q WHERE q.scope_id=m.scope_id AND q.thread_id=m.thread_id
                           AND q.branch=m.branch AND q.role='user' AND q.external_id=m.parent_id
                      ) END,m.mirror_key FROM (
                 SELECT m.id FROM json_each(?) k CROSS JOIN messages m ON m.mirror_key=k.value
                   WHERE m.scope_id IS NOT ?
                 UNION ALL SELECT value FROM json_each(?)
               ) ids CROSS JOIN visible_messages m ON m.id=ids.id
               WHERE m.role IN ('user','assistant')""",
            (keys, toggled, originals),
        )
    }


@dataclass(frozen=True, slots=True)
class Selection:
    keys: str
    originals: str
    before: dict[str, tuple[str, str | None, str | None]]
    toggled: str | None = None

    def refresh(
        self,
        db: Connection,
        at: int,
        *,
        created: set[str] | None = None,
    ) -> set[str]:
        """Reconcile only final ownership. Intermediate batch revisions cannot cancel a live owner."""
        from . import maintenance

        if self.keys == "[]":
            return set()
        _elect(db, self.keys)
        after = _visible(db, self.keys, self.originals, self.toggled)
        previous = {key for _, _, key in self.before.values() if key}
        changes: dict[str, set[str]] = defaultdict(set)
        lost = set()
        for mid in self.before.keys() - after.keys():
            scope, parent, _ = self.before[mid]
            if parent is None:
                continue
            changes[scope].add(parent)
            lost.add(scope)
        for mid in after.keys() - self.before.keys():
            scope, parent, key = after[mid]
            if parent is None or (created and mid in created and key not in previous):
                continue
            changes[scope].add(parent)
        local = set()
        for sid, ids in changes.items():
            maintenance.restore_mirrors(db, sid, sorted(ids), at, can_hide=sid in lost)
            local.update(ids)
        return local


def _watch(
    db: Connection, groups: set[str], originals: set[str] | None = None, toggled: str | None = None
) -> Selection:
    if not groups:
        return Selection("[]", "[]", {})
    # An answer can precede its question. Its first parent may also belong
    # to a different question group, making that copy ineligible elsewhere.
    groups.update(
        row[0]
        for row in db.execute(
            """SELECT q.mirror_key FROM json_each(?) k CROSS JOIN messages a ON a.mirror_key=k.value
               CROSS JOIN messages q ON q.scope_id=a.scope_id AND q.thread_id=a.thread_id
                 AND q.branch=a.branch AND q.external_id=a.parent_id
               WHERE a.role='assistant' AND q.role='user' AND q.mirror_key IS NOT NULL""",
            (encode(sorted(groups)),),
        )
    )
    # A question handover can move an already recorded answer, even if no
    # answer was included in this batch or in the scope being switched.
    groups.update(
        row[0]
        for row in db.execute(
            """SELECT a.mirror_key FROM json_each(?) k CROSS JOIN messages q ON q.mirror_key=k.value
               CROSS JOIN messages a ON a.scope_id=q.scope_id AND a.thread_id=q.thread_id
                 AND a.branch=q.branch AND a.parent_id=q.external_id
               WHERE q.role='user' AND a.role='assistant' AND a.mirror_key IS NOT NULL""",
            (encode(sorted(groups)),),
        )
    )
    keys, prior = encode(sorted(groups)), encode(sorted(originals or ()))
    return Selection(keys, prior, _visible(db, keys, prior, toggled), toggled)


def for_batch(
    db: Connection, sid: str, incoming: Iterable[tuple[str, str, str, str | None, str | None]]
) -> Selection:
    """Remember both sides before a new identity or a late reply can reorder existing copies."""
    groups, originals = set(), set()
    for mid, old, new, parent, child in db.execute(
        """WITH batch AS (
                SELECT json_extract(value,'$[0]') AS thread,json_extract(value,'$[1]') AS branch,
                       json_extract(value,'$[2]') AS external,json_extract(value,'$[3]') AS parent,
                       json_extract(value,'$[4]') AS key FROM json_each(?)
           )
           SELECT m.id,m.mirror_key,b.key,q.mirror_key,a.mirror_key FROM batch b
           LEFT JOIN messages m ON m.scope_id=? AND m.thread_id=b.thread AND m.branch=b.branch
                AND m.external_id=b.external
           LEFT JOIN messages q ON q.scope_id=? AND q.thread_id=b.thread AND q.branch=b.branch
                AND q.external_id=b.parent AND q.role='user'
           LEFT JOIN messages a ON b.parent IS NULL AND a.scope_id=? AND a.thread_id=b.thread
                AND a.branch=b.branch AND a.parent_id=b.external AND a.role='assistant'
                AND a.mirror_key IS NOT NULL""",
        (encode(list(incoming)), sid, sid, sid),
    ):
        if old or new or parent or child:
            groups.update(k for k in (old, new, parent, child) if k)
            if mid:
                originals.add(mid)
    return _watch(db, groups, originals)


def for_scope(db: Connection, sid: str, *, toggle: bool) -> Selection:
    return _watch(
        db,
        {
            row[0]
            for row in db.execute(
                """SELECT m.mirror_key FROM messages m WHERE m.scope_id=? AND m.mirror_key IS NOT NULL
                   AND EXISTS(SELECT 1 FROM messages peer
                        WHERE peer.mirror_key=m.mirror_key AND peer.id<>m.id)""",
                (sid,),
            )
        },
        toggled=sid if toggle else None,
    )


def upgrade(db: Connection, at: int) -> None:
    """Resolve pre-existing copies once, in the schema upgrade transaction."""
    groups = {
        row[0]
        for row in db.execute(
            """SELECT mirror_key FROM messages WHERE mirror_key IS NOT NULL
               GROUP BY mirror_key HAVING count(*)>1"""
        )
    }
    _watch(db, groups).refresh(db, at)
