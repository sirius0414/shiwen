"""Atomic application of proposals, separate from source ingestion and grades."""

from __future__ import annotations

import json
import re
from sqlite3 import Connection

from . import (
    context,
    exclusions,
    knowledge_exclusion,
    learning,
    practice_upgrade,
    projection,
    prompt_context,
    retrieval,
    snapshot_context,
)
from .db import Problem, digest, insert, one, rows, uid, update, val
from .knowledge import Analysis, Candidate, Message, compare, questions
from .knowledge.alignment import question_reply
from .knowledge.compare import prompt_conditions, scenario_key
from .knowledge.text import clean_list_prefix, part_key
from .privacy import redact

_EXTRA_ATTRIBUTIONS = ("claim_", "history_", "basis_")


def _evidence(
    db: Connection, question: dict, parts: tuple[Candidate, ...], local: context.Supplement | None
) -> None:
    """Only this turn and previously authorized premises can support a new proposal."""
    allowed = {
        r["id"]: r
        for r in rows(
            db,
            """SELECT r.id,r.text,m.role FROM visible_messages m JOIN revisions r ON r.id=m.head
        WHERE m.id IN (SELECT ? UNION ALL SELECT a.id FROM turn_replies a
           WHERE a.scope_id=? AND a.thread_id=? AND a.branch=? AND a.parent_id=? AND a.role='assistant')""",
            (question["id"], *context.target(question), question["external_id"]),
        )
    }
    if local and local.triggers:
        context.ensure_current(db, question["id"], local)
        for turn in local.history:
            for m in (turn.question, *turn.answers):
                allowed[m.ref] = {"text": m.text, "role": m.role, "historical": True}
    for candidate in parts:
        if not any(e.ref == question["head"] for e in candidate.evidence):
            raise Problem("missing_evidence", 409)
        for evidence in candidate.evidence:
            record = allowed.get(evidence.ref)
            if (
                not record
                or record["role"] != evidence.role
                or not evidence.quote
                or (record.get("historical") and evidence.usage == "support")
                or not 0 <= evidence.start < evidence.end <= len(record["text"])
                or record["text"][evidence.start : evidence.end] != evidence.quote
            ):
                raise Problem("stale_evidence", 409)


def _status(candidate: Candidate) -> str:
    return {
        "missing": "missing",
        "incomplete": "review",
        "uncertain": "review",
        "conflict": "conflict",
        "reference": "pending",
        "ready": "pending",
    }[candidate.status]


def new_version(
    db: Connection,
    kid: str,
    anchor_id: str,
    candidate: Candidate,
    at: int,
    *,
    status: str | None = None,
    previous: str | None = None,
    manual: bool = False,
) -> str:
    identifier = uid()
    insert(
        db,
        "versions",
        id=identifier,
        knowledge_id=kid,
        anchor_id=anchor_id,
        question=candidate.question,
        answer=candidate.answer,
        scope=candidate.scope,
        domain=candidate.domain,
        scene=candidate.scene,
        hint=candidate.hint,
        conditions="\n".join(candidate.conditions),
        exceptions="\n".join(candidate.exceptions),
        reason=candidate.reason,
        status=status or _status(candidate),
        reviewable=candidate.reviewable,
        candidate=candidate.model_dump_json(),
        created_at=at,
        manual=manual,
        supersedes=previous,
    )
    db.executemany(
        "INSERT OR IGNORE INTO evidence VALUES(?,?,?,?,?)",
        [(identifier, e.ref, e.start, e.end, e.usage) for e in candidate.evidence],
    )
    if not manual:
        practice_upgrade.hold_old_split(db, kid, identifier, anchor_id)
    return identifier


def _activate(db: Connection, kid: str, vid: str, at: int, *, pin: bool = False) -> None:
    old = one(db, "SELECT * FROM knowledge WHERE id=?", (kid,), required=True)
    if old["active_id"] and old["active_id"] != vid:
        learning.invalidate(db, at, knowledge_id=kid)
        retrieval.delete(db, old["active_id"], "version")
        # A historical answer can be chosen again during conflict resolution.
        db.execute(
            "UPDATE practice_checks SET waiting=1 WHERE version_id=? AND NOT waiting",
            (old["active_id"],),
        )
    update(db, "knowledge", kid, active_id=vid, pinned=int(pin or old["pinned"]))


def _same_claim(first: Candidate, second: Candidate) -> bool:
    return (first.answer, first.conditions, first.exceptions, first.scope) == (
        second.answer,
        second.conditions,
        second.exceptions,
        second.scope,
    )


def _adjudicated(previous: Candidate, proposal: Candidate) -> bool:
    """A different order or a missing explanation does not change the cited claim."""
    if previous.part_id != proposal.part_id:
        return False
    before, after = set(previous.evidence), set(proposal.evidence)
    return after <= before and all(item.usage == "reason" for item in before - after)


def _renewed(db: Connection, vid: str, old: Candidate, proposal: Candidate) -> Candidate | None:
    """Carry a ruling across revision numbers only if every cited source is unchanged."""
    # Some sources confirm completion with an unchanged final payload.
    # Permit that flag transition only for the same reply revision, after
    # rechecking the entire claim and every cited byte.
    completion = (
        old.status == "incomplete"
        and proposal.status == "ready"
        and proposal.reviewable
        and not proposal.correction
        and _same_claim(old, proposal)
        and old.question == proposal.question
        and old.reason == proposal.reason
    )
    refs = dict(
        db.execute(
            """SELECT r.id,m.head FROM evidence e JOIN revisions r ON r.id=e.revision_id
               JOIN visible_messages m ON m.id=r.message_id JOIN revisions h ON h.id=m.head
               WHERE e.version_id=? AND r.text=h.text AND (r.complete=h.complete OR
                     (? AND m.role='assistant' AND h.complete AND r.revision=h.revision))""",
            (vid, completion),
        )
    )
    if not all(e.ref in refs for e in old.evidence):
        return None
    remapped = old.model_copy(
        update={
            "part_id": proposal.part_id,
            "evidence": tuple(e.model_copy(update={"ref": refs[e.ref]}) for e in old.evidence),
        }
    )
    if completion:
        return proposal if set(remapped.evidence) == set(proposal.evidence) else None
    return remapped if _adjudicated(remapped, proposal) else None


