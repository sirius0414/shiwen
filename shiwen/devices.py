"""Device grants, single-use enrollment and per-device coverage."""

from __future__ import annotations

import json
import secrets
import unicodedata
from collections.abc import Iterable, Iterator
from datetime import date, datetime, time, timedelta
from heapq import merge
from sqlite3 import Connection

from . import mirrors, recheck
from .contracts import Batch, DeviceCreate, Scope, ScopeCreate, ScopePatch, ScopeProof, Settings, Verify
from .db import ZONE, Problem, day, digest, encode, insert, midnight, one, prefs, rows, uid, update, val
from .privacy import acceptable_location, receipt_reason, redact

Interval = tuple[int, int]


def in_progress(status: str, reason: str) -> bool:
    return status == "partial" and reason in ("continuation", "interrupted")


def enroll(db: Connection, request: DeviceCreate, at: int) -> dict:
    scope_ids = set(request.scope_ids)
    if any(not val(db, "SELECT enabled FROM scopes WHERE id=?", (sid,)) for sid in scope_ids):
        raise Problem("scope_denied", 403)
    identifier, code = uid(), secrets.token_urlsafe(20)
    insert(
        db,
        "devices",
        id=identifier,
        label=redact(request.label),
        permissions=encode(sorted(set(request.permissions))),
        pairing_digest=digest("pair", code),
        expires_at=at + 600,
    )
    db.executemany("INSERT INTO access_grants VALUES(?,?)", [(identifier, sid) for sid in scope_ids])
    return {"device_id": identifier, "code": code, "expires_at": at + 600}


def pair(db: Connection, code: str, at: int) -> dict:
    record = one(
        db,
        "SELECT id FROM devices WHERE enabled AND pairing_digest=? AND expires_at>?",
        (digest("pair", code), at),
    )
    if not record:
        raise Problem("invalid_pairing", 403)
    token = secrets.token_urlsafe(40)
    update(
        db,
        "devices",
        record["id"],
        pairing_digest=None,
        token_digest=digest("device", token),
        last_seen=at,
    )
    return {"device_id": record["id"], "token": token}


def revoke(db: Connection, device_id: str) -> None:
    update(db, "devices", device_id, enabled=0, token_digest=None, pairing_digest=None)
    db.execute("DELETE FROM backfills WHERE device_id=?", (device_id,))


def authorize(
    db: Connection, bearer: str, at: int, *, permission: str | None = None, touch: bool = True
) -> dict:
    if not bearer.startswith("Bearer "):
        raise Problem("unauthorized", 401)
    device = one(
        db,
        "SELECT id,label,permissions FROM devices WHERE enabled AND token_digest=?",
        (digest("device", bearer[7:]),),
    )
    if not device:
        raise Problem("unauthorized", 401)
    device["permissions"] = json.loads(device["permissions"])
    if permission and permission not in device["permissions"]:
        raise Problem("scope_denied", 403)
    if touch:
        update(db, "devices", device["id"], last_seen=at)
    device["scope_ids"] = [
        r[0]
        for r in db.execute(
            """SELECT s.id FROM scopes s JOIN access_grants g ON s.id=g.scope_id
        WHERE g.device_id=? AND s.enabled""",
            (device["id"],),
        )
    ]
    return device


def require_scope(
    db: Connection,
    device: dict,
    scope_id: str,
    *,
    revision: int | None = None,
    background: bool = False,
    session_id: str | None = None,
) -> dict:
    if scope_id not in device["scope_ids"]:
        raise Problem("scope_denied", 403)
    scope = one(db, "SELECT * FROM scopes WHERE id=? AND enabled", (scope_id,))
    if not scope:
        raise Problem("scope_denied", 403)
    if revision is not None and revision != scope["revision"]:
        raise Problem("grant_changed", 409)
    settings = prefs(db)
    if session_id is not None:
        if not scope["lookup"] or val(
            db, "SELECT 1 FROM exclusions WHERE scope_id=? AND thread_id=?", (scope_id, session_id)
        ):
            raise Problem("scope_denied", 403)
    else:
        if scope["paused"] or settings.paused:
            raise Problem("paused", 403)
        # A file selection is always a foreground action. General background
        # permission applies only to ongoing source collection.
        if background and (scope["kind"] == "snapshot" or not settings.background):
            raise Problem("background_denied", 403)
    return scope


