"""Wire types shared by the collector and the service."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from .privacy import acceptable_location, receipt_reason

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:@+-]{1,192}$")]


def _location(value: str) -> str:
    if not acceptable_location(value):
        raise ValueError("protected_identifier")
    return value


Location = Annotated[Identifier, AfterValidator(_location)]
Epoch = Annotated[int, Field(ge=0, lt=32503680000)]
Revision = Annotated[int, Field(ge=1, lt=2**63)]
Locale = Literal["zh-CN", "en"]
Source = Literal["chat", "work", "codex", "side", "snapshot"]
Permission = Literal["sync", "lookup", "review"]
ClockTime = Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]
Alias = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[\p{L}\p{N}._ +()-]+$")]
Status = Literal[
    "success", "partial", "offline", "denied", "unsupported", "preview", "missing", "unreadable"
]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class PersonalInput(Input):
    personal: Literal[True]

    @field_validator("personal", mode="before")
    @classmethod
    def personal_only(cls, value: object) -> bool:
        if value is not True:
            raise ValueError("personal_only")
        return True


class ParentVersion(Input):
    """Revision of the parent observed on the same authorized path."""

    revision: Revision
    complete: bool


class Incoming(PersonalInput):
    thread_id: Location
    message_id: Location
    role: Literal["user", "assistant", "tool"]
    text: str = Field(min_length=1, max_length=500_000)
    sent_at: Epoch | None
    parent_id: Location | None = None
    parent_version: ParentVersion | None = Field(default=None, exclude_if=lambda value: value is None)
    turn_id: Location | Literal[""] = ""
    branch: Location | Literal[""] = ""
    title: str = Field(default="", max_length=512)
    archived: bool = False
    # A conversation clock is independent of the text revision and send time.
    thread_updated_at: Epoch | None = Field(default=None, exclude_if=lambda value: value is None)
    precision: Literal["message", "turn", "boundary", "unknown"] = "message"
    revision: Revision = 1
    complete: bool = True
    automatic: bool = False
    mirror_id: Location | None = None

    @model_validator(mode="after")
    def validate_origin(self) -> Self:
        if (self.role != "user" or self.parent_version is not None) and (
            not self.parent_id or self.parent_id == self.message_id
        ):
            raise ValueError("parent_required")
        if self.sent_at is None:
            self.precision = "unknown"
        return self


class Window(Input):
    start: Epoch
    stop: Epoch
    request_id: str | None = Field(
        default=None, pattern=r"^[a-f0-9]{32}$", exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.start >= self.stop:
            raise ValueError("invalid_window")
        return self


class ScopeProof(Input):
    scope_id: Identifier
    revision: Revision


class Batch(Window):
    batch_id: Location
    observed_at: Epoch | None = Field(default=None, exclude_if=lambda value: value is None)
    scope_id: Identifier
    revision: Revision
    parent: ScopeProof | None = Field(default=None, exclude_if=lambda proof: proof is None)
    status: Status
    reason: str = Field(default="", max_length=80, pattern=r"^[a-z0-9_-]*$")
    background: bool = False
    messages: list[Incoming] = Field(default_factory=list, max_length=500)

    @field_validator("reason")
    @classmethod
    def status_code(cls, value: str) -> str:
        return receipt_reason(value)

    @model_validator(mode="after")
    def check_status(self) -> Self:
        if self.observed_at is not None and self.observed_at < self.stop:
            raise ValueError("invalid_window")
        if self.messages and self.status not in {"success", "partial", "preview"}:
            raise ValueError("inconsistent_batch")
        return self


class ScopeCreate(PersonalInput):
    kind: Source
    account: Alias
    workspace: Alias
    project: Alias
    label: str = Field(min_length=1, max_length=80)
    first_at: Epoch
    retention: Literal["body", "summary"]
    lookup: bool = False
    allow_model: bool = False


class ScopePatch(Input):
    expected_revision: Revision | None = None
    label: str | None = Field(default=None, min_length=1, max_length=80)
    first_at: Epoch | None = None
    enabled: bool | None = None
    paused: bool | None = None
    lookup: bool | None = None
    allow_model: bool | None = None


class DeviceCreate(Input):
    label: str = Field(min_length=1, max_length=80)
    scope_ids: list[Identifier] = Field(min_length=1, max_length=100)
    permissions: list[Permission] = Field(min_length=1, max_length=3)


class Settings(Input):
    paused: bool = False
    mode: Literal["daily", "incremental"] = "incremental"
    interval_minutes: int = Field(default=60, ge=1, le=1440)
    daily_time: ClockTime = "07:00"
    background: bool = False
    reminders: bool = False
    remind_time: ClockTime = "08:30"
    limit: int = Field(default=3, ge=0, le=50)
    minutes: int = Field(default=5, ge=0, le=180)
    focus: str = Field(default="", max_length=100)
    focus_scene: str = Field(default="", max_length=100)
    focus_start: Epoch | None = None
    focus_stop: Epoch | None = None
    confirmed_only: bool = False
    locale: Locale = "en"

    @model_validator(mode="after")
    def focus_window(self) -> Self:
        if (
            self.focus_start is not None
            and self.focus_stop is not None
            and self.focus_stop <= self.focus_start
        ):
            raise ValueError("invalid_window")
        return self


class Scope(Input):
    id: Identifier
    kind: Source
    label: str
    account: str
    workspace: str
    project: str
    revision: Revision
    enabled: bool
    paused: bool
    lookup: bool
    allow_model: bool
    retention: Literal["body", "summary"]
    first_at: Epoch
    due_at: Epoch
    excluded_threads: list[str]
    windows: list[Window]


class Access(Input):
    scope_id: Identifier
    session_id: Location


class Lookup(Access):
    revision: Revision
    turn_id: Location
    query: str = Field(min_length=1, max_length=512)
    locale: Locale = "en"


class Verify(ScopeProof):
    # Fail before reading a selected snapshot if the service cannot bind replies.
    revision_parents: Literal[True] | None = Field(default=None, exclude_if=lambda value: value is None)
    parent: ScopeProof | None = Field(default=None, exclude_if=lambda proof: proof is None)
    window: Window | None = Field(default=None, exclude_if=lambda window: window is None)
    background: bool = False


class Day(Input):
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")

    @model_validator(mode="after")
    def valid_day(self) -> Self:
        if not 1970 <= date.fromisoformat(self.day).year < 3000:
            raise ValueError("invalid_day")
        return self
