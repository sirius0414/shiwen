"""Owner-only collection preferences and grant management."""

from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Request

from . import backup, devices, exclusions, learning, maintenance, practice_upgrade, tasks
from .auth import service, session
from .contracts import Day, DeviceCreate, Identifier, Input, ScopeCreate, ScopePatch, Settings
from .db import Problem, day, one, prefs, put, rows, val
from .privacy import public_location, redact

router = APIRouter()


class JobAction(Input):
    action: Literal["retry", "cancel"]


def _jobs(db):
    entries = []
    policy = tasks.policy_version(db)
    for index, condition in (("queue_pending", "NOT IN"), ("queue_history", "IN")):
        entries += rows(
            db,
            f"""SELECT j.id,j.kind,j.state,j.scope_id,j.attempts,j.reason,j.next_at,j.updated_at,
                j.task_key,j.message_id,j.manual,j.generation,j.scope_revision,j.policy,s.revision AS current_revision,
                s.enabled,s.paused,s.allow_model,
                EXISTS(SELECT 1 FROM checkpoints cp WHERE cp.job_id=j.id
                     AND cp.item_key='preview') AS has_preview,
                (SELECT m.generation FROM visible_messages m
                    WHERE m.id=j.message_id AND m.scope_id=j.scope_id) AS current_generation,
                (SELECT m.id FROM visible_messages m WHERE m.id=j.message_id AND m.scope_id=s.id
                 AND m.kind='question' AND m.role='user' AND NOT m.dirty
                 AND m.sent_at>=s.first_at AND m.generation=j.generation) AS question_id,
                CASE WHEN c.job_id IS NOT NULL THEN json_object('triggers',json(c.triggers),
                  'outcome',c.outcome,'turns',c.turns,'total_bytes',c.total_bytes) END AS context
                FROM jobs j INDEXED BY {index} CROSS JOIN scopes s ON j.scope_id=s.id AND s.enabled=1
                LEFT JOIN job_context c ON c.job_id=j.id
                WHERE j.state {condition} ('done','skipped','cancelled')
                ORDER BY j.updated_at DESC,j.rowid DESC LIMIT ?""",
            (100 - len(entries),),
        )
        if len(entries) >= 100:
            break
    for job in entries:
        job["can_retry"] = tasks.can_retry(job, policy)
        for key in (
            "task_key",
            "message_id",
            "manual",
            "generation",
            "scope_revision",
            "policy",
            "current_revision",
            "enabled",
            "paused",
            "allow_model",
            "has_preview",
            "current_generation",
        ):
            del job[key]
        if job["context"]:
            job["context"] = json.loads(job["context"])
    entries.extend(
        job | {"question_id": None, "can_retry": bool(job["can_retry"])} for job in maintenance.jobs(db)
    )
    entries.sort(key=lambda j: (j["state"] in {"done", "skipped", "cancelled"}, -j["updated_at"]))
    return entries[:100]


@router.get("/settings")
def settings(request: Request):
    with session(request) as db:
        config = prefs(db)
        now = service(request).clock()
        return {
            "config": config,
            "server_time": now,
            "browser_sessions": val(db, "SELECT count(*) FROM sessions WHERE expires_at>?", (now,)),
            "delivery": learning.delivery(db, day(now)),
            "scopes": [
                devices.describe(db, s, now, config)
                for s in rows(db, "SELECT * FROM scopes ORDER BY rowid")
            ],
            "devices": devices.device_list(db, now),
            "coverage": devices.coverage(db, at=now),
            "jobs": _jobs(db),
            "practice_checks": practice_upgrade.count(db),
            "backup": backup.get_backup_status(db, now=now),
            "exclusions": [
                x | {"thread_id": public_location(x["thread_id"])} for x in exclusions.list_visible(db)
            ],
        }


@router.patch("/settings")
def change_settings(data: Settings, request: Request):
    with session(request, write=True) as db:
        changes = data.model_dump(exclude_unset=True)
        for key in ("focus", "focus_scene"):
            if key in changes:
                changes[key] = redact(changes[key])
        updated = Settings.model_validate(prefs(db).model_dump() | changes)
        put(db, "prefs", updated.model_dump())
        return updated


@router.post("/scopes")
def create_scope(data: ScopeCreate, request: Request):
    with session(request, write=True) as db:
        now = service(request).clock()
        sid = devices.create_scope(db, data, now)
        scope = one(db, "SELECT * FROM scopes WHERE id=?", (sid,), required=True)
        return devices.describe(db, scope, now, prefs(db))


@router.patch("/scopes/{scope_id}")
def change_scope(scope_id: Identifier, data: ScopePatch, request: Request):
    with session(request, write=True) as db:
        env = service(request)
        scope = devices.patch_scope(db, scope_id, data, env.clock())
        result = devices.describe(db, scope, env.clock(), prefs(db))
    env.pipeline.wake.set()
    return result


@router.post("/scopes/{scope_id}/backfill")
def backfill(scope_id: Identifier, data: Day, request: Request):
    with session(request, write=True) as db:
        devices.backfill(db, scope_id, data.day, service(request).clock())
        return {"queued": True}


@router.post("/devices")
def enroll(data: DeviceCreate, request: Request):
    with session(request, write=True) as db:
        if service(request).demo:
            raise Problem("demo", 403)
        return devices.enroll(db, data, service(request).clock())


@router.delete("/devices/{device_id}")
def revoke(device_id: Identifier, request: Request):
    with session(request, write=True) as db:
        devices.revoke(db, device_id)
        return {"ok": True}


@router.post("/jobs/{job_id}")
def job(job_id: Identifier, data: JobAction, request: Request):
    with session(request, write=True) as db:
        at = service(request).clock()
        if not maintenance.action(db, job_id, data.action, at):
            tasks.action(db, job_id, data.action, at)
    service(request).pipeline.wake.set()
    return {"ok": True}