def _overlap(scope: dict, main: dict) -> dict:
    return {
        **scope,
        "first_at": max(scope["first_at"], main["first_at"]),
        "paused": bool(scope["paused"] or main["paused"]),
    }


def collection_scope(db: Connection, scope: dict, did: str) -> dict | None:
    """Narrow new side reads, without changing retention of previously stored material."""
    if scope["kind"] != "side":
        return scope
    main = one(
        db,
        """SELECT s.id,s.revision,s.first_at,s.paused FROM scopes s JOIN access_grants g ON g.scope_id=s.id
           WHERE s.enabled AND s.kind='codex' AND s.account=? AND s.workspace=? AND s.project=?
           AND g.device_id=?""",
        (scope["account"], scope["workspace"], scope["project"], did),
    )
    if not main:
        return None
    return {
        **_overlap(scope, main),
        "parent_scope_id": main["id"],
        "parent_revision": main["revision"],
    }


def require_source(
    db: Connection,
    device: dict,
    scope_id: str,
    revision: int,
    parent: ScopeProof | None,
    *,
    background: bool,
) -> dict:
    """Authorize the current source and any required parent in one database snapshot."""
    scope = require_scope(db, device, scope_id, revision=revision, background=background)
    if scope["kind"] != "side":
        if parent is not None:
            raise Problem("scope_denied", 403)
    elif parent is None:
        raise Problem("parent_required", 403)
    else:
        main = require_scope(
            db, device, parent.scope_id, revision=parent.revision, background=background
        )
        if main["kind"] != "codex" or any(
            main[key] != scope[key] for key in ("account", "workspace", "project")
        ):
            raise Problem("scope_denied", 403)
        return _overlap(scope, main)
    return scope


def verify(db: Connection, device: dict, data: Verify, at: int) -> dict:
    try:
        scope = require_source(
            db, device, data.scope_id, data.revision, data.parent, background=data.background
        )
    except Problem as exc:
        # Earlier collectors sent two separate checks and discarded pending ciphertext
        # on a 403. Refuse this request while distinguishing a missing precondition
        # from revocation. A fresh collector must still prove both current grants.
        if (
            exc.code == "parent_required"
            and "window" not in data.model_fields_set
            and "parent" not in data.model_fields_set
        ):
            side = one(db, "SELECT * FROM scopes WHERE id=?", (data.scope_id,), required=True)
            allowed = collection_scope(db, side, device["id"])
            if allowed and not allowed["paused"]:
                raise Problem("parent_required", 428) from None
        raise
    if data.window and (data.window.start < scope["first_at"] or data.window.stop > at + 1):
        raise Problem("invalid_window")
    return {"enabled": True}


def device_list(db: Connection, at: int) -> list[dict]:
    result = rows(
        db,
        """SELECT id,label,enabled,permissions,last_seen,
                  CASE WHEN NOT enabled THEN 'revoked'
                       WHEN last_seen IS NOT NULL OR token_digest IS NOT NULL THEN 'paired'
                       WHEN expires_at<=? THEN 'expired'
                       ELSE 'pending' END AS state, expires_at
           FROM devices ORDER BY rowid DESC""",
        (at,),
    )
    for item in result:
        if item["state"] not in {"pending", "expired"}:
            item["expires_at"] = None
        item["enabled"] = bool(item["enabled"])
        item["permissions"] = json.loads(item["permissions"])
        item["scope_ids"] = [
            r[0]
            for r in db.execute("SELECT scope_id FROM access_grants WHERE device_id=?", (item["id"],))
        ]
    return result


def create_scope(db: Connection, data: ScopeCreate, at: int) -> str:
    if data.first_at > at:
        raise Problem("invalid_window")
    if unicodedata.normalize("NFKC", data.workspace).strip().casefold() in {
        "shared",
        "business",
        "enterprise",
        "organization",
        "organisation",
        "organizational",
        "团队",
        "企业",
        "教育版",
        "team",
        "edu",
        "组织",
        "共享",
    }:
        raise Problem("personal_only", 403)
    key = uid()
    values = data.model_dump(exclude={"personal"})
    for field in ("account", "workspace", "project", "label"):
        if not values[field].strip() or redact(values[field]) != values[field]:
            raise Problem("invalid_alias")
    if val(
        db,
        "SELECT 1 FROM scopes WHERE kind=? AND account=? AND workspace=? AND project=?",
        (data.kind, data.account, data.workspace, data.project),
    ):
        raise Problem("scope_exists", 409)
    insert(db, "scopes", id=key, **values)
    return key


