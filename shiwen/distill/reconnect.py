"""Restore one reviewed trial across a session-only credential renewal."""

from __future__ import annotations

import hmac
import json
from dataclasses import dataclass
from sqlite3 import Connection

from fastapi import Request

from .. import auth
from ..db import Problem, insert, one, put, rows, uid
from ..gateway import connections
from ..model_api import seal_preview
from . import session
from .contract import SUPPORTED


def offer(db: Connection, request: Request, env, selected: str, revision: int) -> dict | None:
    """Allow a fresh owner decision only for the same configured recipient and evidence."""
    now = env.clock()
    batch = session.current(db)
    if (
        not batch
        or batch["policy"] != revision
        or batch["protocol"] not in SUPPORTED
        or now >= batch["created"] + session.LIFETIME
        or (batch["flight"] and batch["lease_until"] > now)
    ):
        return None
    config = one(db, "SELECT settings FROM gateway_settings WHERE revision=?", (revision,))
    if not config:
        return None
    settings = json.loads(config["settings"])
    if settings["generate"] != selected or not settings["daily_calls"] or settings["background"]:
        return None
    routes = connections.load(db, selected)
    if not routes or not env.gateway.credentials.session_missing(routes[0], now):
        return None
    groups = session.groups(db, batch)
    if not groups or any(g["state"] == "stale" for g in groups):
        return None
    sources = rows(
        db,
        """SELECT id,kind,label,revision FROM scopes WHERE enabled AND NOT paused AND allow_model
            AND retention='body' AND id IN (SELECT scope_id FROM distill_groups WHERE batch=?)
            ORDER BY kind,id""",
        (batch["id"],),
    )
    if {s["id"] for s in sources} != {g["scope_id"] for g in groups}:
        return None
    other = rows(
        db,
        """SELECT id,revision FROM scopes WHERE allow_model
            AND id NOT IN (SELECT scope_id FROM distill_groups WHERE batch=?) ORDER BY id""",
        (batch["id"],),
    )
    preview = seal_preview(
        request,
        bytes.fromhex(batch["secret"]),
        batch["created"],
        "reconnect",
        batch["id"],
        batch["cursor"],
        batch["policy"],
        routes[0].version,
        sources,
        other,
        [(g["id"], g["stamp"], g["state"], g["review"]) for g in groups],
    )
    return {
        "preview_id": preview,
        "sources": [s["label"] for s in sources],
        "groups": len(groups),
        "other_sources": len(other),
    }


@dataclass(repr=False)
class Checkpoints:
    batch: dict
    members: list[dict]
    cached: list[dict]
    origin: int

    @property
    def scopes(self) -> frozenset[str]:
        return frozenset(g["scope_id"] for g in self.members)

    def restore(self, db: Connection, revision: int) -> None:
        # A policy change clears all trials and caches. Restore only the verified snapshot
        # in this same transaction. Never transfer a runner or an approval to a new grant.
        batch = self.batch | {
            "policy": revision,
            "cursor": self.batch["cursor"] + 1,
            "secret": uid(),
            "owner": "",
        }
        if batch["state"] == "active":
            batch.update(state="paused", reason="interrupted")
        insert(db, "distill_batches", **batch)
        put(
            db,
            session.MATERIAL_KEY,
            {"batch": batch["id"], "revision": revision, "origin": self.origin},
        )
        for group in self.members:
            session.check_branch(db, batch, group)
            insert(db, "distill_groups", **group)
        for entry in self.cached:
            insert(db, "distill_cache", **entry)


def capture(
    db: Connection, request: Request, env, selected: str, revision: int, preview: str
) -> Checkpoints:
    if not auth.logged_in(db, request):
        raise Problem("unauthorized", 401)
    current = offer(db, request, env, selected, revision)
    if not current or not hmac.compare_digest(current["preview_id"], preview):
        raise Problem("stale_preview", 409)
    session.expire(db, env.clock())
    batch = session.current(db)
    if not batch or batch["flight"]:
        raise Problem("trial_busy", 409)
    members = rows(db, "SELECT * FROM distill_groups WHERE batch=?", (batch["id"],))
    cached = rows(
        db,
        """SELECT c.* FROM distill_cache c JOIN distill_groups g
             ON g.stamp=c.stamp AND g.anchor=c.anchor WHERE g.batch=?""",
        (batch["id"],),
    )
    return Checkpoints(batch, members, cached, session.material_policy(db, batch))
