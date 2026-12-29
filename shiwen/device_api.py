"""Device bearer tokens do not grant access to owner or browser routes."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime

from fastapi import APIRouter, Request
from pydantic import Field

from . import catalog, devices, ingest, learning
from .auth import service
from .contracts import Access, Batch, Day, Identifier, Input, Location, Lookup, Revision, Verify
from .db import ZONE, Problem, day, digest, prefs, val
from .review_api import Mark

router = APIRouter(prefix="/device")


class Pair(Input):
    code: str = Field(min_length=1, max_length=256)


class ReviewContext(Input):
    scope_id: Identifier | None = None
    session_id: Location | None = None
    revision: Revision | None = None

    def grants(self, db, device: dict) -> tuple[list[str], str]:
        permitted = device["scope_ids"]
        if not permitted:
            raise Problem("scope_denied", 403)
        if not self.model_fields_set.intersection({"scope_id", "session_id", "revision"}):
            return permitted, device["id"]
        if not self.scope_id or not self.revision or not self.session_id:
            raise Problem("review_context")
        if (
            self.scope_id not in permitted
            or not prefs(db).reminders
            or not val(
                db,
                """SELECT 1 FROM scopes s WHERE s.id=? AND s.enabled AND NOT s.paused AND s.kind='codex'
            AND s.revision=? AND NOT EXISTS(SELECT 1 FROM exclusions e WHERE e.scope_id=s.id AND e.thread_id=?)""",
                (self.scope_id, self.revision, self.session_id),
            )
        ):
            raise Problem("scope_denied", 403)
        return [self.scope_id], digest(
            "review-recipient", device["id"], self.scope_id, str(self.revision), self.session_id
        )


class Acknowledgement(Day, ReviewContext):
    pass


class Today(ReviewContext):
    claim: bool = False


class Answer(Mark, ReviewContext):
    id: Identifier


@contextmanager
def authorized(request: Request, permission: str | None = None, *, touch: bool = True):
    env = service(request)
    with env.database.session(write=touch) as db:
        at = env.clock()
        device = devices.authorize(
            db, request.headers.get("authorization", ""), at, permission=permission, touch=touch
        )
        yield db, device, at


@router.post("/pair")
def pair(request: Request, data: Pair):
    env = service(request)
    env.limiter.attempt("pair", env.clock())
    with env.database.session(write=True) as db:
        return devices.pair(db, data.code, env.clock())


@router.post("/plan")
def plan(request: Request):
    with authorized(request) as (db, device, at):
        # Older collectors validate a closed schema and cannot confirm a
        # rescan separately from an ordinary window covering the same time.
        current = request.headers.get("x-shiwen-metadata") == "1"
        data = devices.plan(db, device, at, include_requests=current)
        if current:
            data["metadata_clock"] = True
        return data


def _background(request: Request) -> bool:
    """Use the stronger restriction if multiple layers provide collection flags."""
    return any(
        value.strip().casefold() not in {"0", "false"}
        for header in request.headers.getlist("x-shiwen-background")
        for value in header.split(",")
    )


@router.post("/ingest")
def receive(request: Request, data: Batch):
    background = _background(request)
    with authorized(request, "sync", touch=False) as (db, device, at):
        permit = ingest.preflight(db, device, data, at, background=background)
    prepared = ingest.prepare(data, permit)
    with authorized(request, "sync") as (db, device, at):
        # This optional hint only withholds a coverage claim. It is not
        # part of the sealed packet, authorization or idempotency proof.
        replay = any(
            value.strip() == "1"
            for header in request.headers.getlist("x-shiwen-replay")
            for value in header.split(",")
        )
        result = ingest.store(db, device, prepared, at, background=background, replay=replay)
    service(request).pipeline.wake.set()
    return result


@router.post("/verify")
def verify(request: Request, data: Verify):
    if _background(request) and not data.background:
        data = data.model_copy(update={"background": True})
    with authorized(request, "sync", touch=False) as (db, device, at):
        return devices.verify(db, device, data, at)


@router.post("/access")
def access(request: Request, data: Access):
    with authorized(request, "lookup") as (db, device, _):
        scope = devices.require_scope(db, device, data.scope_id, session_id=data.session_id)
        return {"enabled": True, "revision": scope["revision"]}


def _search(request: Request, data: Lookup, manual: bool):
    from .lookup import lookup

    with authorized(request, "lookup") as (db, device, at):
        devices.require_scope(
            db, device, data.scope_id, revision=data.revision, session_id=data.session_id
        )
        return lookup(db, data, at, manual=manual, device_id=device["id"])


@router.post("/lookup")
def find(request: Request, data: Lookup):
    return _search(request, data, False)


@router.post("/search")
def search(request: Request, data: Lookup):
    return _search(request, data, True)


@router.post("/today")
def today(request: Request, data: Today):
    with authorized(request, "review") as (db, device, at):
        settings = prefs(db)
        options = catalog.options(db)
        ids, recipient = data.grants(db, device)
        if not data.claim:
            items = learning.daily(db, at, scope_ids=ids, **options)
            if data.scope_id is not None:
                items = [
                    review
                    for review in items
                    if learning.was_claimed(db, review["id"], at, recipient=recipient)
                ]
        elif (
            not settings.reminders
            or datetime.fromtimestamp(at, ZONE).strftime("%H:%M") < settings.remind_time
        ):
            items = []
        else:
            items = learning.claim(db, at, scope_ids=ids, recipient=recipient, **options)
        return {"day": day(at), "reviews": items}


@router.post("/delivered")
def delivered(request: Request, data: Acknowledgement):
    with authorized(request, "review") as (db, device, at):
        ids, recipient = data.grants(db, device)
        success = learning.delivered(db, data.day, at, scope_ids=ids, recipient=recipient)
        return {"delivered": success}


@router.post("/review")
def review(request: Request, data: Answer):
    with authorized(request, "review") as (db, device, at):
        ids, recipient = data.grants(db, device)
        if data.scope_id is not None and not learning.was_claimed(db, data.id, at, recipient=recipient):
            raise Problem("review_unavailable", 403)
        return learning.act(
            db,
            data.id,
            data.action,
            at,
            version=data.version,
            confirm=data.confirm,
            via="codex",
            scope_ids=ids,
            confirmed_only=prefs(db).confirmed_only,
        )