def cancel_inflight(db: Connection, scope_id: str, at: int) -> None:
    db.execute(
        """UPDATE jobs SET state='cancelled',reason='grant_changed',lease=lease+1,updated_at=?
        WHERE scope_id=? AND state NOT IN ('done','skipped','cancelled')""",
        (at, scope_id),
    )
    db.execute(
        "DELETE FROM checkpoints WHERE job_id IN (SELECT id FROM jobs WHERE scope_id=?)", (scope_id,)
    )


def restore_visibility(db: Connection, scope_id: str, at: int, prior: mirrors.Selection) -> None:
    from . import maintenance, projection

    prior.refresh(db, at)
    enabled = val(db, "SELECT enabled FROM scopes WHERE id=?", (scope_id,))
    if enabled and projection.reindex_scope(db, scope_id, inline_limit=64) is None:
        maintenance.restore_source(db, scope_id, at)


def patch_scope(db: Connection, scope_id: str, patch: ScopePatch, at: int) -> dict:
    from . import learning, maintenance, retrieval

    prior = one(db, "SELECT * FROM scopes WHERE id=?", (scope_id,), required=True)
    if patch.expected_revision is not None and prior["revision"] != patch.expected_revision:
        raise Problem("grant_changed", 409)
    values = patch.model_dump(exclude_none=True, exclude={"expected_revision"})
    changes = {k: v for k, v in values.items() if prior[k] != v}
    if "label" in changes:
        changes["label"] = redact(changes["label"])
    if changes.get("first_at", 0) > at:
        raise Problem("invalid_window")
    resume, pending_mirrors = False, []
    if set(changes) - {"label"}:
        only_pause = (
            set(changes) - {"label"} == {"paused"} and prior["enabled"] and prior["allow_model"]
        )
        if not only_pause or changes["paused"]:
            db.execute("DELETE FROM source_pauses WHERE scope_id=?", (scope_id,))
        if only_pause and changes["paused"]:
            db.execute(
                """INSERT INTO source_pauses(scope_id,resume_revision,policy,day)
                   SELECT ?,?,revision,? FROM gateway_settings WHERE singleton=1
                     AND json_extract(settings,'$.background') AND json_extract(settings,'$.daily_calls')>0""",
                (scope_id, prior["revision"] + 2, day(at)),
            )
        changes["revision"] = prior["revision"] + 1
        if prior["enabled"] and "enabled" not in changes:
            resume, pending_mirrors = maintenance.unfinished(db, scope_id)
        cancel_inflight(db, scope_id, at)
    owners = (
        mirrors.for_scope(db, scope_id, toggle="enabled" in changes)
        if changes.keys() & {"enabled", "first_at"}
        else None
    )
    update(db, "scopes", scope_id, **changes)
    if changes.get("enabled") is False:
        learning.invalidate(db, at, scope_id=scope_id)
        retrieval.delete_scope(db, scope_id)
    elif changes.get("allow_model") is False or changes.get("first_at", 0) > prior["first_at"]:
        # A version vector can reflect more than its anchor. Rebuild only by
        # explicit request after the source's read window narrows.
        retrieval.clear_vectors(db, scope_id=scope_id)
    # Restored libraries start with every scope disabled. Inspect eligible
    # evidence only once its source has been explicitly reopened.
    if changes.get("enabled") is True or (
        "first_at" in changes
        and changes["first_at"] < prior["first_at"]
        and changes.get("enabled", prior["enabled"])
    ):
        from . import claim_upgrade, knowledge_exclusion, replies

        knowledge_exclusion.backfill(db, at, scope_id)
        replies.reconcile(db, at, scope_id)
        claim_upgrade.reconcile(db, at, scope_id)
    if owners:
        if "enabled" in changes:
            restore_visibility(db, scope_id, at, owners)
        else:
            owners.refresh(db, at)
    if resume:
        maintenance.restore_source(db, scope_id, at)
    if pending_mirrors:
        maintenance.restore_mirrors(db, scope_id, pending_mirrors, at, can_hide=False)
    actual = one(db, "SELECT * FROM scopes WHERE id=?", (scope_id,), required=True)
    if "revision" in changes and actual["enabled"]:
        from . import context, practice_upgrade, tasks

        if changes.get("enabled") is True:
            practice_upgrade.step(db, at, scope_id)
        deferred = not actual["paused"] and maintenance.defer_rules(db, scope_id, at)
        for mid, dirty in db.execute(
            """SELECT id,dirty FROM visible_messages WHERE scope_id=? AND role='user'
                AND (dirty OR status='queued') ORDER BY sent_at,external_id""",
            (scope_id,),
        ):
            if actual["paused"] or deferred:
                # Restores never carry temporary checks or work queues. A re-enabled
                # library is readable before collection has permission to resume.
                if dirty:
                    context.hold(db, mid)
            else:
                tasks.enqueue(db, mid, at, manual=maintenance.local_only(db, scope_id, mid, at))
        if not actual["paused"] and not deferred:
            db.execute("DELETE FROM source_pauses WHERE scope_id=?", (scope_id,))
    return actual


