"""Authenticated connection management and a metered, source-free generation check."""

from __future__ import annotations

import secrets
from typing import Annotated, Literal

from fastapi import APIRouter, Request
from pydantic import Field, SecretStr, ValidationError

from . import auth, tasks
from .contracts import Alias, Input
from .db import Problem, digest, one, uid, val
from .distill import reconnect
from .gateway import GatewayError
from .gateway import connections as links
from .gateway.config import digest as gateway_digest
from .gateway.protocol import ResponseCheck
from .model_api import ExpectedRevision, PreviewID, _problem, _service, settings_changed

router = APIRouter(prefix="/models/connections")
Identity = Annotated[str, Field(pattern=r"^web-[a-f0-9]{32}$")]
Version = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Existing(Input):
    expected_revision: ExpectedRevision
    id: Identity
    version: Version


class Reconnect(Existing):
    api_key: SecretStr = Field(repr=False)
    preview_id: PreviewID
    authorize_sources: bool
    allow_charges: bool


class Endpoint(Input):
    expected_revision: ExpectedRevision
    id: Identity | None = None
    version: Version | None = None
    protocol: links.Protocol
    base_url: str = Field(min_length=1, max_length=512, repr=False)
    api_key: SecretStr | None = Field(default=None, repr=False)


class Edit(Endpoint):
    label: Alias
    model: str = Field(min_length=1, max_length=160)
    reasoning_effort: links.ReasoningEffort | None = None
    format: Literal["json_schema", "json_object"] = "json_schema"
    remember: bool = False
    activate: bool = False
    allow_charges: bool = False
    input_micros: int = Field(default=0, ge=0, le=10_000_000_000)
    output_micros: int = Field(default=0, ge=0, le=10_000_000_000)
    daily_calls: int = Field(default=0, ge=0, le=100000)
    daily_cost_micros: int = Field(default=0, ge=0, le=100_000_000_000)


class Probe(Existing):
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")


def _lookup(request: Request, data: Existing | Endpoint):
    env = _service(request, write=True)
    if not env.gateway.credentials or env.temporary:
        raise Problem("authorization", 403)
    if request.url.scheme != "https" and request.url.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise Problem("https_required", 403)
    with auth.session(request) as db:
        if data.expected_revision != tasks.policy_version(db):
            raise Problem("stale_config", 409)
        expires = val(db, "SELECT expires_at FROM sessions WHERE digest=?", (links.caller.get(),))
        if not expires:
            raise Problem("unauthorized", 401)
        current = links.load(db, data.id) if data.id else []
        old = current[0] if current else None
        if (data.id and not old) or ((old.version if old else None) != data.version):
            raise Problem("stale_config", 409)
    return env, old, expires


def _key(data: Endpoint | Reconnect, old: links.ConnectionRoute | None, base: str) -> str | None:
    if data.api_key is not None:
        key = data.api_key.get_secret_value()
        if not key or len(key) > 8192 or not key.isascii() or not key.isprintable() or " " in key:
            raise Problem("connection_key", 400)
        if len(key) >= 6 and key in base:
            raise Problem("connection_url", 400)
        return key
    if not old or old.base_url != base or old.protocol != data.protocol:
        raise Problem("connection_key", 400)
    return None


@router.post("/models")
def models(request: Request, data: Endpoint):
    env, old, _ = _lookup(request, data)
    address = links.endpoint(data.base_url)
    key = _key(data, old, address)
    credentials = env.gateway.credentials
    if key is None:
        stamp = credentials.stamp(old, env.clock())
        key = credentials.bearer(old, stamp, env.clock())
    options = links.available_models(address, key, env.gateway.transport)
    _lookup(request, data)
    return {"models": options}


def _commit(request, env, data, old, new, config):
    snapshot = None

    def preserve(db):
        nonlocal snapshot
        snapshot = reconnect.capture(db, request, env, old.id, data.expected_revision, data.preview_id)

    def write(db, revision, reauthorize):
        if isinstance(data, Reconnect) and not snapshot:
            raise Problem("stale_preview", 409)
        renewed = snapshot.scopes if snapshot else frozenset()
        settings_changed(request, env, renewed=renewed)(db, revision, reauthorize)
        links.save(db, old, new)
        if snapshot:
            snapshot.restore(db, revision)

    if config is not None:
        return env.gateway.save_settings(
            config,
            expected_revision=data.expected_revision,
            pending=new,
            on_save=write,
            before_reconnect=preserve if isinstance(data, Reconnect) else None,
        )
    with auth.session(request, write=True) as db:
        if tasks.policy_version(db) != data.expected_revision:
            raise Problem("stale_config", 409)
        links.save(db, old, new)
    return data.expected_revision


@router.post("/reconnect")
def reconnect_trial(request: Request, data: Reconnect):
    env, old, expires = _lookup(request, data)
    if not data.authorize_sources or not data.allow_charges:
        raise Problem("consent", 403)
    key = _key(data, old, old.base_url)
    if old.remember or not key or len(key) >= 6 and (key in old.label or key in old.model):
        raise Problem("connection_key", 400)
    config = env.gateway.status()["config"]
    if config["generate"] != old.id or not env.gateway.credentials.session_missing(old, env.clock()):
        raise Problem("stale_config", 409)
    new = old.model_copy(update={"slot": uid()})
    return _save(request, env, data, old, new, config, expires)


