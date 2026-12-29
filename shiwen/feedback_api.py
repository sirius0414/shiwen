"""One foreground, transient exercise comparison. It cannot record a grade."""

from __future__ import annotations

import hmac
import secrets
import sqlite3

from fastapi import APIRouter, Request
from pydantic import Field

from . import auth, tasks
from .contracts import Identifier, Input, Locale
from .db import Problem, digest
from .gateway import GatewayError
from .learning import coaching
from .model_api import ExpectedRevision, PreviewID, _problem, _service, seal_preview
from .privacy import safe_for_model

router = APIRouter()
_PREVIEW_KEY = secrets.token_bytes(32)
_PREVIEW_SECONDS = 15 * 60


class ResponseText(Input):
    version_id: Identifier
    version: int = Field(default=0, ge=0, lt=2**63)
    text: str = Field(min_length=1, max_length=4000, repr=False)
    locale: Locale
    expected_revision: ExpectedRevision


class Confirm(ResponseText):
    preview_id: PreviewID
    confirm: bool


def _seal(
    request: Request,
    issued: int,
    data: ResponseText,
    material: coaching.Material,
    generation: dict,
    route: dict,
) -> str:
    # Short-lived, bound to this browser and process. Only the browser holds the
    # receipt. Neither an answer hash nor the answer is needed in the library.
    return seal_preview(
        request,
        _PREVIEW_KEY,
        issued,
        data.version,
        data.locale,
        data.text,
        material.identity,
        generation,
        route,
    )


def _material(db: sqlite3.Connection, review_id: str, data: ResponseText, at: int) -> coaching.Material:
    if tasks.policy_version(db) != data.expected_revision:
        raise Problem("stale_config", 409)
    material = coaching.material(
        db,
        review_id,
        version_id=data.version_id,
        version=data.version,
        text=data.text,
        locale=data.locale,
        at=at,
    )
    if isinstance(data, Confirm):
        coaching.current(db, review_id, at)
    return material


def _prepare(request: Request, review_id: str, data: ResponseText):
    env = _service(request, write=True)
    if isinstance(data, Confirm) and not data.confirm:
        raise Problem("consent", 403)
    if not data.text.strip():
        raise Problem("review_text")
    if not safe_for_model(data.text):
        raise Problem("protected", 409)
    with auth.session(request) as db:
        material = _material(db, review_id, data, env.clock())
    generation = {
        # Retrying in a different language, session, route or wording must not
        # turn an already delivered attempt into a second paid call.
        "task_id": digest("exercise-feedback", review_id, data.version_id),
        "expected_revision": data.expected_revision,
        "instructions": coaching.INSTRUCTIONS,
        "payload": material.payload,
        "schema": coaching.Suggestion.model_json_schema(),
    }
    try:
        route = env.gateway.preview_generation(**generation)
    except GatewayError as error:
        raise _problem(error) from None
    if isinstance(data, Confirm):
        issued = int(data.preview_id[:16], 16)
        if not 0 <= env.clock() - issued < _PREVIEW_SECONDS or not hmac.compare_digest(
            data.preview_id, _seal(request, issued, data, material, generation, route)
        ):
            raise Problem("stale_preview", 409)
    return env, material, generation, route


@router.post("/review/{review_id}/feedback/preview")
def preview(request: Request, review_id: Identifier, data: ResponseText):
    env, material, generation, route = _prepare(request, review_id, data)
    with auth.session(request, write=True) as db:
        at = int(env.clock())
        if _material(db, review_id, data, at) != material:
            raise Problem("stale_preview", 409)
        # Reading the reference is assistance even if the owner now cancels.
        review = coaching.hint(db, review_id, at)
        return {
            "preview_id": _seal(request, at, data, material, generation, route),
            "route": route,
            "payload": material.payload,
            "review": review,
        }


@router.post("/review/{review_id}/feedback")
def feedback(request: Request, review_id: Identifier, data: Confirm):
    env, material, generation, _ = _prepare(request, review_id, data)

    def authorized() -> bool:
        try:
            with auth.session(request) as db:
                return _material(db, review_id, data, env.clock()) == material
        except Problem:
            return False

    try:
        raw = env.gateway.generate(**generation, authorize=authorized, background=False)
        feedback = coaching.validate(raw, material.payload)
    except GatewayError as error:
        raise _problem(error) from None
    except (Problem, sqlite3.Error):
        raise
    except Exception:  # noqa: BLE001
        # Unexpected provider failures can contain submitted text or diagnostics.
        raise Problem("provider", 502) from None
    with auth.session(request) as db:
        at = env.clock()
        if _material(db, review_id, data, at) != material:
            raise Problem("stale_preview", 409)
        return {**feedback, "review": coaching.current(db, review_id, at)}
