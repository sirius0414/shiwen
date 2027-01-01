"""Authenticated preview, explicit consent and one-step execution. No unattended worker."""

from __future__ import annotations

import hmac
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Request
from pydantic import Field

from .. import auth
from ..contracts import Input, Locale
from ..db import Problem, digest, uid, update
from ..gateway import GatewayError, connections
from ..model_api import ExpectedRevision, PreviewID, _problem, _service, seal_preview
from . import delivery, reconnect, repeat, sampling, session
from .validation import checkpoint

router = APIRouter(prefix="/distillation")
Key = Annotated[str, Field(pattern="^[a-f0-9]{32}$")]
Material = Literal["filtered", "stored"]


class Selection(Input):
    expected_revision: ExpectedRevision
    language: Locale
    scopes: list[Key] = Field(min_length=1, max_length=64)
    count: int = Field(default=40, ge=1, le=sampling.MAX_GROUPS)
    include_restored: bool = False
    mode: Literal["sample", "all"] = "sample"
    material: Material = "filtered"


class Batch(Input):
    batch: Key


class Shelf(Batch):
    window: int = Field(ge=1)


class Group(Batch):
    group: Key


class Grade(Group):
    review: Literal["", "useful", "unnecessary", "missing", "incorrect", "uncertain"]


class Repeat(Batch):
    preview_id: PreviewID


class Skip(Group):
    preview_id: PreviewID


class Resume(Batch):
    preview_id: PreviewID
    confirmed_timeout: PreviewID | None = None
    max_calls: int = Field(ge=1, le=100000)
    max_cost_micros: int = Field(ge=0, le=100_000_000_000)
    approvals: list[PreviewID] = Field(default_factory=list, max_length=session.MAX_APPROVALS)
    material: Material = "filtered"
    restored_turns: int = Field(default=0, ge=0, le=sampling.MAX_GROUPS * 512)


class Next(Batch):
    run: Key
    cursor: ExpectedRevision


class Discard(Batch):
    forget: bool = True


def _route(env, policy):
    try:
        return env.gateway.require_ready("generate", expected_revision=policy)
    except GatewayError as error:
        raise _problem(error) from None


def _seal(request, batch, *data):
    return seal_preview(
        request, bytes.fromhex(batch["secret"]), batch["created"], batch["id"], batch["policy"], *data
    )


def _view(request, db, batch):
    data = session.summary(db, batch)
    data["preview_id"] = _seal(
        request,
        batch,
        "preview",
        batch["cursor"],
        data["blocked_group"],
        data["mode"],
        data["material"],
        data["window"],
        [(g["id"], g["state"], g["protected"], g["review"]) for g in data["groups"]],
    )
    if (
        data["blocked_group"]
        and batch["state"] == "paused"
        and data["usage"]["calls"] < batch["max_calls"]
        and (receipt := delivery.unresolved(db, batch))
        and delivery.can_retry(db, batch, receipt)
    ):
        data["timeout_retry"] = {
            "position": receipt["position"],
            "stage": receipt["stage"],
            "started_at": receipt["started_at"],
            "elapsed_ms": receipt["elapsed_ms"],
            "confirmation": _seal(
                request,
                batch,
                "timeout",
                data["preview_id"],
                receipt,
                batch["max_calls"],
                batch["max_cost"],
            ),
        }
    return data


def _owner(request, run):
    return digest("distillation", request.cookies.get(auth.COOKIE), run)


def _expire(request, env):
    with auth.session(request, write=True) as db:
        session.expire(db, env.clock())


@router.get("")
def status(request: Request):
    env = _service(request, write=True)
    _expire(request, env)
    with auth.session(request) as db:
        batch = session.current(db)
        return {"sources": sampling.sources(db), "batch": _view(request, db, batch) if batch else None}


