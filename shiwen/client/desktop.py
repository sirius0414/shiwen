"""Single-request JSON protocol shared by the two desktop shells."""

from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
from pydantic import Field, ValidationError

from ..contracts import Identifier, Input
from ..privacy import redact
from .bindings import authorize, bind_project, enabled, parent_scope, permitted, stop
from .collector import Collector, PageReader, Result
from .errors import ClientError
from .plan import Plan
from .selection import confirmed_file, preview
from .state import Connection, DeviceState, Vault, local_status, native_vault
from .transport import DeviceAPI, server_origin

_MESSAGE_LIMIT = 1024 * 1024
_SYNC_SECONDS = 120
_LAST_SYNC_ISSUES = {
    "unsupported",
    "partial",
    "invalid_project",
    "codex_unavailable",
    "server_update",
    "offline",
    "parent_required",
    "snapshot_required",
    "no_sync_scope",
    "invalid_window",
}
_CODES = {
    "offline",
    "invalid_server",
    "server_update",
    "invalid_pairing",
    "unauthorized",
    "unpaired",
    "already_paired",
    "paused",
    "background_denied",
    "scope_denied",
    "grant_changed",
    "unsupported",
    "no_sync_scope",
    "snapshot_required",
    "parent_required",
    "invalid_window",
    "partial",
    "invalid_project",
    "codex_unavailable",
    "storage",
    "busy",
    "invalid_request",
    "invalid_snapshot",
    "snapshot_size",
    "snapshot_changed",
    "snapshot_selection",
}
_CODES_FROM_CORE = {
    "not_paired": "unpaired",
    "binding_required": "invalid_project",
    "personal_required": "scope_denied",
    "platform_unavailable": "unsupported",
    "identity_unavailable": "codex_unavailable",
    "identity_changed": "grant_changed",
    "codex_incomplete": "partial",
    "codex_partial": "partial",
    "vault_unavailable": "storage",
    "unsafe_folder": "storage",
    "invalid_state": "storage",
    "pending": "busy",
    "invalid_reply": "offline",
}


class PairReply(Input):
    device_id: Identifier
    token: str = Field(min_length=1, max_length=2048, pattern=r"^[A-Za-z0-9._~+/=-]+$", repr=False)


def enroll(
    folder: Path,
    server: str,
    code: str,
    *,
    vault: Vault | None = None,
    transport: httpx.BaseTransport | None = None,
) -> None:
    if not isinstance(server, str) or not isinstance(code, str) or not code.strip() or len(code) > 256:
        raise ClientError("invalid_pairing")
    if local_status(folder)["paired"]:
        raise ClientError("already_paired")
    origin = server_origin(server)
    vault = native_vault() if vault is None else vault
    with DeviceAPI(origin, transport=transport) as api:
        try:
            result = PairReply.model_validate(api.post("pair", {"code": code.strip()}))
        except ValidationError:
            raise ClientError("invalid_reply") from None
    with DeviceState.create(folder, Connection(origin, result.device_id, result.token), vault=vault):
        pass


def _code(code: str) -> str:
    if code in _CODES:
        return code
    return _CODES_FROM_CORE.get(code, "codex_unavailable" if code.startswith("codex_") else "partial")


def last_sync_issue(flags: dict[str, Any]) -> str | None:
    # Only known, content-free codes may cross the local, unauthenticated status boundary.
    value = flags.get("status")
    if flags.get("paired") and isinstance(value, str) and value in _LAST_SYNC_ISSUES:
        return value
    return None


def _record_failure(state: DeviceState, code: str) -> None:
    if code in _LAST_SYNC_ISSUES:
        with state.transaction():
            state.db.execute("UPDATE runtime SET status=? WHERE id=1", (code,))