def union(periods: Iterable[Interval]) -> list[Interval]:
    result: list[Interval] = []
    for start, stop in sorted(periods):
        if start >= stop:
            continue
        if result and result[-1][1] >= start:
            result[-1] = (result[-1][0], max(result[-1][1], stop))
        else:
            result.append((start, stop))
    return result


def subtract(periods: Iterable[Interval], covered: Iterable[Interval]) -> list[Interval]:
    result = []
    spans = iter(union(covered))
    overlap = next(spans, None)
    for start, stop in union(periods):
        while overlap and overlap[1] <= start:
            overlap = next(spans, None)
        while overlap and overlap[0] < stop:
            if overlap[0] > start:
                result.append((start, overlap[0]))
            start = max(start, overlap[1])
            if start >= stop:
                break
            overlap = next(spans, None)
        if start < stop:
            result.append((start, stop))
    return result


def defer_replay(db: Connection, did: str, batch: Batch, at: int) -> None:
    """A delayed upload can establish an earlier scan, not a new observation."""
    start = max(batch.start, midnight(day(at)) - recheck.HOT)
    if batch.request_id or start >= batch.stop:
        return
    observed = batch.observed_at or batch.stop
    parent = batch.parent.scope_id if batch.parent else None
    # A sealed receipt may reappear after an independent, newer full scan.
    # A receipt time alone cannot establish the time the source was read.
    proof = ""
    params = ()
    if batch.parent:
        proof = """ AND EXISTS(SELECT 1 FROM side_receipts p WHERE
            p.device_id=r.device_id AND p.batch_id=r.batch_id
            AND p.parent_scope_id=? AND p.parent_revision=?)"""
        params = (parent, batch.parent.revision)
    # An accepted stop is at most one second past its receipt. Use that
    # bound to search only recent records, keeping the +1 second edge.
    later = val(
        db,
        f"""SELECT 1 FROM receipts r WHERE device_id=? AND scope_id=?
        AND revision=? AND complete AND start<=? AND stop>? AND created_at>=? {proof} LIMIT 1""",
        (did, batch.scope_id, batch.revision, start, observed, observed, *params),
    )
    db.execute(
        """INSERT OR IGNORE INTO history_refresh(device_id,batch_id,scope_id,parent_id,observed,opened,remaining)
           VALUES (?,?,?,?,?,?,?)""",
        (
            did,
            batch.batch_id,
            batch.scope_id,
            parent,
            observed,
            at,
            None if later else encode([(start, batch.stop)]),
        ),
    )


