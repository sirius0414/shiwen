"""Owner-initiated refresh of an existing question's local history links."""

from fastapi import APIRouter, Request

from . import catalog, matches
from .auth import session
from .contracts import Identifier, Input
from .db import Problem, one

router = APIRouter()


@router.post("/questions/{mid}/rematch")
def rematch(request: Request, mid: Identifier, data: Input):
    """Use only persisted projections and embeddings. Never start a model job."""
    with session(request, write=True) as db:
        one(
            db,
            "SELECT id FROM visible_messages WHERE id=? AND role='user'",
            (mid,),
            required=True,
        )
        if not matches.can_reconcile(db, mid):
            raise Problem("invalid_action", 409)
        matches.reconcile(db, mid)
        return catalog.question(db, mid)