def _reparsed_question(old: Candidate, new: Candidate) -> bool:
    """Only the same reply can repair a question previously mistaken for evidence."""
    if (
        old.correction
        or new.correction
        or old.status in {"conflict", "incomplete", "missing"}
        or new.status in {"conflict", "incomplete", "missing"}
        or (old.part_id, old.question, old.scope) != (new.part_id, new.question, new.scope)
    ):
        return False
    before, after = ([e for e in item.evidence if e.usage == "support"] for item in (old, new))
    if len(before) != 1 or len(after) != 1:
        return False
    a, b = before[0], after[0]
    if a.ref != b.ref or a.role != "assistant" or b.role != "assistant" or b.quote != new.answer:
        return False
    was_inquiry = question_reply(old.question, clean_list_prefix(a.quote))
    prior, current = set(old.evidence) - {a}, set(new.evidence) - {b}
    if not current <= prior:
        return False
    # A discarded qualifier must itself be an inquiry or part of that
    # inquiry. Never discard a real exception or silently change its source.
    for e in prior - current:
        if (
            e.ref != a.ref
            or e.usage not in {"condition", "exception", "reason"}
            or not (
                question_reply(old.question, e.quote)
                or was_inquiry
                and a.start <= e.start
                and e.end <= a.end
            )
        ):
            return False
    if a == b:
        return prior != current
    if was_inquiry and (a.end <= b.start or b.end <= a.start):
        return not question_reply(new.question, b.quote)
    if new.origin != "rules":
        return False
    # Rejoining a title previously cut exactly at the question mark.
    if b.start <= a.start and a.end <= b.end:
        return (
            a.start == b.start
            and a.quote.endswith(("?", "？"))
            or a.end == b.end
            and b.quote[a.start - b.start - 1] in "?？"
        ) and a.quote == b.quote[a.start - b.start : a.end - b.start]
    return False


def _historical(db: Connection, vid: str) -> bool:
    return bool(
        val(
            db,
            """SELECT 1 FROM evidence e JOIN revisions r ON r.id=e.revision_id
               JOIN messages m ON m.id=r.message_id WHERE e.version_id=? AND m.head<>r.id""",
            (vid,),
        )
    )


def _contested(db: Connection, record: dict, claim: Candidate) -> bool:
    """An exact repeat of either disputed assertion cannot start a fresh exercise."""
    ruled = record["pinned"] and record["status"] == "confirmed"
    if not claim.answer or (record["status"] != "conflict" and not ruled):
        return False
    return any(
        _same_claim(Candidate.model_validate_json(row["candidate"]), claim)
        and not knowledge_exclusion.hidden(db, row["id"])
        for row in rows(
            db,
            """SELECT id,candidate FROM versions WHERE knowledge_id=?
               AND (status='conflict' OR (? AND status IN ('updated','confirmed')))
               AND question=? AND answer=? AND scope=?""",
            (record["id"], bool(ruled), claim.question, claim.answer, claim.scope),
        )
    )


def _known(
    db: Connection, sid: str, candidate: Candidate, old_part: dict | None
) -> tuple[dict | None, bool]:
    matches = rows(
        db,
        """SELECT k.*,v.candidate,v.anchor_id,v.status,v.manual FROM knowledge k
        JOIN versions v ON v.id=k.active_id WHERE k.scope_id=? AND (k.knowledge_key=? OR k.subject=? OR k.id=?)
        AND NOT EXISTS(SELECT 1 FROM separations x WHERE x.knowledge_id=k.id)
        ORDER BY k.id=? DESC,k.created_at,k.id""",
        (
            sid,
            candidate.knowledge_key,
            candidate.subject,
            old_part and old_part["knowledge_id"],
            old_part and old_part["knowledge_id"],
        ),
    )
    for record in matches:
        if record["status"] == "stale" and snapshot_context.unverified(db, record["active_id"]):
            continue
        if knowledge_exclusion.hidden(db, record["active_id"]):
            # An independent occurrence may have identical wording, but
            # cannot be attached to another source's suppressed version.
            continue
        old = Candidate.model_validate_json(record["candidate"])
        same_occurrence = old_part and old_part["knowledge_id"] == record["id"]
        if prompt_conditions(old) != prompt_conditions(candidate):
            if not same_occurrence or old_part["version_id"] != record["active_id"]:
                # A different setup is an independent question, even if this
                # answer is missing or the other scenario has an open dispute.
                continue
            if record["status"] in {
                "pending",
                "review",
                "confirmed",
            } and prompt_context.adds_only_setup(old, candidate):
                # The same quoted answer acquired its previously missing
                # premise. An owner's decision still takes precedence.
                return record, False
        # A correction may leave the topic unresolved. That cannot detach one
        # side of a conflict from the exact same authorized question span.
        if (
            candidate.status == "conflict"
            and old_part
            and old_part["knowledge_id"] == record["id"]
            and old_part["id"] == candidate.part_id
            and old_part["question"] == candidate.question
            and old.scope == candidate.scope
        ):
            return record, bool(old.answer and candidate.answer and not _same_claim(old, candidate))
        if old_part and old_part["knowledge_id"] == record["id"] and record["pinned"]:
            if _adjudicated(old, candidate):
                return record, False
            if record["manual"] and old.subject == candidate.subject and old.scope != candidate.scope:
                return record, True
        if (
            old.status in {"incomplete", "missing"}
            and old.subject == candidate.subject
            and (
                old.scope == candidate.scope
                or (
                    old_part and old.scope == "unspecified" and old_part["knowledge_id"] == record["id"]
                )
            )
        ):
            return record, False
        if _contested(db, record, candidate):
            return record, False
        relation = compare(old, candidate, locale=candidate.locale)
        if relation.reuse:
            return record, relation.freeze
        # A changed answer to the same question deserves review even when semantic comparison abstains.
        if (
            old_part
            and old_part["knowledge_id"] == record["id"]
            and old.scope == candidate.scope
            and old.subject == candidate.subject
            and candidate.answer
            and old.answer
        ):
            return record, True
    return None, False


def _refine(db: Connection, record: dict, old: Candidate, proposal: Candidate, at: int) -> None:
    # Metadata is mutable. The reviewed claim, evidence and past prompts are immutable.
    status = record["status"]
    if proposal.status == "conflict":
        status = "conflict"
    elif status == "pending" and proposal.status in {"uncertain", "incomplete"}:
        status = "review"
    reviewable = old.reviewable and proposal.reviewable and status == "pending"
    if status != record["status"] or (old.reviewable and not reviewable):
        learning.invalidate(db, at, knowledge_id=record["id"])
    fields = {
        field: getattr(proposal, field) for field in ("topic", "domain", "scene", "aliases", "hint")
    }
    if status == "conflict":
        fields["status"] = "conflict"
    elif status == "review":
        fields["status"] = "uncertain"
    adapted = old.model_copy(update={**fields, "origin": "model", "reviewable": reviewable})
    if adapted != old or status != record["status"]:
        update(
            db,
            "versions",
            record["active_id"],
            domain=adapted.domain,
            scene=adapted.scene,
            hint=adapted.hint,
            status=status,
            reviewable=reviewable,
            candidate=adapted.model_dump_json(),
        )


