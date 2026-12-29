"""Optional local evidence comparison. Free text is never part of a persisted event."""

from __future__ import annotations

import re
import unicodedata
from sqlite3 import Connection

from ..db import Problem
from ..knowledge.compare import duration_form
from .attempts import Scopes, _load, act
from .guidance import alternative_name
from .premise import read_setup

_QUESTIONS = {
    "uncertain": (
        "The wording differs. Can you explain how your answer follows from the cited evidence?",
        "表述不同，暂时无法判断。能否对照依据，解释你的答案是如何推出的？",
    ),
    "condition": (
        "Under which conditions would your answer hold? Check the original wording.",
        "你的答案在什么条件下成立？可以对照原话再核对一遍。",
    ),
    "exception": (
        "Can you give a case where the same conclusion would no longer hold?",
        "在哪种情况下，原结论可能不再成立？",
    ),
    "literal": (
        "Can you explain the same idea in your own words?",
        "你能用自己的话把这个思路再解释一遍吗？",
    ),
    "duration": (
        "The durations match after conversion. When does this timing apply?",
        "换算后时长一致。这个时间在什么条件下适用？",
    ),
    "equivalent": (
        "The name and its abbreviation correspond. Can you explain the concept in a sentence?",
        "全称和缩写对应。你能用一句话解释它的含义吗？",
    ),
}


def _clauses(text: str) -> list[str]:
    parts = re.split(r"[。！？；;，\n]+|(?<!\d),|,(?!\d)|[.!?]+(?:\s+|$)", text)
    return [part.strip() for part in parts if part.strip()]


def _normalize(text: str) -> str:
    # Preserve negation, signs, quantities, units and symbol order.
    return " ".join(unicodedata.normalize("NFC", text).split())


def _duration_key(text: str) -> tuple[str, tuple[str, ...]]:
    # When an explicit '+' is an operator rather than a sign, it must survive conversion.
    return duration_form(text), tuple(re.findall(r"[+\-−±]", text))


def reflect(
    db: Connection,
    review_id: str,
    text: str,
    at: int,
    *,
    locale: str = "en",
    confirmed_only: bool = False,
    scope_ids: Scopes = None,
) -> dict:
    if not text.strip() or len(text) > 4000:
        raise Problem("review_text")
    evidence = _load(db, review_id, scope_ids)
    setup = read_setup(db, evidence)
    review = act(db, review_id, "hint", at, confirmed_only=confirmed_only, scope_ids=scope_ids)
    original = _clauses(evidence["answer"])
    # Repeating the givens is not an answer. A suppressed setup must also
    # stay out of the list of unmatched points returned before disclosure.
    conditions = (
        []
        if setup.withheld
        else [
            fact
            for line in evidence["conditions"].splitlines()
            if line not in setup.quoted
            for fact in _clauses(line)
        ]
    )
    exceptions = [] if setup.withheld else _clauses(evidence["exceptions"])
    written = {_normalize(part) for part in _clauses(text)}
    facts = list(dict.fromkeys(original + conditions + exceptions))
    normalized = {fact: _normalize(fact) for fact in facts}
    keys = {_duration_key(part) for part in written}
    converted = {fact: _duration_key(text) for fact, text in normalized.items()}
    name = alternative_name(evidence)
    alias = _normalize(name.rstrip(".。")) if name else None
    if alias in written and len(original) == 1:
        keys.discard(_duration_key(alias))
        keys.add(converted[original[0]])
    matched = [fact for fact in facts if normalized[fact] in written]
    equivalent = [fact for fact in facts if normalized[fact] not in written and converted[fact] in keys]
    check = [fact for fact in dict.fromkeys(conditions + exceptions) if converted[fact] not in keys]
    # No inference about correctness from a matched phrase or unit conversion.
    if not matched and not equivalent:
        state = prompt = "uncertain"
    elif written == set(normalized.values()):
        state = prompt = "literal"
    elif equivalent and keys == set(converted.values()):
        state = prompt = "equivalent" if alias in written else "duration"
    else:
        state = "partial"
        prompt = (
            "condition"
            if any(item in conditions for item in check)
            else ("exception" if check else "uncertain")
        )
    return {
        "state": state,
        "matched": matched,
        "equivalent": equivalent,
        "check": check,
        "follow_up": _QUESTIONS[prompt][int(locale == "zh-CN")],
        "review": review,
    }
