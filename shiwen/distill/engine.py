"""Replay validated steps to obtain either one more request or an isolated review report."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from ..gateway import GatewayError, RequestTooLarge
from ..knowledge.policy import CONDITION, CORRECTION, EXCEPTION
from ..knowledge.quantities import negated
from .packets import Book, Part, Request
from .validation import can_quote, project_lookup

_CORRECTION = re.compile(
    r"更正|撤回|改口|说反|说错|先前有误|纠正|修正|应该是|仅适用于|只适用|前面.*不对|"
    r"\b(?:correction|retract|withdraw|mistaken|meant to say|actually|was wrong|only applies|"
    r"previously (?:said|stated)|instead of)\b",
    re.IGNORECASE,
)
_BOUNDARY = re.compile(
    r"仅|例外|条件|只[能在有对]|不能|不要|不得|不宜|必须|除非|前提|否则|不适用|"
    r"\b(?:only|except|unless|not|must|never|otherwise|requires?|provided|conditional)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, repr=False)
class Report:
    items: list[dict]
    changes: list[dict]
    issues: list[str]

    @property
    def totals(self) -> dict[str, int]:
        return dict(
            Counter(item["status"] for item in self.items)
            + Counter(
                {
                    "excerpts": sum(item["via"] == "copy" for item in self.items),
                    "changes": len(self.changes),
                    "issues": len(self.issues),
                }
            )
        )


def _readings(book: Book, results: dict, req: Request):
    answer = results.get(req.key)
    if answer is None:
        yield req, None
    elif answer.get("overflow") and (children := book.halve(req)):
        for part in children:
            yield from _readings(book, results, part)
    else:
        yield req, answer


def _supplement(
    book: Book, item: dict, prior: Request, seen: dict[str, Part], pos: int, attempt: int
) -> Request | None:
    units = [book.index[u] for u in item["units"]]
    own = {p.line.turn for u in units for p in u.parts}
    nearest = sorted(book.by_turn, key=lambda t: (min(abs(t - x) for x in own), t))
    unseen = []
    for t in nearest:
        if book.sections[t] != book.sections[min(own)] or min(abs(t - x) for x in own) > 2:
            continue
        for piece in book.by_turn[t]:
            original = seen.get(piece.ref)
            if original != piece:
                unseen.append(piece)
    if not unseen:
        return None
    try:
        packet = book.reading(
            units,
            f"extra{pos}.{attempt}",
            prior.payload["page"],
            unseen,
            stage="context",
            gap=item["need"],
        )
    except RequestTooLarge:
        return None
    if not packet.payload["background"]:
        return None
    return packet


def _reconcile(book: Book, decisions: list[dict], events: list[dict]):
    # Preserve separately expressed intents. Merge only repeated pointers to the same
    # subject in a continued turn, never similar text from unrelated turns.
    merged = {}
    for item in decisions:
        key = (
            item["focus"],
            tuple(sorted({p.line.turn for u in item["units"] for p in book.index[u].parts})),
        )
        if item["route"] == "candidate" and len(key[1]) == 1 and len(book.by_turn[key[1][0]]) == 2:
            left, right = book.by_turn[key[1][0]]
            if (
                left.whole
                and right.whole
                and left.line.role == "user"
                and right.line.role == "assistant"
                and left.line.turn == right.line.turn
                and project_lookup(left.text, right.text)
            ):
                reason = (
                    "只确认了当前项目的情况，没有说明可复用的方法。"
                    if book.language == "zh-CN"
                    else "This short lookup supplies only a project-specific fact."
                )
                item = {**item, "route": "project", "why": reason, "copy": []}
        if item["route"] != "candidate":
            yield item
        elif key not in merged:
            merged[key] = dict(item)
        else:
            previous = merged[key]
            for field in ("units", "refs"):
                previous[field] = list(dict.fromkeys(previous[field] + item[field]))
            previous["copy"] = []
    explicit = {ref for e in events for ref in e["source"]}
    for part in book.parts.values():
        if part.ref not in explicit and _CORRECTION.search(part.text):
            events.append({"kind": "check", "source": [part.ref], "target": [], "effect": ""})
    yield from merged.values()


def _excerpt(book: Book, item: dict, events: list[dict], counts: Counter) -> dict | None:
    if not item["copy"] or events or len(item["units"]) != 1 or counts[item["units"][0]] != 1:
        return None
    question, answer = (book.parts[r] for r in item["copy"])
    if (
        len(book.by_turn[question.line.turn]) != 2
        or not can_quote(question.text, answer.text)
        or len(book.by_turn) != 1
    ):
        return None
    # Store only a reference to each original string, including the full answer.
    return {"via": "copy", "status": "draft", "refs": item["copy"], "practice": False}


def _qualification(part: Part) -> bool:
    # Look beyond a packet boundary so a split qualifier protects both
    # halves. Never send this inspection window as an artificial excerpt.
    passage = part.line.text[max(0, part.start - 96) : part.end + 96]
    return negated(passage) or any(
        marker.search(passage) for marker in (_BOUNDARY, CONDITION, CORRECTION, EXCEPTION)
    )


def _draft(book: Book, item: dict, events: list[dict], number: int) -> Request:
    turns = {p.line.turn for u in item["units"] for p in book.index[u].parts if not p.line.context_only}
    if not turns:
        raise GatewayError("insufficient_evidence")
    direct = [p for p in book.parts.values() if p.line.turn in turns]
    cited = set(item["refs"])
    # Resolve dependent questions against their original, contiguous chain.
    # If that evidence cannot fit, the candidate stays unresolved.
    for turn in sorted(turns):
        while book.by_turn[turn][0].line.follows:
            if book.sections.get(turn - 1) != book.sections[turn]:
                raise GatewayError("insufficient_evidence")
            turn -= 1
            cited.update(p.ref for p in book.by_turn[turn])
    # An explicit target may live on another page. Treat unknown targets as potentially
    # relevant to every candidate. Never drop contrary evidence to fit a request.
    must = []
    for i, e in enumerate(events, 1):
        section = book.parts[e["source"][0]].line.section
        if section != direct[0].line.section:
            if section > direct[0].line.section and not e["target"]:
                raise GatewayError("insufficient_evidence")
            continue
        must.append({"id": f"e{i}", "kind": e["kind"], "source": e["source"], "target": e["target"]})
        cited.update(e["source"])
        cited.update(e["target"])
    context = [p for p in book.parts.values() if p.ref in cited and p.line.turn not in turns]
    try:
        return book.synthesis(f"c{number}", item["focus"], direct, context, must)
    except RequestTooLarge:
        # All pages have been read. Retain source questions, the cited fragments,
        # continued conditions and every event, or leave the candidate unresolved.
        essential = [
            p
            for p in direct
            if p.ref in cited or p.line.role == "user" or p.line.omitted or _qualification(p)
        ]
        if len(essential) == len(direct):
            raise
        return book.synthesis(f"c{number}", item["focus"], essential, context, must)


def _decision(item: dict, **extra: Any) -> dict:
    return {
        "status": item["route"],
        "focus": item["focus"],
        "via": "read",
        "refs": item["refs"],
        "reason": item["why"],
        "need": [item["need"]] if item["need"] else [],
        **extra,
    }


def advance(book: Book, results: dict[str, dict]) -> Request | Report:
    """An incomplete initial reading blocks the entire branch. Do not charge for cached steps."""
    try:
        return _advance(book, results)
    except GatewayError as error:
        # An excerpt can fail stricter transport checks after splitting or
        # combining source passages. Hold it without leaving a dispatch active.
        return Report([], [], [error.code])


def _advance(book: Book, results: dict[str, dict]) -> Request | Report:
    items = []
    events = []
    issues = []
    pending = []
    for page in book.pages:
        for req, obj in _readings(book, results, page):
            if obj is None:
                return req
            if obj.get("overflow") or obj.get("error"):
                return Report([], [], [obj.get("error", "incomplete")])
            events.extend(obj["changes"])
            for item in obj["items"]:
                if item["route"] == "need":
                    pending.append((req, item))
                else:
                    items.append(item)
    for pos, (previous, gap) in enumerate(pending, 1):
        # Resolve references only within the already previewed source set.
        seen = dict(previous.refs)
        for attempt in range(1, 3):
            extra = _supplement(book, gap, previous, seen, pos, attempt)
            if not extra:
                break
            answer = results.get(extra.key)
            if answer is None:
                return extra
            if answer.get("error") or answer.get("overflow"):
                return Report([], [], [answer.get("error", "incomplete")])
            events.extend(answer["changes"])
            if len(answer["items"]) != 1 or answer["items"][0]["route"] != "need":
                items.extend(answer["items"])
                gap = None
                break
            gap = answer["items"][0]
            seen.update(extra.refs)
            previous = extra
        if gap:
            items.append(gap)
    counts = Counter(u for item in items for u in item["units"])
    decisions = list(_reconcile(book, items, events))
    unique = []
    for event in events:
        if event not in unique:
            unique.append(event)
    out = []
    for pos, item in enumerate(decisions, 1):
        if item["route"] != "candidate":
            out.append(_decision(item))
            continue
        if excerpt := _excerpt(book, item, unique, counts):
            out.append(_decision(item, **excerpt))
            continue
        try:
            req = _draft(book, item, unique, pos)
        except GatewayError as error:
            if error.code not in ("insufficient_evidence", "too_large"):
                raise
            issues.append(error.code)
            out.append(_decision(item, status="need", issue=error.code))
            continue
        result = results.get(req.key)
        if result is None:
            return req
        if result.get("error") or result.get("overflow"):
            issue = result.get("error", "incomplete")
            issues.append(issue)
            out.append(_decision(item, status="need", issue=issue))
        else:
            out.append(_decision(item, via="draft", **result))
    return Report(out, unique, issues)