def _recheck_reference(
    db: Connection, record: dict, old: Candidate, proposal: Candidate, at: int
) -> None:
    """Reassess the exercise, without changing its evidence or any grade."""
    if (
        record["status"] == "pending"
        and not record["pinned"]
        and not record["manual"]
        and old.reviewable
        and not proposal.reviewable
        and question_reply(proposal.question, proposal.answer)
    ):
        vid = record["active_id"]
        update(db, "versions", vid, status="review", reviewable=False)
        learning.invalidate(db, at, version_id=vid)
        projection.index_version(db, record["id"])
        return
    if (
        record["status"] != "pending"
        or record["pinned"]
        or record["manual"]
        or old.origin != "rules"
        or old.status != "reference"
        or old.reviewable
        or old.correction
        or proposal.status != "ready"
        or not proposal.reviewable
    ):
        return
    # Do not promote any changed text, attributions, qualifications, model
    # judgments or review holds. A new hint is allowed for the same prompt.
    promoted = old.model_copy(update={"status": "ready", "reviewable": True, "hint": proposal.hint})
    if promoted == proposal:
        update(
            db,
            "versions",
            record["active_id"],
            reviewable=True,
            hint=proposal.hint,
            candidate=promoted.model_dump_json(),
        )


def _assignments(
    db: Connection, message: dict, existing: dict, proposed: list[tuple]
) -> dict[str, dict]:
    """A changed span may inherit a manual separation only through a unique correspondence."""
    related = rows(
        db,
        """SELECT x.id AS split_id,x.part_id,k.*,v.candidate,v.anchor_id,v.status,v.manual,
                  v.scope,coalesce(base.question,v.question) AS separated_question
            FROM separations x JOIN knowledge k ON k.id=x.knowledge_id
            JOIN versions v ON v.id=k.active_id LEFT JOIN versions base ON base.id=x.created_version_id
            WHERE x.message_id=?""",
        (message["id"],),
    )
    if not related:
        return {}
    current = {key: text for key, text, part in proposed if part}
    result = {}
    for chosen in related:
        span = chosen["part_id"]
        if span in current:
            result[span] = chosen
            continue
        if span.startswith(_EXTRA_ATTRIBUTIONS):
            # Same-question answers are bound by their own source, never by
            # text alone. A missing answer is not a choice of its sibling.
            continue
        if chosen["anchor_id"] == message["head"]:
            continue
        target = chosen["separated_question"]
        candidates = [key for key, text in current.items() if text == target]
        if not candidates:
            continue
        old = [
            r
            for r in existing.values()
            if r["question"] == target and not r["id"].startswith(_EXTRA_ATTRIBUTIONS)
        ]
        if len(candidates) != 1 or len(old) != 1 or old[0]["knowledge_id"] != chosen["id"]:
            raise Problem("split_changed", 409)
        [key] = candidates
        if key in result or key in existing:
            raise Problem("split_changed", 409)
        result[key] = chosen
        update(db, "separations", chosen["split_id"], part_id=key)
    return result


def _ambiguous(db: Connection, sid: str, candidate: Candidate) -> bool:
    # Repeating the original environment also repeats the unresolved distinction.
    return bool(
        val(
            db,
            """SELECT 1 FROM knowledge k CROSS JOIN separations x ON x.knowledge_id=k.id
           LEFT JOIN versions v ON v.id=x.prior_version_id
           WHERE k.scope_id=? AND (k.subject=? OR v.question=?) AND (?='unspecified' OR ?=v.scope)""",
            (sid, candidate.subject, candidate.question, candidate.scope, candidate.scope),
        )
    )


def _refresh_snapshot_context(
    db: Connection, message: dict, kid: str, candidate: Candidate, at: int
) -> str | None:
    """Keep a single occurrence when only its provable parent context changes."""
    if not candidate.answer or candidate.status == "conflict" or candidate.correction:
        return None
    old = one(
        db,
        """SELECT k.knowledge_key,k.active_id,k.pinned,v.candidate,v.anchor_id,v.status
           FROM knowledge k JOIN versions v ON v.id=k.active_id
           JOIN revisions r ON r.id=v.anchor_id
           WHERE k.id=? AND r.message_id=? AND v.question=? AND v.status NOT IN ('invalid','conflict')
             AND NOT EXISTS(SELECT 1 FROM parts p WHERE p.knowledge_id=k.id AND p.message_id<>r.message_id)
             AND NOT EXISTS(SELECT 1 FROM separations s WHERE s.original_id=k.id OR s.knowledge_id=k.id)""",
        (kid, message["id"], candidate.question),
    )
    if not old or knowledge_exclusion.hidden(db, old["active_id"]):
        return None
    prior = Candidate.model_validate_json(old["candidate"])
    if not _same_claim(prior, candidate):
        return None
    before = {e.ref for e in prior.evidence if e.usage == "context" and e.ref != old["anchor_id"]}
    after = {e.ref for e in candidate.evidence if e.usage == "context" and e.ref != message["head"]}
    if before == after or (
        before and after and _renewed(db, old["active_id"], prior, candidate) is not None
    ):
        return None
    # Neither losing evidence nor regaining it confers a previous human ruling.
    # Keep earlier citations and scores on their original immutable version.
    previous = old["active_id"]
    if old["status"] != "stale":
        update(db, "versions", previous, status="updated")
    vid = new_version(db, kid, message["head"], candidate, at, status="review", previous=previous)
    key = candidate.knowledge_key
    if old["pinned"] and exclusions.unassigned_key(db, kid, old["knowledge_key"]):
        key = old["knowledge_key"]
    update(db, "knowledge", kid, subject=candidate.subject, knowledge_key=key)
    _activate(db, kid, vid, at)
    return vid