def resolve_replays(db: Connection, did: str, batch: Batch) -> None:
    """Retire exactly the seconds covered by a new terminal result, even across a split."""
    observed = batch.observed_at or batch.stop
    active = rows(
        db,
        """SELECT batch_id,remaining FROM history_refresh
        WHERE device_id=? AND scope_id=? AND remaining IS NOT NULL
        AND (observed<? OR observed=?)""",
        (did, batch.scope_id, observed, batch.observed_at),
    )
    for task in active:
        ranges = json.loads(task["remaining"])
        left = subtract(ranges, [(batch.start, batch.stop)])
        # Keep any uncertain remainder if an abnormal number of tiny slots fragments it.
        if len(left) > 16:
            left = [(left[0][0], left[-1][1])]
        encoded = encode(left) if left else None
        if encoded != task["remaining"]:
            db.execute(
                "UPDATE history_refresh SET remaining=? WHERE device_id=? AND batch_id=?",
                (encoded, did, task["batch_id"]),
            )


def pending_checks(db: Connection, did: str, sid: str, *, as_of: int | None = None) -> list[Interval]:
    active = db.execute(
        """SELECT remaining FROM history_refresh WHERE device_id=? AND scope_id=?
        AND remaining IS NOT NULL AND opened<=?""",
        (did, sid, as_of if as_of is not None else 2**63 - 1),
    )
    return union(part for (remaining,) in active for part in json.loads(remaining))


def coverage_intervals(db: Connection, did: str, sid: str) -> list[Interval]:
    return [
        (r[0], r[1])
        for r in db.execute(
            """SELECT w.start,w.stop FROM windows w JOIN scopes s ON s.id=w.scope_id
               WHERE w.device_id=? AND w.scope_id=? AND s.kind IN (?,?) ORDER BY w.start""",
            (did, sid, *recheck.HISTORY_KINDS),
        )
    ]


def mark(
    db: Connection,
    did: str,
    sid: str,
    interval: Interval,
    complete: bool,
    request_id: str | None = None,
) -> None:
    periods = coverage_intervals(db, did, sid)
    if complete and request_id:
        # An earlier sealed packet may cover the same seconds without having
        # performed the rescan. Only a receipt for this exact request clears it.
        db.execute(
            """DELETE FROM backfills WHERE device_id=? AND scope_id=? AND start>=? AND stop<=?
               AND request_id=?""",
            (did, sid, *interval, request_id),
        )
    new = union([*periods, interval]) if complete else subtract(periods, [interval])
    if periods != new:
        db.execute("DELETE FROM windows WHERE device_id=? AND scope_id=?", (did, sid))
        db.executemany("INSERT INTO windows VALUES(?,?,?,?)", [(did, sid, a, b) for a, b in new])


def backfill(db: Connection, sid: str, selected: str, at: int) -> None:
    scope = one(db, "SELECT * FROM scopes WHERE id=? AND enabled", (sid,), required=True)
    start = max(scope["first_at"], midnight(selected))
    stop = min(midnight((date.fromisoformat(selected) + timedelta(days=1)).isoformat()), at)
    if stop <= start or scope["kind"] == "snapshot":
        raise Problem("invalid_window")
    if scope["kind"] not in recheck.HISTORY_KINDS:
        raise Problem("source_unavailable", 409)
    devices = rows(
        db,
        """SELECT d.id FROM devices d JOIN access_grants g ON g.device_id=d.id
        WHERE d.enabled AND d.token_digest IS NOT NULL AND g.scope_id=? AND instr(d.permissions,'"sync"')""",
        (sid,),
    )
    if not devices:
        raise Problem("no_device", 409)
    queued = False
    for device in devices:
        allowed = collection_scope(db, scope, device["id"])
        if not allowed:
            continue
        begin = max(start, allowed["first_at"])
        if stop <= begin:
            raise Problem("invalid_window")
        db.execute(
            """INSERT INTO backfills(device_id,scope_id,start,stop,requested_at,request_id)
               VALUES(?,?,?,?,?,?) ON CONFLICT(device_id,scope_id,start) DO UPDATE SET
               stop=excluded.stop,requested_at=excluded.requested_at,request_id=excluded.request_id""",
            (device["id"], sid, begin, stop, at, uid()),
        )
        queued = True
    if not queued:
        raise Problem("parent_required", 403)


def _daily_at(at: int, hhmm: str) -> int:
    return int(
        datetime.combine(date.fromisoformat(day(at)), time.fromisoformat(hhmm), ZONE).timestamp()
    )


