"""Frozen source grants from a single authenticated device."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from typing import Literal, Self
from zoneinfo import ZoneInfo

from pydantic import Field, ValidationError

from ..contracts import (
    ClockTime,
    Epoch,
    Identifier,
    Input,
    Permission,
    Scope,
    ScopeProof,
    Verify,
    Window,
)
from .errors import ClientError
from .transport import DeviceAPI

ZONE = ZoneInfo("Asia/Shanghai")


class ClientScope(Scope):
    @property
    def proof(self) -> ScopeProof:
        return ScopeProof(scope_id=self.id, revision=self.revision)

    @property
    def target(self) -> dict[str, str]:
        return {
            "kind": self.kind,
            "account": self.account,
            "workspace": self.workspace,
            "project": self.project,
        }

    def check(self) -> None:
        if not self.enabled:
            raise ClientError("scope_denied")
        if self.paused:
            raise ClientError("paused")

    def day_window(self, value: str, now: int) -> Window:
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                raise ValueError
            day = date.fromisoformat(value)
            start = datetime.combine(day, time(), ZONE)
            stop = min(int((start + timedelta(days=1)).timestamp()), now)
            lower = max(self.first_at, int(start.timestamp()))
            if lower >= stop:
                raise ValueError
            request_id = next(
                (
                    w.request_id
                    for w in self.windows
                    if w.request_id and lower <= w.start < w.stop <= stop
                ),
                None,
            )
            return Window(start=lower, stop=stop, request_id=request_id)
        except (ValueError, OverflowError, OSError):
            raise ClientError("invalid_day") from None


class Plan(Input):
    device_id: Identifier
    now: Epoch
    metadata_clock: bool = False
    paused: bool
    mode: Literal["incremental", "daily"]
    interval_minutes: int = Field(gt=0)
    daily_time: ClockTime
    background: bool
    reminders: bool = False
    remind_time: ClockTime = "08:30"
    scopes: list[ClientScope]
    permissions: list[Permission]

    @classmethod
    def read(cls, api: DeviceAPI, device_id: str) -> Self:
        try:
            plan = cls.model_validate(api.post("plan"))
        except ValidationError:
            raise ClientError("invalid_reply") from None
        if plan.device_id != device_id:
            raise ClientError("invalid_pairing")
        if len({scope.id for scope in plan.scopes}) != len(plan.scopes):
            raise ClientError("invalid_reply")
        return plan

    def check_sync(self, *, background: bool) -> None:
        if "sync" not in self.permissions:
            raise ClientError("scope_denied")
        if self.paused:
            raise ClientError("paused")
        if background and not self.background:
            raise ClientError("background_denied")

    def scope(self, scope_id: str) -> ClientScope:
        for scope in self.scopes:
            if scope.id == scope_id:
                return scope
        raise ClientError("scope_denied")


def verify(
    api: DeviceAPI,
    scope: ClientScope,
    *,
    background: bool,
    parent: ClientScope | None = None,
    window: Window | None = None,
) -> None:
    scope.check()
    if parent:
        parent.check()
    if window is not None and (
        window.start < scope.first_at or parent and window.start < parent.first_at
    ):
        raise ClientError("invalid_window")
    payload = Verify(
        scope_id=scope.id,
        revision=scope.revision,
        revision_parents=True if scope.kind == "snapshot" else None,
        background=background,
        parent=parent.proof if parent else None,
        window=window,
    ).model_dump()
    try:
        result = api.post("verify", payload)
    except ClientError as exc:
        if exc.status in (404, 422):
            # An older service may not know the window, parent grant or snapshot links.
            # Keep sealed uploads intact and never retry with weaker proof.
            raise ClientError("server_update") from None
        raise
    if result.get("enabled") is not True:
        raise ClientError("grant_changed")
