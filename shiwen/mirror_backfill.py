"""Prove source membership for an exclusion whose identity arrived late."""

from __future__ import annotations

from collections.abc import Iterator
from sqlite3 import Connection
from typing import NamedTuple

from .db import digest, encode, val
from .knowledge import Message, analyze_turn, questions
from .knowledge.compare import scenario_key
from .knowledge.text import identifier


class Proof(NamedTuple):
    sid: str
    receipt: str
    key: str
    text: str
    start: int
    end: int
    reply: str


def split_origin(mid: str, prompt: str, reply: str, slot: str) -> str:
    """Identify the original side of a split by its exact question and reply revisions."""
    return digest("split-reply", mid, prompt, reply, slot)


def _selected(scope: str | None, mids: set[str] | None) -> tuple[str, tuple]:
    if mids is not None:
        return (
            """SELECT DISTINCT q.mirror_key FROM json_each(?) ids
                  CROSS JOIN messages m ON m.id=ids.value
                  CROSS JOIN messages q ON q.scope_id=m.scope_id AND q.thread_id=m.thread_id
                    AND q.branch=m.branch AND q.role='user' AND q.external_id=CASE
                    WHEN m.role='user' THEN m.external_id ELSE m.parent_id END
                  WHERE m.role IN ('user','assistant') AND q.mirror_key IS NOT NULL""",
            (encode(sorted(mids)),),
        )
    if scope:
        return (
            """SELECT DISTINCT mirror_key FROM messages
                  WHERE scope_id=? AND role='user' AND mirror_key IS NOT NULL""",
            (scope,),
        )
    return (
        """SELECT DISTINCT q.mirror_key FROM (
               SELECT DISTINCT scope_id FROM exclusions
               WHERE thread_id='' AND knowledge_key NOT LIKE 'mirror%:%'
           ) x CROSS JOIN messages q ON q.scope_id=x.scope_id
           WHERE q.role='user' AND q.mirror_key IS NOT NULL""",
        (),
    )


def _legacy_pair(db: Connection, owner: str, answer: str, removed_at: int) -> bool:
    """An unlocated receipt cannot disambiguate another unbound turn in the same batch.

    If the candidate arrived in the removal second it could even be newer
    than the receipt. In that case an older source could also own it.
    """
    return bool(
        val(
            db,
            """SELECT 1 FROM messages o CROSS JOIN revisions a ON a.id=?
               WHERE o.id=? AND o.generation>0
                 AND NOT EXISTS(SELECT 1 FROM revisions r WHERE r.message_id=o.id AND r.id<>o.head)
                 AND NOT EXISTS(SELECT 1 FROM revisions r WHERE r.message_id=a.message_id AND r.id<>a.id)
                 AND NOT EXISTS (
                   SELECT 1 FROM messages other INDEXED BY received_by_role
                   WHERE other.role='user' AND other.received_at BETWEEN
                     CASE WHEN o.received_at=? THEN 0 ELSE o.received_at END AND o.received_at
                     AND other.scope_id=o.scope_id AND other.id<>o.id AND other.generation>0
                     AND other.kind='question' AND NOT EXISTS(
                       SELECT 1 FROM parts p WHERE p.message_id=other.id AND p.knowledge_id IS NOT NULL)
                     AND EXISTS(SELECT 1 FROM messages b WHERE b.scope_id=other.scope_id
                       AND b.thread_id=other.thread_id AND b.branch=other.branch
                       AND b.parent_id=other.external_id AND b.role='assistant')
                 )""",
            (answer, owner, removed_at),
        )
    )