def describe(
    db: Connection,
    scope: dict,
    at: int,
    settings: Settings,
    device_id: str | None = None,
    *,
    include_requests: bool = True,
) -> dict:
    sid = scope["id"]
    requests: dict[Interval, str] = {}
    intervals, due_at = [], at
    if device_id and scope["kind"] == "side":
        allowed = collection_scope(db, scope, device_id)
        scope = allowed if allowed else {**scope, "paused": True}
    if device_id and scope["kind"] != "snapshot" and scope["enabled"] and not scope["paused"]:
        lower = scope["first_at"]
        periods = coverage_intervals(db, device_id, sid)
        missing = list(uncovered(lower, at, periods))
        recent = one(
            db,
            """SELECT created_at,status,reason,complete FROM receipts WHERE device_id=? AND scope_id=?
               ORDER BY created_at DESC,rowid DESC LIMIT 1""",
            (device_id, sid),
        )
        last = recent["created_at"] if recent else 0
        if recent and recent["complete"] and periods:
            # Finishing yesterday's frozen task today must not suppress today's scan.
            last = min(last, periods[-1][1])
        if settings.mode == "daily":
            today = _daily_at(at, settings.daily_time)
            due_at = today + (86400 if last >= today else 0)
            # Resume an overdue, previously authorized scan before today's normal run.
            previous = today - 86400
            if last < previous and lower < previous and any(a < previous for a, _ in missing):
                due_at = at
        else:
            due_at = last + settings.interval_minutes * 60
        if include_requests and scope["kind"] in recheck.HISTORY_KINDS:
            requests = {
                (max(a, lower), min(b, at)): request_id
                for a, b, request_id in db.execute(
                    """SELECT start,stop,request_id FROM backfills
                       WHERE device_id=? AND scope_id=? ORDER BY start""",
                    (device_id, sid),
                )
                if max(a, lower) < min(b, at)
            }
        requested = list(requests)
        if requested or recent and in_progress(recent["status"], recent["reason"]):
            due_at = at
        hot = max(lower, midnight(day(at)) - recheck.HOT)
        if any(b > hot and a < at for a, b in pending_checks(db, device_id, sid, as_of=at)):
            due_at = at
        # A failed older page must not invalidate the current interval on retry.
        # Leave a continuous first import intact. Explicit dates take priority.
        if requested:
            # Keep even adjacent requests independent. A partial scan today
            # must not invalidate a successful, explicitly requested date.
            intervals = list(requested)
            intervals.extend(subtract([(hot, at)], requested))
            intervals.extend(subtract(missing, [*requested, (hot, at)]))
        else:
            intervals = union([(hot, at), *(p for p in missing if p[1] > hot)])
            intervals.extend(p for p in missing if p[1] <= hot)
        if due_at <= at and not requested and not (scope["paused"] or settings.paused):
            sweep = recheck.next_sweep(db, device_id, scope, at)
            if sweep and not any(a < sweep.stop and b > sweep.start for a, b in intervals):
                intervals.append((sweep.start, sweep.stop))
    result = dict(scope)
    result.pop("parent_scope_id", None)
    result.pop("parent_revision", None)
    for key in ("lookup", "paused", "allow_model", "enabled"):
        result[key] = bool(result[key])
    excluded = []
    if result["enabled"]:
        excluded = [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT thread_id FROM exclusions WHERE scope_id=? AND thread_id<>''", (sid,)
            )
        ]
    if any(not acceptable_location(key) for key in excluded):
        # An older library may hold an identifier that cannot leave the server.
        # Never offer scan windows without the full set of local exclusions.
        result["paused"] = True
        excluded, intervals = [], []
    return Scope(
        **result,
        due_at=due_at,
        excluded_threads=excluded,
        windows=[{"start": a, "stop": b, "request_id": requests.get((a, b))} for a, b in intervals],
    ).model_dump()


def plan(db: Connection, device: dict, at: int, *, include_requests: bool = True) -> dict:
    config = prefs(db)
    grants = rows(
        db,
        """SELECT s.* FROM scopes s JOIN access_grants g
        ON g.scope_id=s.id WHERE g.device_id=? AND s.enabled ORDER BY s.rowid""",
        (device["id"],),
    )
    return dict(
        device_id=device["id"],
        now=at,
        permissions=device["permissions"],
        **config.model_dump(
            include={
                "paused",
                "mode",
                "interval_minutes",
                "daily_time",
                "background",
                "remind_time",
                "reminders",
            }
        ),
        scopes=[
            describe(
                db,
                s,
                at,
                config,
                device["id"] if "sync" in device["permissions"] else None,
                include_requests=include_requests,
            )
            for s in grants
        ],
    )