def _relink_reply(db: Connection, message: dict, part: dict, claim: Candidate, at: int) -> str | None:
    """Keep one occurrence and its study history as direct proof disappears or returns."""
    if not part["version_id"] or part["question"] != claim.question:
        return None
    current = one(
        db,
        """SELECT k.id,k.active_id,v.status,v.supersedes
           FROM knowledge k JOIN versions v ON v.id=k.active_id
           WHERE k.id=? AND v.id=? AND v.anchor_id=? AND v.question=?
             AND v.status IN ('pending','confirmed','review','missing')
             AND NOT EXISTS (SELECT 1 FROM parts p WHERE p.knowledge_id=k.id AND p.message_id<>?)
             AND NOT EXISTS (SELECT 1 FROM separations s WHERE s.original_id=k.id OR s.knowledge_id=k.id)""",
        (part["knowledge_id"], part["version_id"], message["head"], claim.question, message["id"]),
    )
    if not current or (claim.answer and current["status"] != "missing"):
        return None
    if knowledge_exclusion.hidden(db, part["version_id"]):
        return None
    kid, active = current["id"], current["active_id"]
    if not claim.answer:
        if current["status"] == "missing" or not val(
            db, "SELECT 1 FROM detached_support WHERE version_id=?", (active,)
        ):
            return None
        vid = new_version(db, kid, message["head"], claim, at, previous=active)
    else:
        if not current["supersedes"]:
            return None
        # Compare the new claim to the last actual answer, whether or not
        # the worker ran while the direct link was missing. The gap carries
        # no decision and must not mask a changed or contradictory answer.
        previous = val(
            db,
            """SELECT v.id FROM versions v JOIN visible_versions x ON x.version_id=v.id
               WHERE v.id=? AND v.knowledge_id=? AND v.anchor_id=?
                 AND v.status IN ('pending','confirmed','review')""",
            (current["supersedes"], kid, message["head"]),
        )
        if not previous:
            return None
        update(db, "versions", active, status="updated")
        _activate(db, kid, previous, at)
        part["version_id"] = previous
        return None
    _activate(db, kid, vid, at)
    return vid


