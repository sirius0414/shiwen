"""Authenticated browser library. Every mutation is authorized in its transaction."""

from __future__ import annotations

import hmac
import json
import secrets
from sqlite3 import Connection
from typing import Annotated, Literal

from fastapi import APIRouter, Request
from pydantic import Field

from . import catalog, comparisons, library, projection, relationships, tasks
from .auth import COOKIE, logged_in, service, session
from .contracts import Identifier, Input, Locale
from .db import Problem, digest, encode, one, prefs, rows, uid, update, val
from .privacy import redact

router = APIRouter()
Label = Annotated[str, Field(min_length=1, max_length=120)]


class QuestionEdit(Input):
    expected_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    kind: Literal["question", "request", "context"] | None = None
    domain: Label | None = None
    scene: Label | None = None
    parts: list[Annotated[str, Field(min_length=1, max_length=4000)]] | None = Field(
        default=None, min_length=1, max_length=100
    )


class VersionEdit(Input):
    version_id: Identifier
    preference: Literal["auto", "important", "reference", "once"] | None = None
    note: str | None = Field(default=None, max_length=16000)
    status: Literal["confirmed", "invalid", "stale"] | None = None
    question: str | None = Field(default=None, max_length=4000)
    answer: str | None = Field(default=None, max_length=16000)
    conditions: str | None = Field(default=None, max_length=8000)
    exceptions: str | None = Field(default=None, max_length=8000)
    scope: str | None = Field(default=None, max_length=300)


class Resolve(Input):
    version_id: Identifier
    expected_version_id: Identifier
    action: Literal["accept", "split"]
    scope: str = Field(default="", max_length=300)


class Link(comparisons.Selection):
    from_version_id: Identifier
    to_version_id: Identifier
    expected_link: relationships.Revision | None = None
    proposal_id: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    expected_revision: int | None = Field(default=None, ge=0, lt=2**63)
    locale: Locale | None = None
    kind: Literal[
        "related",
        "prerequisite",
        "contrast",
        "application",
        "analogy",
        "derivation",
        "exception",
        "correction",
    ]
    boundary: str = Field(default="", max_length=2000)
    reason: str = Field(min_length=1, max_length=2000)


class GapDecision(Input):
    decision: Literal["later", "known", "dismiss"] | None


class MatchDecision(Input):
    decision: (
        Literal[
            "wrong",
            "mute",
            "confirm",
            "forgot",
            "scenario",
            "deeper",
            "not_understood",
            "application",
            "obsolete",
            "procedure",
            "prerequisite",
        ]
        | None
    )


@router.get("/categories")
def categories(request: Request):
    with session(request) as db:
        fields = rows(
            db,
            """SELECT DISTINCT domain,scene FROM visible_messages WHERE role='user'
                          UNION SELECT domain,scene FROM active_versions""",
        )
        return {
            key + "s": sorted({item[key] for item in fields if item[key]})
            for key in ("domain", "scene")
        }


@router.get("/today")
def today(request: Request, locale: Locale | None = None):
    with session(request, write=True) as db:
        return catalog.today(db, service(request).clock(), locale=locale)


_RESULT_KEY = secrets.token_bytes(32)


class Revalidate(Input):
    area: Literal["knowledge", "questions"]
    ids: list[Identifier] = Field(min_length=1, max_length=100)
    topic_id: Identifier | None = None
    revalidation: str = Field(pattern="^[0-9a-f]{64}$")


def _index_state(db: Connection, kind: str, items: list[dict]) -> list[tuple]:
    """Include searchable replies and vector availability without retaining their contents."""
    field = "id" if kind == "message" else "version_id"
    keys = [(item["scope_id"], item[field]) for item in items]
    return [
        tuple(row)
        for row in db.execute(
            """SELECT p.key,d.revision,d.verified,d.blocked,d.occurred_at,
                      v.model,v.revision,v.dimensions
               FROM json_each(?) p CROSS JOIN search_documents d
                 ON d.scope_id=json_extract(p.value,'$[0]') AND d.doc_type=?
                 AND d.doc_id=json_extract(p.value,'$[1]')
               LEFT JOIN search_vectors v ON v.document=d.row_id AND v.revision=d.revision
                 AND typeof(v.embedding)='blob' AND typeof(v.dimensions)='integer'
                 AND length(v.embedding)=4*v.dimensions
               ORDER BY p.key,v.model""",
            (encode(keys), kind),
        )
    ]