def manual_sync(
    runner: Collector,
    *,
    plan: Plan | None = None,
    scope_id: str | None = None,
    day: str | None = None,
    budget: float | None = None,
) -> Iterator[Result]:
    """Explain an empty manual plan without generating receipts or changing the schedule."""
    runner.state.check_local(background=False)
    plan = plan or runner.read_plan()
    plan.check_sync(background=False)
    targets = [plan.scope(scope_id)] if scope_id is not None else plan.scopes
    if scope_id is not None and targets[0].kind == "side" and targets[0].enabled:
        # A missing primary grant also looks paused in plans from earlier servers.
        parent_scope(plan, targets[0])
    reported: set[str] = set()
    for result in runner.sync(plan=plan, scope_id=scope_id, day=day, budget=budget):
        reported.add(result.scope_id)
        yield result
    if runner.yielded:
        return
    for scope in targets:
        if scope.id in reported or not scope.enabled or scope.kind == "snapshot":
            continue
        if scope.kind == "side":
            try:
                parent_scope(plan, scope)
            except ClientError as exc:
                if exc.code == "parent_required":
                    reported.add(scope.id)
                    yield Result(scope.id, "error", reason=exc.code)
                continue
        if scope.paused:
            continue
        reported.add(scope.id)
        if runner.reader is None and scope.kind in {"chat", "work"}:
            yield Result(scope.id, "unsupported", reason="no_history_provider")
        else:
            yield Result(scope.id, "error", reason="invalid_window")
    if not reported:
        if any(s.enabled and s.kind == "snapshot" and not s.paused for s in targets):
            raise ClientError("snapshot_required")
        if any(s.enabled and s.paused for s in targets):
            raise ClientError("paused")
        raise ClientError("no_sync_scope")


def _outcome(results: list[Result]) -> str:
    issues = [
        item
        for item in results
        if not item.complete and item.reason not in {"continuation", "interrupted"}
    ]
    if not issues:
        return "ok"
    if any(item.reason in {"offline", "invalid_reply"} for item in issues):
        return "offline"
    if any(item.reason == "server_update" for item in issues):
        return "server_update"
    if any(item.complete or item.accepted for item in results):
        return "partial"
    if all(item.status == "unsupported" for item in issues):
        return "unsupported"
    if all(item.status == "offline" for item in issues):
        return "codex_unavailable"
    return _code(issues[0].reason or issues[0].status)


def _wait(plan: Plan, *, completed: bool) -> int:
    intervals = [
        scope.due_at - plan.now
        for scope in plan.scopes
        if scope.kind != "snapshot" and scope.enabled and not scope.paused and scope.due_at > plan.now
    ]
    if completed:
        intervals.append(plan.interval_minutes * 60 if plan.mode == "incremental" else 1800)
    return max(30, min(1800, min(intervals, default=300)))


def _summaries(state: DeviceState, plan: Plan) -> list[dict[str, Any]]:
    items = []
    for scope in plan.scopes:
        binding = state.get("binding", scope.id)
        items.append(
            {
                "id": scope.id,
                "kind": scope.kind,
                "label": " ".join(redact(scope.label).split())[:80],
                "enabled": scope.enabled and not scope.paused,
                "bound": bool(binding and binding["target"] == scope.target),
                "can_review": permitted(plan, scope, "review"),
                "can_lookup": permitted(plan, scope, "lookup"),
                "allow_review": enabled(state, scope.id, "review"),
                "allow_lookup": enabled(state, scope.id, "lookup"),
            }
        )
    return items


def _sync_result(
    state: DeviceState, plan: Plan, results: list[Result], code: str, *, yielded: bool
) -> int:
    # A manual run can also report unavailable Chat or Work history. Keep
    # that warning separate from the last completed automatic-source scan.
    history = {scope.id for scope in plan.scopes if scope.kind in {"codex", "side"}}
    scans = [item for item in results if item.scope_id in history]
    through = (
        max((r.through for r in scans if r.through is not None), default=None)
        if not yielded and code in {"ok", "partial"} and _outcome(scans) == "ok"
        else None
    )
    delay = 30 if yielded else _wait(plan, completed=bool(results))
    next_due = plan.now + delay
    with state.transaction():
        state.db.execute(
            """UPDATE runtime SET last_attempt=?,last_success=COALESCE(max(COALESCE(last_success,0),?),last_success),next_due=?,status=?
               WHERE id=1""",
            (
                plan.now,
                through,
                next_due,
                "scanning" if yielded and code == "ok" else code,
            ),
        )
    return delay