def uncovered(start: int, stop: int, ordered: Iterable[Interval]) -> Iterator[Interval]:
    """Find gaps in sorted intervals without rescanning a fragmented history."""
    cursor = start
    for lo, hi in ordered:
        if lo > cursor:
            yield cursor, min(stop, lo)
        cursor = max(cursor, hi)
        if cursor >= stop:
            return
    if cursor < stop:
        yield cursor, stop


def check_coverage(
    db: Connection,
    did: str,
    scope: dict,
    start: int,
    stop: int,
    *,
    as_of: int | None = None,
) -> tuple[list[Interval], list[Interval]]:
    """Separate missing windows from retained windows without current grant receipts.

    Only the first set can indicate an actual gap. Neither check changes what
    a device is asked to collect.
    """
    if start >= stop:
        return [], []
    if scope["kind"] not in recheck.HISTORY_KINDS:
        return [(start, stop)], []
    sid = scope["id"]
    windows = db.execute(
        """SELECT start,stop FROM windows
           WHERE device_id=? AND scope_id=? AND start<? AND stop>? ORDER BY start""",
        (did, sid, stop, start),
    )
    missing = list(uncovered(start, stop, windows))
    pending = pending_checks(db, did, sid, as_of=as_of)
    if pending:
        missing = union([*missing, *((max(start, a), min(stop, b)) for a, b in pending)])
    if missing == [(start, stop)]:
        return missing, []
    proof = ""
    args = ()
    if scope["kind"] == "side":
        proof = """ AND EXISTS (
            SELECT 1 FROM side_receipts p WHERE p.device_id=r.device_id AND p.batch_id=r.batch_id
            AND p.parent_scope_id=? AND p.parent_revision=?)"""
        args = (scope.get("parent_scope_id"), scope.get("parent_revision"))
    receipts = db.execute(
        f"""SELECT start,stop FROM receipts r WHERE device_id=? AND scope_id=?
            AND revision=? AND complete AND status='success'
            AND created_at>=? AND created_at<=? AND start<? AND stop>? {proof} ORDER BY start""",
        (
            did,
            sid,
            scope["revision"],
            start,
            as_of if as_of is not None else 2**63 - 1,
            stop,
            start,
            *args,
        ),
    )
    checked = merge(receipts, missing, key=lambda window: window[0]) if missing else receipts
    return missing, list(uncovered(start, stop, checked))


