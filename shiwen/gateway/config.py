"""Server-owned model catalog and the much narrower user settings."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

OPENAI = "https://api.openai.com/v1"
Operation = Literal["generate", "verify", "embed"]
OPERATIONS = ("generate", "verify", "embed")
RouteID = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]


class GatewayError(Exception):
    """Only controlled codes and counters may cross the gateway boundary."""

    def __init__(
        self,
        code: str,
        *,
        retryable: bool = False,
        retry_after: int | None = None,
        fallback_to_rules: bool = False,
    ):
        super().__init__(code)
        self.code = code
        self.response_stage = ""
        self.response_field = ""
        self.retryable = retryable
        self.retry_after = retry_after
        self.fallback_to_rules = fallback_to_rules


class RequestTooLarge(GatewayError):
    """This request failed the local byte check before provider dispatch."""

    def __init__(self):
        super().__init__("too_large")


def _unique(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _finite(value: str) -> float:
    n = float(value)
    if not math.isfinite(n):
        raise ValueError("invalid number")
    return n


def decode(raw: bytes | str) -> dict:
    """Reject ambiguous, non-UTF-8, non-finite and non-object replies."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    obj = json.loads(raw, object_pairs_hook=_unique, parse_float=_finite, parse_constant=_finite)
    if not isinstance(obj, dict):
        raise TypeError("expected object")
    return obj


def encode(obj: object) -> bytes:
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(*fields: object) -> str:
    return hashlib.sha256(encode(fields)).hexdigest()


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)


class Settings(_Closed):
    generate: RouteID | None = None
    verify: RouteID | None = None
    embed: RouteID | None = None
    background: bool = False
    allow_paid: bool = False
    allow_plan: bool = False
    daily_calls: int = Field(default=0, ge=0, le=100_000)
    calls_per_minute: int = Field(default=4, ge=1, le=600)
    daily_cost_micros: int = Field(default=0, ge=0, le=100_000_000_000)
    on_limit: Literal["pause", "rules"] = "pause"


class Route(_Closed):
    id: RouteID
    kind: Literal["api", "compatible", "plan", "local"]
    profile: RouteID | None = None
    model: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9:._/+-]{0,159}$")
    operations: list[Operation] = Field(min_length=1, max_length=3)
    base_url: str = Field(default=OPENAI, min_length=1, max_length=512, repr=False)
    auth: Literal["system", "none"] = "system"
    model_dir: str | None = Field(default=None, min_length=1, max_length=4096, repr=False)
    input_micros: int | None = Field(default=None, ge=0, le=10_000_000_000)
    output_micros: int | None = Field(default=None, ge=0, le=10_000_000_000)
    max_input_bytes: int = Field(default=65_536, ge=256, le=1_000_000)
    max_output_tokens: int = Field(default=2048, ge=32, le=65_536)
    dimensions: int | None = Field(default=None, ge=1, le=8192)
    format: Literal["json_schema", "json_object"] = "json_schema"

    @model_validator(mode="after")
    def validate_route(self) -> Self:
        if self.profile is not None and self.kind != "plan":
            raise ValueError("profile is reserved for local ChatGPT registrations")
        if len(set(self.operations)) != len(self.operations):
            raise ValueError("duplicate operation")
        if "embed" in self.operations:
            if self.kind == "plan" or self.dimensions is None or len(self.operations) != 1:
                raise ValueError("use a dedicated embedding route")
        elif self.dimensions is not None:
            raise ValueError("unexpected embedding dimension")
        if self.kind == "local":
            from .local import SUPPORTED_MODELS

            if (
                self.operations != ["embed"]
                or self.model not in SUPPORTED_MODELS
                or self.dimensions != 384
                or not self.model_dir
                or self.auth != "none"
                or "base_url" in self.model_fields_set
                or self.paid
                or not self.model_dir.isprintable()
                or "://" in self.model_dir
                or self.model_dir.startswith(("//", "\\\\"))
            ):
                raise ValueError("invalid offline profile")
            return self
        if self.model_dir is not None:
            raise ValueError("unexpected model directory")
        if self.kind == "compatible" and "base_url" not in self.model_fields_set:
            raise ValueError("declare a compatible endpoint")
        url = urlsplit(self.base_url)
        if (
            not self.base_url.isascii()
            or any(c <= " " or c >= "\x7f" or c in "\\?#%@" for c in self.base_url)
            or not url.hostname
            or url.port == 0
            or self.base_url.endswith("/")
            or any(x in {".", ".."} for x in url.path.split("/"))
            or url.scheme not in {"https", "http"}
            or (url.scheme == "http" and url.hostname not in {"127.0.0.1", "::1"})
        ):
            raise ValueError("invalid endpoint")
        if self.kind != "compatible" and (self.base_url != OPENAI or self.auth != "system"):
            raise ValueError("invalid route")
        if self.kind == "plan":
            if self.input_micros is not None or self.output_micros is not None:
                raise ValueError("plan usage is not priced by this application")
        elif self.input_micros is None or self.output_micros is None:
            raise ValueError("declare both rates")
        elif self.kind == "api" and (
            not self.input_micros or ("embed" not in self.operations and not self.output_micros)
        ):
            raise ValueError("missing price")
        return self

    @property
    def paid(self) -> bool:
        return bool(self.input_micros or self.output_micros)

    @property
    def chat_completions(self) -> bool:
        return self.kind == "compatible"

    @property
    def unpriced(self) -> bool:
        return False

    @property
    def profile_label(self) -> str | None:
        return (self.profile or "default") if self.kind == "plan" else None

    @property
    def account(self) -> str:
        if self.kind == "local":
            from .local import model_space

            return digest(self.kind, model_space(self.model))
        if self.kind == "plan" and self.profile_label != "default":
            return digest(self.kind, self.base_url, self.auth, self.profile_label)
        return digest(self.kind, self.base_url, self.auth)

    def binding(self, grant: str) -> str:
        return digest(self.model_dump(), grant)

    def cost(self, in_tokens: int, out_tokens: int) -> int:
        total = in_tokens * (self.input_micros or 0) + out_tokens * (self.output_micros or 0)
        return (total + 999_999) // 1_000_000


class _Catalog(_Closed):
    routes: list[Route] = Field(min_length=1, max_length=64)


@dataclass(frozen=True)
class Profiles:
    routes: tuple[Route, ...]
    path: Path


def load_profiles(path: str | Path) -> Profiles:
    """Load only an explicitly supplied local administrator file."""
    try:
        path = Path(path).resolve(strict=True)
        with path.open("rb") as stream:
            data = stream.read(131_073)
        if len(data) <= 131_072:
            catalog = _Catalog.model_validate(decode(data))
            if len({r.id for r in catalog.routes}) == len(catalog.routes):
                routes = tuple(
                    r.model_copy(update={"model_dir": str(path.parent / r.model_dir)})
                    if r.kind == "local"
                    else r
                    for r in catalog.routes
                )
                return Profiles(routes, path)
    except (OSError, RuntimeError, ValidationError, ValueError, TypeError):
        pass
    raise GatewayError("invalid_config")
