"""Source page boundaries are independent of server batch boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Self, TypeGuard

from pydantic import Field, TypeAdapter, ValidationError, model_validator

from ..contracts import Incoming, Input, Location

_EXTERNAL = TypeAdapter(Location)


def external_id(value: object) -> TypeGuard[str]:
    """Opaque source keys must remain unchanged or be rejected before use."""
    try:
        _EXTERNAL.validate_python(value, strict=True)
    except ValidationError:
        return False
    return True


class ScanPoint(Input, frozen=True):
    """An ordered prefix of fully examined units, never an upstream cursor."""

    count: int = Field(ge=0, le=2**31 - 1)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    branches: str = Field(default="", max_length=250_026, pattern=r"^[a-f0-9]*$")
    turns: int = Field(default=0, ge=0, le=2**31 - 1)
    # Present only inside an attached tree. Omission preserves existing receipts.
    children: int | None = Field(
        default=None, ge=0, le=2**31 - 1, exclude_if=lambda value: value is None
    )
    # A later healthy root may advance despite an explicitly reported earlier gap.
    incomplete_roots: int = Field(default=0, ge=0, le=2**31 - 1, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def nonempty(self) -> Self:
        if not self.turns and not (self.count if self.children is None else self.children):
            raise ValueError("empty_checkpoint")
        return self

    @property
    def offset(self) -> int:
        return self.count + self.incomplete_roots

    @property
    def position(self) -> tuple[int, int] | tuple[int, int, int]:
        if self.children is not None:
            # The root boundary (n, 0) sorts before (n, 0, turn) and after
            # every child of the preceding root, including its last turn.
            return self.offset, self.children, self.turns
        return self.offset, self.turns


@dataclass(frozen=True, slots=True)
class SourcePage:
    messages: tuple[Incoming, ...] = ()
    status: str = "success"
    code: str = ""
    checkpoint: ScanPoint | None = None
    resumed: bool = False
    yielded: bool = False