def _result_receipt(
    request: Request, db: Connection, kind: str, items: list[dict], topic_id: str | None
) -> str:
    """Bind an ordered result page to its reader, visible records and grant revisions."""
    scope_ids = sorted({item["scope_id"] for item in items})
    grants = rows(
        db,
        """SELECT id,revision FROM scopes WHERE enabled AND id IN (SELECT value FROM json_each(?))
           ORDER BY id""",
        (encode(scope_ids),),
    )
    reader = digest("session", request.cookies.get(COOKIE))
    fields = (reader, kind, topic_id, tasks.policy_version(db), grants, _index_state(db, kind, items))
    receipt = hmac.new(_RESULT_KEY, encode(fields).encode(), "sha256")
    for item in items:
        # Ranking labels depend on the original query. It is never retained or resubmitted.
        record = {key: value for key, value in item.items() if key != "search_match"}
        receipt.update(encode(record).encode())
    return receipt.hexdigest()


@router.post("/search/revalidate")
def revalidate(request: Request, data: Revalidate):
    kind = "message" if data.area == "questions" else "version"
    with session(request) as db:
        items = catalog.current_page(db, kind, data.ids)
        valid = bool(items) and hmac.compare_digest(
            data.revalidation, _result_receipt(request, db, kind, items, data.topic_id)
        )
        if valid and data.topic_id:
            from . import wiki

            scopes = {item["scope_id"] for item in items}
            valid = len(scopes) == 1 and set(data.ids).issubset(
                wiki.members(db, data.topic_id, scope_id=items[0]["scope_id"])
            )
        return {"valid": valid}


def _browse(request: Request, data: catalog.Filter, kind: Literal["message", "version"]):
    env = service(request)

    def authorized(space: str):
        with env.database.session() as db:
            return logged_in(db, request) and bool(catalog.vector_scopes(db, data, space, kind))

    if data.semantic:
        # Reject anonymous requests before inspecting model settings or the index.
        with session(request) as db:
            if data.scope_id and not projection.available_scopes(db, data.scope_id):
                raise Problem("scope_denied", 403)
    semantic = catalog.semantic_query(env, data, authorized)
    with session(request) as db:
        result = catalog.browse(db, data, kind, semantic, at=env.clock())
        if data.semantic and data.query.strip() and result["items"]:
            if data.expected_revision != tasks.policy_version(db):
                raise Problem("stale_config", 409)
            topic_id = data.topic_id if kind == "version" else None
            result["revalidation"] = _result_receipt(request, db, kind, result["items"], topic_id)
            if topic_id:
                result["topic_id"] = topic_id
        return result


@router.post("/questions")
def questions(request: Request, data: catalog.Filter):
    return _browse(request, data, "message")


@router.post("/knowledge")
def items(request: Request, data: catalog.Filter):
    return _browse(request, data, "version")


@router.get("/questions/{mid}")
def question(request: Request, mid: Identifier):
    with session(request) as db:
        return catalog.question(db, mid)


@router.patch("/questions/{mid}")
def edit_question(request: Request, mid: Identifier, data: QuestionEdit):
    from .worker import prepare, reconcile

    with session(request, write=True) as db:
        at = service(request).clock()
        current = one(
            db, "SELECT * FROM visible_messages WHERE id=? AND role='user'", (mid,), required=True
        )
        if data.expected_revision != catalog.edit_revision(db, mid):
            raise Problem("stale_version", 409)
        overrides = json.loads(current["manual"])
        for key in ("kind", "domain", "scene"):
            if (value := getattr(data, key)) is not None:
                overrides[key] = redact(value.strip())
        if data.kind and data.kind != "question":
            overrides.pop("parts", None)
        if data.parts:
            if data.kind and data.kind != "question":
                raise Problem("invalid_parts")
            parts = [redact(p.strip()) for p in data.parts]
            if not all(parts) or len(parts) != len(set(parts)):
                raise Problem("invalid_parts")
            overrides.update(parts=parts, kind="question")
        update(db, "messages", mid, manual=encode(overrides))
        packet = prepare(db, mid)
        result, local = reconcile(db, mid, packet)
        # Invalidate proposals based on a superseded classification, even in a running worker.
        job = tasks.enqueue(db, mid, at, changed=True)
        if local.triggers:
            local.record(db, job)
        library.apply(db, mid, result, at, local=local)
        update(db, "jobs", job, state="done")
        return catalog.question(db, mid)


@router.post("/questions/{mid}/retry")
def retry(request: Request, mid: Identifier):
    env = service(request)
    with session(request, write=True) as db:
        tasks.enqueue(db, mid, env.clock(), force=True, manual=True)
    env.pipeline.wake.set()
    return {"queued": True}


@router.get("/knowledge/{kid}")
def knowledge(request: Request, kid: Identifier, locale: Locale | None = None):
    with session(request) as db:
        return catalog.knowledge(db, kid, service(request).clock(), locale=locale)


