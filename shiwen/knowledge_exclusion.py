"""Carry an owner's exclusion across strong copies, never across similar questions."""

from __future__ import annotations

import re
from collections.abc import Iterator
from sqlite3 import Connection
from typing import NamedTuple

from .db import digest, encode, put, uid, val
from .knowledge import Candidate, Message, questions
from .knowledge.split_compat import counterparts
from .knowledge.text import part_key

_ENTRY = "mirror-entry:"
_VERSION = "mirror-version:"
_REVIEW = "mirror-review:"
_ORIGIN = "mirror-origin:"


class _Anchor(NamedTuple):
    prompt: str
    start: int
    end: int
    reply: str
    current: bool = True


def _keys(db: Connection, mid: str) -> set[str]:
    return {
        row[0]
        for row in db.execute(
            """SELECT mirror_key FROM messages WHERE id=? AND mirror_key IS NOT NULL
               UNION SELECT mirror_key FROM prior_mirrors WHERE message_id=?
               UNION SELECT mirror_key FROM restored_mirrors WHERE message_id=?""",
            (mid, mid, mid),
        )
    }


def _replies(db: Connection, candidate: Candidate) -> set[str]:
    support = {e.ref for e in candidate.evidence if e.usage == "support" and e.role == "assistant"}
    if len(support) != 1:
        return set()
    mid = val(db, "SELECT message_id FROM revisions WHERE id=?", (support.pop(),))
    return _keys(db, mid) if mid else set()


def _anchors(
    keys: set[str],
    replies: set[str],
    text: str,
    start: int,
    end: int,
    *,
    only_reply: bool,
    lookup: bool = False,
) -> Iterator[tuple[_Anchor, str]]:
    # Only expand when reading. Storing the enclosing prompt for a deleted
    # member would let a later lookup hide every other member of that prompt.
    if lookup:
        for other in counterparts(text, start, end):
            yield from _anchors(keys, replies, text, other.start, other.end, only_reply=only_reply)
    quote = text[start:end]
    if not quote:
        return
    ordinal = text.count(quote, 0, start)
    for strong in keys:
        anchor = digest(strong, quote, ordinal)
        if not only_reply:
            yield _Anchor(strong, start, end, ""), digest("occurrence", anchor)
        for reply in replies:
            yield _Anchor(strong, start, end, reply), digest("answer", anchor, reply)


def _tokens(
    db: Connection, mid: str, candidate: Candidate, *, slot: str = "", only_reply: bool = False
) -> Iterator[tuple[_Anchor, str]]:
    """Bind to the prompt's original occurrence, not a later user-edited title."""
    keys = _keys(db, mid)
    if not keys:
        return
    span = next(
        (
            e
            for e in candidate.evidence
            if e.role == "user"
            and e.usage in {"question", "correction"}
            and part_key(e) == candidate.part_id
        ),
        None,
    )
    text = (
        val(
            db,
            """SELECT r.text FROM revisions r CROSS JOIN visible_messages m ON m.id=r.message_id
               WHERE r.id=? AND m.id=?""",
            (span.ref, mid),
        )
        if span
        else None
    )
    if text is None and slot:
        # A repeated question that had no answer of its own may point at a
        # different question's version. Recover only its exact original span.
        owner = db.execute(
            "SELECT r.id,r.text,m.split_version FROM visible_messages m JOIN revisions r ON r.id=m.head WHERE m.id=?",
            (mid,),
        ).fetchone()
        if owner is None:
            return
        head, text, split = owner
        _, spans = questions(Message(ref=head, role="user", text=text, split_version=split))
        span = next((e for e in spans if part_key(e) == slot), None)
    if text is None or not span or not span.quote:
        return
    replies = _replies(db, candidate) if only_reply or not slot else set()
    current = (
        val(db, "SELECT mirror_key FROM messages WHERE id=? AND head=?", (mid, span.ref))
        if slot
        else None
    )
    for anchor, token in _anchors(
        keys, replies, text, span.start, span.end, only_reply=only_reply, lookup=not slot
    ):
        if slot and anchor.prompt != current:
            anchor = anchor._replace(current=False)
        yield anchor, token