@router.post("")
def save_connection(request: Request, data: Edit):
    env, old, expires = _lookup(request, data)
    base = links.endpoint(data.base_url)
    key = _key(data, old, base)
    store = env.gateway.credentials
    if key is None and (old.remember != data.remember or not store.stamp(old, env.clock())):
        raise Problem("connection_key", 400)
    if key and len(key) >= 6 and (key in data.label or key in data.model):
        raise Problem("invalid_config", 400)
    if bool(data.input_micros) != bool(data.output_micros):
        raise Problem("connection_prices", 400)
    effort = data.reasoning_effort
    if (
        "reasoning_effort" not in data.model_fields_set
        and old
        and (old.model, old.protocol, old.base_url) == (data.model.strip(), data.protocol, base)
    ):
        effort = old.reasoning_effort
    try:
        new = links.ConnectionRoute(
            id=old.id if old else "web-" + uid(),
            slot=uid() if key else old.slot,
            label=data.label.strip(),
            protocol=data.protocol,
            base_url=base,
            model=data.model.strip(),
            reasoning_effort=effort,
            format=data.format,
            operations=["generate", "verify"],
            remember=data.remember,
            input_micros=data.input_micros,
            output_micros=data.output_micros,
        )
    except ValidationError:
        raise Problem("invalid_config", 400) from None
    if new.id in env.gateway.routes:
        raise Problem("invalid_config", 409)
    settings = env.gateway.status()["config"]
    if old and key and old.id == settings["generate"] and store.session_missing(old, env.clock()):
        # A browser left open before the restart may still submit the ordinary editor.
        with auth.session(request) as db:
            if reconnect.offer(db, request, env, old.id, data.expected_revision):
                raise Problem("trial_reconnect_required", 409)
    selected = new.id in (settings["generate"], settings["verify"])
    config = None
    if data.activate or selected:
        if not data.allow_charges or not data.daily_calls:
            raise Problem("consent", 403)
        if new.paid and not data.daily_cost_micros:
            raise Problem("budget", 400)
        if new.unpriced and (data.daily_cost_micros or settings["daily_cost_micros"]):
            raise Problem("connection_prices", 400)
        config = settings | {
            "generate": new.id if data.activate else settings["generate"],
            "daily_calls": data.daily_calls,
            "daily_cost_micros": data.daily_cost_micros,
            "allow_paid": True,
            "background": False,
        }
    return _save(request, env, data, old, new, config, expires)


def _save(request, env, data, old, new, config, expires):
    store = env.gateway.credentials
    if data.api_key is not None:
        store.put(new, data.api_key, expires)
    try:
        revision = _commit(request, env, data, old, new, config)
    except GatewayError as exc:
        if data.api_key is not None:
            store.forget(new)
        raise _problem(exc) from None
    except BaseException:
        if data.api_key is not None:
            store.forget(new)
        raise
    if old and old.account != new.account:
        store.forget(old)
    return {"id": new.id, "version": new.version, "revision": revision}


@router.post("/remove")
def remove(request: Request, data: Existing):
    env, old, _ = _lookup(request, data)
    settings = env.gateway.status()["config"]
    config = None
    for operation in ("generate", "verify"):
        if settings[operation] == old.id:
            settings[operation] = None
            config = settings
    if config and not any(config[k] for k in ("generate", "verify", "embed")):
        config.update(daily_calls=0, background=False)
    try:
        _commit(request, env, data, old, None, config)
    except GatewayError as exc:
        raise _problem(exc) from None
    env.gateway.credentials.forget(old)
    return {"removed": True}


_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"answer": {"type": "integer"}},
    "required": ["answer"],
}


@router.post("/test")
def test_connection(request: Request, data: Probe):
    env, route, _ = _lookup(request, data)
    gateway = env.gateway
    try:
        if gateway.require_ready("generate", expected_revision=data.expected_revision) != route:
            raise Problem("connection_inactive", 409)
    except GatewayError as exc:
        raise _problem(exc) from None
    task = digest("connection-check", route.id, route.version, data.expected_revision, data.request_id)
    numbers = [secrets.randbelow(90) + 10 for _ in range(2)]

    def authorized():
        try:
            with auth.session(request) as db:
                return tasks.policy_version(db) == data.expected_revision and links.load(
                    db, route.id
                ) == [route]
        except Problem:
            return False

    check = ResponseCheck()
    try:
        result = gateway.generate(
            task_id=task,
            expected_revision=data.expected_revision,
            authorize=authorized,
            instructions="Add the two supplied integers. Return only a JSON object with the integer sum in answer.",
            payload={"numbers": numbers},
            schema=_SCHEMA,
            response_check=check,
        )
    except GatewayError as exc:
        if exc.code == "invalid_output":
            raise Problem(check.failure, 400) from None
        raise _problem(exc) from None
    if type(result["answer"]) is not int or result["answer"] != sum(numbers):
        raise Problem("connection_answer", 409)
    with auth.session(request) as db:
        receipt = one(
            db,
            """SELECT metered,input_tokens,output_tokens,cost_micros,elapsed_ms
                           FROM gateway_attempts WHERE task_key=? AND state='complete'""",
            (gateway_digest("generate", task),),
            required=True,
        )
        if not receipt["metered"] or route.unpriced:
            receipt["cost_micros"] = None
    return {
        "model": route.model,
        "model_match": check.model_match,
        "numbers": numbers,
        "answer": sum(numbers),
        "usage": receipt,
    }
