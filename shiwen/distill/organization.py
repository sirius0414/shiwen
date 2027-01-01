"""Plan one section at a time. Only original excerpts may support an article."""

from __future__ import annotations

from collections import defaultdict

from ..gateway import GatewayError, RequestTooLarge
from . import recovery
from .packets import Book, Request


def _outline(book: Book, indices: list[int], choices: list[dict]):
    """A small roster of locators needs no second copy of the underlying exchanges."""
    entries = []
    for ix in indices:
        item = choices[ix]
        turns = sorted({book.index[u].parts[0].line.turn for u in item["units"]})
        entries.append({"id": f"i{ix + 1}", "turns": turns, "focus": item["focus"], "why": item["why"]})
    try:
        yield book.outline(f"o{indices[0] + 1}", entries)
    except RequestTooLarge:
        # An isolated item is composed directly, with its own evidence and corrections.
        mid = len(indices) // 2
        for half in (indices[:mid], indices[mid:]):
            if len(half) > 1:
                yield from _outline(book, half, choices)
    except GatewayError:
        return


def organize(book: Book, decisions: list[dict], results: dict, log: list[dict]) -> Request | list[dict]:
    """Preserve order, stage one coverage and scope even if the model can't make a plan."""
    sections = defaultdict(list)
    for ix, item in enumerate(decisions):
        if item["route"] == "candidate":
            section = book.index[item["units"][0]].parts[0].line.section
            sections[section].append(ix)
    merged = {}
    consumed = set()
    for indices in sections.values():
        if len(indices) < 2:
            continue
        for page in _outline(book, indices, decisions):
            plan = recovery.resolve(book, page, results, log)
            if isinstance(plan, Request):
                return plan
            for topic in plan.get("topics", []):
                members = sorted(int(v[1:]) - 1 for v in topic["members"])
                head = members[0]
                item = decisions[head].copy()
                for field in ("units", "refs"):
                    item[field] = list(dict.fromkeys(v for i in members for v in decisions[i][field]))
                item.update(
                    focus=topic["subject"],
                    form=topic["form"],
                    copy=[],
                    combined=len(members),
                )
                merged[head] = item
                consumed.update(members[1:])
    return [merged.get(ix, item) for ix, item in enumerate(decisions) if ix not in consumed]


def format_lesson(item: dict, result: dict) -> dict:
    """The last reading can demote a narrow note but cannot elevate a planned aside."""
    if result["status"] not in ("draft", "reference"):
        return result
    if item.get("form") == "reference":
        result = result | {"status": "reference", "form": "reference"}
    if item.get("combined", 1) > 1:
        result = result | {"combined": item["combined"]}
    return result