def _bind(
    db: Connection, message: dict, candidate: Candidate, at: int, assigned: dict | None
) -> tuple[str | None, str | None]:
    sid = message["scope_id"]
    mid = message["id"]
    if candidate.reviewable and not prompt_context.available(candidate):
        candidate = candidate.model_copy(update={"reviewable": False, "status": "reference"})
    if assigned:
        candidate = candidate.model_copy(
            update={"scope": assigned["scope"], "knowledge_key": assigned["knowledge_key"]}
        )
    elif (qualified := scenario_key(candidate)) != candidate.knowledge_key:
        candidate = candidate.model_copy(update={"knowledge_key": qualified})
    key = assigned["part_id"] if assigned else candidate.part_id
    old_part = one(db, "SELECT * FROM parts WHERE id=? AND message_id=?", (key, mid))
    if not old_part:
        # A source edit changes the span id, even if the question stays identical.
        occurrences = rows(
            db,
            """SELECT * FROM parts WHERE message_id=? AND question=?
               AND id NOT GLOB 'claim_*' AND id NOT GLOB 'history_*'
               AND id NOT GLOB 'basis_*' LIMIT 2""",
            (mid, candidate.question),
        )
        if len(occurrences) == 1:
            old_part = occurrences[0]
    separate_key = digest("unresolved-attribution", mid, candidate.part_id)
    if not assigned and old_part and old_part["knowledge_id"]:
        retained = val(
            db, "SELECT knowledge_key FROM knowledge WHERE id=? AND pinned", (old_part["knowledge_id"],)
        )
        if (
            retained
            and retained != candidate.knowledge_key
            and exclusions.unassigned_key(db, old_part["knowledge_id"], retained)
        ):
            candidate = candidate.model_copy(update={"knowledge_key": retained})
    if exclusions.excluded(db, message, candidate):
        return None, None
    if not assigned and old_part and old_part["knowledge_id"]:
        restored = _relink_reply(db, message, old_part, candidate, at)
        if restored:
            return old_part["knowledge_id"], restored
        if message.get("snapshot"):
            refreshed = _refresh_snapshot_context(db, message, old_part["knowledge_id"], candidate, at)
            if refreshed:
                return old_part["knowledge_id"], refreshed
    ambiguous = False
    if assigned:
        previous = Candidate.model_validate_json(assigned["candidate"])
        match = assigned
        freeze = bool(previous.answer and candidate.answer and not _same_claim(previous, candidate))
    elif not (old_part and old_part["knowledge_id"]) and _ambiguous(db, sid, candidate):
        ambiguous = True
        match, freeze = None, False
        candidate = candidate.model_copy(
            update={
                "knowledge_key": separate_key,
                "status": "uncertain"
                if candidate.status in {"ready", "reference"}
                else candidate.status,
                "reviewable": False,
            }
        )
    else:
        match, freeze = _known(db, sid, candidate, old_part)
    if not match:
        kid = uid()
        insert(
            db,
            "knowledge",
            id=kid,
            scope_id=sid,
            active_id="",
            created_at=at,
            knowledge_key=candidate.knowledge_key,
            subject=candidate.subject,
        )
        vid = new_version(db, kid, message["head"], candidate, at)
        _activate(db, kid, vid, at, pin=ambiguous)
        return kid, vid
    kid, active = match["id"], match["active_id"]
    old = Candidate.model_validate_json(match["candidate"])
    if (
        not assigned
        and not freeze
        and not match["manual"]
        and match["anchor_id"] == message["head"]
        and prompt_context.adds_only_setup(old, candidate)
    ):
        if match["pinned"] and match["status"] == "confirmed" and prompt_context.missing(db, active):
            # Confirmation belongs to the original wording. Keep that version
            # intact, and ask for review of the newly qualified exercise.
            vid = new_version(db, kid, message["head"], candidate, at, status="review", previous=active)
            _activate(db, kid, vid, at)
            if match["knowledge_key"] == old.knowledge_key:
                update(db, "knowledge", kid, knowledge_key=candidate.knowledge_key)
            return kid, vid
        if (
            not match["pinned"]
            and match["knowledge_key"] == old.knowledge_key
            and old.knowledge_key != candidate.knowledge_key
        ):
            update(db, "knowledge", kid, knowledge_key=candidate.knowledge_key)
    if not candidate.answer:
        return kid, active
    history = rows(
        db,
        """SELECT id,candidate FROM versions
        WHERE knowledge_id=? AND anchor_id=? ORDER BY rowid DESC""",
        (kid, message["head"]),
    )
    stale = _historical(db, active) or bool(
        val(db, "SELECT 1 FROM detached_support WHERE version_id=?", (active,))
    )
    if (
        not stale
        and not assigned
        and old_part
        and old_part["knowledge_id"] == kid
        and match["anchor_id"] == message["head"]
        and match["status"] in {"pending", "review", "confirmed"}
        and (
            match["manual"] or any(e.usage == "support" and e.quote == old.answer for e in old.evidence)
        )
        and _reparsed_question(old, candidate)
    ):
        if match["pinned"] or match["manual"] or match["status"] == "confirmed":
            return kid, active
        if _same_claim(old, candidate) and question_reply(candidate.question, candidate.answer):
            _recheck_reference(db, match, old, candidate, at)
            return kid, active
        freeze = False
    completed = (
        old.status == "incomplete"
        and not match["pinned"]
        and match["status"] == "review"
        and candidate.status in {"ready", "reference"}
    )
    for v in history:
        prior = Candidate.model_validate_json(v["candidate"])
        if completed and prior.status == "incomplete":
            continue
        if set(prior.evidence) == set(candidate.evidence) or (
            match["pinned"] and _adjudicated(prior, candidate)
        ):
            if _same_claim(prior, candidate):
                if (
                    v["id"] == active
                    and candidate.origin == "model"
                    and not match["pinned"]
                    and match["status"] in {"pending", "review", "conflict"}
                ):
                    _refine(db, match, prior, candidate, at)
                elif v["id"] == active and not stale and candidate.origin == "rules":
                    _recheck_reference(db, match, prior, candidate, at)
                return kid, v["id"]
            if match["pinned"]:
                # Re-extraction of evidence already adjudicated by the owner.
                return kid, active
    if (
        match["pinned"]
        and match["status"] in {"confirmed", "review", "pending"}
        and old_part
        and old_part["knowledge_id"] == kid
        and old_part["version_id"]
        and old_part["version_id"] != active
        and candidate.status != "conflict"
    ):
        # A secondary occurrence owns its own evidence. Renewing it without
        # a text change cannot replace the owner's ruling on another occurrence.
        other = one(
            db,
            """SELECT v.candidate FROM versions v JOIN revisions r ON r.id=v.anchor_id
                       JOIN revisions a ON a.id=? AND a.message_id<>r.message_id
                       WHERE v.id=? AND v.knowledge_id=? AND r.message_id=? AND v.status='updated'""",
            (match["anchor_id"], old_part["version_id"], kid, mid),
        )
        if other and not knowledge_exclusion.hidden(db, old_part["version_id"]):
            prior = Candidate.model_validate_json(other["candidate"])
            linked = _renewed(db, old_part["version_id"], prior, candidate)
            if linked and _same_claim(linked, candidate):
                version = new_version(
                    db,
                    kid,
                    message["head"],
                    linked,
                    at,
                    status="updated",
                    previous=old_part["version_id"],
                )
                return kid, version
    if (
        stale
        and match["pinned"]
        and match["status"] in {"pending", "confirmed", "review"}
        and old_part
        and old_part["knowledge_id"] == kid
        and (renewed := _renewed(db, active, old, candidate))
    ):
        # Keep old evidence and attempts immutable. The current version must
        # point at the new heads before it can participate in practice again.
        update(db, "versions", active, status="updated")
        vid = new_version(
            db,
            kid,
            message["head"],
            renewed,
            at,
            status=match["status"],
            previous=active,
            manual=bool(match["manual"]),
        )
        practice_upgrade.inherit(db, active, vid)
        _activate(db, kid, vid, at)
        return kid, vid
    if (
        not stale
        and not freeze
        and not completed
        and candidate.status != "conflict"
        and (_same_claim(old, candidate) or _contested(db, match, candidate))
    ):
        if match["anchor_id"] != message["head"]:
            alternate = new_version(db, kid, message["head"], candidate, at, status="updated")
            return kid, alternate
        return kid, active
    if match["pinned"] and old.answer and (old_part or stale) and not _same_claim(old, candidate):
        freeze = True
    if old.answer and candidate.status in {"incomplete", "missing"}:
        return kid, active
    conflict = bool(
        freeze or (old.answer and candidate.status == "conflict") or match["status"] == "conflict"
    )
    if conflict:
        update(db, "versions", active, status="conflict")
        status = "conflict"
    elif (stale or completed) and _same_claim(old, candidate):
        # A provisional hold on a truncated source ends once the complete
        # passage has been checked. A manual ruling remains the owner's.
        if match["status"] == "confirmed":
            # Identical extracted text is not a renewed citation. Only
            # _renewed above can transfer a prior decision to new heads.
            status = "review"
        else:
            status = _status(candidate) if completed else match["status"]
            update(db, "versions", active, status="updated")
    elif match["pinned"] and old.answer:
        # The curator can add evidence, but cannot replace a user's version.
        return kid, active
    else:
        update(db, "versions", active, status="updated")
        status = _status(candidate)
        if match["pinned"] and not old.answer and status == "pending":
            status = "review"
    vid = new_version(db, kid, message["head"], candidate, at, status=status, previous=active)
    _activate(db, kid, vid, at)
    return kid, vid


def _claims(part: Candidate) -> tuple[Candidate, ...]:
    """Keep conflicting source assertions separate, each with its own quoted support."""
    if part.status != "conflict":
        return (part,)
    supporting = {e.ref: e for e in part.evidence if e.usage == "support" and e.role == "assistant"}
    if len(supporting) < 2:
        return (part,)
    choices = []
    for ref, source in supporting.items():
        correction = any(e.usage == "correction" and e.ref == ref for e in part.evidence)
        evidence = tuple(
            e
            for e in part.evidence
            if (e.role != "assistant" or e.ref == ref)
            and not (
                e.usage == "context"
                and e.ref == ref
                and (
                    (e.start == source.start and e.end == source.end)
                    # A later reply may have pulled every older sentence
                    # into its context. Keep the older claim's own anchors.
                    or (part.correction and not correction)
                )
            )
        )
        updates = {
            "answer": clean_list_prefix(source.quote),
            "correction": any(e.usage == "correction" for e in evidence),
            "evidence": evidence,
            "conditions": tuple(e.quote for e in evidence if e.usage == "condition"),
            "exceptions": tuple(e.quote for e in evidence if e.usage == "exception"),
            "reason": next((e.quote for e in evidence if e.usage == "reason"), ""),
        }
        choices.append(part.model_copy(update=updates))
    return tuple(choices)


def _claim_slot(db: Connection, mid: str, candidate: Candidate) -> str:
    marker = exclusions.claim_marker(db, mid, candidate)
    return "claim_" + marker.removeprefix("claim:") if marker else ""


