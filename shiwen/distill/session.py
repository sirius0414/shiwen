"""Small transactional checkpoints for one owner-controlled, resumable foreground batch."""

from __future__ import annotations

import json
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from sqlite3 import Connection

from ..db import Problem, digest, encode, get, insert, one, rows, uid, update, val
from ..gateway import GatewayError, Route
from ..tasks import policy_version
from . import delivery, sampling
from .contract import LEGACY, SUPPORTED, VERSION
from .engine import Report, advance
from .packets import Book, Request

LIFETIME = 7 * 86400
LEASE = 300
MATERIAL_KEY = "distill.material_policy"
MAX_APPROVALS = 3072


def current(db: Connection, identity: str | None = None) -> dict | None:
    batch = one(db, "SELECT * FROM distill_batches WHERE singleton=1")
    if identity and (not batch or batch["id"] != identity or batch["policy"] != policy_version(db)):
        raise Problem("stale_version", 409)
    return batch


def expire(db: Connection, now: int):
    db.execute(
        f"DELETE FROM distill_batches WHERE created<=? OR protocol NOT IN ({','.join('?' for _ in SUPPORTED)})",
        (now - LIFETIME, *SUPPORTED),
    )
    db.execute(
        """DELETE FROM local_config WHERE key=? AND NOT EXISTS (
           SELECT 1 FROM distill_batches WHERE id=json_extract(local_config.value,'$.batch')
             AND policy=json_extract(local_config.value,'$.revision'))""",
        (MATERIAL_KEY,),
    )
    db.execute(
        """DELETE FROM distill_cache WHERE created<=? AND NOT EXISTS(
        SELECT 1 FROM distill_groups WHERE stamp=distill_cache.stamp)""",
        (now - LIFETIME,),
    )
    db.execute(
        """UPDATE distill_batches SET state='paused',reason='interrupted',owner='',flight='',
        lease_until=0,cursor=cursor+1 WHERE flight<>'' AND lease_until<=?""",
        (now,),
    )


def material_policy(db: Connection, batch: dict) -> int:
    # An explicitly reconnected trial keeps its original evidence and work fingerprints.
    # Authorization and new preview receipts always use the current gateway revision.
    record = get(db, MATERIAL_KEY, {})
    if record.get("batch") == batch["id"] and record.get("revision") == batch["policy"]:
        return record["origin"]
    return batch["policy"]


def check_branch(db: Connection, batch: dict, group: dict) -> sampling.Snapshot:
    if group["state"] == "stale" or batch["protocol"] not in SUPPORTED:
        raise Problem("stale_version", 409)
    manifest = json.loads(batch["skipped"])
    branch = sampling.load(
        db,
        group["anchor"],
        policy=material_policy(db, batch),
        language=batch["language"],
        stored=manifest["material"] == "stored",
        protocol=batch["protocol"],
        namespace=manifest.get("namespace", ""),
    )
    if branch.stamp != group["stamp"] or branch.scope != group["scope_id"]:
        raise Problem("stale_version", 409)
    return branch


def _manifest(selection: sampling.Selection, limit: int) -> dict:
    """Only counts and window endpoints are persisted alongside skipped reasons."""
    endpoints = []
    approvals = 0
    start = 0
    coverage = []
    for index, entry in enumerate(selection.selected):
        branch = entry.branch
        protected = 0 if selection.stored else len(branch.restored)
        if index - start == limit or approvals + protected > MAX_APPROVALS:
            endpoints.append(index)
            start, approvals = index, 0
        approvals += protected
        counts = Counter(branch.decisions)
        coverage.append(
            [counts["intact"], counts["excerpt"], len(branch.decisions), counts["context_only"]]
        )
    endpoints.append(len(selection.selected))
    return {
        "mode": selection.mode,
        "material": "stored" if selection.stored else "filtered",
        "include_restored": selection.include_restored,
        "skipped": selection.skipped,
        "held": selection.held,
        "endpoints": endpoints,
        "coverage": coverage,
        "approved_end": 0,
    }


