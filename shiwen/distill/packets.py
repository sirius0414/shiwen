"""Build a bounded, ordered book of excerpts. External identifiers never enter a request."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import groupby

from ..db import digest
from ..gateway import GatewayError, RequestTooLarge, Route, protocol
from ..gateway.config import encode
from ..privacy import contains_mask, safe_for_model
from .contract import (
    ARTICLE_SCHEMA,
    AUDIT_SCHEMA,
    CHECK_CHANGES,
    CHECKED_SCHEMA,
    COMPOSE,
    DRAFT,
    DRAFT_PLAIN_SCHEMA,
    DRAFT_SCHEMA,
    EVIDENCE_SCHEMA,
    INITIAL,
    LOCATE,
    ORGANIZE,
    OUTLINE_SCHEMA,
    READ,
    READ_SCHEMA,
    REDUCE,
    REDUCTION_SCHEMA,
    REVIEW,
    SELECT,
    SURVEY,
    WRITE,
)

MAX_PAGES = 96
MAX_UNITS = 8
INPUT_LIMIT = 12_000
DEFAULT_WINDOW = 16_384
_MARGIN = 2048
_ENVELOPE = 256
_CUT = re.compile(r"\n\n|\r?\n|[。！？]\s?|[.!?](?:\s|$)|[；;，,]\s?")


@dataclass(frozen=True, repr=False)
class Line:
    mid: str
    head: str
    turn: int
    role: str
    text: str
    offset: int = 0
    omitted: bool = False
    section: int = 0
    follows: bool = False
    context_only: bool = False


@dataclass(frozen=True, repr=False)
class Part:
    ref: str
    line: Line
    start: int
    end: int

    @property
    def text(self) -> str:
        return self.line.text[self.start : self.end]

    @property
    def whole(self) -> bool:
        return self.start == 0 and self.end == len(self.line.text)

    def wire(self) -> dict:
        obj = {"ref": self.ref, "role": self.line.role, "turn": self.line.turn, "text": self.text}
        if self.line.omitted:
            obj["omitted"] = True
        if self.line.follows:
            obj["follows"] = True
        if self.line.context_only:
            obj["context_only"] = True
        if not self.whole:
            obj.update(before=self.start > 0, after=self.end < len(self.line.text))
        return obj


_BREAK = re.compile(r"\r?\n+|[。！？!?]+[ \t]*|\.(?=\s|$)")


def paragraphs(part: Part) -> list[Part]:
    """Partition without changing the original string, including indents and line endings."""
    line = part.line
    cuts = [m.end() for m in _BREAK.finditer(line.text, part.start, part.end)]
    start = part.start
    blocks = []
    for end in [*cuts, part.end]:
        if end <= start:
            continue
        if not line.text[start:end].strip():
            if blocks:
                previous = blocks.pop()
                blocks.append(Part(part.ref, line, previous.start, end))
                start = end
            continue
        # Keep short formula lines with the prose that introduces them.
        if end < part.end and end - start < 38 and line.text[end - 1] == "\n":
            continue
        blocks.append(Part(part.ref, line, start, end))
        start = end
    return blocks or [part]


def _wire(
    parts: list[Part], index: dict[str, Part], slices: dict[str, list[Part]], *, numbered: bool
) -> list[dict]:
    output = []
    for part in parts:
        obj = part.wire()
        if part.ref in slices:
            blocks = slices[part.ref]
            obj["selected"] = True
        elif numbered and part.line.role == "assistant" and len(part.text) > 260:
            blocks = paragraphs(part)
        else:
            output.append(obj)
            continue
        del obj["text"]
        labels = {}
        for block in blocks:
            key = f"@{len(index) + 1}"
            index[key] = block
            labels[key] = block.text
        obj["passages"] = labels
        output.append(obj)
    return output


@dataclass(frozen=True, repr=False)
class Request:
    stage: str
    payload: dict
    upper: int
    reserve: int
    refs: dict[str, Part] = field(compare=False)
    stored: bool = False
    legacy: bool = False
    editorial: bool = False
    passages: dict[str, Part] = field(default_factory=dict, compare=False)
    pending_review: tuple[Part, ...] = field(default=(), compare=False)

    @property
    def key(self) -> str:
        return digest(self.stage, self.payload, self.stored)

    def arguments(self) -> dict:
        instructions, schema = _format(self.stage, self.payload, self.legacy, self.editorial)
        return {
            "instructions": instructions,
            "schema": schema,
            "payload": self.payload,
            "stored_exchange": self.stored,
        }


def _format(stage: str, payload: dict, legacy: bool, editorial: bool) -> tuple[str, dict]:
    if editorial:
        if "audit" in payload:
            return REVIEW, AUDIT_SCHEMA
        if "selection" in payload:
            return REDUCE, REDUCTION_SCHEMA
        if "outline" in payload:
            return ORGANIZE, OUTLINE_SCHEMA
        if "segment" in payload:
            return SELECT, EVIDENCE_SCHEMA
        if stage != "draft":
            return SURVEY, READ_SCHEMA
        if payload["must_check"]:
            return WRITE + CHECK_CHANGES, CHECKED_SCHEMA
        return WRITE, ARTICLE_SCHEMA
    if "segment" in payload:
        return LOCATE, EVIDENCE_SCHEMA
    if stage != "draft":
        return (READ if legacy else INITIAL), READ_SCHEMA
    prompt = DRAFT if legacy else COMPOSE
    if payload["must_check"]:
        return prompt + CHECK_CHANGES, DRAFT_SCHEMA
    return prompt, DRAFT_PLAIN_SCHEMA


_ASCII_RUN = re.compile(rb"[a-zA-Z0-9]+")
_CJK = re.compile(r"[\u3400-\u9fff]")


def context_estimate(data: bytes) -> int:
    """A planning estimate only. Keep wire limits and billing reservations byte based."""
    # Count two tokens per Han character, half a token per alphanumeric ASCII
    # character rounded up per run, and one per remaining byte. No remote tokenizer.
    return (
        len(data)
        + _ENVELOPE
        - len(_CJK.findall(data.decode()))
        - sum(len(run) // 2 for run in _ASCII_RUN.findall(data))
    )


def _size(value: object) -> int:
    # Message content itself is a JSON string inside the provider request.
    return len(encode(encode(value).decode()))


def _split(line: Line, index: int, width: int, *, editorial: bool = False) -> list[Part]:
    # Search code point boundaries, then favor paragraph and sentence breaks.
    text = line.text
    result = []
    start = 0
    while start < len(text):
        lo, hi = start + 1, min(start + width, len(text))
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _size(text[start:mid]) <= width:
                lo = mid
            else:
                hi = mid - 1
        if lo < len(text):
            lower = start + (lo - start) // 2
            matches = list(_BREAK.finditer(text, lower, lo)) if editorial else []
            if not matches:
                matches = list(_CUT.finditer(text, lower, lo))
            if matches:
                lo = matches[-1].end()
            if text[lo - 1 : lo + 1] == "\r\n":
                lo -= 1
        if lo <= start or len(result) >= MAX_PAGES * MAX_UNITS:
            raise RequestTooLarge()
        result.append(Part(f"r{index}.{len(result) + 1}", line, start, lo))
        start = lo
    return result


@dataclass(frozen=True, repr=False)
class Unit:
    id: str
    parts: tuple[Part, ...]

    def wire(self):
        return {"id": self.id, "parts": [p.wire() for p in self.parts]}


def _units(parts: list[Part], limit: int) -> tuple[Unit, ...]:
    result: list[Unit] = []
    for _, group in groupby(parts, key=lambda p: p.line.turn):
        current: list[Part] = []
        for part in group:
            if current and (
                not part.whole
                or not current[-1].whole
                or _size([p.wire() for p in (*current, part)]) > limit
                or len(current) >= 8
            ):
                result.append(Unit(f"u{len(result) + 1}", tuple(current)))
                current = []
            current.append(part)
        result.append(Unit(f"u{len(result) + 1}", tuple(current)))
    return tuple(result)


def _copyable(unit: Unit) -> bool:
    parts = unit.parts
    return (
        len(parts) == 2
        and all(
            p.whole and not p.line.omitted and not p.line.section and not p.line.follows for p in parts
        )
        and parts[0].line.role == "user"
        and parts[1].line.role == "assistant"
        and not any(p.line.context_only or contains_mask(p.text) for p in parts)
        and len(parts[0].text) <= 128
        and len(parts[1].text) <= 720
    )


class Book:
    """Keep complete initial pages small and budget longer synthesis independently."""

    def __init__(
        self,
        lines: tuple[Line, ...],
        route: Route,
        language: str,
        *,
        stored: bool = False,
        legacy: bool = False,
        editorial: bool = True,
    ):
        self.route = route
        self.language = language
        self.stored = stored
        self.legacy = legacy
        self.editorial = editorial and not legacy
        self.token_budget = DEFAULT_WINDOW - route.max_output_tokens - _MARGIN
        self.cap = min(INPUT_LIMIT, self.token_budget)
        self.parts: dict[str, Part] = {}
        if not lines or any(not line.text.strip() for line in lines):
            raise GatewayError("insufficient_evidence")
        if not stored and any(not safe_for_model(line.text) for line in lines):
            raise GatewayError("unsafe_input")
        if sum(len(line.text) for line in lines) > 800_000:
            raise RequestTooLarge()
        prompt, schema = _format("read", {}, legacy, self.editorial)
        empty = len(protocol.generation(route, prompt, {}, schema).data)
        usable = min(self.cap - _ENVELOPE, route.max_input_bytes) - empty - 450
        if usable < 800:
            raise RequestTooLarge()
        width = min(2750, usable // 2)
        for index, line in enumerate(lines, 1):
            pieces = _split(line, index, width, editorial=self.editorial)
            if "".join(p.text for p in pieces) != line.text:
                raise GatewayError("incomplete")
            self.parts.update((p.ref, p) for p in pieces)
        self.units = _units(list(self.parts.values()), min(5400, usable - 120))
        self.index = {unit.id: unit for unit in self.units}
        self.by_ref = {p.ref: unit.id for unit in self.units for p in unit.parts}
        self.by_turn = {
            turn: tuple(group)
            for turn, group in groupby(self.parts.values(), key=lambda p: p.line.turn)
        }
        self.sections = {turn: parts[0].line.section for turn, parts in self.by_turn.items()}
        self.pages = self._pages()

    def _request(
        self, stage: str, payload: dict, parts: list[Part], passages: dict[str, Part] | None = None
    ) -> Request:
        instructions, schema = _format(stage, payload, self.legacy, self.editorial)
        query = protocol.generation(
            self.route, instructions, payload, schema, stored_exchange=self.stored
        )
        # Conservative UTF-8 upper bound for byte-level tokenizers, including wire formatting.
        upper = len(query.data) + _ENVELOPE
        if not self.legacy and (
            stage == "draft" or "segment" in payload or "selection" in payload or "audit" in payload
        ):
            if upper > self.token_budget and context_estimate(query.data) > self.token_budget:
                raise RequestTooLarge()
        elif upper > self.cap:
            raise RequestTooLarge()
        return Request(
            stage,
            payload,
            upper,
            self.route.cost(upper, self.route.max_output_tokens),
            {part.ref: part for part in parts},
            self.stored,
            self.legacy,
            self.editorial,
            passages or {},
        )

    def _pages(self) -> tuple[Request, ...]:
        groups: list[list[Unit]] = []
        group: list[Unit] = []
        for unit in self.units:
            if group:
                items = [*group, unit]
                try:
                    if (
                        group[-1].parts[-1].line.section != unit.parts[0].line.section
                        or len(items) > MAX_UNITS
                        or _size([u.wire() for u in items]) > 8000
                    ):
                        raise RequestTooLarge()
                    self.reading(items, "p999", [MAX_PAGES, MAX_PAGES], [])
                except GatewayError as exc:
                    independent = (
                        group[-1].parts[-1].line.turn != unit.parts[0].line.turn
                        and not unit.parts[0].line.follows
                    )
                    if exc.code != "too_large" and not (exc.code == "unsafe_input" and independent):
                        raise
                    groups.append(group)
                    group = []
            group.append(unit)
        groups.append(group)
        if len(groups) > MAX_PAGES:
            raise RequestTooLarge()
        pages = []
        for i, group in enumerate(groups):
            left = groups[i - 1][-1].parts[-1] if i else None
            right = groups[i + 1][0].parts[0] if i + 1 < len(groups) else None
            nearby = []
            if left:
                nearby.append(self.edge(left, tail=True))
            if right:
                nearby.append(self.edge(right, tail=False))
            parent = self.by_turn[group[0].parts[0].line.turn][0]
            if parent.line.follows:
                previous = self.by_turn.get(parent.line.turn - 1, ())
                if previous:
                    nearby = [
                        self.edge(previous[0], tail=False),
                        self.edge(previous[-1], tail=True),
                        *nearby,
                    ]
            if parent not in group[0].parts and parent.line.role == "user" and parent.whole:
                nearby = [parent, *(p for p in nearby if p.ref != parent.ref)]
            pages.append(self.reading(group, f"p{i + 1}", [i + 1, len(groups)], nearby))
        return tuple(pages)

    @staticmethod
    def edge(part: Part, *, tail: bool) -> Part:
        if _size(part.text) <= 384:
            return part
        text = part.text[::-1] if tail else part.text
        lo, hi = 1, min(len(text), 384)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _size(text[:mid]) <= 384:
                lo = mid
            else:
                hi = mid - 1
        return Part(
            part.ref,
            part.line,
            part.end - lo if tail else part.start,
            part.end if tail else part.start + lo,
        )

    def reading(
        self,
        units: list[Unit],
        packet: str,
        page: list[int],
        nearby: list[Part],
        *,
        stage: str = "read",
        gap: str = "",
        retry: dict | None = None,
    ) -> Request:
        payload = {
            "packet": packet,
            "language": self.language,
            "page": page,
            "eligible": [u.id for u in units if len(self.by_turn) == 1 and _copyable(u)],
            "core": [u.wire() for u in units],
            "background": [],
        }
        if gap:
            payload["gap"] = gap
        if retry:
            payload["retry"] = retry
        parts = [p for u in units for p in u.parts]
        section = parts[0].line.section
        if any(p.line.section != section for p in parts):
            raise GatewayError("insufficient_evidence")
        if section:
            payload["partial_branch"] = True
        req = self._request(stage, payload, parts)
        for part in nearby:
            if part.line.section != section or part.ref in req.refs or not part.text.strip():
                continue
            refs = [*payload["background"], part.wire()]
            if _size(refs) > 2000:
                continue
            try:
                trial = self._request(stage, payload | {"background": refs}, [*parts, part])
            except RequestTooLarge:
                continue
            req, payload, parts = trial, trial.payload, [*parts, part]
        return req

    def repair(self, request: Request, diagnosis: dict, units: list[str]) -> Request:
        """Never send provider output or a neighbouring intent as the subject of a repair."""
        src = request.payload
        retry = {k: diagnosis[k] for k in ("cause", "field") if k in diagnosis}
        if "core" not in src:
            return self._request(
                request.stage, src | {"retry": retry}, list(request.refs.values()), request.passages
            )
        selected = [self.index[u["id"]] for u in src["core"] if not units or u["id"] in units]
        background = []
        if units:
            # A focused retry can separate the question from a continued reply
            # that originally shared the page. Keep that question as context.
            for unit in selected:
                turn = unit.parts[0].line.turn
                parent = self.by_turn[turn][0]
                if parent.line.role == "user" and parent.whole and parent.ref in request.refs:
                    background.append(parent)
                if parent.line.follows:
                    previous = self.by_turn.get(turn - 1, ())
                    if previous:
                        background.extend(
                            (self.edge(previous[0], tail=False), self.edge(previous[-1], tail=True))
                        )
        background.extend(request.refs[p["ref"]] for p in src["background"])
        return self.reading(
            selected,
            src["packet"] + "r",
            src["page"],
            background,
            stage=request.stage,
            gap=src.get("gap", ""),
            retry=retry,
        )

    def outline(self, key: str, items: list[dict]) -> Request:
        return self._request("context", {"outline": key, "language": self.language, "items": items}, [])

    def compare(
        self, key: str, blocks: list[Part], *, locator: str = "", article: dict | None = None
    ) -> Request:
        index = {}
        grid = {}
        for p in blocks:
            grid.setdefault(p.ref, []).append(p)
        sources = [self.parts[ref] for ref in grid]
        return self._request(
            "context",
            {
                **(
                    {"selection": key, "locator": locator}
                    if article is None
                    else {"audit": key, "article": article}
                ),
                "language": self.language,
                "parts": _wire(sources, index, grid, numbered=True),
            },
            sources,
            index,
        )

    def segment(self, key: str, locator: str, parts: list[Part], amendments: set[str]) -> Request:
        index = {}
        if len({part.line.section for part in parts}) != 1:
            raise GatewayError("insufficient_evidence")
        return self._request(
            "context",
            {
                "segment": key,
                "language": self.language,
                "locator": locator,
                "change_refs": [p.ref for p in parts if p.ref in amendments],
                "parts": _wire(parts, index, {}, numbered=self.editorial),
            },
            parts,
            index,
        )

    def halve(self, request: Request) -> list[Request]:
        obj = request.payload
        units = [self.index[u["id"]] for u in obj["core"]]
        if len(units) < 2:
            return []
        middle = len(units) // 2
        return [
            self.reading(
                half,
                obj["packet"] + tag,
                obj["page"],
                nearby,
                stage=request.stage,
                gap=obj.get("gap", ""),
                retry=obj.get("retry"),
            )
            for half, tag, nearby in (
                (units[:middle], "a", [self.edge(units[middle].parts[0], tail=False)]),
                (units[middle:], "b", [self.edge(units[middle - 1].parts[-1], tail=True)]),
            )
        ]

    def synthesis(
        self,
        key: str,
        hint: str,
        direct: list[Part],
        context: list[Part],
        events: list[dict],
        slices: dict[str, list[Part]] | None = None,
        *,
        provisional: bool = False,
    ) -> Request:
        if any(p.line.section != direct[0].line.section for p in (*direct, *context)):
            raise GatewayError("insufficient_evidence")
        payload = {
            "candidate": key,
            "language": self.language,
            "hint": hint,
            "direct": [p.wire() for p in direct],
            "context": [p.wire() for p in context],
            "must_check": events,
            "gaps": [],
            "practice_allowed": False,
        }
        if provisional:
            payload["provisional"] = True
        if any(p.line.omitted for p in (*direct, *context)):
            payload["explanation_only"] = True
        if direct[0].line.section:
            payload["partial_branch"] = True
        if self.editorial:
            index = {}
            windows = slices or {}
            if windows:
                payload["excerpts"] = True
            numbered = payload | {
                "direct": _wire(direct, index, windows, numbered=True),
                "context": _wire(context, index, windows, numbered=True),
            }
            if index:
                try:
                    return self._request("draft", numbered, [*direct, *context], index)
                except RequestTooLarge:
                    if windows:
                        raise
        return self._request("draft", payload, [*direct, *context])