def _validate(request: Any) -> str:
    if not isinstance(request, dict) or not isinstance(request.get("action"), str):
        raise ClientError("invalid_request")
    action = request["action"]
    required = {
        "status": set(),
        "pair": {"server", "code"},
        "refresh": set(),
        "preview": {"scope_id", "file", "personal", "offset"},
        "snapshot": {
            "scope_id",
            "file",
            "personal",
            "current_branch",
            "confirmation",
            "revision",
            "thread_ids",
        },
        "open": set(),
        "bind": {"scope_id", "directory", "personal"},
        "authorize": {"scope_id", "permission", "personal"},
        "stop": {"permission"},
        "sync": set(),
        "tick": set(),
        "unpair": {"confirm"},
    }
    extra = set(request) - {"action"}
    if action == "configure":
        if (
            not extra
            or not extra <= {"paused", "background"}
            or any(type(request[k]) is not bool for k in extra)
        ):
            raise ClientError("invalid_request")
    elif action == "bind":
        optional = {"allow_lookup", "allow_review"}
        if extra - optional != required[action] or any(
            type(request[k]) is not bool for k in extra & optional
        ):
            raise ClientError("invalid_request")
    elif action == "stop":
        if extra - {"scope_id"} != required[action]:
            raise ClientError("invalid_request")
    elif action == "preview":
        if (
            extra - {"confirmation"} != required[action]
            or "confirmation" in extra
            and not isinstance(request["confirmation"], str)
        ):
            raise ClientError("invalid_request")
    elif required.get(action) != extra:
        raise ClientError("invalid_request")
    if action in ("preview", "snapshot") and (
        request["personal"] is not True
        or not isinstance(request["scope_id"], str)
        or not request["scope_id"]
        or not isinstance(request["file"], str)
        or not Path(request["file"]).is_absolute()
        or action == "snapshot"
        and request["current_branch"] is not True
    ):
        raise ClientError("invalid_request")
    if action in ("authorize", "stop") and (
        request["permission"] not in ("review", "lookup")
        or "scope_id" in request
        and (not isinstance(request["scope_id"], str) or not request["scope_id"])
        or action == "authorize"
        and request["personal"] is not True
    ):
        raise ClientError("invalid_request")
    if action == "bind" and (
        request["personal"] is not True
        or not all(isinstance(request[k], str) and request[k] for k in ("scope_id", "directory"))
        or not Path(request["directory"]).is_absolute()
    ):
        raise ClientError("invalid_project")
    if action == "unpair" and request["confirm"] is not True:
        raise ClientError("invalid_request")
    return action


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ClientError("invalid_request")
    return data