def _receipt(
    db: Connection, sid: str, key: str, kind: str, seen: int, owner: str, head: str, reply: str
) -> str | None:
    match = db.execute(
        """SELECT x.id,r.created_at,EXISTS(SELECT 1 FROM exclusions marker WHERE marker.scope_id=x.scope_id
                    AND marker.thread_id='' AND marker.knowledge_key='mirror-origin:'||?||':'||x.id)
           FROM exclusions x CROSS JOIN exclusion_receipts r ON r.exclusion_id=x.id
           WHERE x.scope_id=? AND x.thread_id='' AND x.knowledge_key=? AND r.kind=? AND r.created_at>=?""",
        (digest(owner, head, reply), sid, key, kind, seen),
    ).fetchone()
    if not match:
        return None
    receipt, removed_at, located = match
    if located:
        return receipt
    if val(
        db,
        """SELECT 1 FROM exclusions WHERE scope_id=? AND thread_id=''
           AND (knowledge_key GLOB 'mirror-entry:*:'||? OR knowledge_key GLOB 'mirror-origin:*:'||?)""",
        (sid, receipt, receipt),
    ):
        return None
    # Old claim and part digests already include the local message ID.
    if kind == "knowledge" and not _legacy_pair(db, owner, reply, removed_at):
        return None
    return receipt


def _claims(db: Connection, selected: str, params: tuple) -> Iterator[Proof]:
    """An answer-specific receipt encodes both local message IDs and the precise prompt occurrence."""
    for sid, owner, strong, reply, key, seen, head, text, origin_head, reply_head, split in db.execute(
        f"""WITH selected AS ({selected})
           SELECT o.scope_id,o.id,o.mirror_key,a.id,a.mirror_key,max(o.received_at,a.received_at),q.head,r.text,
                  o.head,a.head,o.split_version
           FROM selected x CROSS JOIN messages o ON o.mirror_key=x.mirror_key
           CROSS JOIN permitted_messages q ON q.mirror_key=o.mirror_key AND q.id<>o.id
           CROSS JOIN scopes s ON s.id=q.scope_id AND q.sent_at>=s.first_at
           CROSS JOIN revisions r ON r.id=q.head AND r.complete
           CROSS JOIN messages a ON a.scope_id=o.scope_id AND a.thread_id=o.thread_id
             AND a.branch=o.branch AND a.parent_id=o.external_id AND a.role='assistant'
           WHERE o.role='user' AND q.role='user' AND a.mirror_key IS NOT NULL
             AND (EXISTS (SELECT 1 FROM exclusions ex WHERE ex.scope_id=o.scope_id
                          AND ex.thread_id='' AND ex.knowledge_key GLOB 'claim:*')
                OR (EXISTS (SELECT 1 FROM exclusions ex WHERE ex.scope_id=o.scope_id
                           AND ex.thread_id='' AND ex.knowledge_key GLOB 'mirror-origin:*')
                  AND EXISTS (SELECT 1 FROM messages other WHERE other.scope_id=o.scope_id
                      AND other.thread_id=o.thread_id AND other.branch=o.branch AND other.role='assistant'
                      AND other.parent_id=o.external_id AND other.id<>a.id)))
             AND EXISTS (SELECT 1 FROM permitted_messages b WHERE b.mirror_key=a.mirror_key
                          AND b.role='assistant' AND b.scope_id=q.scope_id AND b.sent_at>=s.first_at
                          AND b.thread_id=q.thread_id AND b.branch=q.branch AND b.parent_id=q.external_id)
        """,
        params,
    ):
        _, spans = questions(Message(ref=head, role="user", text=text, split_version=split))
        for span in spans:
            ordinal = text.count(span.quote, 0, span.start)
            marker = "claim:" + digest(owner, span.quote, ordinal, reply)
            if receipt := _receipt(db, sid, marker, "claim", seen, owner, origin_head, reply_head):
                yield Proof(sid, receipt, strong, text, span.start, span.end, key)
            slot = identifier("part", origin_head, span.start, span.end)
            origin = split_origin(owner, origin_head, reply_head, slot)
            for (receipt,) in db.execute(
                """SELECT x.id FROM exclusions m
                   CROSS JOIN exclusions x ON x.id=substr(m.knowledge_key,-32)
                     AND x.scope_id=m.scope_id AND x.thread_id=''
                   CROSS JOIN exclusion_receipts r ON r.exclusion_id=x.id
                   WHERE m.scope_id=? AND m.thread_id='' AND m.knowledge_key GLOB ?
                     AND r.kind IN ('knowledge','part') AND r.created_at>=?""",
                (sid, "mirror-origin:" + origin + ":*", seen),
            ):
                yield Proof(sid, receipt, strong, text, span.start, span.end, key)