def _correction_basis(db: Connection, kid: str) -> None:
    """A user amendment refers to an earlier question. Never count it as a new one."""
    key = "basis_" + digest(kid)
    source = one(
        db,
        """SELECT v.id,vv.source,q.id AS mid,substr(r.text,e.start+1,e.end-e.start) AS question
           FROM knowledge k JOIN versions v ON v.id=k.active_id
           JOIN visible_versions vv ON vv.version_id=v.id
           JOIN revisions a ON a.id=v.anchor_id JOIN messages c ON c.id=a.message_id
           JOIN evidence e ON e.version_id=v.id AND e.usage='question'
           JOIN revisions r ON r.id=e.revision_id JOIN visible_messages q ON q.id=r.message_id
           WHERE k.id=? AND k.pinned AND c.kind='context' AND c.role='user'
             AND q.kind='question' AND q.role='user' AND q.scope_id=c.scope_id
             AND q.thread_id=c.thread_id
             AND ((vv.source<>'snapshot' AND q.branch=c.branch AND q.sent_at<c.sent_at)
                  OR (vv.source='snapshot' AND c.parent_id=c.branch AND q.sent_at<=c.sent_at))
             AND EXISTS (SELECT 1 FROM evidence x WHERE x.version_id=v.id
                         AND x.usage='correction' AND x.revision_id=a.id)
             AND EXISTS (SELECT 1 FROM parts p WHERE p.knowledge_id=k.id AND p.message_id=c.id)
             AND NOT EXISTS (SELECT 1 FROM parts p WHERE p.knowledge_id=k.id AND p.message_id=q.id
                             AND p.id<>?)""",
        (kid, key),
    )
    if not source or (source["source"] == "snapshot" and snapshot_context.unverified(db, source["id"])):
        db.execute("DELETE FROM parts WHERE id=?", (key,))
        return
    db.execute(
        """INSERT INTO parts(id,message_id,question,knowledge_id,version_id) VALUES(?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET message_id=excluded.message_id,question=excluded.question,
              version_id=excluded.version_id""",
        (key, source["mid"], clean_list_prefix(source["question"]), kid, source["id"]),
    )


def _routes(
    db: Connection, message: dict, entries: list[tuple[str, str, Candidate | None]]
) -> dict[str, tuple[str, list[Candidate]]]:
    """Group each reviewed assertion under the source occurrence that owns it.

    A part ID in the candidate is always an original question span. Only its
    association row acquires a distinct ID if two answers share one span.
    """
    mid = message["id"]
    slots = {
        row[0]
        for row in db.execute(
            "SELECT part_id FROM separations WHERE message_id=? AND part_id GLOB 'claim_*'", (mid,)
        )
    }
    result: dict[str, tuple[str, list[Candidate]]] = {}
    for key, text, part in entries:
        if not part:
            result[key] = text, []
            continue
        choices = _claims(part)
        if len(choices) > 1:
            kept = [c for c in choices if not knowledge_exclusion.excluded(db, message, c)]
            if len(kept) == 1:
                # A switch of source may leave only one proposition. Keep it
                # for review without copying the other source's verdict.
                knowledge_exclusion.review_remaining(db, message, kept[0])
                choices = (kept[0].model_copy(update={"status": "uncertain", "reviewable": False}),)
        for choice in choices:
            source = _claim_slot(db, mid, choice) if slots else ""
            slot = source if source in slots else key
            result.setdefault(slot, (text, []))[1].append(choice)
    return result


def retire(db: Connection, previous: set[str], at: int) -> None:
    for kid in previous:
        if not val(db, "SELECT 1 FROM parts WHERE knowledge_id=?", (kid,)):
            if knowledge_exclusion.hidden(
                db, val(db, "SELECT active_id FROM knowledge WHERE id=?", (kid,))
            ):
                # A retained mirror still owns its versions and attempts.
                continue
            db.execute(
                """UPDATE versions SET status='stale' WHERE id=(SELECT active_id FROM knowledge
                WHERE id=?) AND status NOT IN ('invalid','updated')""",
                (kid,),
            )
            learning.invalidate(db, at, knowledge_id=kid)
        projection.index_version(db, kid)


def _validate_split(
    db: Connection, message: dict, existing: dict, parts: tuple[Candidate, ...]
) -> None:
    removed = {key for key in existing if not key.startswith(_EXTRA_ATTRIBUTIONS)} - {
        part.part_id for part in parts
    }
    if not removed:
        return
    text = val(db, "SELECT text FROM revisions WHERE id=?", (message["head"],))
    _, anchors = questions(
        Message(ref=message["head"], role="user", text=text, split_version=message["split_version"])
    )
    spans = {part_key(a): a for a in anchors}
    for key in removed:
        anchor = spans.get(key)
        if not anchor or val(
            db, "SELECT pinned FROM knowledge WHERE id=?", (existing[key]["knowledge_id"],)
        ):
            raise Problem("partial_proposal", 409)
        children = sorted(
            (e.start, e.end)
            for p in parts
            if p.answer and any(x.role == "assistant" and x.usage == "support" for x in p.evidence)
            for e in p.evidence
            if e.ref == anchor.ref
            and e.usage == "question"
            and anchor.start <= e.start < e.end <= anchor.end
            and p.part_id == part_key(e)
        )
        cursor = anchor.start
        for start, end in children:
            if start < cursor or re.search(r"\w", text[cursor:start]):
                raise Problem("partial_proposal", 409)
            cursor = end
        if len(children) < 2 or re.search(r"\w", text[cursor : anchor.end]):
            raise Problem("partial_proposal", 409)


