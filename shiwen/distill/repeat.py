"""Prepare one fresh, ordered comparison under the original expiry and material grants."""

from __future__ import annotations

import json
from dataclasses import asdict
from sqlite3 import Connection

from ..db import Problem, encode, insert, put, uid
from ..gateway import GatewayError, Route
from . import sampling, session
from .contract import VERSION
from .engine import Report, advance


def prepare(db: Connection, batch: dict, route: Route, now: int) -> dict:
    """Rebuild both plans inside one write transaction, without sampling or dispatch."""
    manifest = json.loads(batch["skipped"])
    groups = session.groups(db, batch)
    if (
        batch["state"] != "complete"
        or batch["flight"]
        or manifest["mode"] != "sample"
        or "previous" in manifest
        or not 1 <= len(groups) <= sampling.MAX_GROUPS
        or len(groups) != len(manifest["coverage"])
        or session.usage(db, batch)["uncertain"]
    ):
        raise Problem("trial_busy", 409)
    origin = session.material_policy(db, batch)
    identity = uid()
    manifest.update(
        approved_end=0, namespace=identity, previous={"id": batch["id"], "protocol": batch["protocol"]}
    )
    entries = []
    for position, old in enumerate(groups, 1):
        if old["position"] != position or old["state"] not in ("done", "held"):
            raise Problem("stale_version", 409)
        original, prior = session.book_for(db, batch, old, route)
        report = advance(prior, session.cached(db, old["stamp"]))
        totals = json.loads(old["totals"])
        if not isinstance(report, Report) or report.totals != totals:
            raise Problem("stale_version", 409)
        snapshot = sampling.load(
            db,
            old["anchor"],
            policy=origin,
            language=batch["language"],
            stored=manifest["material"] == "stored",
            namespace=identity,
        )
        try:
            branch, book = sampling.prepare(
                snapshot,
                route,
                batch["language"],
                include_restored=manifest["include_restored"],
            )
        except GatewayError:
            raise Problem("stale_version", 409) from None
        if (
            branch.lines != original.lines
            or branch.restored != original.restored
            or branch.decisions != original.decisions
            or branch.scope != original.scope
        ):
            raise Problem("stale_version", 409)
        # Preserve validated decisions and offsets, never raw messages, credentials or prior grants.
        baseline = encode(
            {"report": asdict(report), "totals": totals, "review": old["review"], "id": old["id"]}
        )
        entries.append((old, branch.stamp, book.pages, baseline))
    db.execute("DELETE FROM distill_batches WHERE id=?", (batch["id"],))
    insert(
        db,
        "distill_batches",
        id=identity,
        policy=batch["policy"],
        language=batch["language"],
        protocol=VERSION,
        created=batch["created"],
        secret=uid(),
        requested=batch["requested"],
        available=batch["available"],
        skipped=encode(manifest),
    )
    put(db, session.MATERIAL_KEY, {"batch": identity, "revision": batch["policy"], "origin": origin})
    for old, stamp, pages, baseline in entries:
        insert(
            db,
            "distill_groups",
            id=uid(),
            batch=identity,
            stamp=stamp,
            pages=len(pages),
            input_bound=sum(p.upper for p in pages),
            reservation=sum(p.reserve for p in pages),
            **{
                k: old[k] for k in ("position", "bucket", "anchor", "scope_id", "messages", "protected")
            },
        )
        insert(
            db,
            "distill_cache",
            stamp=stamp,
            request="baseline",
            stage="baseline",
            anchor=old["anchor"],
            result=baseline,
            created=now,
        )
    return session.current(db, identity)