def _window(manifest: dict, position: int) -> dict:
    ends = manifest["endpoints"]
    index = bisect_left(ends, position)
    return {
        "index": index + 1,
        "total": len(ends),
        "first": (ends[index - 1] if index else 0) + 1,
        "last": ends[index],
    }


def approve_window(batch: dict, window: dict, retry_task: str = "") -> str:
    manifest = json.loads(batch["skipped"])
    manifest["approved_end"] = window["last"]
    manifest.pop("retry_task", None)
    if retry_task:
        manifest["retry_task"] = retry_task
    return encode(manifest)


def save(
    db: Connection, selection: sampling.Selection, policy: int, language: str, limit: int, now: int
):
    expire(db, now)
    if policy != policy_version(db):
        raise Problem("stale_config", 409)
    if current(db):
        raise Problem("trial_exists", 409)
    if not selection.selected:
        raise Problem(
            "trial_empty",
            409,
            {
                "skipped": dict(selection.skipped),
                "available": selection.available,
                "held": dict(selection.held),
            },
        )
    batch = uid()
    insert(
        db,
        "distill_batches",
        id=batch,
        policy=policy,
        language=language,
        protocol=VERSION,
        created=now,
        secret=uid(),
        requested=limit,
        available=selection.available,
        skipped=encode(_manifest(selection, limit)),
    )
    for position, entry in enumerate(selection.selected, 1):
        branch = entry.branch
        if (
            sampling.load(
                db, branch.anchor, policy=policy, language=language, stored=selection.stored
            ).stamp
            != branch.stamp
        ):
            raise Problem("stale_version", 409)
        insert(
            db,
            "distill_groups",
            id=uid(),
            batch=batch,
            position=position,
            bucket=entry.bucket,
            stamp=branch.stamp,
            anchor=branch.anchor,
            scope_id=branch.scope,
            pages=entry.pages,
            messages=len({line.mid for line in branch.lines}),
            protected=len(branch.restored),
            input_bound=entry.upper,
            reservation=entry.reserve,
        )
    return current(db, batch)


def groups(db: Connection, batch: dict) -> list[dict]:
    return rows(
        db,
        """SELECT g.*,s.kind AS source,s.label FROM distill_groups g
                     JOIN scopes s ON s.id=g.scope_id WHERE g.batch=? ORDER BY g.position""",
        (batch["id"],),
    )


def member(db: Connection, batch: dict, group_id: str) -> dict:
    return one(
        db,
        "SELECT * FROM distill_groups WHERE batch=? AND id=?",
        (batch["id"], group_id),
        required=True,
    )


def usage(db: Connection, batch: dict, group_id: str = "") -> dict:
    return one(
        db,
        """SELECT count(*) AS calls, coalesce(sum(a.input_tokens),0) AS input_tokens,
           coalesce(sum(a.output_tokens),0) AS output_tokens,coalesce(sum(a.cost_micros),0) AS cost_micros,
           coalesce(sum(a.metered=0 OR a.state IN ('reserved','uncertain')),0) AS uncertain,
           coalesce(sum(c.stage='read'),0) AS reading,coalesce(sum(c.stage='context'),0) AS supplements,
           coalesce(sum(c.stage='draft'),0) AS synthesis
           FROM distill_charges c JOIN gateway_attempts a ON a.task_key=c.task_key
           WHERE c.batch=? AND a.state<>'unsent' AND (?='' OR c.group_id=?)""",
        (batch["id"], group_id, group_id),
        required=True,
    )


def blocked_group(db: Connection, batch: dict) -> str | None:
    """An unresolved receipt remains billable even after its group has been set aside."""
    receipt = delivery.unresolved(db, batch)
    return receipt["group_id"] if receipt else None


def skip_unconfirmed(db: Connection, batch: dict, identity: str):
    if batch["flight"] or batch["state"] != "paused":
        raise Problem("trial_busy", 409)
    if blocked_group(db, batch) != identity:
        raise Problem("stale_preview", 409)
    group = member(db, batch, identity)
    if group["state"] != "queued":
        raise Problem("stale_version", 409)
    check_branch(db, batch, group)
    update(db, "distill_groups", identity, state="held", totals=encode({"issues": 1, "unconfirmed": 1}))
    stop(db, batch, "")
    _complete(db, batch)


