"""Owner-initiated checks sent only to the separately configured review route."""

from __future__ import annotations

import hmac
import secrets
import sqlite3

from fastapi import APIRouter, Request
from pydantic import ValidationError

from . import answer_check, auth
from .contracts import Identifier, Input, Locale
from .db import Problem, insert
from .gateway import GatewayError
from .model_api import PreviewID, _problem, _service, seal_preview

router = APIRouter()
_PREVIEW_KEY = secrets.token_bytes(32)
_VALID_SECONDS = 15 * 60


class Selection(Input):
    version_id: Identifier
    locale: Locale


class Confirm(Selection):
    preview_id: PreviewID
    confirm: bool


def _prepare(request: Request, kid: str, data: Selection):
    env = _service(request, write=True)
    if isinstance(data, Confirm) and not data.confirm:
        raise Problem("consent", 403)
    with auth.session(request) as db:
        material = answer_check.material(db, kid, data.version_id)
    generation = material.generation(data.locale)
    try:
        route = env.gateway.preview_generation(**generation)
    except GatewayError as error:
        raise _problem(error) from None
    with auth.session(request) as db:
        if answer_check.material(db, kid, data.version_id) != material:
            raise Problem("stale_preview", 409)
    now = int(env.clock())
    issued = int(data.preview_id[:16], 16) if isinstance(data, Confirm) else now
    receipt = seal_preview(
        request, _PREVIEW_KEY, issued, data.locale, material.identity, generation, route
    )
    if isinstance(data, Confirm) and (
        not 0 <= now - issued < _VALID_SECONDS or not hmac.compare_digest(receipt, data.preview_id)
    ):
        raise Problem("stale_preview", 409)
    return env, material, generation, route, receipt


@router.post("/knowledge/{kid}/answer-check/preview")
def preview(request: Request, kid: Identifier, data: Selection):
    _, material, _, route, receipt = _prepare(request, kid, data)
    return {"preview_id": receipt, "route": route, "payload": material.payload}


@router.post("/knowledge/{kid}/answer-check")
def check(request: Request, kid: Identifier, data: Confirm):
    env, material, generation, _, _ = _prepare(request, kid, data)

    def authorized() -> bool:
        try:
            with auth.session(request) as db:
                return answer_check.material(db, kid, data.version_id) == material
        except Problem:
            return False

    try:
        raw = env.gateway.generate(**generation, authorize=authorized, background=False)
        answer = answer_check.Assessment.model_validate(raw)
    except GatewayError as error:
        raise _problem(error) from None
    except ValidationError:
        raise Problem("invalid_proposal", 409) from None
    except (Problem, sqlite3.Error):
        raise
    except Exception:  # noqa: BLE001
        # Provider diagnostics may include private source text.
        raise Problem("provider", 502) from None
    with auth.session(request, write=True) as db:
        if answer_check.material(db, kid, data.version_id) != material:
            raise Problem("stale_preview", 409)
        result = {"judgment": answer.judgment, "checked_at": int(env.clock())}
        insert(db, "answer_checks", version_id=data.version_id, **result)
        return result