def _active(db: Connection) -> bool:
    return bool(
        val(
            db,
            "SELECT 1 FROM exclusions WHERE knowledge_key<>'' AND knowledge_key GLOB 'mirror-entry:*'",
        )
    )


def excluded(db: Connection, message: dict, candidate: Candidate) -> bool:
    """Used before any local-scope fast path, even when the owner is disabled."""
    if not _active(db):
        return False
    for _, token in _tokens(db, message["id"], candidate):
        if val(
            db,
            """SELECT 1 FROM exclusions WHERE knowledge_key<>'' AND thread_id=''
                  AND knowledge_key GLOB ?""",
            (_ENTRY + token + ":*",),
        ):
            return True
    return False


def hidden(db: Connection, version_id: str | None) -> bool:
    return bool(
        version_id
        and val(
            db,
            """SELECT 1 FROM exclusions WHERE knowledge_key<>''
               AND knowledge_key>=? AND knowledge_key<?""",
            (_VERSION + version_id + ":", _VERSION + version_id + ";"),
        )
    )


def _owners(
    db: Connection, sid: str, key: str, kind: str
) -> Iterator[tuple[str, str, Candidate, bool]]:
    for mid, slot, source, owner_key, siblings in db.execute(
        """SELECT p.message_id,p.id,v.candidate,k.knowledge_key,EXISTS (
               SELECT 1 FROM parts s WHERE s.message_id=p.message_id
                 AND s.knowledge_id IS NOT NULL AND s.knowledge_id<>k.id
                 AND s.id GLOB 'claim_*' AND s.question=p.question)
           FROM rm_entry removed CROSS JOIN knowledge k ON k.id=removed.id
           CROSS JOIN parts p ON p.knowledge_id=k.id
           CROSS JOIN versions v ON v.id=coalesce(p.version_id,k.active_id)
           CROSS JOIN visible_messages own ON own.id=p.message_id AND own.scope_id=k.scope_id
           CROSS JOIN visible_versions shown ON shown.version_id=v.id
           WHERE removed.replacement IS NULL AND k.scope_id=?""",
        (sid,),
    ):
        if slot.startswith(("history_", "basis_")):
            continue
        marker = (
            "claim:" + slot.removeprefix("claim_")
            if kind == "claim"
            else digest("exclude", digest("separate", mid, slot))
            if kind == "part"
            else digest("exclude", owner_key)
        )
        if marker == key:
            yield mid, slot, Candidate.model_validate_json(source), bool(siblings or kind == "claim")


def _copies(db: Connection, anchors: set[_Anchor], tokens: set[str], *, removal: bool) -> Iterator[str]:
    # An inactive copy can already own a manually edited version or a grade.
    # Match its opaque mirror keys and offsets without reading its content.
    skip_planned = "v.id NOT IN (SELECT id FROM rm_version)" if removal else "1"
    for (vid,) in db.execute(
        f"""WITH wanted AS (
               SELECT json_extract(value,'$[0]') AS prompt,json_extract(value,'$[1]') AS start,
                      json_extract(value,'$[2]') AS end,json_extract(value,'$[3]') AS reply
               FROM json_each(?)
           )
           SELECT v.id FROM wanted c CROSS JOIN messages m ON m.mirror_key=c.prompt
           CROSS JOIN scopes s ON s.id=m.scope_id AND (NOT s.enabled OR m.sent_at<s.first_at)
           CROSS JOIN versions v ON v.anchor_id=m.head
           CROSS JOIN evidence e ON e.version_id=v.id AND e.revision_id=m.head
              AND e.start=c.start AND e.end=c.end AND e.usage IN ('question','correction')
           WHERE {skip_planned} AND (c.reply='' OR EXISTS (
               SELECT 1 FROM evidence support CROSS JOIN revisions ar ON ar.id=support.revision_id
               CROSS JOIN messages answer ON answer.id=ar.message_id AND answer.role='assistant'
               WHERE support.version_id=v.id AND support.usage='support' AND (
                   answer.mirror_key=c.reply
                   OR EXISTS (SELECT 1 FROM prior_mirrors p
                              WHERE p.message_id=answer.id AND p.mirror_key=c.reply)
                   OR EXISTS (SELECT 1 FROM restored_mirrors p
                              WHERE p.message_id=answer.id AND p.mirror_key=c.reply)
               )
           ))""",
        (encode(sorted(a for a in anchors if a.current)),),
    ):
        yield vid
    # A previous mirror key may refer to a different revision of the same
    # message. Equal offsets alone cannot prove which subquestion survived.
    mids = {
        row[0]
        for row in db.execute(
            """WITH keys AS (SELECT value FROM json_each(?))
               SELECT m.id FROM keys k CROSS JOIN messages m ON m.mirror_key=k.value
               UNION SELECT h.message_id FROM keys k CROSS JOIN prior_mirrors h ON h.mirror_key=k.value
               UNION SELECT h.message_id FROM keys k CROSS JOIN restored_mirrors h ON h.mirror_key=k.value""",
            (encode(sorted({a.prompt for a in anchors})),),
        )
    }
    for vid, token in _materialized(db, mids):
        if token in tokens and not (removal and val(db, "SELECT 1 FROM rm_version WHERE id=?", (vid,))):
            yield vid


