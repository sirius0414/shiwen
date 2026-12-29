"""Reconcile historical conflicts attached to the right question but to a second topic."""

from __future__ import annotations

from sqlite3 import Connection

from . import (
    exclusions,
    knowledge_exclusion,
    learning,
    library,
    projection,
    retrieval,
    snapshot_context,
)
from .db import one, rows, update, val
from .knowledge import Candidate
from .knowledge.context import may_refer
from .knowledge.policy import subject_of
from .knowledge.text import identifier


def _unowned(db: Connection, kid: str, slot: str | None = None) -> bool:
    """Only retire generated versions. Keep annotations and all learning history."""
    return bool(
        val(
            db,
            """SELECT 1 FROM knowledge k JOIN versions v ON v.id=k.active_id
        WHERE k.id=? AND k.note='' AND NOT k.pinned AND k.preference='auto'
        AND NOT EXISTS (SELECT 1 FROM versions alt WHERE alt.knowledge_id=k.id AND (
            alt.manual OR (? IS NULL AND (alt.id<>v.id OR alt.supersedes IS NOT NULL))
            OR (? IS NOT NULL AND (alt.anchor_id<>v.anchor_id OR alt.status<>'conflict'))
            OR EXISTS (SELECT 1 FROM review_attempts r WHERE r.version_id=alt.id)
            OR EXISTS (SELECT 1 FROM review_cards c WHERE c.version_id=alt.id)))
        AND NOT EXISTS (SELECT 1 FROM parts p WHERE p.knowledge_id=k.id AND p.id IS NOT ?)
        AND NOT EXISTS (SELECT 1 FROM separations s WHERE s.knowledge_id=k.id OR s.original_id=k.id)
        AND NOT EXISTS (SELECT 1 FROM topic_items t WHERE t.knowledge_id=k.id)
        AND NOT EXISTS (SELECT 1 FROM gap_decisions d WHERE d.knowledge_id=k.id)
        AND NOT EXISTS (SELECT 1 FROM relations r WHERE r.from_id=k.id OR r.to_id=k.id)""",
            (kid, slot, slot, slot),
        )
    )


def _archive(db: Connection, kid: str, vid: str) -> None:
    # Preserve the detached record and its immutable evidence for history and export.
    db.execute("UPDATE versions SET status='updated',reviewable=0 WHERE knowledge_id=?", (kid,))
    update(db, "knowledge", kid, active_id="", subject="")
    retrieval.delete(db, vid, "version")


def _reattach(db: Connection, row: dict, claim: Candidate, at: int) -> None:
    binding = one(
        db,
        """SELECT k.id, k.active_id, v.status FROM parts p
        JOIN knowledge k ON k.id=p.knowledge_id JOIN versions v ON v.id=k.active_id
        WHERE p.message_id=? AND p.id=? AND p.question=? AND k.scope_id=? AND v.scope=?
        AND k.id<>? AND v.status IN ('confirmed','pending','review')
        AND NOT EXISTS (SELECT 1 FROM separations s WHERE s.message_id=p.message_id AND s.part_id=p.id)""",
        (row["mid"], claim.part_id, claim.question, row["sid"], claim.scope, row["kid"]),
    )
    if not binding:
        return
    kid, previous = binding["id"], binding["active_id"]
    learning.invalidate(db, at, knowledge_id=kid)
    update(db, "versions", previous, status="conflict")
    # An ambiguous or hidden source cannot supply new evidence or be retired.
    if (
        _unowned(db, row["kid"])
        and not knowledge_exclusion.hidden(db, previous)
        and not knowledge_exclusion.hidden(db, row["vid"])
        and val(db, "SELECT 1 FROM visible_versions WHERE version_id=?", (row["vid"],))
    ):
        vid = library.new_version(
            db, kid, row["anchor_id"], claim, at, status="conflict", previous=previous
        )
        update(db, "knowledge", kid, active_id=vid)
        _archive(db, row["kid"], row["vid"])
    projection.index_version(db, kid)


