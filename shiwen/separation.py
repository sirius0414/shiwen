"""Split one reviewed question attribution without moving grades or replacing original evidence."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from sqlite3 import Connection

from fastapi import APIRouter, Request
from pydantic import Field

from . import catalog, context, library, projection, retrieval, worker
from .auth import service, session
from .contracts import Identifier, Input
from .db import Problem, digest, insert, one, rows, uid, update, val
from .knowledge import Candidate
from .privacy import redact

router = APIRouter()


class Selection(Input):
    part_id: Identifier
    token: str = Field(pattern="^[0-9a-f]{64}$")
    scope: str = Field(min_length=1, max_length=300)


@dataclass(frozen=True, slots=True)
class Choice:
    public: dict
    source: dict
    candidate: Candidate


def _pair(db: Connection, mid: str) -> dict:
    return one(db, catalog.MATCH + " WHERE t.id=?", (mid,), required=True)


def _counts(db: Connection, kid: str) -> tuple[int, int, str]:
    grades = pending = 0
    trail = []
    for record in db.execute(
        """SELECT id,version,grade,invalidated_at,day,hint_at,revealed_at,deferred_at
        FROM review_attempts WHERE knowledge_id=? ORDER BY seq""",
        (kid,),
    ):
        grades += int(record["grade"] is not None)
        pending += int(record["grade"] is None and record["invalidated_at"] is None)
        trail.append(tuple(record))
    return grades, pending, digest(trail)


def _single(db: Connection, row: dict) -> Candidate | None:
    # Reuse only a surviving proposal anchored in this particular user message.
    version = one(
        db,
        """SELECT v.candidate FROM versions v JOIN visible_versions vv ON vv.version_id=v.id
        WHERE v.id=? AND v.knowledge_id=? AND v.anchor_id=? AND NOT v.manual""",
        (row["prior_version_id"], row["knowledge_id"], row["head"]),
    )
    if version:
        choice = Candidate.model_validate_json(version["candidate"])
        if choice.part_id == row["part_id"] and not choice.correction:
            try:
                local = None
                if any(e.ref != row["head"] and e.role == "user" for e in choice.evidence):
                    local = context.read(db, row["id"], ("reference",))
                library._evidence(db, row, (choice,), local)
            except Problem:
                pass
            else:
                return choice
    # An unanswered repeat may have borrowed the original version. Never clone that answer.
    packet = worker.prepare(db, row["id"])
    result, local = worker.reconcile(db, row["id"], packet)
    candidates = [c for c in result.parts if c.part_id == row["part_id"] and not c.correction]
    if len(candidates) != 1:
        return None
    [choice] = candidates
    library._evidence(db, row, (choice,), local)
    return choice


def _choices(db: Connection, pair: dict) -> list[Choice]:
    if pair["decision"] not in {"wrong", "scenario"}:
        return []
    candidates = rows(
        db,
        """
        SELECT p.id AS part_id,p.version_id AS prior_version_id,p.knowledge_id,
               m.id,m.scope_id,m.thread_id,m.branch,m.external_id,m.head,m.generation,s.revision,
               v.version_id,v.question,v.answer,v.scope,v.status
        FROM parts p JOIN visible_messages m ON m.id=p.message_id
        JOIN scopes s ON s.id=m.scope_id JOIN active_versions v ON v.knowledge_id=p.knowledge_id
             AND v.scope_id=m.scope_id
        WHERE m.id IN (?,?) AND m.kind='question' AND NOT m.dirty AND v.status<>'conflict'
          AND NOT EXISTS(SELECT 1 FROM separations x WHERE x.knowledge_id=p.knowledge_id)
          AND NOT EXISTS(SELECT 1 FROM review_holds h WHERE h.knowledge_id=p.knowledge_id)
        ORDER BY m.sent_at DESC,p.rowid""",
        (pair["current_id"], pair["previous_id"]),
    )
    groups: dict[str, list[dict]] = {}
    for row in candidates:
        groups.setdefault(row["knowledge_id"], []).append(row)
    result = []
    for kid, entries in groups.items():
        if len(entries) != 2 or entries[0]["id"] == entries[1]["id"]:
            continue
        # Retain the current source on the original entry, including after late arrival.
        for row in entries:
            if val(
                db,
                """SELECT 1 FROM evidence e JOIN revisions r ON r.id=e.revision_id
                    JOIN messages x ON x.id=r.message_id WHERE e.version_id=? AND
                       (x.id=? OR (x.scope_id=? AND x.thread_id=? AND x.branch=? AND x.parent_id=?))""",
                (row["version_id"], row["id"], *context.target(row), row["external_id"]),
            ):
                continue
            choice = _single(db, row)
            if not choice:
                continue
            bound = [
                tuple(item)
                for item in db.execute(
                    """SELECT p.id,p.message_id,p.version_id,m.head
                FROM parts p JOIN visible_messages m ON m.id=p.message_id
                WHERE p.knowledge_id=? AND m.kind='question' ORDER BY p.id""",
                    (kid,),
                )
            ]
            remaining = len({entry[1] for entry in bound if entry[1] != row["id"]})
            if remaining < 1:
                continue
            grades, pending, attempts = _counts(db, kid)
            epoch = val(db, "SELECT nonce FROM separation_epochs WHERE knowledge_id=?", (kid,))
            token = digest("separate", epoch, pair, entries, bound, attempts, choice.model_dump())
            result.append(
                Choice(
                    {
                        "part_id": row["part_id"],
                        "knowledge_id": kid,
                        "question": row["question"],
                        "answer": row["answer"],
                        "scope": row["scope"],
                        "detached_question": choice.question,
                        "detached_answer": choice.answer,
                        "detached": "current" if row["id"] == pair["current_id"] else "previous",
                        "remaining": remaining,
                        "grades": grades,
                        "pending": pending,
                        "token": token,
                    },
                    row,
                    choice,
                )
            )
            break
    return result


def _undoable(db: Connection, record: dict) -> bool:
    """Only undo an untouched split. A later study record must never be discarded."""
    if not record["original_id"] or not record["prior_version_id"] or not record["relation_id"]:
        return False
    return bool(
        val(
            db,
            """SELECT 1 FROM separations x JOIN knowledge k ON k.id=x.knowledge_id
          JOIN active_versions fresh ON fresh.knowledge_id=x.knowledge_id AND fresh.version_id=x.created_version_id
          JOIN active_versions original ON original.knowledge_id=x.original_id AND original.scope_id=fresh.scope_id
          JOIN visible_versions prior ON prior.version_id=x.prior_version_id AND prior.knowledge_id=x.original_id
          JOIN relations link ON link.id=x.relation_id AND link.from_id=k.id AND link.to_id=x.original_id
          JOIN parts p ON p.id=x.part_id AND p.message_id=x.message_id AND p.knowledge_id=k.id
          JOIN visible_messages m ON m.id=x.message_id AND NOT m.dirty
          JOIN versions new ON new.id=x.created_version_id AND new.anchor_id=m.head
          WHERE x.id=? AND k.preference='auto' AND k.note='' AND fresh.status IN ('review','missing')
            AND original.status NOT IN ('invalid','conflict','stale')
            AND ((x.decision='scenario' AND link.confirmed AND NOT link.hidden AND link.reason=fresh.scope)
              OR (x.decision='wrong' AND link.hidden AND NOT link.confirmed))
            AND NOT EXISTS(SELECT 1 FROM versions v WHERE v.knowledge_id=k.id AND v.id<>k.active_id)
            AND NOT EXISTS(SELECT 1 FROM parts pp WHERE pp.knowledge_id=k.id AND pp.id<>x.part_id)
            AND NOT EXISTS(SELECT 1 FROM review_attempts a WHERE a.knowledge_id=k.id)
            AND NOT EXISTS(SELECT 1 FROM topic_items t WHERE t.knowledge_id=k.id)
            AND NOT EXISTS(SELECT 1 FROM gap_decisions d WHERE d.knowledge_id=k.id)
            AND NOT EXISTS(SELECT 1 FROM relations r WHERE (r.from_id=k.id OR r.to_id=k.id) AND r.id<>x.relation_id)
            AND NOT EXISTS(SELECT 1 FROM evidence e JOIN revisions r ON r.id=e.revision_id
                JOIN messages em ON em.id=r.message_id WHERE e.version_id=k.active_id AND em.head<>r.id)""",
            (record["id"],),
        )
    )


@router.post("/matches/{mid}/separation/preview")
def preview(mid: Identifier, request: Request):
    with session(request) as db:
        pair = _pair(db, mid)
        applied = []
        for row in rows(
            db,
            """SELECT x.*,v.scope FROM separations x
                JOIN active_versions v ON v.knowledge_id=x.knowledge_id WHERE x.match_id=?""",
            (mid,),
        ):
            applied.append(
                {
                    "id": row["id"],
                    "knowledge_id": row["knowledge_id"],
                    "original_id": row["original_id"],
                    "scope": row["scope"],
                    "can_undo": _undoable(db, row),
                }
            )
        return {"choices": [choice.public for choice in _choices(db, pair)], "applied": applied}


@router.post("/matches/{mid}/separation")
def separate(mid: Identifier, data: Selection, request: Request):
    env = service(request)
    with session(request, write=True) as db:
        pair = _pair(db, mid)
        target = next(
            (
                item
                for item in _choices(db, pair)
                if item.public["part_id"] == data.part_id
                and secrets.compare_digest(item.public["token"], data.token)
            ),
            None,
        )
        if not target:
            raise Problem("stale_preview", 409)
        source = target.source
        note = data.scope.strip()
        if not note or note in {source["scope"], "unspecified"} or redact(note) != note:
            raise Problem("different_scope_required", 409)
        at = env.clock()
        original = source["knowledge_id"]
        kid, rid, key_id = uid(), uid(), uid()
        key = digest("separate", source["id"], data.part_id)
        detached = target.candidate.model_copy(
            update={"scope": note, "knowledge_key": key, "reviewable": False}
        )
        insert(
            db,
            "knowledge",
            id=kid,
            scope_id=source["scope_id"],
            knowledge_key=key,
            subject=detached.subject,
            active_id="",
            created_at=at,
            pinned=1,
        )
        vid = library.new_version(
            db,
            kid,
            source["head"],
            detached,
            at,
            status="review" if detached.answer else "missing",
            manual=True,
        )
        library._activate(db, kid, vid, at, pin=True)
        update(db, "parts", data.part_id, knowledge_id=kid, version_id=vid)
        scenario = pair["decision"] == "scenario"
        insert(
            db,
            "relations",
            id=rid,
            from_id=kid,
            to_id=original,
            kind="contrast" if scenario else "related",
            reason=note if scenario else "",
            confirmed=int(scenario),
            hidden=int(not scenario),
        )
        insert(
            db,
            "separations",
            id=key_id,
            match_id=mid,
            original_id=original,
            knowledge_id=kid,
            message_id=source["id"],
            part_id=data.part_id,
            prior_version_id=source["prior_version_id"],
            created_version_id=vid,
            relation_id=rid,
            decision=pair["decision"],
            created_at=at,
        )
        db.execute(
            """INSERT INTO separation_epochs VALUES (?,?)
               ON CONFLICT(knowledge_id) DO UPDATE SET nonce=excluded.nonce""",
            (original, key_id),
        )
        projection.index_version(db, original)
        projection.index_version(db, kid)
        result = {"id": key_id, "knowledge_id": kid, "original_id": original}
    env.pipeline.wake.set()
    return result


@router.post("/separations/{sid}/undo")
def undo(sid: Identifier, request: Request):
    env = service(request)
    with session(request, write=True) as db:
        record = one(
            db,
            """SELECT x.* FROM separations x JOIN active_versions v
            ON v.knowledge_id=x.knowledge_id WHERE x.id=?""",
            (sid,),
            required=True,
        )
        if not _undoable(db, record):
            raise Problem("split_changed", 409)
        original = record["original_id"]
        update(
            db, "parts", record["part_id"], knowledge_id=original, version_id=record["prior_version_id"]
        )
        retrieval.delete(db, record["created_version_id"], "version")
        db.execute("DELETE FROM knowledge WHERE id=?", (record["knowledge_id"],))
        projection.index_version(db, original)
    env.pipeline.wake.set()
    return {"knowledge_id": original}