def may_compare(db: Connection, batch: dict, manifest: dict, billed: dict) -> bool:
    """Allow another explicit baseline on a protocol upgrade, never an unconfirmed delivery."""
    upgrade = batch["protocol"] in SUPPORTED and batch["protocol"] != VERSION
    return bool(
        batch["state"] == "complete"
        and not batch["flight"]
        and manifest["mode"] == "sample"
        and (upgrade or "previous" not in manifest)
        and (not billed["uncertain"] or (upgrade and delivery.settled_timeouts(db, batch)))
    )


def summary(db: Connection, batch: dict) -> dict:
    public = (
        "id",
        "policy",
        "language",
        "created",
        "requested",
        "available",
        "state",
        "cursor",
        "max_calls",
        "max_cost",
        "reason",
        "lease_until",
    )
    manifest = json.loads(batch["skipped"])
    items = []
    previous = manifest.get("previous")
    for group in groups(db, batch):
        counts = one(
            db,
            """SELECT count(*) AS steps,coalesce(sum(stage='read'),0) AS scans
                         FROM distill_cache WHERE stamp=? AND stage<>'baseline'""",
            (group["stamp"],),
        )
        item = {
            key: group[key]
            for key in (
                "id",
                "position",
                "bucket",
                "source",
                "label",
                "pages",
                "messages",
                "protected",
                "state",
                "review",
                "input_bound",
                "reservation",
            )
        }
        if previous and group["state"] != "stale":
            saved = val(
                db,
                """SELECT json_extract(result,'$.totals') FROM distill_cache
                          WHERE stamp=? AND request='baseline'""",
                (group["stamp"],),
            )
            if saved:
                item["previous_totals"] = json.loads(saved)
        position = group["position"]
        intact, excerpts, turns, context_only = manifest["coverage"][position - 1]
        item.update(
            intact=intact,
            excerpts=excerpts,
            turns=turns,
            context_only=context_only,
            window=bisect_left(manifest["endpoints"], position) + 1,
        )
        items.append(item | counts | {"totals": json.loads(group["totals"])})
    first_pending = next((item["position"] for item in items if item["state"] == "queued"), None)
    billed = usage(db, batch)
    return {key: batch[key] for key in public} | {
        "groups": items,
        "mode": manifest["mode"],
        "material": manifest["material"],
        "window": _window(manifest, first_pending or manifest["endpoints"][-1]),
        "skipped": manifest["skipped"],
        "held": manifest["held"],
        "usage": billed,
        "previous_usage": usage(db, previous) if previous else None,
        "organized": batch["protocol"] == VERSION,
        "repeatable": bool(
            may_compare(db, batch, manifest, billed)
            and 1 <= len(items) <= sampling.MAX_GROUPS
            and len(items) == len(manifest["coverage"])
            and all(
                g["state"] in ("done", "held") and not g["totals"].get("unconfirmed") for g in items
            )
        ),
        "blocked_group": blocked_group(db, batch) if not batch["flight"] else None,
        "busy": bool(batch["flight"]),
    }


def cached(db: Connection, stamp: str) -> dict[str, dict]:
    return {
        key: json.loads(item)
        for key, item in db.execute(
            "SELECT request,result FROM distill_cache WHERE stamp=? AND stage<>'baseline'", (stamp,)
        )
    }


def book_for(db: Connection, batch: dict, group: dict, route: Route) -> tuple[sampling.Branch, Book]:
    snapshot = check_branch(db, batch, group)
    try:
        branch, book = sampling.prepare(
            snapshot,
            route,
            batch["language"],
            include_restored=json.loads(batch["skipped"])["include_restored"],
            protocol=batch["protocol"],
        )
    except GatewayError:
        raise Problem("stale_version", 409) from None
    if len(book.pages) != group["pages"] or len(branch.restored) != group["protected"]:
        raise Problem("stale_version", 409)
    return branch, book