def _duplicates(db: Connection, row: dict, claim: Candidate) -> None:
    # Before any confirmation the detached duplicate was sometimes the earlier
    # answer. Only hide an exact duplicate without any independent user state.
    for old in rows(
        db,
        """SELECT v.id,v.knowledge_id,v.candidate FROM versions v
        JOIN knowledge k ON k.active_id=v.id AND k.id=v.knowledge_id
        WHERE v.anchor_id=? AND k.scope_id=? AND v.status='stale'
        AND v.scope=? AND v.answer=? AND v.question=? AND k.id<>?""",
        (row["anchor_id"], row["sid"], claim.scope, claim.answer, claim.question, row["kid"]),
    ):
        if not _unowned(db, old["knowledge_id"]) or knowledge_exclusion.hidden(db, old["id"]):
            continue
        prior = Candidate.model_validate_json(old["candidate"])
        if (
            claim.part_id == prior.part_id
            and set(claim.evidence) == set(prior.evidence)
            and library._same_claim(claim, prior)
        ):
            _archive(db, old["knowledge_id"], old["id"])


def _separate_repeat(db: Connection, kid: str, previous: str, outside: str, at: int) -> bool:
    """A later manual split cannot label a different unqualified occurrence."""
    owned = rows(
        db,
        """SELECT p.id,p.message_id,p.version_id FROM parts p
        JOIN visible_messages m ON m.id=p.message_id
        JOIN versions v ON v.id=p.version_id AND v.anchor_id=m.head AND v.knowledge_id=p.knowledge_id
        WHERE p.knowledge_id=? AND p.message_id<>? AND NOT v.manual
        AND p.id=json_extract(v.candidate,'$.part_id') ORDER BY m.sent_at,m.id""",
        (kid, outside),
    )
    if not owned:
        return False
    item = owned[0]
    active = item["version_id"]
    learning.invalidate(db, at, knowledge_id=kid)
    if active != previous:
        update(db, "versions", previous, status="updated")
    update(db, "versions", active, status="review")
    update(
        db,
        "knowledge",
        kid,
        active_id=active,
        pinned=1,
        knowledge_key=exclusions.pending_key(kid),
    )
    projection.index_version(db, kid)
    return True


