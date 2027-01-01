"""Build topic-specific evidence graphs and, only on overflow, review bounded segments."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace

from ..gateway import GatewayError, RequestTooLarge
from ..knowledge.policy import CORRECTION
from . import recovery
from .packets import Book, Part, Request, paragraphs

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


def _windows(part: Part, spans: list[list[int]], qualifies: Callable[[Part], bool]) -> list[Part]:
    """Keep disjoint evidence disjoint. Never join intervening text or lose qualifications."""
    blocks = []
    for unit in paragraphs(part):
        # Include context outside the part only at a real split in the original sentence.
        check = Part(unit.ref, replace(unit.line, text=unit.text), 0, len(unit.text))
        boundary = (unit.start == part.start and part.start > 0) or (
            unit.end == part.end and unit.end < len(part.line.text)
        )
        if (
            any(lo < unit.end and hi > unit.start for lo, hi in spans)
            or qualifies(check)
            or (boundary and qualifies(unit))
        ):
            if blocks and blocks[-1].end == unit.start and unit.end - blocks[-1].start <= 210:
                unit = Part(part.ref, part.line, blocks.pop().start, unit.end)
            blocks.append(unit)
    return blocks


def _review_blocks(
    book: Book,
    key: str,
    locator: str,
    blocks: list[Part],
    protected: set[str],
    results: dict,
    log: list[dict],
) -> list[Part] | Request:
    """Only a complete second review may remove a digression from the guarded windows."""
    kept = []
    pos = 0
    for i in range(_MAX_SEGMENTS):
        if pos == len(blocks):
            return kept
        size = min(52, len(blocks) - pos)
        while True:
            try:
                req = book.compare(f"{key}.r{i + 1}", blocks[pos : pos + size], locator=locator)
                break
            except RequestTooLarge:
                if size == 1:
                    raise
                size //= 2
        verdict = recovery.resolve(book, req, results, log)
        if isinstance(verdict, Request):
            return verdict
        if "omit" not in verdict:
            raise GatewayError(verdict.get("error", "incomplete"))
        omit = set(verdict["omit"])
        kept.extend(
            p
            for token, p in req.passages.items()
            if token not in omit or p.ref in protected or CORRECTION.search(p.text)
        )
        pos += size
    if pos < len(blocks):
        raise RequestTooLarge()
    return kept


def _provisional(
    book: Book,
    key: str,
    focus: str,
    direct: list[Part],
    context: list[Part],
    changes: list[dict],
    blocks: list[Part],
    hits: set[str],
    mandatory: set[str],
) -> Request:
    """Keep source changes in the draft. Every other deferred block requires a veto check."""
    priority = set(mandatory)
    fixed = {p for p in blocks if p.ref in priority or CORRECTION.search(p.text)}
    candidates = []
    seen = set()
    for p in blocks:
        if p in fixed:
            continue
        # Give every matching part a chance before adding more material from the same example.
        rank = (p.ref not in hits, p.ref in seen)
        seen.add(p.ref)
        candidates.append((rank, p))
    candidates.sort(key=lambda v: v[0])
    reviewed = {p.ref for p in blocks}
    size = len(candidates)
    while size > 0:
        size //= 2
        subset = fixed | {p for _, p in candidates[:size]}
        chosen = {}
        for part in blocks:
            if part in subset:
                chosen.setdefault(part.ref, []).append(part)
        primary = [p for p in direct if p.ref in chosen or p.ref not in reviewed]
        background = [p for p in context if p.ref in chosen or p.ref not in reviewed]
        if not any(p.ref in hits and p.line.role == "assistant" for p in primary):
            break
        try:
            req = book.synthesis(key, focus, primary, background, changes, chosen, provisional=True)
        except RequestTooLarge:
            continue
        return replace(req, pending_review=tuple(p for p in blocks if p not in subset))
    raise RequestTooLarge()


def audit(book: Book, draft: Request, result: dict, results: dict, log: list[dict]) -> Request | str:
    """Each block must explicitly pass. Errors, gaps and new limits all prevent publication."""
    article = {
        "title": result["title"],
        "question": result["question"],
        "claims": [{k: c[k] for k in ("kind", "text")} for c in result["claims"]],
    }
    blocks = draft.pending_review
    pos = 0
    for i in range(_MAX_SEGMENTS):
        if pos == len(blocks):
            return ""
        size = min(52, len(blocks) - pos)
        while True:
            try:
                req = book.compare(
                    f"{draft.payload['candidate']}.a{i + 1}",
                    list(blocks[pos : pos + size]),
                    article=article,
                )
                break
            except RequestTooLarge:
                if size == 1:
                    return "too_large"
                size //= 2
        verdict = recovery.resolve(book, req, results, log)
        if isinstance(verdict, Request):
            return verdict
        if not verdict.get("accepted"):
            return verdict.get("error") or ("conflict" if verdict.get("conflict") else "unclear_scope")
        pos += size
    return "" if pos == len(blocks) else "too_large"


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
    windows = {}
    hits = set()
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
            if book.editorial:
                if selection["relation"] == "relevant":
                    hits.add(ref)
                blocks = _windows(part, selection["spans"], qualifies)
                if selection["relation"] == "different_scope" and (
                    ref in mandatory or part.line.follows
                ):
                    fixed[ref] = part
                elif blocks:
                    if len(blocks) == 1:
                        fixed[ref] = blocks[0]
                    else:
                        fixed[ref] = part
                        windows[ref] = blocks
                elif selection["relation"] != "different_scope":
                    raise GatewayError("insufficient_evidence")
                continue
            if selection["relation"] == "different_scope":
                if ref in mandatory or qualifies(part) or part.line.follows:
                    fixed[ref] = part
                continue
            fixed[ref] = _window(part, selection["spans"], qualifies)
    selected = [fixed[p.ref] for p in direct if p.ref in fixed]
    if not any(p.line.role == "assistant" for p in selected):
        raise GatewayError("insufficient_evidence")
    kept = [fixed[p.ref] for p in context if p.ref in fixed]
    try:
        return book.synthesis(key, focus, selected, kept, changes, windows)
    except RequestTooLarge:
        if not book.editorial or not hits:
            raise
    # Retain original questions and every amendment. Only the intermediate
    # selection is sent again, not the full thread or a generated summary.
    blocks = [
        unit
        for part in (*selected, *kept)
        if part.line.role == "assistant" and not part.line.omitted
        for unit in windows.get(part.ref) or paragraphs(part)
    ]
    if not blocks:
        raise RequestTooLarge()
    review = _review_blocks(book, key, locator, blocks, mandatory, results, log)
    if isinstance(review, Request):
        return review
    reviewed = {p.ref for p in blocks}
    reduced = {}
    for p in review:
        reduced.setdefault(p.ref, []).append(p)
    if not hits.intersection(reduced):
        raise GatewayError("insufficient_evidence")
    selected = [p for p in selected if p.ref not in reviewed or p.ref in reduced]
    kept = [p for p in kept if p.ref not in reviewed or p.ref in reduced]
    if not any(p.line.role == "assistant" for p in selected):
        raise GatewayError("insufficient_evidence")
    try:
        return book.synthesis(key, focus, selected, kept, changes, reduced)
    except RequestTooLarge:
        return _provisional(book, key, focus, selected, kept, changes, review, hits, mandatory)