def _parts(book: Book) -> list[dict]:
    return [
        p.wire() | {"start": p.line.offset + p.start, "end": p.line.offset + p.end}
        for p in book.parts.values()
    ]


def details(db: Connection, batch: dict, group: dict, route: Route) -> dict:
    branch, book = book_for(db, batch, group, route)
    result = advance(book, cached(db, group["stamp"]))
    info = {
        "id": group["id"],
        "parts": _parts(book),
        "decisions": branch.decisions,
        "protected": [] if book.stored else list(branch.restored),
        "old": [],
        "report": None,
        "pages": [],
    }
    info["usage"] = usage(db, batch, group["id"])
    manifest = json.loads(batch["skipped"])
    if earlier := manifest.get("previous"):
        saved = val(
            db,
            "SELECT result FROM distill_cache WHERE stamp=? AND request='baseline'",
            (group["stamp"],),
        )
        if not saved:
            raise Problem("stale_version", 409)
        baseline = json.loads(saved)
        prior = baseline["report"]
        for item in prior["items"]:
            if item["via"] == "copy":
                question, answer = branch.lines
                item.update(
                    title=question.text,
                    question=question.text,
                    claims=[
                        {"kind": "answer", "text": answer.text, "basis": "assistant", "evidence": []}
                    ],
                )
        old_book = Book(
            branch.lines,
            route,
            batch["language"],
            stored=book.stored,
            legacy=earlier["protocol"] == LEGACY,
            editorial=earlier["protocol"] == VERSION,
        )
        info["previous"] = {
            "parts": _parts(old_book) if old_book.parts != book.parts else None,
            "report": prior,
            "review": baseline["review"],
            "usage": usage(db, earlier, baseline["id"]),
        }
    for page in book.pages:
        data = page.payload
        info["pages"].append(
            {
                "packet": data["packet"],
                "upper": page.upper,
                "core": [p["ref"] for u in data["core"] for p in u["parts"]],
                "background": data["background"],
            }
        )
    mids = [line.mid for line in branch.lines if line.role == "user"]
    # Keep comparisons entirely local. Neither earlier titles nor prior answers are in the model book.
    info["old"] = rows(
        db,
        f"""SELECT DISTINCT a.knowledge_id,a.status,a.question,a.answer,a.eligible,
                               a.conditions,a.exceptions,k.preference,k.pinned,v.manual
                          FROM parts p JOIN active_versions a ON a.knowledge_id=p.knowledge_id
                          JOIN knowledge k ON k.id=a.knowledge_id JOIN versions v ON v.id=a.version_id
                          WHERE p.message_id IN ({",".join("?" for _ in mids)}) ORDER BY a.question""",
        mids,
    )
    if json.loads(group["totals"]).get("unconfirmed"):
        info["report"] = {"items": [], "changes": [], "issues": ["unknown_usage"]}
    elif isinstance(result, Report) and group["state"] in ("done", "held"):
        for item in result.items:
            if item["via"] == "copy":
                q, a = [book.parts[r] for r in item["refs"]]
                item.update(
                    title=q.text,
                    question=q.text,
                    claims=[
                        {
                            "kind": "answer",
                            "text": a.text,
                            "basis": "assistant",
                            "evidence": [
                                {"ref": a.ref, "start": a.start, "end": a.end, "role": a.line.role}
                            ],
                        }
                    ],
                )
            if item["status"] in ("draft", "reference"):
                answer = "\n".join(
                    claim["text"] for claim in item["claims"] if claim["kind"] == "answer"
                )
                item["matches"] = [
                    row["knowledge_id"]
                    for row in info["old"]
                    if row["question"] == item["question"]
                    and row["answer"] == answer
                    and not row["conditions"]
                    and not row["exceptions"]
                ]
        info["report"] = {
            "items": result.items,
            "changes": result.changes,
            "issues": result.issues,
            "diagnostics": result.diagnostics,
        }
    elif group["state"] == "held":
        info["report"] = {"items": [], "changes": [], "issues": ["duplicate"]}
    return info