@router.post("/preview")
def preview(request: Request, data: Selection):
    env = _service(request, write=True)
    _expire(request, env)
    route = _route(env, data.expected_revision)
    with auth.session(request) as db:
        if session.current(db):
            raise Problem("trial_exists", 409)
        selection = sampling.select(
            db,
            data.scopes,
            route,
            policy=data.expected_revision,
            language=data.language,
            limit=data.count,
            seed=uid(),
            include_restored=data.include_restored,
            mode=data.mode,
            stored=data.material == "stored",
        )
    with auth.session(request, write=True) as db:
        batch = session.save(
            db, selection, data.expected_revision, data.language, data.count, env.clock()
        )
        return _view(request, db, batch)


@router.post("/repeat")
def repeat_sample(request: Request, data: Repeat):
    env = _service(request, write=True)
    _expire(request, env)
    with auth.session(request) as db:
        batch = session.current(db, data.batch)
    route = _route(env, batch["policy"])
    with auth.session(request, write=True) as db:
        batch = session.current(db, data.batch)
        view = _view(request, db, batch)
        if not hmac.compare_digest(view["preview_id"], data.preview_id):
            raise Problem("stale_preview", 409)
        if not view["repeatable"]:
            raise Problem("trial_busy", 409)
        return _view(request, db, repeat.prepare(db, batch, route, env.clock()))


def _inspection_route(request: Request, data: Batch, env):
    _expire(request, env)
    with auth.session(request) as db:
        batch = session.current(db, data.batch)
    try:
        return _route(env, batch["policy"])
    except Problem as exc:
        if exc.code != "credential" or not env.gateway.credentials:
            raise
        # Reviewing an existing local report does not require an outbound credential.
        selected = env.gateway.status()["config"]["generate"]
        with auth.session(request) as db:
            if not selected or not reconnect.offer(db, request, env, selected, batch["policy"]):
                raise
            return connections.load(db, selected)[0]


@router.post("/shelf")
def shelf(request: Request, data: Shelf):
    env = _service(request, write=True)
    route = _inspection_route(request, data, env)
    with auth.session(request) as db:
        batch = session.current(db, data.batch)
        return session.shelf(db, batch, route, data.window)


@router.post("/group")
def group(request: Request, data: Group):
    env = _service(request, write=True)
    route = _inspection_route(request, data, env)
    with auth.session(request) as db:
        batch = session.current(db, data.batch)
        member = session.member(db, batch, data.group)
        detail = session.details(db, batch, member, route)
        detail["approvals"] = {
            str(i): _seal(request, batch, "turn", member["stamp"], i) for i in detail["protected"]
        }
        return detail


@router.post("/start")
def start(request: Request, data: Resume):
    env = _service(request, write=True)
    _expire(request, env)
    with auth.session(request) as db:
        batch = session.current(db, data.batch)
    route = _route(env, batch["policy"])
    if route.paid and not data.max_cost_micros:
        raise Problem("budget", 409)
    with auth.session(request, write=True) as db:
        batch = session.current(db, data.batch)
        if batch["flight"] or batch["state"] == "complete":
            raise Problem("trial_busy", 409)
        view = _view(request, db, batch)
        if data.material != view["material"] or not hmac.compare_digest(
            view["preview_id"], data.preview_id
        ):
            raise Problem("stale_preview", 409)
        expected = []
        restored_turns = 0
        queued = 0
        for item in session.groups(db, batch):
            if item["state"] != "queued" or item["position"] > view["window"]["last"]:
                continue
            queued += 1
            branch, _ = session.book_for(db, batch, item, route)
            if data.material == "stored":
                restored_turns += len(branch.restored)
            else:
                for i in branch.restored:
                    expected.append(_seal(request, batch, "turn", item["stamp"], i))
        if data.restored_turns != restored_turns or sorted(data.approvals) != sorted(expected):
            raise Problem("restored_protected", 403)
        if not queued:
            raise Problem("stale_version", 409)
        retry_task = ""
        if data.confirmed_timeout is not None:
            option = view.get("timeout_retry")
            if not option or not hmac.compare_digest(data.confirmed_timeout, option["confirmation"]):
                raise Problem("stale_preview", 409)
            if data.max_calls != batch["max_calls"] or data.max_cost_micros != batch["max_cost"]:
                raise Problem("trial_limit", 409)
            retry_task = delivery.unresolved(db, batch)["task_key"]
        elif view["blocked_group"]:
            raise Problem("unknown_usage", 409)
        run = uid()
        update(
            db,
            "distill_batches",
            batch["id"],
            state="active",
            owner=_owner(request, run),
            skipped=session.approve_window(batch, view["window"], retry_task),
            cursor=batch["cursor"] + 1,
            max_calls=data.max_calls,
            max_cost=data.max_cost_micros,
            reason="",
        )
        return {"batch": _view(request, db, session.current(db, data.batch)), "run": run}