def _refresh(db: Connection, versions: set[str], *, at: int | None = None) -> None:
    if not versions:
        return
    from . import learning, projection, tasks

    members = db.execute(
        """SELECT DISTINCT v.knowledge_id,k.scope_id,k.active_id FROM json_each(?) selected
           CROSS JOIN versions v ON v.id=selected.value CROSS JOIN knowledge k ON k.id=v.knowledge_id""",
        (encode(sorted(versions)),),
    ).fetchall()
    for sid in {row[1] for row in members}:
        db.execute("DELETE FROM wiki_state WHERE scope_id=?", (sid,))
    for vid in versions:
        if at is not None:
            learning.invalidate(db, at, version_id=vid)
    for kid, _, active in members:
        # One knowledge ID can represent several independent observations.
        # Disconnect only a hidden occurrence of an otherwise visible item.
        # A wholly hidden item's own attributions are essential for undo.
        inactive = hidden(db, active)
        occurrences = db.execute(
            """SELECT p.id,p.message_id,p.version_id,p.knowledge_id FROM versions v
               CROSS JOIN revisions r ON r.id=v.anchor_id
               CROSS JOIN parts p ON p.message_id=r.message_id AND p.version_id=v.id
               WHERE v.knowledge_id=?""",
            (kid,),
        ).fetchall()
        retry = set()
        for pid, mid, vid, owner in occurrences:
            blocked = hidden(db, vid)
            if blocked and owner and not inactive:
                db.execute("UPDATE parts SET knowledge_id=NULL WHERE id=?", (pid,))
            if not blocked and owner is None and vid in versions:
                db.execute("UPDATE parts SET knowledge_id=? WHERE id=?", (kid, pid))
            if (
                not blocked
                and at is not None
                and active in versions
                and val(
                    db,
                    """SELECT 1 FROM visible_messages m JOIN scopes s ON s.id=m.scope_id
                   WHERE m.id=? AND NOT s.paused""",
                    (mid,),
                )
            ):
                retry.add(mid)
        if at is not None:
            for mid in retry:
                tasks.enqueue(db, mid, at, force=True, manual=True)
        projection.index_version(db, kid)