def shelf(db: Connection, batch: dict, route: Route, window: int) -> list[dict]:
    """Rebuild a local reading list from validated decisions, never raw cached responses."""
    if batch["state"] != "complete" or batch["protocol"] != VERSION:
        raise Problem("trial_busy", 409)
    manifest = json.loads(batch["skipped"])
    if not 1 <= window <= len(manifest["endpoints"]):
        raise Problem("stale_preview", 409)
    out = []
    for group in groups(db, batch):
        if _window(manifest, group["position"])["index"] != window:
            continue
        totals = json.loads(group["totals"])
        if group["state"] not in ("done", "held") or not (
            totals.get("draft") or totals.get("reference")
        ):
            continue
        _, book = book_for(db, batch, group, route)
        result = advance(book, cached(db, group["stamp"]))
        if not isinstance(result, Report) or result.totals != totals:
            raise Problem("stale_version", 409)
        for item in result.items:
            if item["status"] not in ("draft", "reference"):
                continue
            if item["via"] == "copy":
                question, answer = [book.parts[r].text for r in item["refs"]]
                title = question
                claims = [{"kind": "answer", "text": answer}]
            else:
                title, question = item["title"], item["question"]
                claims = [{"kind": c["kind"], "text": c["text"]} for c in item["claims"]]
            out.append(
                {
                    "group": group["id"],
                    "title": title,
                    "question": question,
                    "form": item.get("form", "concept"),
                    "claims": claims,
                    "combined": item.get("combined", 1),
                }
            )
    return out


def _status(db: Connection, group: dict, report: Report):
    update(
        db,
        "distill_groups",
        group["id"],
        state="held" if report.issues else "done",
        totals=encode(report.totals),
    )


def _complete(db: Connection, batch: dict):
    pending = val(
        db, "SELECT min(position) FROM distill_groups WHERE batch=? AND state='queued'", (batch["id"],)
    )
    if not pending:
        update(db, "distill_batches", batch["id"], state="complete", owner="", reason="")
    elif pending > json.loads(batch["skipped"])["approved_end"]:
        update(db, "distill_batches", batch["id"], state="paused", owner="", reason="next_window")


def stop(db: Connection, batch: dict, reason: str) -> None:
    update(
        db,
        "distill_batches",
        batch["id"],
        state="paused",
        reason=reason,
        flight="",
        lease_until=0,
        cursor=batch["cursor"] + 1,
        owner="",
    )


@dataclass(frozen=True, repr=False)
class Pending:
    batch: str
    group: str
    owner: str
    task: str
    key: str
    policy: int
    book: Book
    request: Request