def apply(
    db: Connection,
    message_id: str,
    result: Analysis,
    at: int,
    *,
    model: bool = False,
    local: context.Supplement | None = None,
) -> None:
    message = one(
        db,
        """SELECT m.*,s.kind='snapshot' AS snapshot FROM visible_messages m
           JOIN scopes s ON s.id=m.scope_id WHERE m.id=? AND m.role='user'""",
        (message_id,),
        required=True,
    )
    if message["snapshot"]:
        snapshot_context.reconcile(db, at, message_id=message_id)
    manual = json.loads(message["manual"])
    if result.status == "invalid" or (model and not result.parts):
        raise Problem("invalid_proposal", 409)
    if model and manual:
        raise Problem("manual_override", 409)
    affected = set()
    existing = {r["id"]: r for r in rows(db, "SELECT * FROM parts WHERE message_id=?", (message_id,))}
    question_type = manual.get("kind", result.kind)
    parts = result.parts
    if parts:
        _evidence(db, message, parts, local)
    if model and existing:
        _validate_split(db, message, existing, parts)
    elif (
        not manual
        and existing
        and not {key for key in existing if not key.startswith(_EXTRA_ATTRIBUTIONS)}.issubset(
            {p.part_id for p in parts}
        )
        # A cheaper rules pass must not collapse a complete adjudicated split on the same revision.
        and val(
            db,
            """SELECT 1 FROM parts p JOIN versions v ON v.id=p.version_id
            WHERE p.message_id=? AND v.anchor_id=? AND json_extract(v.candidate,'$.origin')='model'
            AND NOT EXISTS(SELECT 1 FROM evidence e JOIN revisions r ON r.id=e.revision_id
                JOIN messages m ON m.id=r.message_id WHERE e.version_id=v.id AND m.head<>e.revision_id)""",
            (message_id, message["head"]),
        )
        and not message["dirty"]
    ):
        return
    retained = set()
    entries = []
    if manual.get("parts"):
        # A hand-written split is an annotation. Do not guess which answer goes with it.
        by_text = {part.question: part for part in parts}
        for text in manual["parts"]:
            part = by_text.get(text)
            key = part.part_id if part else digest("manual", message_id, text)[:32]
            entries.append((key, text, part))
    else:
        entries = [
            (p.part_id, p.question, p)
            for p in parts
            if question_type == "question" or (p.correction and "kind" not in manual)
        ]
    routes = _routes(db, message, entries)
    assignments = _assignments(
        db, message, existing, [(key, text, group) for key, (text, group) in routes.items()]
    )
    for key, (text, choices) in routes.items():
        retained.add(key)
        kid = vid = None
        for choice in choices:
            target, version = _bind(db, message, choice, at, assignments.get(key))
            if target:
                kid, vid = target, version
        if not kid and choices and existing:
            # An unchanged question may acquire a new span ID on resync.
            # Preserve the linkage needed to restore the user's own judgement.
            previous = existing.get(key)
            if not previous and not key.startswith(_EXTRA_ATTRIBUTIONS):
                matches = [
                    r
                    for slot, r in existing.items()
                    if not slot.startswith(_EXTRA_ATTRIBUTIONS)
                    and r["question"] == text
                    and slot not in routes
                ]
                if len(matches) == 1 and sum(title == text for title, _ in routes.values()) == 1:
                    previous = matches[0]
            if previous and knowledge_exclusion.hidden(db, previous["version_id"]):
                if previous["id"] != key:
                    db.execute("UPDATE parts SET id=? WHERE id=?", (key, previous["id"]))
                    retained.add(previous["id"])
                if previous["knowledge_id"]:
                    affected.add(previous["knowledge_id"])
                continue
        if kid:
            affected.add(kid)
        db.execute(
            """INSERT INTO parts(id,message_id,question,knowledge_id,version_id)
           VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET question=excluded.question,
           knowledge_id=excluded.knowledge_id,version_id=excluded.version_id
           WHERE parts.message_id=excluded.message_id""",
            (key, message_id, text, kid, vid),
        )
    for removed in existing.keys() - retained:
        old = existing[removed]
        if knowledge_exclusion.hidden(db, old["version_id"]):
            if old["knowledge_id"]:
                affected.add(old["knowledge_id"])
            continue
        if (
            removed.startswith(("history_", "basis_"))
            and old["knowledge_id"]
            and val(db, "SELECT 1 FROM visible_versions WHERE version_id=?", (old["version_id"],))
        ):
            # A retained revision or amendment refers to this question but
            # cannot be reconstructed by extracting this question alone.
            affected.add(old["knowledge_id"])
            continue
        if (
            not manual
            and question_type == "question"
            and old["question"] in {text for _, text, _ in entries}
            and (removed.startswith("claim_") or any(k.startswith("claim_") for k in retained))
            and val(
                db,
                """SELECT 1 FROM versions v JOIN visible_versions x ON x.version_id=v.id
                   WHERE v.id=? AND v.anchor_id=? AND NOT EXISTS (
                       SELECT 1 FROM evidence e JOIN revisions r ON r.id=e.revision_id
                       JOIN messages m ON m.id=r.message_id
                       WHERE e.version_id=v.id AND m.head<>e.revision_id
                   )""",
                (old["version_id"], message["head"]),
            )
        ):
            # A narrower model response may cite just one of the accepted
            # answers. It cannot revoke a still-current sibling attribution.
            affected.add(old["knowledge_id"])
            continue
        db.execute("DELETE FROM parts WHERE id=?", (removed,))
    domain = parts[0].domain if parts else message["domain"]
    scene = parts[0].scene if parts else message["scene"]
    update(
        db,
        "messages",
        message_id,
        status=result.status,
        kind=question_type,
        dirty=0,
        domain=manual.get("domain", domain),
        scene=manual.get("scene", scene),
    )
    db.execute("DELETE FROM pending_checks WHERE message_id=?", (message_id,))
    projection.index_message(db, message_id)
    previous = {r["knowledge_id"] for r in existing.values() if r["knowledge_id"]}
    if question_type == "context" or message["kind"] == "context" and existing:
        for kid in previous | affected:
            _correction_basis(db, kid)
    retire(db, previous - affected, at)
    for kid in affected:
        projection.index_version(db, kid)
    projection.match_question(db, message_id)


def _active(db: Connection, kid: str) -> dict:
    return one(
        db,
        """SELECT k.*,v.candidate,v.status,v.anchor_id,v.answer FROM knowledge k
        JOIN versions v ON v.id=k.active_id JOIN active_versions av ON av.version_id=v.id
        WHERE k.id=?""",
        (kid,),
        required=True,
    )


