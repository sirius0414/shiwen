"""Transactional catalog edits. A reference is never a new copy of a knowledge item."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field

from . import wiki
from .auth import service, session
from .contracts import Identifier, Input, Locale
from .db import Problem, insert, prefs, uid, val
from .privacy import redact

router = APIRouter(prefix="/wiki")


class CatalogRevision(Input):
    scope_id: Identifier
    revision: Identifier


class TopicEdit(CatalogRevision):
    kind: Literal["create", "rename", "include", "exclude", "move", "merge", "split", "confirm"]
    topic_id: Identifier | None = None
    target_id: Identifier | None = None
    title: str = Field(default="", max_length=96)
    knowledge_ids: list[Identifier] = Field(default_factory=list, max_length=500)


def _current(db, token: CatalogRevision, at: int) -> dict:
    view = wiki.edit_state(db, token.scope_id, prefs(db).locale)
    state = view["topics"] or view.get("undo", [])
    if not state:
        raise Problem("not_found", 404)
    if state[0]["revision"] != token.revision:
        raise Problem("topic_changed", 409)
    return view


def change(db, edit: TopicEdit, at: int) -> dict:
    current = _current(db, edit, at)
    topics = {p["id"]: p for p in current["topics"]}
    available = {key for topic in topics.values() for key in topic["knowledge_ids"]}
    kind = edit.kind
    title = redact(edit.title.strip())
    source = edit.topic_id or ""
    target = edit.target_id or ""
    selected = set(edit.knowledge_ids)
    if kind in {"create", "include"} and not selected <= available:
        # A previous edit can remove the last topic reference without removing
        # the underlying, still visible note.
        placeholders = ",".join("?" for _ in selected)
        available.update(
            r[0]
            for r in db.execute(
                f"""SELECT av.knowledge_id FROM active_versions av JOIN versions v ON v.id=av.version_id
                WHERE av.scope_id=? AND av.knowledge_id IN ({placeholders})
                AND av.status NOT IN ('invalid','updated')
                AND json_array_length(v.candidate,'$.evidence')=(
                       SELECT count(*) FROM evidence e WHERE e.version_id=av.version_id)""",
                (edit.scope_id, *selected),
            )
        )
    if (
        len(selected) != len(edit.knowledge_ids)
        or not selected <= available
        or ((kind == "create") != (not source))
        or (source and source not in topics)
        or ((kind in {"move", "merge"}) != bool(target))
        or (target and (target not in topics or target == source))
        or ((kind in {"create", "split", "rename"}) != bool(title))
        or len(title) > 96
        or any(not ch.isprintable() for ch in title)
    ):
        raise Problem("invalid_topic")
    members = set(topics[source]["knowledge_ids"]) if source else set()
    if kind in {"rename", "merge", "confirm"}:
        if selected:
            raise Problem("invalid_topic")
        selected = members
    elif kind == "include":
        if selected & members:
            raise Problem("invalid_topic")
    elif source and not selected <= members:
        raise Problem("invalid_topic")
    if (
        not selected
        or (kind == "split" and selected == members)
        or (kind == "confirm" and topics[source]["confirmed"])
    ):
        raise Problem("invalid_topic")
    if kind in {"create", "split"}:
        target = uid()
    if kind in {"include", "move", "merge"}:
        # Preserve an explicitly named destination if its founding entry is
        # later removed. Never turn an inferred label into durable user text.
        destination = target or source
        page = topics[destination]
        if page["manual"] and val(
            db,
            """SELECT 1 FROM topic_changes WHERE scope_id=? AND title=?
               AND coalesce(nullif(target_id,''),source_id)=? AND undone_at IS NULL LIMIT 1""",
            (edit.scope_id, page["title"], destination),
        ):
            title = page["title"]
    identifier = uid()
    ordinal = val(
        db, "SELECT COALESCE(max(ordinal),0)+1 FROM topic_changes WHERE scope_id=?", (edit.scope_id,)
    )
    insert(
        db,
        "topic_changes",
        id=identifier,
        scope_id=edit.scope_id,
        ordinal=ordinal,
        kind=kind,
        source_id=source,
        target_id=target,
        title=title,
        created_at=at,
    )
    db.executemany(
        "INSERT INTO topic_items(change_id,knowledge_id) VALUES(?,?)",
        ((identifier, kid) for kid in sorted(selected)),
    )
    destination = target or source
    if kind == "exclude" and selected == members:
        destination = None
    return {"id": identifier, "topic_id": destination}


def undo(db, change_id: str, token: CatalogRevision, at: int) -> dict:
    current = _current(db, token, at)
    stack = current.get("undo", [])
    if not stack or stack[0]["id"] != change_id:
        raise Problem("topic_changed", 409)
    db.execute(
        """UPDATE topic_changes SET undone_at=?
                  WHERE id=? AND scope_id=? AND undone_at IS NULL""",
        (at, change_id, token.scope_id),
    )
    return {"ok": True}


@router.post("/changes")
def apply_change(request: Request, data: TopicEdit):
    with session(request, write=True) as db:
        return change(db, data, service(request).clock())


@router.post("/changes/{change_id}/undo")
def undo_change(request: Request, change_id: Identifier, data: CatalogRevision):
    with session(request, write=True) as db:
        return undo(db, change_id, data, service(request).clock())


class Browse(Input):
    scope_id: Identifier | None = None
    topic_id: Identifier | None = None
    query: str = Field(default="", max_length=512)
    offset: int | None = Field(default=None, ge=0, le=10_000_000)
    limit: int = Field(default=20, ge=1, le=100)
    directory_only: bool = False


class Destinations(Input):
    scope_id: Identifier
    exclude_id: Identifier
    query: str = Field(default="", max_length=512)
    offset: int = Field(default=0, ge=0, le=10_000_000)
    limit: int = Field(default=20, ge=1, le=100)


@router.post("")
def browse(request: Request, data: Browse, locale: Locale | None = None):
    with session(request) as db:
        return wiki.browse(
            db, service(request).clock(), locale or prefs(db).locale, **data.model_dump()
        )


@router.post("/directory")
def destinations(request: Request, data: Destinations, locale: Locale | None = None):
    with session(request) as db:
        return wiki.destinations(
            db,
            data.scope_id,
            locale or prefs(db).locale,
            exclude_id=data.exclude_id,
            query=data.query,
            offset=data.offset,
            limit=data.limit,
        )