def _hold_repeats(db: Connection, row: dict, claim: Candidate, at: int) -> None:
    """A prior occurrence may still be the answer to a second question.

    A shared revision and identical quoted evidence prove an earlier link.
    An automatic split may be reversed. Explicit decisions remain independent,
    and each score stays with its original claim and version.
    """
    if may_refer(claim.question) or knowledge_exclusion.hidden(db, row["vid"]):
        return
    sources = rows(
        db,
        """SELECT id,candidate FROM versions
        WHERE knowledge_id=? AND anchor_id=? AND question=? AND scope=? AND NOT manual
        AND status IN ('updated','conflict','confirmed','pending')""",
        (row["kid"], row["anchor_id"], claim.question, claim.scope),
    )
    direct = []
    for source in sources:
        if knowledge_exclusion.hidden(db, source["id"]):
            continue
        part = Candidate.model_validate_json(source["candidate"])
        if part.part_id == claim.part_id and any(
            e.role == "assistant" and e.usage == "support" for e in part.evidence
        ):
            direct.append(part)
    if len(direct) < 2 or not any(c.correction for c in direct):
        return
    subject = subject_of(claim.question)
    if not subject:
        return
    # Only correct the comparison index. Historical candidate bodies and
    # suppression keys must still identify the original versions.
    db.execute(
        "UPDATE knowledge SET subject=? WHERE id=? AND subject=?", (subject, row["kid"], claim.subject)
    )
    bindings = rows(
        db,
        """SELECT k.id,k.active_id,v.candidate,origin.candidate AS prior,
        origin.id AS prior_id FROM versions origin
        JOIN knowledge k ON k.id=origin.knowledge_id AND k.scope_id=? AND k.id<>?
        JOIN versions v ON v.id=k.active_id AND v.status IN ('pending','confirmed')
        WHERE origin.anchor_id=? AND origin.scope=? AND origin.question=?
        AND v.question=origin.question AND v.scope=origin.scope AND v.answer=origin.answer
        AND NOT EXISTS (SELECT 1 FROM separations s WHERE s.knowledge_id=k.id OR s.original_id=k.id)
        AND EXISTS (SELECT 1 FROM parts p WHERE p.knowledge_id=k.id)""",
        (row["sid"], row["kid"], row["anchor_id"], claim.scope, claim.question),
    )
    for binding in bindings:
        prior = Candidate.model_validate_json(binding["prior"])
        active = Candidate.model_validate_json(binding["candidate"])
        if (
            prior.part_id != claim.part_id
            or prior.subject != subject
            or not library._same_claim(prior, active)
            or knowledge_exclusion.hidden(db, binding["prior_id"])
            or not any(library._same_claim(prior, c) and library._adjudicated(prior, c) for c in direct)
        ):
            continue
        other = next((part for part in direct if not library._same_claim(prior, part)), None)
        if not other or val(
            db,
            """SELECT 1 FROM versions WHERE knowledge_id=? AND anchor_id=?
            AND scope=? AND question=? AND answer=?""",
            (binding["id"], row["anchor_id"], other.scope, other.question, other.answer),
        ):
            # The owner has already seen this alternative under this entry.
            continue
        if not val(
            db,
            """SELECT 1 FROM versions v JOIN visible_versions visible ON visible.version_id=v.id
            WHERE v.knowledge_id=? AND v.anchor_id=? AND v.scope=? AND v.question=? AND v.answer=?""",
            (row["kid"], row["anchor_id"], other.scope, other.question, other.answer),
        ):
            continue
        kid, previous = binding["id"], binding["active_id"]
        if val(db, "SELECT 1 FROM separations WHERE original_id=?", (row["kid"],)) and _separate_repeat(
            db, kid, previous, row["mid"], at
        ):
            continue
        learning.invalidate(db, at, knowledge_id=kid)
        update(db, "versions", previous, status="conflict")
        vid = library.new_version(
            db, kid, row["anchor_id"], other, at, status="conflict", previous=previous
        )
        update(db, "knowledge", kid, active_id=vid)
        projection.index_version(db, kid)
        if (
            len(bindings) == 1
            and len(direct) == len(sources) == 2
            and _unowned(db, row["kid"], claim.part_id)
        ):
            # The second topic was generated from this single occurrence. Put
            # its link back without transferring any grades or discarding evidence.
            cursor = db.execute(
                """UPDATE parts SET knowledge_id=?,version_id=?
                  WHERE id=? AND knowledge_id=? AND message_id=?""",
                (kid, binding["prior_id"], claim.part_id, row["kid"], row["mid"]),
            )
            if cursor.rowcount:
                _archive(db, row["kid"], row["vid"])


def reconcile(db: Connection, at: int, scope_id: str | None = None) -> None:
    """Reconcile enabled sources at upgrade or reauthorization, in the same transaction."""
    snapshot_context.reconcile(db, at, scope_id=scope_id)
    # Drive this scan from the active version of each scoped record. Joining
    # through every message first can visit each record once per question.
    disputed = rows(
        db,
        """SELECT k.id AS kid,k.scope_id AS sid,v.id AS vid,v.anchor_id,
        v.candidate,m.id AS mid,EXISTS(SELECT 1 FROM parts p WHERE p.knowledge_id=k.id) AS linked
        FROM scopes s CROSS JOIN knowledge k ON k.scope_id=s.id AND s.enabled
        CROSS JOIN versions v ON v.id=k.active_id AND v.knowledge_id=k.id
        CROSS JOIN revisions r ON r.id=v.anchor_id
        CROSS JOIN visible_messages m ON m.id=r.message_id AND m.head=v.anchor_id AND m.scope_id=k.scope_id
        AND m.role='user'
        WHERE (v.status='conflict' OR (v.status='confirmed' AND k.pinned)
            OR (v.status='pending' AND EXISTS(SELECT 1 FROM separations s WHERE s.original_id=k.id)))
        AND NOT v.manual AND (? IS NULL OR k.scope_id=?)
        AND json_extract(v.candidate, '$.subject') GLOB 'unresolved_*'""",
        (scope_id, scope_id),
    )
    for row in disputed:
        claim = Candidate.model_validate_json(row["candidate"])
        if claim.status != "conflict" or claim.subject != identifier("unresolved", claim.part_id):
            continue
        if row["linked"]:
            _duplicates(db, row, claim)
            _hold_repeats(db, row, claim, at)
        elif val(db, "SELECT status FROM versions WHERE id=?", (row["vid"],)) == "conflict":
            _reattach(db, row, claim, at)
