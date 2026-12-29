"""One resumable, bounded scan per scope. Only a receipt can advance the saved prefix."""

from __future__ import annotations

import hashlib
import json
from uuid import uuid4

from pydantic import Field, ValidationError

from ..contracts import Epoch, Input, Status, Window
from ..privacy import receipt_reason
from .errors import ClientError
from .plan import ClientScope, Plan
from .sources import ScanPoint
from .state import DeviceState

MAX_IDLE = 24 * 3600
MAX_AGE = 7 * MAX_IDLE


class Progress(Input, frozen=True):
    marker: str = Field(pattern=r"^[0-9a-f]{32}$")
    catchup: bool = Field(default=False, exclude_if=lambda value: not value)
    grant: str = Field(pattern=r"^[0-9a-f]{64}$")
    window: Window
    day: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    started: Epoch
    updated: Epoch
    point: ScanPoint
    batches: int = Field(gt=0)
    status: Status
    reason: str = Field(pattern=r"^[a-z0-9_-]{0,80}$")

    def current(self, plan: Plan, grant: str) -> bool:
        return (
            self.grant == grant
            and self.window.stop <= self.started <= self.updated <= plan.now
            and plan.now - self.started < MAX_AGE
            and plan.now - self.updated < MAX_IDLE
            and self.status in {"success", "partial", "preview"}
            and not (self.point.incomplete_roots and self.status == "success")
            and self.reason == receipt_reason(self.reason)
        )


def grant_key(state: DeviceState, plan: Plan, scope: ClientScope) -> str:
    """Bind to complete local and server identities without retaining a second locator."""
    grants = [scope]
    if scope.kind == "side":
        target = {**scope.target, "kind": "codex"}
        grants.extend(s for s in plan.scopes if s.target == target)
    fields: list[object] = ["scan-v1", plan.device_id]
    for item in grants:
        fields.extend(
            (
                item.id,
                item.revision,
                item.target,
                item.first_at,
                item.retention,
                sorted(item.excluded_threads),
                state.get("binding", item.id) if item.kind in {"codex", "side"} else None,
            )
        )
    return hashlib.sha256(
        json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def load(state: DeviceState, scope_id: str) -> Progress | None:
    entry = state.get("scan", scope_id)
    return Progress.model_validate(entry) if entry is not None else None


class Refresh(Input, frozen=True):
    """An old delivery is no proof that its source has stayed unchanged."""

    marker: str = Field(default_factory=lambda: uuid4().hex, pattern=r"^[0-9a-f]{32}$")
    window: Window
    grant: str = Field(pattern=r"^[0-9a-f]{64}$")

    def overlaps(self, scope: ClientScope) -> list[Window]:
        # Only revisit intervals still listed in the current plan. A dated
        # request has its own receipt and must be kept separate.
        return sorted(
            (
                Window(start=max(w.start, self.window.start), stop=min(w.stop, self.window.stop))
                for w in scope.windows
                if not w.request_id and w.start < self.window.stop and w.stop > self.window.start
            ),
            key=lambda w: w.start,
        )


def refresh(state: DeviceState, scope_id: str) -> Refresh | None:
    entry = state.get("refresh", scope_id)
    return Refresh.model_validate(entry) if entry is not None else None


def prune(state: DeviceState, plan: Plan, scopes: dict[str, ClientScope]) -> None:
    for sid, entry in state.all("refresh"):
        scope = scopes.get(sid)
        if scope and scope.kind in {"codex", "side"}:
            try:
                task = Refresh.model_validate(entry)
                if task.grant == grant_key(state, plan, scope) and task.overlaps(scope):
                    continue
            except ValidationError:
                pass
        state.remove("refresh", sid)
    for sid, entry in state.all("scan"):
        scope = scopes.get(sid)
        if scope and scope.enabled and scope.kind != "snapshot":
            try:
                if Progress.model_validate(entry).current(plan, grant_key(state, plan, scope)):
                    continue
            except ValidationError:
                pass
        state.write_scan(sid, None)


class Advance(Input):
    before: str | None
    after: Progress | None

    def check(self, state: DeviceState, sid: str) -> None:
        saved = load(state, sid)
        if (saved.marker if saved else None) != self.before:
            raise ClientError("pending")

    def commit(self, state: DeviceState, sid: str) -> None:
        self.check(state, sid)
        if self.after is not None or self.before is not None:
            state.write_scan(sid, self.after.model_dump() if self.after else None)


class Scan:
    """Keep the previous receipt distinct from work still buffered or in flight."""

    def __init__(
        self,
        plan: Plan,
        grant: str,
        window: Window,
        day: str | None,
        previous: Progress | None,
        *,
        catchup: bool = False,
    ):
        self.resume = (
            previous if previous and previous.day == day and previous.window == window else None
        )
        self.catchup = self.resume.catchup if self.resume else catchup
        self.active: Progress | None = None
        self.before = previous.marker if previous else None
        self.grant = grant
        self.window = window
        self.day = day
        self.now = plan.now
        self.batches = 0
        self.yielded = False

    def restore(self, point: ScanPoint | None) -> tuple[Status, str]:
        if not self.resume or self.resume.point != point:
            raise ClientError("invalid_state")
        self.active = self.resume
        self.batches = self.resume.batches
        return self.active.status, self.active.reason

    def checkpoint(self, point: ScanPoint, status: Status, reason: str) -> None:
        if point.incomplete_roots and status == "success":
            raise ClientError("invalid_state")
        if self.active and self.active.point.position >= point.position:
            raise ClientError("invalid_state")
        self.active = Progress(
            marker=uuid4().hex,
            catchup=self.catchup,
            grant=self.grant,
            window=self.window,
            started=self.active.started if self.active else self.now,
            updated=self.now,
            day=self.day,
            point=point,
            batches=self.batches + 1,
            status=status if status in ("success", "preview") else "partial",
            reason=receipt_reason(reason),
        )

    def advance(self, *, more: bool) -> Advance:
        self.batches += 1
        after = None
        if more and self.active:
            after = self.active.model_copy(update={"marker": uuid4().hex, "batches": self.batches})
        step = Advance(before=self.before, after=after)
        self.before = after.marker if after else None
        return step
