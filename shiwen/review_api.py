"""Browser review and learning history."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import Field

from . import catalog, learning
from .auth import service, session
from .contracts import Identifier, Input, Locale
from .db import prefs

router = APIRouter()


class Practice(Input):
    knowledge_id: Identifier
    version_id: Identifier | None = None
    kind: str = Field(default="recall", max_length=32)
    locale: Locale | None = None


class Mark(Input):
    action: str = Field(max_length=32)
    version: int = Field(ge=0, lt=2**63)
    confirm: bool = False


class Reflection(Input):
    text: str = Field(min_length=1, max_length=4000)
    locale: Locale | None = None


class Replacement(Input):
    version: int = Field(ge=0, le=0)


class Sample(Input):
    kind: str = Field(min_length=1, max_length=32)
    hinted: bool
    same_day: bool
    model: str | None = Field(default=None, min_length=1, max_length=256)
    bucket: int | None = Field(default=None, ge=0, le=9)


class DetailQuery(Input):
    metric: str = Field(min_length=1, max_length=32)
    start: int = Field(ge=0, lt=32503680000)
    stop: int = Field(gt=0, le=32503680000)
    domain: str | None = Field(default=None, max_length=120)
    topic_id: str | None = Field(default=None, max_length=256)
    knowledge_id: Identifier | None = None
    sample: Sample | None = None
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, lt=2**63)


@router.get("/review")
def summary(
    request: Request,
    start: int | None = None,
    stop: int | None = None,
    offset: int = 0,
    limit: int = 100,
    domain: str | None = None,
    repeated_only: bool = False,
):
    with session(request) as db:
        return learning.summary(
            db,
            service(request).clock(),
            start=start,
            stop=stop,
            offset=offset,
            limit=limit,
            domain=domain,
            repeated_only=repeated_only,
        )


@router.get("/review/plan")
def plan(request: Request, offset: int = 0):
    with session(request) as db:
        return learning.plan(db, service(request).clock(), catalog.options(db), offset=offset)


@router.get("/review/insights")
def insights(
    request: Request,
    start: int | None = None,
    stop: int | None = None,
    locale: Locale | None = None,
):
    with session(request) as db:
        return learning.insights(
            db, service(request).clock(), start=start, stop=stop, locale=locale or prefs(db).locale
        )


@router.get("/review/{knowledge_id}")
def history(request: Request, knowledge_id: Identifier):
    with session(request) as db:
        return learning.timeline(db, knowledge_id, service(request).clock())


@router.post("/review/details")
def details(request: Request, data: DetailQuery):
    with session(request) as db:
        return learning.details(db, service(request).clock(), **data.model_dump())


@router.post("/review/practice")
def practice(request: Request, data: Practice):
    with session(request, write=True) as db:
        settings = prefs(db)
        return learning.practice(
            db,
            data.knowledge_id,
            service(request).clock(),
            version_id=data.version_id,
            kind=data.kind,
            locale=data.locale or settings.locale,
            confirmed_only=settings.confirmed_only,
        )


@router.post("/review/{review_id}")
def mark(request: Request, review_id: Identifier, data: Mark):
    with session(request, write=True) as db:
        return learning.act(
            db,
            review_id,
            data.action,
            service(request).clock(),
            version=data.version,
            confirm=data.confirm,
            confirmed_only=prefs(db).confirmed_only,
        )


@router.post("/review/{review_id}/reflect")
def reflect(request: Request, review_id: Identifier, data: Reflection):
    with session(request, write=True) as db:
        settings = prefs(db)
        return learning.reflect(
            db,
            review_id,
            data.text,
            service(request).clock(),
            locale=data.locale or settings.locale,
            confirmed_only=settings.confirmed_only,
        )


@router.post("/review/{review_id}/replace")
def replace(request: Request, review_id: Identifier, data: Replacement):
    with session(request, write=True) as db:
        return learning.replace(db, review_id, service(request).clock(), catalog.options(db))
