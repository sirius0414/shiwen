"""Live source changes for already authorized library views, independent of practice status."""

from __future__ import annotations

import json
from collections.abc import Iterable
from sqlite3 import Connection

from .db import encode

# The message alias is always m. A completed task, another generation or
# an embedding-only retry cannot put a previously learned answer on hold.
RULE_JOB = """EXISTS (
    SELECT 1 FROM jobs j WHERE j.message_id=m.id AND j.generation=m.generation
    AND j.kind='rules' AND j.state IN ('queued','running','retry_wait')
)"""


def knowledge_ids(db: Connection, scope_id: str | None = None) -> set[str]:
    """Read changed sources once per response, including adjacent corrections.

    A historical revision alone is not an update in progress. Start with the
    pending user turns, then follow their prior question attributions and any
    superseded citations used by other active entries. Completed historical
    choices and model-only retries stay outside this set.
    """
    clause = " AND m.scope_id=?" if scope_id is not None else ""
    params = (scope_id,) if scope_id is not None else ()
    return {
        row[0]
        for row in db.execute(
            f"""WITH waiting AS MATERIALIZED (
                SELECT m.rowid AS seq
                FROM messages m INDEXED BY source_pending
                CROSS JOIN visible_messages visible ON visible.id=m.id
                WHERE m.role='user' AND (m.dirty OR m.status='queued'){clause}
                  AND (m.dirty OR {RULE_JOB})
            ), questions AS (
                SELECT m.id,m.scope_id FROM waiting w CROSS JOIN messages m ON m.rowid=w.seq
                UNION ALL
                SELECT hold.prior_id,m.scope_id FROM waiting w CROSS JOIN messages m ON m.rowid=w.seq
                CROSS JOIN pending_checks hold ON hold.message_id=m.id
            ), sources AS (
                SELECT m.id,m.head,m.scope_id FROM waiting w CROSS JOIN messages m ON m.rowid=w.seq
                UNION ALL
                SELECT reply.id,reply.head,m.scope_id FROM waiting w CROSS JOIN messages m ON m.rowid=w.seq
                CROSS JOIN visible_messages reply ON reply.scope_id=m.scope_id
                    AND reply.thread_id=m.thread_id AND reply.branch=m.branch
                    AND reply.parent_id=m.external_id AND reply.role='assistant'
            )
            SELECT k.id FROM questions q CROSS JOIN parts p ON p.message_id=q.id
            CROSS JOIN knowledge k ON k.id=p.knowledge_id AND k.scope_id=q.scope_id
            UNION ALL
            SELECT k.id FROM sources s CROSS JOIN revisions r ON r.message_id=s.id AND r.id<>s.head
            CROSS JOIN evidence e ON e.revision_id=r.id
            CROSS JOIN versions v ON v.id=e.version_id
            CROSS JOIN knowledge k ON k.id=v.knowledge_id AND k.active_id=v.id AND k.scope_id=s.scope_id""",
            params,
        )
    }


# A large import should not allocate a set of every pending knowledge ID to
# answer a one-note request. Look up the same paths in the other direction
# for the authorized items on the requested page.
_TURN = f"""m.scope_id=k.scope_id AND m.role='user' AND (
    m.dirty OR m.status='queued' AND {RULE_JOB}
)"""
_AFFECTED = f"""(
    EXISTS (
        SELECT 1 FROM parts p CROSS JOIN visible_messages m ON m.id=p.message_id
        WHERE p.knowledge_id=k.id AND {_TURN}
    ) OR EXISTS (
        SELECT 1 FROM parts p CROSS JOIN pending_checks h ON h.prior_id=p.message_id
        CROSS JOIN visible_messages m ON m.id=h.message_id
        WHERE p.knowledge_id=k.id AND {_TURN}
    ) OR EXISTS (
        SELECT 1 FROM evidence e CROSS JOIN revisions r ON r.id=e.revision_id
        CROSS JOIN visible_messages origin ON origin.id=r.message_id AND origin.head<>r.id
        CROSS JOIN visible_messages m ON m.scope_id=origin.scope_id AND m.thread_id=origin.thread_id
             AND m.branch=origin.branch AND m.external_id=CASE WHEN origin.role='assistant'
                 THEN origin.parent_id ELSE origin.external_id END
        WHERE e.version_id=k.active_id AND origin.role IN ('user','assistant') AND {_TURN}
    )
)"""