def _materialized(db: Connection, mids: set[str]) -> Iterator[tuple[str, str]]:
    """Recheck just the newly identified turns, within the incoming scope's current grant."""
    for mid, text, vid, start, end in db.execute(
        """WITH changed AS (
               SELECT DISTINCT q.id FROM json_each(?) x CROSS JOIN messages m ON m.id=x.value
               CROSS JOIN permitted_messages q ON q.scope_id=m.scope_id AND q.thread_id=m.thread_id
                 AND q.branch=m.branch AND q.role='user' AND q.external_id=CASE
                     WHEN m.role='user' THEN m.external_id ELSE m.parent_id END
               CROSS JOIN scopes s ON s.id=q.scope_id AND q.sent_at>=s.first_at
               WHERE m.role IN ('user','assistant')
           )
           SELECT q.id,r.text,v.id,e.start,e.end FROM changed q
           CROSS JOIN revisions r ON r.message_id=q.id
           CROSS JOIN versions v ON v.anchor_id=r.id
           CROSS JOIN evidence e ON e.version_id=v.id AND e.revision_id=r.id
             AND e.usage IN ('question','correction')""",
        (encode(sorted(mids)),),
    ):
        keys = _keys(db, mid)
        if not keys:
            continue
        replies = {
            row[0]
            for row in db.execute(
                """SELECT m.id FROM evidence e CROSS JOIN revisions r ON r.id=e.revision_id
                   CROSS JOIN messages m ON m.id=r.message_id AND m.role='assistant'
                   WHERE e.version_id=? AND e.usage='support'""",
                (vid,),
            )
        }
        support = _keys(db, replies.pop()) if len(replies) == 1 else set()
        for _, token in _anchors(keys, support, text, start, end, only_reply=False, lookup=True):
            yield vid, token


def backfill(
    db: Connection, at: int, scope_id: str | None = None, *, mids: set[str] | None = None
) -> None:
    """Recover source bindings only when the current, authorized evidence proves them."""
    # Hex digests and claim keys share this index range. A collection with
    # only thread exclusions never needs to scan the unindexed receipt kind.
    if not val(
        db,
        """SELECT 1 FROM exclusions x CROSS JOIN exclusion_receipts r ON r.exclusion_id=x.id
        WHERE x.knowledge_key<>'' AND x.knowledge_key>='0' AND x.knowledge_key<'g' AND x.thread_id=''
        AND r.kind IN ('knowledge','part','claim')""",
    ):
        return
    from .mirror_backfill import proofs

    # Updating the text index may change temporary tables. Finish the evidence
    # cursor first and carry forward only opaque keys, never question bodies.
    bindings: dict[tuple[str, str], tuple[set[_Anchor], set[str]]] = {}
    for sid, receipt, strong, text, start, end, reply in proofs(db, scope_id, mids):
        anchors, tokens = bindings.setdefault((sid, receipt), (set(), set()))
        for anchor, token in _anchors(
            {strong}, {reply} if reply else set(), text, start, end, only_reply=bool(reply)
        ):
            anchors.add(anchor)
            tokens.add(token)
    for (sid, receipt), (anchors, tokens) in bindings.items():
        if any(
            not val(
                db,
                "SELECT 1 FROM exclusions WHERE scope_id=? AND thread_id='' AND knowledge_key=?",
                (sid, _ENTRY + token + ":" + receipt),
            )
            for token in tokens
        ):
            _install(db, sid, receipt, anchors, tokens, at, removal=False)
    if scope_id and _active(db):
        # Historical material could not be checked while this scope was
        # disabled. Inspect only turns that actually have older versions.
        revised = {
            r[0]
            for r in db.execute(
                """SELECT m.id FROM messages m WHERE m.scope_id=? AND m.role='user'
                   AND (EXISTS (SELECT 1 FROM messages peer WHERE peer.mirror_key=m.mirror_key
                                AND peer.split_version<>m.split_version AND peer.role='user')
                     OR EXISTS (SELECT 1 FROM prior_mirrors p WHERE p.mirror_key=m.mirror_key)
                     OR EXISTS (SELECT 1 FROM restored_mirrors p WHERE p.mirror_key=m.mirror_key AND p.message_id<>m.id)
                     OR (EXISTS(SELECT 1 FROM revisions r WHERE r.message_id=m.id AND r.id<>m.head)
                       AND (m.mirror_key IS NOT NULL OR EXISTS(SELECT 1 FROM prior_mirrors p WHERE p.message_id=m.id)
                        OR EXISTS(SELECT 1 FROM restored_mirrors r WHERE r.message_id=m.id))))""",
                (scope_id,),
            )
        }
        if revised:
            _protect(db, revised, at)


def on_identities(db: Connection, mids: set[str], at: int) -> None:
    """A previously weak copy can acquire a strong identity after it was indexed."""
    if not mids:
        return
    backfill(db, at, mids=mids)
    if not _active(db):
        return
    _protect(db, mids, at)


