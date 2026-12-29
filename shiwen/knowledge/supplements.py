"""Build narrowly scoped repairs for an omitted part of an otherwise valid result."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence

from .concepts import grounded
from .model import ModelRequest, _check_claim
from .policy import allowed_for_practice, identity, subject_of
from .rules import _assign, _quotes
from .text import clean_list_prefix, identifier, part_key
from .types import Analysis, Candidate, Evidence


def _inside(inner: Evidence, outer: Evidence) -> bool:
    return (
        inner.ref == outer.ref
        and inner.role == outer.role
        and outer.start <= inner.start < inner.end <= outer.end
        and outer.quote[inner.start - outer.start : inner.end - outer.start] == inner.quote
    )


def _disjoint(
    original: Sequence[ModelRequest], results: Sequence[Analysis], proposed: Sequence[ModelRequest]
) -> bool:
    """No answer span crosses packet ownership. Parts may recur on sibling pages."""
    locations: dict[str, list[tuple[int, int, str]]] = defaultdict(list)

    def add(span: Evidence, owner: str = "") -> None:
        locations[span.ref].append((span.start, span.end, owner))

    selected = set()
    for req in proposed:
        anchor = req.anchors[0]
        add(anchor, part_key(anchor))
        for s in req.sources:
            if s.usage == "support":
                add(s, req.request_id)
                selected.add((req.parent_request_id, s))
    for req in original:
        for s in req.sources:
            if s.usage == "support" and (req.request_id, s) not in selected:
                add(s)
    for receipt in results:
        for part in receipt.parts:
            for span in part.evidence:
                add(span)
    for intervals in locations.values():
        end, owner = 0, ""
        for left, right, current in sorted(intervals):
            if left < end and current != owner:
                return False
            if right > end:
                end, owner = right, current
    return True


def _valid(card: Candidate, anchor: Evidence, req: ModelRequest) -> bool:
    if (
        card.origin != "model"
        or card.locale != req.locale
        or not card.answer
        or card.status in {"missing", "incomplete"}
        or not card.evidence
        or card.evidence[0] != anchor
        or card.question != clean_list_prefix(anchor.quote)
        or card.part_id != part_key(anchor)
        or card.subject != subject_of(card.question)
        or card.knowledge_key != identity(card.subject, card.scope)
        or card.reviewable != (card.status == "ready")
        or card.reviewable
        and not allowed_for_practice(
            card.question,
            card.answer,
            card.kind,
            conditions=card.conditions,
            exceptions=card.exceptions,
        )
        or any(not grounded(name, card.evidence) for name in card.aliases)
    ):
        return False
    for usage, values in (("condition", card.conditions), ("exception", card.exceptions)):
        if values != _quotes([e for e in card.evidence if e.usage == usage]):
            return False
    if card.reason != "\n".join(_quotes([e for e in card.evidence if e.usage == "reason"])):
        return False
    support = []
    for item in card.evidence[1:]:
        if item.usage == "support":
            if item.role != "assistant" or item not in req.sources:
                return False
            support.append(item)
        elif item.usage == "question" or not any(
            _inside(item, s) for s in (*req.sources, *req.declared)
        ):
            return False
    try:
        exact = _check_claim(card.answer, support)
    except ValueError:
        return False
    return exact or card.status in {"uncertain", "conflict"}


def _targets(
    req: ModelRequest, result: Analysis, owners: dict[Evidence, Evidence]
) -> tuple[ModelRequest, ...]:
    # No guessing around rewritten subquestions, rejected assertions, multiple
    # overlapping pages or a skipped answer. Ordinary recovery handles missing pages.
    if (
        not req.complete
        or req.original_part
        or result.status != "partial"
        or result.kind != "question"
        or result.issues != ("missing_part",)
        or not result.parts
        or not result.pending
    ):
        return ()
    pending = set(result.pending)
    existing = {card.part_id: card for card in result.parts}
    if (
        len(pending) != len(result.pending)
        or len(existing) != len(result.parts)
        or pending & existing.keys()
    ):
        return ()
    parts = {part_key(q) for q in req.parts}
    if parts != pending | existing.keys() or len(parts) != len(req.parts):
        return ()
    direct = [s for s in req.sources if s.usage == "support"]
    if any(s.role != "assistant" or s not in owners for s in direct):
        return ()
    repairs = []
    for name, anchor in zip(req.part_names, req.parts, strict=True):
        group = [s for s in direct if owners[s] == anchor]
        key = part_key(anchor)
        if key in existing:
            card = existing[key]
            if not _valid(card, anchor, req) or any(
                e not in group for e in card.evidence if e.usage == "support"
            ):
                return ()
            continue
        if not group:
            return ()
        # Shared explicit user limitations travel only when they were in the
        # original packet. Never send neighboring turns or other answer spans.
        target = set(group)
        chosen = [(label, s) for label, s in req.source_map.items() if s in target or s in req.declared]
        refs = tuple(label for label, _ in chosen)
        repairs.append(
            ModelRequest(
                request_id=identifier("supplement-v1", req.request_id, key, name, *refs),
                parts=(anchor,),
                sources=tuple(v for _, v in chosen),
                locale=req.locale,
                complete=True,
                chunk_index=req.chunk_index,
                chunk_count=req.chunk_count,
                declared=req.declared,
                part_refs=(name,),
                source_refs=refs,
                runs=tuple(run for run in req.runs if run[0] in target),
                parent_request_id=req.request_id,
            )
        )
    return tuple(repairs)


def missing_requests(
    requests: Sequence[ModelRequest], results: Sequence[Analysis]
) -> tuple[ModelRequest, ...]:
    """Return exact omitted questions for owner review, or no admissible repair."""
    saved = {r.request_id: r for r in results}
    keys = {q.request_id for q in requests}
    if len(saved) != len(results) or len(keys) != len(requests) or keys != saved.keys():
        return ()
    if any(not r.complete or r.part_refs or r.source_refs or r.parent_request_id for r in requests):
        return ()
    if any(result.status not in {"ok", "no_knowledge", "partial"} for result in results):
        return ()
    batches: dict[tuple[Evidence, ...], list[ModelRequest]] = defaultdict(list)
    for req in requests:
        batches[req.anchors].append(req)
    owners: dict[str, dict[Evidence, Evidence]] = {}
    for pages in batches.values():
        # All pages must agree on the missing items. A question already answered
        # anywhere in the batch may not be sent again.
        if (
            any(page.chunk_count != len(pages) for page in pages)
            or sorted(p.chunk_index for p in pages) != list(range(len(pages)))
            or len({frozenset(saved[p.request_id].pending) for p in pages}) != 1
        ):
            return ()
        if any(p.declared for p in pages):
            sent = {s for p in pages for s in p.sources}
            if any(s not in sent for p in pages for s in p.declared):
                return ()
        if not saved[pages[0].request_id].pending:
            continue
        # A numbered paragraph may continue on the next page. Determine ownership
        # in the original order before narrowing each request to its own sources.
        if any(p.original_part or p.parts != pages[0].parts for p in pages):
            return ()
        direct = [
            s
            for p in sorted(pages, key=lambda p: p.chunk_index)
            for s in p.sources
            if s.usage == "support"
        ]
        assignments = _assign(pages[0].parts, direct)
        mapping = {
            s: part for part, group in zip(pages[0].parts, assignments, strict=True) for s in group
        }
        if len(mapping) != len(direct):
            return ()
        for p in pages:
            owners[p.request_id] = mapping
    plans = []
    for req in requests:
        result = saved[req.request_id]
        if result.status != "partial":
            if result.issues or result.pending:
                return ()
            continue
        targets = _targets(req, result, owners.get(req.request_id, {}))
        if not targets:
            return ()
        plans.extend(targets)
    return tuple(plans) if plans and _disjoint(requests, results, plans) else ()


def apply_supplements(
    requests: Sequence[ModelRequest],
    results: Sequence[Analysis],
    supplemental_requests: Sequence[ModelRequest],
    supplemental_results: Sequence[Analysis],
) -> tuple[Analysis, ...]:
    """Verify an exact one-to-one receipt set. Never replace a previously accepted part."""
    expected = missing_requests(requests, results)
    received = {r.request_id: r for r in supplemental_results}
    if (
        not expected
        or len(expected) != len(supplemental_requests)
        or {r.request_id: r for r in expected} != {r.request_id: r for r in supplemental_requests}
        or len(expected) != len(supplemental_results)
        or len(received) != len(expected)
    ):
        raise ValueError("invalid_supplement")
    amendments = {}
    for req in expected:
        result = received.get(req.request_id)
        if (
            not result
            or result.status != "ok"
            or result.kind != "question"
            or result.pending
            or result.issues
            or len(result.parts) != 1
            or not _valid(result.parts[0], req.anchors[0], req)
        ):
            raise ValueError("invalid_supplement")
        card = result.parts[0]
        key = (req.parent_request_id, card.part_id)
        if key in amendments:
            raise ValueError("invalid_supplement")
        amendments[key] = card
    saved = {r.request_id: r for r in results}
    combined = []
    for req in requests:
        original = saved[req.request_id]
        if not original.pending:
            combined.append(original)
            continue
        cards = [*original.parts, *(amendments[req.request_id, key] for key in original.pending)]
        combined.append(
            original.model_copy(
                update={
                    "parts": tuple(sorted(cards, key=lambda c: c.evidence[0].start)),
                    "status": "ok",
                    "pending": (),
                    "issues": (),
                }
            )
        )
    return tuple(combined)