# Above this many waiting turns, a short page is cheaper to check in reverse.
# Limit the topic probe too. A long mostly clean topic can otherwise scan
# every member when all the waiting turns belong to another topic.
_QUEUE_LIMIT = 512
_TOPIC_PROBE = 16


class SourceUpdates:
    """Look up pending changes for an already authorized page within this read transaction."""

    def __init__(self, db: Connection, scope_id: str | None = None, *, full: bool = False):
        self.db = db
        self.scope_id = scope_id
        scope = " AND scope_id=?" if scope_id is not None else ""
        args = (scope_id,) if scope_id is not None else ()
        dense = (
            not full
            and db.execute(
                f"""SELECT 1 FROM messages INDEXED BY source_pending
                WHERE role='user' AND (dirty OR status='queued'){scope} LIMIT 1 OFFSET ?""",
                (*args, _QUEUE_LIMIT),
            ).fetchone()
        )
        self.waiting = None if dense else knowledge_ids(db, scope_id)

    def entries(self, selected: Iterable[str]) -> set[str]:
        if self.waiting is not None:
            return self.waiting.intersection(selected) if self.waiting else set()
        members = set(selected)
        if not members:
            return set()
        if len(members) > _QUEUE_LIMIT:
            self.waiting = knowledge_ids(self.db, self.scope_id)
            return self.waiting.intersection(members)
        return {
            kid
            for (kid,) in self.db.execute(
                f"""SELECT k.id FROM json_each(?) ids CROSS JOIN knowledge k ON k.id=ids.value
                    WHERE (? IS NULL OR k.scope_id=?) AND {_AFFECTED}""",
                (encode(sorted(members)), self.scope_id, self.scope_id),
            )
        }

    def topics(self, pages: list[dict]) -> set[str]:
        if not pages or (self.waiting is not None and not self.waiting):
            return set()
        automatic = {p["id"] for p in pages if "knowledge_ids" not in p}
        explicit = {p["id"]: p["knowledge_ids"] for p in pages if "knowledge_ids" in p}
        if self.waiting is None:
            # Keep the probe bounded even for a directory of large topics.
            size = max(1, min(_TOPIC_PROBE, _QUEUE_LIMIT // len(pages)))
            sample = {tid: ids[: size + 1] for tid, ids in explicit.items()}
            if automatic:
                sample.update(
                    (tid, json.loads(members))
                    for tid, members in self.db.execute(
                        """SELECT page.value,(SELECT json_group_array(knowledge_id) FROM (
                             SELECT knowledge_id FROM wiki_members WHERE topic_id=page.value
                             ORDER BY position DESC,knowledge_id LIMIT ?))
                           FROM json_each(?) page""",
                        (size + 1, encode(sorted(automatic))),
                    )
                )
            hits = self.entries(kid for ids in sample.values() for kid in ids[:size])
            changed = {tid for tid, ids in sample.items() if not hits.isdisjoint(ids[:size])}
            if all(len(ids) <= size or tid in changed for tid, ids in sample.items()):
                return changed
            # Do not mistake a clean prefix for a clean article.
            self.waiting = knowledge_ids(self.db, self.scope_id)
        changed = {tid for tid, ids in explicit.items() if not self.waiting.isdisjoint(ids)}
        if automatic:
            changed.update(
                row[0]
                for row in self.db.execute(
                    """SELECT m.topic_id FROM json_each(?) ids CROSS JOIN wiki_members m
                       ON m.knowledge_id=ids.value""",
                    (encode(sorted(self.waiting)),),
                )
                if row[0] in automatic
            )
        return changed
