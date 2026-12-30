"""One explicitly requested comparison, bound to the two source revisions shown to the owner."""

from __future__ import annotations

from fastapi import APIRouter, Request

from . import auth, comparisons
from .contracts import Locale
from .db import Problem
from .gateway import GatewayError, protocol
from .gateway.connections import ConnectionRoute
from .model_api import ExpectedRevision, PreviewID, _problem, _service

router = APIRouter()


class Compare(comparisons.Selection):
    expected_revision: ExpectedRevision
    locale: Locale


class Confirm(Compare):
    preview_id: PreviewID


def _plan(db, data: Compare, at: int) -> comparisons.Material:
    plan = comparisons.material(db, data, data.expected_revision, data.locale, at)
    if isinstance(data, Confirm) and data.preview_id != plan.preview_id:
        raise Problem("stale_preview", 409)
    return plan


@router.post("/relations/preview")
def preview(request: Request, data: Compare):
    env = _service(request, write=True)
    with auth.session(request) as db:
        plan = _plan(db, data, env.clock())
    try:
        route = env.gateway.require_ready("generate", expected_revision=data.expected_revision)
        query = protocol.generation(
            route, comparisons.INSTRUCTIONS, plan.payload, comparisons.Proposal.model_json_schema()
        )
    except GatewayError as error:
        raise _problem(error) from None
    with auth.session(request) as db:
        at = env.clock()
        if plan != _plan(db, data, at):
            raise Problem("stale_preview", 409)
        return {
            "preview_id": plan.preview_id,
            "renewal": plan.renewal,
            "route": {
                "id": route.id,
                "profile": route.profile_label,
                "model": route.model,
                "kind": route.kind,
                "paid": route.paid,
                **({"connection": route.public()} if isinstance(route, ConnectionRoute) else {}),
                "max_output_tokens": route.max_output_tokens,
                "max_cost_micros": route.cost(len(query.data) + 256, route.max_output_tokens),
            },
            "payload": plan.payload,
            "proposal": comparisons.cached(db, plan, at),
        }


@router.post("/relations/propose")
def propose(request: Request, data: Confirm):
    env = _service(request, write=True)
    with auth.session(request) as db:
        at = env.clock()
        plan = _plan(db, data, at)
        existing = comparisons.cached(db, plan, at)
        if existing:
            return {"proposal": existing}

    def authorized() -> bool:
        try:
            with auth.session(request) as db:
                return _plan(db, data, env.clock()) == plan
        except Problem:
            return False

    try:
        raw = env.gateway.generate(
            task_id="compare:" + plan.preview_id,
            instructions=comparisons.INSTRUCTIONS,
            payload=plan.payload,
            schema=comparisons.Proposal.model_json_schema(),
            authorize=authorized,
            background=False,
            expected_revision=data.expected_revision,
        )
    except GatewayError as error:
        raise _problem(error) from None
    draft = comparisons.validate_proposal(raw, plan.payload)
    with auth.session(request, write=True) as db:
        if _plan(db, data, env.clock()) != plan:
            raise Problem("stale_preview", 409)
        comparisons.remember(db, plan, draft, env.clock())
        return {"proposal": draft}