def _protect(db: Connection, mids: set[str], at: int) -> None:
    changes = set()
    for vid, token in _materialized(db, mids):
        prefix = _ENTRY + token + ":"
        for sid, key in db.execute(
            """SELECT scope_id, knowledge_key FROM exclusions WHERE knowledge_key<>''
               AND thread_id='' AND knowledge_key GLOB ?""",
            (prefix + "*",),
        ):
            changes.add((sid, vid, key.removeprefix(prefix)))
    affected = set()
    for sid, vid, receipt in changes:
        if db.execute(
            """INSERT INTO exclusions(id,scope_id,thread_id,knowledge_key) VALUES(?,?,'',?)
               ON CONFLICT(scope_id,thread_id,knowledge_key) DO NOTHING""",
            (uid(), sid, _VERSION + vid + ":" + receipt),
        ).rowcount:
            affected.add(vid)
    if affected:
        put(db, "export_epoch", uid())
        _refresh(db, affected, at=at)


def bind(db: Connection, sid: str, receipt_id: str, key: str, kind: str) -> None:
    """Install hidden dependants while the removal plan can still identify the originals."""
    from .mirror_backfill import split_origin

    anchors: set[_Anchor] = set()
    tokens: set[str] = set()
    origins: set[str] = set()
    for mid, slot, source, specific in _owners(db, sid, key, kind):
        matched = False
        for anchor, token in _tokens(db, mid, source, slot=slot, only_reply=specific):
            matched = True
            anchors.add(anchor)
            tokens.add(token)
        if not matched:
            # A newly supplied mirror ID may extend this rule only for the
            # very same source revisions. No plaintext or device ID is stored.
            prompt = next(
                (
                    e.ref
                    for e in source.evidence
                    if e.role == "user"
                    and e.usage in {"question", "correction"}
                    and part_key(e) == source.part_id
                ),
                "",
            )
            answers = {e.ref for e in source.evidence if e.usage == "support" and e.role == "assistant"}
            answer = answers.pop() if len(answers) == 1 else ""
            if specific and kind != "claim" and prompt and answer:
                # The retained side of a split has a regular public receipt.
                # Bind that receipt to one reply, never to the entire prompt.
                origins.add(split_origin(mid, prompt, answer, source.part_id))
            else:
                origins.add(digest(mid, prompt, answer))
    db.executemany(
        """INSERT INTO exclusions(id,scope_id,thread_id,knowledge_key) VALUES(?,?,'',?)
           ON CONFLICT(scope_id,thread_id,knowledge_key) DO NOTHING""",
        ((uid(), sid, _ORIGIN + origin + ":" + receipt_id) for origin in origins),
    )
    if not tokens:
        return
    at = val(db, "SELECT created_at FROM exclusion_receipts WHERE exclusion_id=?", (receipt_id,))
    _install(db, sid, receipt_id, anchors, tokens, at, removal=True)


def _install(
    db: Connection,
    sid: str,
    receipt_id: str,
    anchors: set[_Anchor],
    tokens: set[str],
    at: int,
    *,
    removal: bool,
) -> None:
    versions = set(_copies(db, anchors, tokens, removal=removal))
    if versions and not removal:
        put(db, "export_epoch", uid())
    db.executemany(
        """INSERT INTO exclusions(id,scope_id,thread_id,knowledge_key) VALUES(?,?,'',?)
           ON CONFLICT(scope_id,thread_id,knowledge_key) DO NOTHING""",
        (
            (uid(), sid, prefix + token + ":" + receipt_id)
            for prefix, items in ((_ENTRY, tokens), (_VERSION, versions))
            for token in items
        ),
    )
    _refresh(db, versions, at=at)


