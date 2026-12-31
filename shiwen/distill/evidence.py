"""Build topic-specific evidence graphs and, only on overflow, review bounded segments."""

from __future__ import annotations

import re
from collections.abc import Callable

from ..gateway import GatewayError, RequestTooLarge
from . import recovery
from .packets import Book, Part, Request

_SENTENCE = re.compile(r"[\n。！？!?;；]|\.(?=\s|$)")
_MAX_SEGMENTS = 8


def consolidate(book: Book, decisions: list[dict]) -> list[dict]:
    """Link continued answers to a single, short question. Keep distinct intents in a unit."""
    groups = {}
    output = []
    for item in decisions:
        turns = {p.line.turn for u in item["units"] for p in book.index[u].parts}
        if item["route"] != "candidate" or len(turns) != 1:
            output.append(item)
            continue
        turn = next(iter(turns))
        question, *reply = book.by_turn[turn]
        if (
            not question.whole
            or question.line.role != "user"
            or len(question.text) > 240
            or len(re.findall(r"[?？\n]", question.text)) > 1
            or len(reply) < 2
            or len({p.line.mid for p in reply}) != 1
        ):
            output.append(item)
            continue
        previous = groups.get(turn)
        if (
            not previous
            or set(previous["units"]).intersection(item["units"])
            or len(previous["focus"]) + len(item["focus"]) > 235
        ):
            groups[turn] = dict(item)
            output.append(groups[turn])
            continue
        previous["focus"] += " / " + item["focus"]
        for field in ("units", "refs"):
            previous[field] = list(dict.fromkeys(previous[field] + item[field]))
        previous["copy"] = []
    return output


def parents(book: Book, turns: set[int]) -> set[int]:
    linked = set(turns)
    for turn in turns:
        while book.by_turn[turn][0].line.follows:
            if book.sections.get(turn - 1) != book.sections[turn]:
                raise GatewayError("insufficient_evidence")
            turn -= 1
            linked.add(turn)
    return linked


def relevant(book: Book, turns: set[int], refs: set[str], events: list[dict]) -> list[dict]:
    """Follow explicit links transitively. Unknown targets always require a scope decision."""
    linked = parents(book, turns | {book.parts[r].line.turn for r in refs})
    section = book.sections[min(turns)]
    selected = set()
    candidates = {}
    for index, event in enumerate(events):
        source = book.parts[event["source"][0]].line
        if source.section != section:
            if source.section > section and not event["target"]:
                raise GatewayError("insufficient_evidence")
            continue
        candidates[index] = parents(
            book, {book.parts[r].line.turn for r in event["source"] + event["target"]}
        )
    while True:
        added = {
            i
            for i, span in candidates.items()
            if i not in selected and (not events[i]["target"] or span & linked)
        }
        if not added:
            break
        for i in added:
            linked.update(candidates[i])
            selected.add(i)
    return [
        {"id": f"e{i + 1}", "kind": event["kind"], "source": event["source"], "target": event["target"]}
        for i, event in enumerate(events)
        if i in selected
    ]


def _segments(
    book: Book, key: str, locator: str, parts: list[Part], amendments: set[str]
) -> list[Request]:
    # Use complete parts. Each segment is independently keyed and has a bounded answer.
    pages = []
    start = 0
    while start < len(parts):
        if len(pages) >= _MAX_SEGMENTS:
            raise RequestTooLarge()
        size = min(6, len(parts) - start)
        while True:
            try:
                pages.append(
                    book.segment(
                        f"{key}.s{len(pages) + 1}", locator, parts[start : start + size], amendments
                    )
                )
                break
            except RequestTooLarge:
                if size == 1:
                    raise
                size //= 2
        start += size
    return pages


def _window(part: Part, spans: list[list[int]], qualifies: Callable[[Part], bool]) -> Part:
    # Expand matching passages to continuous original sentences. Additional qualifiers
    # extend that same window, even if the reader failed to include them in its quotes.
    left = part.start
    kept = []
    for right in [
        *(m.end() for m in _SENTENCE.finditer(part.line.text, part.start, part.end)),
        part.end,
    ]:
        if right <= left:
            continue
        sentence = Part(part.ref, part.line, left, right)
        if any(lo < right and hi > left for lo, hi in spans) or qualifies(sentence):
            kept.append(sentence)
        left = right
    if not kept:
        raise GatewayError("insufficient_evidence")
    return Part(part.ref, part.line, kept[0].start, kept[-1].end)


def narrow(
    book: Book,
    key: str,
    focus: str,
    direct: list[Part],
    context: list[Part],
    changes: list[dict],
    results: dict,
    log: list[dict],
    qualifies: Callable[[Part], bool],
) -> Request:
    # Always retain original questions, gaps and anchors for every amendment.
    # Rebuild all retained evidence from source offsets. Selections are never summaries.
    mandatory = {r for event in changes for r in event["source"] + event["target"]}
    fixed = {
        p.ref: p
        for p in (*direct, *context)
        if p.line.role == "user" or p.line.omitted or (p.ref in mandatory and len(p.text) < 240)
    }
    pieces = [p for p in (*direct, *context) if p.ref not in fixed]
    if not pieces:
        raise RequestTooLarge()
    locator = focus
    questions = [p.text for p in direct if p.line.role == "user" and p.whole and len(p.text) <= 300]
    if questions:
        locator += "\n" + questions[0]
    pages = _segments(book, key, locator, pieces, mandatory)
    for page in pages:
        marked = recovery.resolve(book, page, results, log)
        if isinstance(marked, Request):
            return marked
        if "marked" not in marked:
            raise GatewayError(marked.get("error", "incomplete"))
        for ref, selection in marked["marked"].items():
            part = book.parts[ref]
            if selection["relation"] == "unclear":
                raise GatewayError("unclear_scope")
            if selection["relation"] == "different_scope":
                if ref in mandatory or qualifies(part) or part.line.follows:
                    fixed[ref] = part
                continue
            fixed[ref] = _window(part, selection["spans"], qualifies)
    selected = [fixed[p.ref] for p in direct if p.ref in fixed]
    if not any(p.line.role == "assistant" for p in selected):
        raise GatewayError("insufficient_evidence")
    kept = [fixed[p.ref] for p in context if p.ref in fixed]
    return book.synthesis(key, focus, selected, kept, changes)