def edit(db: Connection, kid: str, revision: str, changes: dict, at: int) -> None:
    current = _active(db, kid)
    if current["active_id"] != revision:
        raise Problem("stale_version", 409)
    for key in ("note", "preference"):
        if key in changes:
            update(db, "knowledge", kid, **{key: redact(changes[key])})
    if changes.get("preference") in {"reference", "once"}:
        learning.invalidate(db, at, knowledge_id=kid)
    fields = {
        k: redact(changes[k])
        for k in ("answer", "question", "scope", "conditions", "exceptions")
        if k in changes
    }
    for key in ("conditions", "exceptions"):
        if key in fields:
            fields[key] = tuple(x.strip() for x in fields[key].splitlines() if x.strip())
    if fields:
        previous = Candidate.model_validate_json(current["candidate"])
        fields = {key: value for key, value in fields.items() if value != getattr(previous, key)}
    status = changes.get("status")
    if (status == "confirmed" or fields) and snapshot_context.unverified(db, revision):
        raise Problem("stale_evidence", 409)
    if current["status"] == "conflict" and not fields and status:
        raise Problem("resolve_first", 409)
    if (status == "confirmed" or fields and not status) and exclusions.unassigned_key(
        db, kid, current["knowledge_key"]
    ):
        previous = Candidate.model_validate_json(current["candidate"])
        scope = fields.get("scope", previous.scope).strip()
        if (
            not scope
            or scope == "unspecified"
            or scope == previous.scope
            and not val(db, "SELECT manual FROM versions WHERE id=?", (revision,))
        ):
            raise Problem("different_scope_required", 409)
    if fields:
        candidate = Candidate.model_validate_json(current["candidate"]).model_copy(update=fields)
        if not candidate.answer.strip() or not candidate.question.strip():
            raise Problem("missing_evidence", 409)
        db.execute(
            """UPDATE versions SET status='updated' WHERE knowledge_id=? AND
            (id=? OR status='conflict')""",
            (kid, revision),
        )
        new = new_version(
            db,
            kid,
            current["anchor_id"],
            candidate,
            at,
            manual=True,
            previous=revision,
            status=status or "confirmed",
        )
        practice_upgrade.inherit(db, revision, new)
        _activate(db, kid, new, at, pin=True)
    elif status:
        if status == "confirmed" and not current["answer"]:
            raise Problem("missing_evidence", 409)
        update(db, "versions", revision, status=status)
        update(db, "knowledge", kid, pinned=1)
        if status != "confirmed":
            learning.invalidate(db, at, knowledge_id=kid)
    projection.index_version(db, kid)


def resolve(
    db: Connection, kid: str, expected: str, choice: str, action: str, scope: str, at: int
) -> str:
    current = _active(db, kid)
    if current["active_id"] != expected or current["status"] != "conflict":
        raise Problem("stale_version", 409)
    chosen = one(
        db,
        """SELECT v.*,r.message_id FROM versions v JOIN visible_versions x ON x.version_id=v.id
           JOIN revisions r ON r.id=v.anchor_id
           WHERE v.id=? AND v.knowledge_id=? AND v.status='conflict'""",
        (choice, kid),
        required=True,
    )
    if not chosen["answer"]:
        raise Problem("missing_evidence", 409)
    if snapshot_context.unverified(db, choice):
        raise Problem("stale_evidence", 409)
    if action == "accept":
        db.execute(
            "UPDATE versions SET status='updated' WHERE knowledge_id=? AND status='conflict'", (kid,)
        )
        update(db, "versions", choice, status="confirmed")
        _activate(db, kid, choice, at, pin=True)
        projection.index_version(db, kid)
        return kid
    scope = scope.strip()
    if not scope or scope in {chosen["scope"], "unspecified"} or redact(scope) != scope:
        raise Problem("different_scope_required", 409)
    remaining = rows(
        db,
        """SELECT v.id,v.anchor_id,v.candidate FROM versions v
           JOIN visible_versions x ON x.version_id=v.id
           WHERE v.knowledge_id=? AND v.id<>? AND v.status='conflict'
           ORDER BY v.id=? DESC,v.created_at DESC,v.rowid DESC""",
        (kid, choice, expected),
    )
    if not remaining:
        raise Problem("missing_evidence", 409)
    # Preserve the original version and past attempts under the old identity.
    candidate = Candidate.model_validate_json(chosen["candidate"])
    mid = chosen["message_id"]
    historical = _historical(db, choice)
    slot = "history_" + digest(mid, choice) if historical else candidate.part_id
    sibling = next(
        (
            row
            for row in remaining
            if not historical
            and row["anchor_id"] == chosen["anchor_id"]
            and Candidate.model_validate_json(row["candidate"]).part_id == candidate.part_id
            and not _historical(db, row["id"])
        ),
        None,
    )
    if sibling:
        # Two distinct assistant messages can answer the very same subquestion.
        # Its canonical occurrence stays with the original knowledge identity.
        slot = _claim_slot(db, mid, candidate)
        other = Candidate.model_validate_json(sibling["candidate"])
        if not slot or slot == _claim_slot(db, mid, other):
            raise Problem("split_changed", 409)
    if val(db, "SELECT 1 FROM separations WHERE message_id=? AND part_id=?", (mid, slot)):
        raise Problem("split_changed", 409)
    new_id = uid()
    key = digest("separate", mid, slot)
    candidate = candidate.model_copy(update={"scope": scope, "knowledge_key": key})
    insert(
        db,
        "knowledge",
        id=new_id,
        scope_id=current["scope_id"],
        knowledge_key=key,
        subject=candidate.subject,
        active_id="",
        created_at=at,
        pinned=1,
    )
    vid = new_version(
        db,
        new_id,
        chosen["anchor_id"],
        candidate,
        at,
        status="stale" if historical else "confirmed",
        manual=True,
    )
    practice_upgrade.inherit(db, choice, vid)
    _activate(db, new_id, vid, at, pin=True)
    update(db, "versions", choice, status="updated")

    def attach(identifier: str, owner: str, version: str, question: str = candidate.question) -> None:
        cursor = db.execute(
            """INSERT INTO parts(id,message_id,question,knowledge_id,version_id)
               VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
               knowledge_id=excluded.knowledge_id,version_id=excluded.version_id
               WHERE parts.message_id=excluded.message_id AND parts.knowledge_id=?""",
            (identifier, mid, question, owner, version, kid),
        )
        if not cursor.rowcount:
            raise Problem("split_changed", 409)

    if sibling:
        attach(candidate.part_id, kid, sibling["id"])
    attach(slot, new_id, vid)
    insert(
        db,
        "separations",
        id=uid(),
        original_id=kid,
        knowledge_id=new_id,
        message_id=mid,
        part_id=slot,
        prior_version_id=choice,
        created_version_id=vid,
        decision="scenario",
        created_at=at,
    )
    if len(remaining) == 1:
        [other] = remaining
        archived = _historical(db, other["id"])
        if (
            archived
            and val(db, "SELECT message_id FROM revisions WHERE id=?", (other["anchor_id"],)) == mid
        ):
            old = Candidate.model_validate_json(other["candidate"])
            attach("history_" + digest(mid, other["id"]), kid, other["id"], old.question)
        update(db, "versions", other["id"], status="stale" if archived else "pending")
    _activate(db, kid, remaining[0]["id"], at, pin=True)
    _correction_basis(db, kid)
    _correction_basis(db, new_id)
    projection.index_version(db, kid)
    projection.index_version(db, new_id)
    return new_id