def proofs(db: Connection, scope: str | None, mids: set[str] | None) -> Iterator[Proof]:
    selected, params = _selected(scope, mids)
    if any(
        val(db, "SELECT 1 FROM exclusions WHERE knowledge_key<>'' AND knowledge_key GLOB ?", (pattern,))
        for pattern in ("claim:*", "mirror-origin:*")
    ):
        yield from _claims(db, selected, params)
    for owner, sid, strong, head, seen, reader, rhead, text, split in db.execute(
        f"""WITH selected AS ({selected})
           SELECT o.id,o.scope_id,o.mirror_key,o.head,o.received_at,q.id,r.id,r.text,o.split_version
           FROM selected x CROSS JOIN messages o ON o.mirror_key=x.mirror_key
           CROSS JOIN permitted_messages q ON q.mirror_key=o.mirror_key AND q.id<>o.id
           CROSS JOIN scopes s ON s.id=q.scope_id AND q.sent_at>=s.first_at
           CROSS JOIN revisions r ON r.id=q.head AND r.complete
           WHERE o.role='user' AND q.role='user' AND o.manual='{{}}' AND o.kind='question'
             AND EXISTS (SELECT 1 FROM exclusions ex JOIN exclusion_receipts rec ON rec.exclusion_id=ex.id
                        WHERE ex.scope_id=o.scope_id AND ex.thread_id='' AND rec.created_at>=o.received_at)
             AND NOT EXISTS(SELECT 1 FROM separations d WHERE d.message_id=o.id)
             AND NOT EXISTS(SELECT 1 FROM parts p WHERE p.message_id=o.id AND p.knowledge_id IS NOT NULL)
           """,
        params,
    ):
        replies = db.execute(
            """SELECT a.head,a.received_at,rr.id,rr.text FROM messages o
               CROSS JOIN messages a ON a.scope_id=o.scope_id AND a.thread_id=o.thread_id
                 AND a.branch=o.branch AND a.parent_id=o.external_id AND a.role='assistant'
               CROSS JOIN permitted_messages q ON q.id=?
               CROSS JOIN permitted_messages b ON b.scope_id=q.scope_id AND b.thread_id=q.thread_id
                 AND b.branch=q.branch AND b.parent_id=q.external_id AND b.role='assistant'
                 AND b.mirror_key=a.mirror_key
               CROSS JOIN scopes s ON s.id=b.scope_id AND b.sent_at>=s.first_at
               CROSS JOIN revisions rr ON rr.id=b.head AND rr.complete WHERE o.id=?
                 AND NOT EXISTS(SELECT 1 FROM messages other WHERE other.scope_id=o.scope_id
                   AND other.thread_id=o.thread_id AND other.branch=o.branch AND other.role='assistant'
                   AND other.parent_id=o.external_id AND other.id<>a.id)
                 AND NOT EXISTS(SELECT 1 FROM messages other WHERE other.scope_id=q.scope_id
                   AND other.thread_id=q.thread_id AND other.branch=q.branch AND other.role='assistant'
                   AND other.parent_id=q.external_id AND other.id<>b.id)
               LIMIT 2""",
            (reader, owner),
        ).fetchall()
        if len(replies) != 1:
            continue
        reply_head, stamp, answer, body = replies[0]
        analysis = analyze_turn(
            Message(ref=rhead, role="user", text=text, split_version=split),
            [Message(ref=answer, role="assistant", text=body)],
        )
        if len(analysis.parts) != 1:
            continue
        part = analysis.parts[0]
        ask = next((e for e in part.evidence if e.usage == "question" and e.ref == rhead), None)
        if not ask or not any(e.usage == "support" and e.ref == answer for e in part.evidence):
            continue
        keys = dict.fromkeys((part.knowledge_key, scenario_key(part)))
        for kind, key in (
            *(("knowledge", digest("exclude", k)) for k in keys),
            (
                "part",
                digest(
                    "exclude", digest("separate", owner, identifier("part", head, ask.start, ask.end))
                ),
            ),
        ):
            receipt = _receipt(db, sid, key, kind, max(seen, stamp), owner, head, reply_head)
            if receipt:
                yield Proof(sid, receipt, strong, text, ask.start, ask.end, "")