class Desktop:
    def __init__(
        self,
        folder: Path,
        *,
        vault: Vault | None = None,
        transport: httpx.BaseTransport | None = None,
        reader: PageReader | None = None,
    ):
        self.folder = folder
        self.vault = vault
        self.transport = transport
        self.reader = reader

    def _action(self, request: dict[str, Any], reply: dict[str, Any]) -> None:
        action = _validate(request)
        if action == "status":
            return
        if action == "pair":
            enroll(
                self.folder,
                request["server"],
                request["code"],
                vault=self.vault,
                transport=self.transport,
            )
            reply["connected"] = True
            return
        if action in ("tick", "sync", "preview", "snapshot"):
            flags = local_status(self.folder)
            if not flags["paired"]:
                raise ClientError("unpaired")
            if flags["paused"]:
                raise ClientError("paused")
            if action == "tick" and not flags["background"]:
                raise ClientError("background_denied")
        with DeviceState.open(self.folder, vault=self.vault) as state:
            if action == "unpair":
                state.forget(vault=self.vault)
                return
            if action == "configure":
                state.control(paused=request.get("paused"), background=request.get("background"))
                return
            if action == "stop":
                stop(state, request["permission"], request.get("scope_id"))
                return
            link = state.connection()
            if action == "open":
                reply["server"] = server_origin(link.server)
                return
            background = action == "tick"
            if action in {"sync", "tick", "preview", "snapshot"}:
                state.check_local(background=background)
            with DeviceAPI(link.server, link.token, transport=self.transport) as api:
                runner = Collector(state, api, reader=self.reader)
                try:
                    plan = runner.read_plan()
                except ClientError as exc:
                    if action == "sync" and _code(exc.code) == "offline":
                        _record_failure(state, "offline")
                    raise
                reply["connected"] = True
                reply["next_check"] = _wait(plan, completed=False)
                if action == "preview":
                    reply.update(
                        preview(
                            runner,
                            request["scope_id"],
                            Path(request["file"]),
                            personal=True,
                            offset=request["offset"],
                            confirmation=request.get("confirmation"),
                            plan=plan,
                        )
                    )
                    return
                if action == "snapshot":
                    reply.update(accepted=0, duplicates=0, skipped=0)
                    reader = confirmed_file(
                        state,
                        Path(request["file"]),
                        personal=True,
                        current_branch=True,
                        confirmation=request["confirmation"],
                        revision=request["revision"],
                        thread_ids=request["thread_ids"],
                    )
                    partial = False
                    for batch in runner.snapshot(request["scope_id"], reader, plan=plan):
                        reply["accepted"] += batch.accepted
                        reply["duplicates"] += batch.duplicates
                        reply["skipped"] += batch.skipped
                        if batch.status != "success" and batch.reason != "continuation":
                            partial = True
                    if partial or reply["skipped"] or not (reply["accepted"] or reply["duplicates"]):
                        raise ClientError("partial")
                    return
                if action in {"bind", "authorize"}:
                    try:
                        if action == "authorize":
                            authorize(state, plan, request["scope_id"], request["permission"])
                        else:
                            bind_project(
                                state,
                                plan,
                                request["scope_id"],
                                Path(request["directory"]),
                                personal=True,
                                allow_lookup=request.get("allow_lookup"),
                                allow_review=request.get("allow_review"),
                            )
                    except (OSError, ValueError, RuntimeError):
                        raise ClientError("invalid_project") from None
                if action in {"sync", "tick"}:
                    if background:
                        results = list(runner.sync(plan=plan, background=True, budget=_SYNC_SECONDS))
                        if not results and not runner.yielded:
                            # A schedule check is not a scan. Keep the last actual outcome.
                            reply["idle"] = True
                            return
                    else:
                        try:
                            results = list(manual_sync(runner, plan=plan, budget=_SYNC_SECONDS))
                        except ClientError as exc:
                            _record_failure(state, exc.code)
                            raise
                    code = _outcome(results)
                    reply["next_check"] = _sync_result(
                        state, plan, results, code, yielded=runner.yielded
                    )
                    if code != "ok":
                        raise ClientError(code)
                if action in {"bind", "authorize", "refresh"}:
                    reply["scopes"] = _summaries(state, plan)

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        reply: dict[str, Any] = {"code": "ok", "connected": None, "next_check": 300}
        try:
            self._action(request, reply)
        except ClientError as exc:
            code = _code(exc.code)
            reply["code"] = code
            if code == "offline":
                reply.update(connected=False, next_check=600)
            elif exc.status:
                reply["connected"] = True
        except sqlite3.OperationalError as exc:
            reply["code"] = (
                "busy"
                if getattr(exc, "sqlite_errorcode", None)
                in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                else "storage"
            )
        except (OSError, ValueError, sqlite3.DatabaseError):
            reply["code"] = "storage"
        try:
            flags = local_status(self.folder)
            reply.update(
                paired=flags["paired"],
                paused=flags["paused"],
                background=flags["background"],
                last_sync=flags["last_success"],
                pending=flags["pending"],
            )
            if (
                reply["code"] == "ok"
                and request.get("action") == "status"
                and (issue := last_sync_issue(flags))
            ):
                reply["last_sync_issue"] = issue
            if flags.get("in_progress"):
                reply.update(
                    in_progress=True,
                    confirmed_units=flags["confirmed_units"],
                    confirmed_batches=flags["confirmed_batches"],
                )
        except (OSError, ClientError, sqlite3.DatabaseError):
            reply["code"] = "storage"
        reply["ok"] = reply["code"] == "ok"
        return reply

    def exchange(self, data: bytes) -> bytes:
        try:
            if len(data) > _MESSAGE_LIMIT:
                raise ValueError
            request = json.loads(data.decode("utf-8"), object_pairs_hook=_once)
            result = self.handle(request)
            encoded = (
                json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
            )
            if len(encoded) <= _MESSAGE_LIMIT:
                return encoded
        except (ValueError, ClientError, RecursionError):
            pass
        except Exception:  # noqa: BLE001 - the desktop protocol must not leak raw failures.
            return b'{"ok":false,"code":"storage"}\n'
        return b'{"ok":false,"code":"invalid_request"}\n'


def run_desktop(folder: Path) -> int:
    reply = Desktop(folder).exchange(sys.stdin.buffer.readline(_MESSAGE_LIMIT + 1))
    sys.stdout.buffer.write(reply)
    sys.stdout.buffer.flush()
    return 0