@router.patch("/knowledge/{kid}")
def edit_knowledge(request: Request, kid: Identifier, data: VersionEdit):
    env = service(request)
    with session(request, write=True) as db:
        at = env.clock()
        library.edit(
            db, kid, data.version_id, data.model_dump(exclude_none=True, exclude={"version_id"}), at
        )
        result = catalog.knowledge(db, kid, at)
    env.pipeline.wake.set()
    return result


@router.post("/knowledge/{kid}/resolve")
def resolve(request: Request, kid: Identifier, data: Resolve):
    env = service(request)
    with session(request, write=True) as db:
        at = env.clock()
        key = library.resolve(
            db, kid, data.expected_version_id, data.version_id, data.action, data.scope, at
        )
        result = catalog.knowledge(db, key, at)
    env.pipeline.wake.set()
    return result


@router.get("/wiki")
def wiki(request: Request, locale: Locale | None = None, scope_id: Identifier | None = None):
    with session(request) as db:
        return projection.wiki(
            db, service(request).clock(), locale or prefs(db).locale, scope_id=scope_id
        )


@router.post("/matches/{mid}")
def decide_match(request: Request, mid: Identifier, data: MatchDecision):
    from . import matches

    with session(request, write=True) as db:
        pair = one(db, catalog.MATCH + " WHERE t.id=?", (mid,), required=True)
        if pair["decision"] == data.decision:
            return {"ok": True}
        at = service(request).clock()
        update(
            db,
            "matches",
            mid,
            decision=data.decision,
            decided_at=at if data.decision else None,
        )
        matches.after_feedback(db, pair, data.decision)
        if data.decision == "forgot":
            from .learning.planner import request_forgot

            request_forgot(db, pair["previous_id"], at)
        elif pair["decision"] == "forgot":
            from .learning.planner import withdraw_forgot

            withdraw_forgot(db, at, previous_id=pair["previous_id"])
        return {"ok": True}


@router.post("/gaps/{gid}")
def decide_gap(request: Request, gid: Identifier, data: GapDecision):
    with session(request, write=True) as db:
        at = service(request).clock()
        if data.decision is None:
            from .wiki import undo_gap

            undo_gap(db, gid)
        else:
            gap = next(
                (g for g in projection.wiki(db, at, prefs(db).locale)["gaps"] if g["id"] == gid), None
            )
            if not gap:
                raise Problem("not_found", 404)
            db.execute(
                """INSERT INTO gap_decisions VALUES(?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET decision=excluded.decision,decided_at=excluded.decided_at""",
                (gid, gap["knowledge_id"], data.decision, at),
            )
        return {"ok": True}


@router.post("/relations")
def add_link(request: Request, data: Link):
    with session(request, write=True) as db:
        if data.from_id == data.to_id or not data.reason.strip():
            raise Problem("invalid_link")
        left, right = comparisons.endpoints(db, data)
        at = service(request).clock()
        approved = comparisons.origin(
            db,
            data,
            data.proposal_id,
            data.expected_revision,
            data.locale,
            {"kind": data.kind, "reason": data.reason, "boundary": data.boundary},
            at,
        )
        reason, boundary = redact(data.reason), redact(data.boundary)
        saved = relationships.check_change(
            db,
            left,
            right,
            data.kind,
            data.expected_link,
            reason,
            boundary,
            proposal=data.proposal_id is not None,
        )
        if saved:
            return {"id": saved}
        if data.kind == "prerequisite" and val(
            db,
            """WITH RECURSIVE descendants(id) AS
                (SELECT ? UNION SELECT r.to_id FROM descendants d CROSS JOIN relations r ON r.from_id=d.id
                WHERE r.kind='prerequisite' AND NOT r.hidden AND r.confirmed)
                SELECT 1 FROM descendants WHERE id=?""",
            (data.to_id, data.from_id),
        ):
            raise Problem("cycle", 409)
        identifier = val(
            db,
            """INSERT INTO relations VALUES(?,?,?,?,?,1,0,?)
            ON CONFLICT(from_id,to_id,kind) DO UPDATE SET hidden=0,confirmed=1,reason=excluded.reason,boundary=excluded.boundary
            RETURNING id""",
            (uid(), data.from_id, data.to_id, data.kind, reason, boundary),
        )
        comparisons.record(db, identifier, (left["version_id"], right["version_id"]), approved, at)
        return {"id": identifier}


@router.delete("/relations/{rid}")
def remove_link(request: Request, rid: Identifier, expected_link: relationships.Revision):
    with session(request, write=True) as db:
        relationships.hide(db, rid, expected_link, service(request).clock(), prefs(db).locale)
        return {"ok": True}