def claim(db: Connection, batch: dict, route: Route, now: int) -> Pending | None:
    if batch["flight"] or batch["state"] != "active":
        raise Problem("trial_busy", 409)
    group = one(
        db,
        """SELECT * FROM distill_groups WHERE batch=? AND state='queued'
                    ORDER BY position LIMIT 1""",
        (batch["id"],),
    )
    if not group:
        _complete(db, batch)
        return None
    # A source edit can invalidate all remaining groups in a window
    # between calls. Never carry consent over to the next window.
    if group["position"] > json.loads(batch["skipped"])["approved_end"]:
        stop(db, batch, "next_window")
        return None
    try:
        branch, book = book_for(db, batch, group, route)
    except Problem:
        update(db, "distill_groups", group["id"], state="stale", review="", totals="{}")
        stop(db, batch, "stale_version")
        return None
    step = advance(book, cached(db, branch.stamp))
    if isinstance(step, Report):
        _status(db, group, step)
        update(db, "distill_batches", batch["id"], cursor=batch["cursor"] + 1)
        _complete(db, batch)
        return None
    size = usage(db, batch)
    # A comparison gets new checkpoints but never bypasses an unresolved
    # delivery for the same material and request.
    stamp = branch.stamp
    if json.loads(batch["skipped"]).get("namespace"):
        stamp = sampling.load(
            db,
            branch.anchor,
            policy=material_policy(db, batch),
            language=batch["language"],
            stored=book.stored,
            protocol=batch["protocol"],
        ).stamp
    work = digest(stamp, step.key)
    task, key = delivery.identity(batch, work)
    if receipt := delivery.unresolved(db, batch):
        if (
            receipt["group_id"] != group["id"]
            or receipt["work"] != work
            or receipt["task_key"] != key
            or json.loads(batch["skipped"]).get("retry_task") != key
            or not delivery.can_retry(db, batch, receipt)
        ):
            stop(db, batch, "unknown_usage")
            return None
        task, key = delivery.identity(batch, work, retry=True)
    elif val(
        db,
        """SELECT 1 FROM distill_charges c
         JOIN gateway_attempts a ON a.task_key=c.task_key WHERE c.work=? AND a.state<>'unsent'
         AND (a.state IN ('reserved','uncertain') OR a.metered=0)""",
        (work,),
    ):
        # The receipt is in another trial. Pin the duplicate to this exact group,
        # even if the next pending branch changes after source edits.
        update(db, "distill_groups", group["id"], totals=encode({"prior_unconfirmed": 1}))
        stop(db, batch, "unknown_usage")
        return None
    if size["calls"] >= batch["max_calls"] or size["cost_micros"] + step.reserve > batch["max_cost"]:
        stop(db, batch, "trial_limit")
        return None
    if val(db, "SELECT 1 FROM gateway_attempts WHERE task_key=? AND state<>'unsent'", (key,)):
        # A prior dispatch was billed but the worker lost its response. Never silently repeat it.
        update(db, "distill_groups", group["id"], state="held", totals=encode({"issues": 1}))
        stop(db, batch, "duplicate")
        return None
    db.execute(
        "INSERT OR IGNORE INTO distill_charges VALUES(?,?,?,?,?)",
        (key, work, batch["id"], group["id"], step.stage),
    )
    update(db, "distill_batches", batch["id"], flight=task, lease_until=now + LEASE, reason="")
    return Pending(batch["id"], group["id"], batch["owner"], task, key, batch["policy"], book, step)


def authorized(db: Connection, pending: Pending, now: int) -> bool:
    try:
        batch = current(db, pending.batch)
        if (
            batch["flight"] != pending.task
            or batch["owner"] != pending.owner
            or batch["lease_until"] <= now
            or now >= batch["created"] + LIFETIME
        ):
            return False
        check_branch(db, batch, member(db, batch, pending.group))
        return True
    except Problem:
        return False


def finish(db: Connection, pending: Pending, now: int, result: dict | None, code: str = ""):
    batch = current(db, pending.batch)
    if batch["flight"] != pending.task or batch["owner"] != pending.owner:
        raise Problem("stale_version", 409)
    if not authorized(db, pending, now):
        stop(db, batch, "stale_version")
        return
    group = member(db, batch, pending.group)
    receipt = one(
        db,
        "SELECT state,metered FROM gateway_attempts WHERE task_key=? AND state<>'unsent'",
        (pending.key,),
    )
    if not receipt:
        if code == "rate_limit":
            update(
                db,
                "distill_batches",
                batch["id"],
                flight="",
                lease_until=0,
                reason=code,
                cursor=batch["cursor"] + 1,
            )
        else:
            stop(db, batch, code or "interrupted")
        return
    if not receipt["metered"] or receipt["state"] in ("reserved", "uncertain"):
        stop(db, batch, "unknown_usage")
        return
    if result is None:
        result = (
            {"overflow": True}
            if code == "incomplete" and pending.request.stage == "read"
            else {"error": code or "invalid_output"}
        )
    if not pending.request.legacy and result.get("error") == "incomplete":
        result.setdefault("diagnosis", {"cause": "incomplete", "field": "response"})
    insert(
        db,
        "distill_cache",
        stamp=group["stamp"],
        request=pending.request.key,
        stage=pending.request.stage,
        anchor=group["anchor"],
        result=encode(result),
        created=now,
    )
    next_step = advance(pending.book, cached(db, group["stamp"]))
    if isinstance(next_step, Report):
        _status(db, group, next_step)
    update(
        db,
        "distill_batches",
        batch["id"],
        cursor=batch["cursor"] + 1,
        flight="",
        lease_until=0,
        reason="",
    )
    _complete(db, batch)