def review_remaining(db: Connection, message: dict, candidate: Candidate) -> None:
    """Reuse a dormant, unadjudicated pair instead of creating a second knowledge ID."""
    for vid, kid, prior, source in db.execute(
        """SELECT v.id,v.knowledge_id,k.active_id,v.candidate FROM versions v
           CROSS JOIN knowledge k ON k.id=v.knowledge_id AND k.scope_id=? AND NOT k.pinned
           CROSS JOIN visible_versions vv ON vv.version_id=v.id
           WHERE v.anchor_id=? AND NOT v.manual AND v.status='conflict' AND v.answer=?""",
        (message["scope_id"], message["head"], candidate.answer),
    ):
        recorded = Candidate.model_validate_json(source)
        if recorded.part_id != candidate.part_id or set(recorded.evidence) != set(candidate.evidence):
            continue
        others = [
            row[0]
            for row in db.execute(
                """SELECT id FROM versions WHERE knowledge_id=? AND id<>? AND status='conflict'""",
                (kid, vid),
            )
        ]
        if len(others) != 1 or prior not in (vid, others[0]):
            continue
        # Record only IDs. Undo restores the earlier choice unless the owner
        # has since adjudicated the survivor or the source has moved on.
        prefix = _VERSION + others[0] + ":"
        rules = db.execute(
            """SELECT scope_id,knowledge_key FROM exclusions WHERE knowledge_key<>''
               AND thread_id='' AND knowledge_key GLOB ?""",
            (prefix + "*",),
        ).fetchall()
        if not rules:
            continue
        db.executemany(
            """INSERT INTO exclusions(id,scope_id,thread_id,knowledge_key) VALUES(?,?,'',?)
               ON CONFLICT(scope_id,thread_id,knowledge_key) DO NOTHING""",
            (
                (uid(), sid, _REVIEW + vid + ":" + prior + ":" + key.removeprefix(prefix))
                for sid, key in rules
            ),
        )
        db.execute("UPDATE versions SET status='review' WHERE id=?", (vid,))
        db.execute("UPDATE knowledge SET active_id=? WHERE id=?", (vid, kid))
        return


def _undo_review(db: Connection, key: str, versions: set[str]) -> None:
    marker = re.fullmatch(r"mirror-review:([0-9a-f]{32}):([0-9a-f]{32}):[0-9a-f]{32}", key)
    if not marker or not versions:
        return
    vid, prior = marker.groups()
    if prior != vid and prior not in versions:
        return
    kid = val(
        db,
        """SELECT k.id FROM knowledge k JOIN versions v ON v.id=k.active_id
           JOIN versions previous ON previous.knowledge_id=k.id AND previous.id=?
           WHERE NOT k.pinned AND k.active_id=? AND NOT v.manual AND v.status='review'
             AND (previous.id=v.id OR previous.status='conflict')
             AND EXISTS(SELECT 1 FROM versions x WHERE x.knowledge_id=k.id AND x.status='conflict'
                        AND x.id IN (SELECT value FROM json_each(?)))
             AND NOT EXISTS(SELECT 1 FROM exclusions WHERE knowledge_key<>'' AND knowledge_key GLOB ?)""",
        (prior, vid, encode(sorted(versions)), _REVIEW + vid + ":*"),
    )
    if kid:
        db.execute("UPDATE versions SET status='conflict' WHERE id=?", (vid,))
        db.execute("UPDATE knowledge SET active_id=? WHERE id=?", (prior, kid))


def release(db: Connection, sid: str, receipt_id: str) -> None:
    """Removing one receipt never removes another owner's identical rule."""
    matches = db.execute(
        """SELECT id,knowledge_key FROM exclusions WHERE scope_id=? AND thread_id=''
           AND (knowledge_key GLOB 'mirror-entry:*' OR knowledge_key GLOB 'mirror-version:*'
             OR knowledge_key GLOB 'mirror-review:*' OR knowledge_key GLOB 'mirror-origin:*')
           AND substr(knowledge_key,-length(?))=?""",
        (sid, ":" + receipt_id, ":" + receipt_id),
    ).fetchall()
    versions = {
        key.removeprefix(_VERSION).rsplit(":", 1)[0] for _, key in matches if key.startswith(_VERSION)
    }
    db.executemany("DELETE FROM exclusions WHERE id=?", ((row[0],) for row in matches))
    for _, key in matches:
        if key.startswith(_REVIEW):
            _undo_review(db, key, versions)
    _refresh(db, versions)