def coverage(
    db: Connection,
    *,
    yesterday: str | None = None,
    at: int | None = None,
    as_of: int | None = None,
) -> list[dict]:
    result = rows(
        db,
        """
        SELECT s.id AS scope_id,s.label,s.kind,s.enabled,s.paused,s.first_at,d.id AS device_id,
               d.label AS device_label,d.last_seen,d.enabled AS device_enabled
        FROM scopes s LEFT JOIN access_grants g ON g.scope_id=s.id AND EXISTS(
            SELECT 1 FROM devices granted WHERE granted.id=g.device_id
              AND (granted.last_seen IS NOT NULL OR granted.token_digest IS NOT NULL)
              AND instr(granted.permissions,'"sync"'))
        LEFT JOIN devices d ON g.device_id=d.id ORDER BY s.rowid,d.rowid""",
    )
    if at is not None:
        settings = prefs(db)
    scopes = {s["id"]: s for s in rows(db, "SELECT * FROM scopes")}
    observed = as_of if as_of is not None else at
    for item in result:
        pair_ids = (item["device_id"], item["scope_id"])
        scope = scopes[item["scope_id"]]
        effective = collection_scope(db, scope, item["device_id"])
        if effective:
            item["first_at"] = effective["first_at"]
            item["paused"] = effective["paused"]
        query = """SELECT batch_id,status,reason,start,stop,complete,revision FROM receipts
                   WHERE device_id=? AND scope_id=?"""
        parameters = pair_ids
        if yesterday and item["kind"] != "snapshot":
            # A later scan of another date must not overwrite this day's result.
            start = max(item["first_at"], midnight(yesterday))
            stop = midnight((date.fromisoformat(yesterday) + timedelta(days=1)).isoformat())
            query += " AND start<? AND stop>? AND created_at>=? AND created_at<=?"
            parameters = (
                *pair_ids,
                stop,
                start,
                start,
                observed if observed is not None else 2**63 - 1,
            )
        recent = one(db, query + " ORDER BY created_at DESC,rowid DESC LIMIT 1", parameters)
        batch = recent.pop("batch_id") if recent else None
        revision = recent.pop("revision") if recent else None
        item.update(
            recent
            or {"status": "unconnected", "reason": "", "start": None, "stop": None, "complete": False}
        )
        item["reason"] = receipt_reason(item["reason"])
        readable = item["kind"] in recheck.HISTORY_KINDS
        item["last_success"] = (
            val(
                db,
                """SELECT max(created_at) FROM receipts
            WHERE device_id=? AND scope_id=? AND complete""",
                pair_ids,
            )
            if readable
            else None
        )
        item["complete"] = readable and bool(item["complete"])
        if yesterday and item["kind"] != "snapshot" and not effective:
            item["gaps"] = []
        elif yesterday and item["kind"] != "snapshot":
            missing, unverified = check_coverage(
                db, item["device_id"], effective, start, stop, as_of=observed
            )
            item["gaps"] = [{"start": a, "stop": b} for a, b in missing]
            if start >= stop or (item["complete"] and missing):
                item.update(
                    complete=False,
                    status="partial",
                    reason="incomplete_window" if missing else "outside_window",
                )
            elif item["complete"] and unverified and (scope["revision"] > 1 or scope["kind"] == "side"):
                item.update(complete=False, status="grant_unverified", reason="grant_changed")
            elif item["complete"] and unverified:
                item.update(complete=False, status="unknown", reason="incomplete_window")
        elif not yesterday and effective and item["complete"]:
            proven = revision == effective["revision"]
            if proven and item["kind"] == "side":
                proven = val(
                    db,
                    """SELECT 1 FROM side_receipts WHERE device_id=? AND batch_id=?
                       AND parent_scope_id=? AND parent_revision=?""",
                    (
                        item["device_id"],
                        batch,
                        effective["parent_scope_id"],
                        effective["parent_revision"],
                    ),
                )
            if not proven:
                item.update(complete=False, status="grant_unverified", reason="grant_changed")
            elif pending_checks(db, *pair_ids, as_of=observed):
                item.update(complete=False, status="unknown", reason="incomplete_window")
        if not item["enabled"] or item["device_enabled"] == 0:
            item.update(status="denied", complete=False)
        elif not effective and item["device_id"]:
            item.update(status="denied", complete=False, reason="parent_required")
        elif item["paused"]:
            item.update(status="paused", complete=False)
        elif item["kind"] == "snapshot":
            item.update(status="snapshot", complete=False)
        elif not readable and item["status"] != "denied":
            item.update(status="unsupported", reason="no_history_provider", complete=False)
        if at is not None:
            item["backfills"] = (
                [
                    {"day": day(start), "start": start, "stop": stop, "requested_at": requested_at}
                    for start, stop, requested_at in db.execute(
                        """SELECT start,stop,requested_at FROM backfills
                       WHERE device_id=? AND scope_id=? ORDER BY start""",
                        pair_ids,
                    )
                ]
                if readable and effective and item["device_enabled"]
                else []
            )
            item["due_at"] = None
            if not item["enabled"] or item["device_enabled"] == 0:
                mode = "disabled"
            elif not effective:
                mode = "unavailable"
            elif settings.paused or item["paused"]:
                mode = "paused"
            elif not readable and item["kind"] != "snapshot":
                mode = "unavailable"
            elif item["kind"] == "snapshot" or not settings.background:
                mode = "manual"
            elif not item["device_id"] or item["status"] in {"unsupported", "denied"}:
                mode = "unavailable"
            else:
                mode = settings.mode
                due = describe(db, scope, at, settings, item["device_id"])["due_at"]
                item["due_at"] = max(item["first_at"], due)
            item["schedule"] = mode
        for key in ("enabled", "device_enabled", "paused"):
            del item[key]
    return result