@router.post("/next")
def step(request: Request, data: Next):
    env = _service(request, write=True)
    _expire(request, env)
    with auth.session(request) as db:
        batch = session.current(db, data.batch)
    route = _route(env, batch["policy"])
    with auth.session(request, write=True) as db:
        batch = session.current(db, data.batch)
        if (
            not hmac.compare_digest(batch["owner"], _owner(request, data.run))
            or data.cursor != batch["cursor"]
        ):
            raise Problem("stale_preview", 409)
        pending = session.claim(db, batch, route, env.clock())
        if pending is None:
            return _view(request, db, session.current(db, data.batch))

    def authorized():
        try:
            with auth.session(request) as db:
                return session.authorized(db, pending, env.clock())
        except Problem:
            return False

    result = None
    code = ""
    delay = None
    try:
        response = env.gateway.generate(
            task_id=pending.task,
            **pending.request.arguments(),
            trial=True,
            expected_revision=pending.policy,
            authorize=authorized,
            background=False,
        )
        result = checkpoint(pending.request, response)
    except GatewayError as exc:
        code = exc.code
        if exc.response_stage and not pending.request.legacy:
            result = {
                "error": code,
                "diagnosis": {"cause": exc.response_stage, "field": exc.response_field or "response"},
            }
        delay = exc.retry_after
    with auth.session(request, write=True) as db:
        session.finish(db, pending, env.clock(), result, code)
        data_out = _view(request, db, session.current(db, data.batch))
        if code == "rate_limit":
            data_out["retry_after"] = delay or 60
        return data_out


@router.post("/pause")
def pause(request: Request, data: Batch):
    env = _service(request, write=True)
    _expire(request, env)
    with auth.session(request, write=True) as db:
        batch = session.current(db, data.batch)
        if batch["state"] == "active":
            # A call already submitted may finish. A new one requires a fresh foreground start.
            update(db, "distill_batches", data.batch, state="paused")
        return _view(request, db, session.current(db, data.batch))


@router.post("/skip")
def skip(request: Request, data: Skip):
    env = _service(request, write=True)
    _expire(request, env)
    with auth.session(request, write=True) as db:
        batch = session.current(db, data.batch)
        if not hmac.compare_digest(_view(request, db, batch)["preview_id"], data.preview_id):
            raise Problem("stale_preview", 409)
        session.skip_unconfirmed(db, batch, data.group)
        return _view(request, db, session.current(db, data.batch))


@router.post("/review")
def review(request: Request, data: Grade):
    env = _service(request, write=True)
    _expire(request, env)
    with auth.session(request, write=True) as db:
        batch = session.current(db, data.batch)
        item = session.member(db, batch, data.group)
        if item["state"] not in ("done", "held") or json.loads(item["totals"]).get("unconfirmed"):
            raise Problem("stale_version", 409)
        session.check_branch(db, batch, item)
        update(db, "distill_groups", data.group, review=data.review)
        return _view(request, db, batch)


@router.post("/discard")
def discard(request: Request, data: Discard):
    env = _service(request, write=True)
    _expire(request, env)
    with auth.session(request, write=True) as db:
        batch = session.current(db, data.batch)
        if batch["flight"] or batch["state"] == "active":
            raise Problem("trial_busy", 409)
        if data.forget:
            db.execute("DELETE FROM distill_cache")
        db.execute("DELETE FROM distill_batches WHERE id=?", (data.batch,))
        db.execute("DELETE FROM local_config WHERE key=?", (session.MATERIAL_KEY,))
        return {"discarded": True}
