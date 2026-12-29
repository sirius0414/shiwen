"""Conservative comparison of two individually supported assertions."""

from __future__ import annotations

import re

from ..retrieval.terms import features
from .policy import ADVICE, OBSERVATION, ambiguous_scope, identity, without_product_versions
from .quantities import (
    assertion_frame,
    duration_form,
    negated,
    ordered_quantities,
    quantities,
    without_contrast,
)
from .text import identifier, literal, localized, normalized
from .types import Candidate, Locale, Relation, RelationKind

__all__ = [
    "assertion_frame",
    "compare",
    "duration_form",
    "negated",
    "ordered_quantities",
    "prompt_conditions",
    "quantities",
    "scenario_key",
    "setup_quotes",
    "without_contrast",
]

_DIRECTION = re.compile(
    r"<=|>=|[<>≤≥≠±×÷√→←]|至少|至多|最多|最少|之前|之后|开启|关闭|"
    r"\b(?:minimum|maximum|at least|at most|before|after|enable[d]?|disable[d]?)\b",
    re.IGNORECASE,
)
_SCOPE_WORD = re.compile(
    r"(?:(?:生产|测试|开发|预发|演示|正式)(?:环境|区|系统)?|线上|"
    r"(?<![a-z])(?:production|staging|test|testing|development|demo|prod|linux|macos|windows)"
    r"(?: environment| server)?(?![a-z])|第[一二三四五六七八九十\d]+版|v(?:ersion\s*)?\d+(?:\.\d+)*)",
    re.IGNORECASE,
)
_MATCH = {
    "same": ("同一问题与依据，保留每次提问。", "The questions match. Each occurrence stays separate."),
    "supplement": ("新材料补充了回答或适用条件。", "New material adds an answer or a condition."),
    "scenario": (
        "环境或版本不同，分别保存适用范围。",
        "The environments or versions differ. Keep their scopes separate.",
    ),
    "correction": (
        "新材料明确更正了原说法，需核对两份依据。",
        "A correction was found. Check both sources.",
    ),
    "conflict": (
        "相同范围内的数值、否定或结论不一致。",
        "The values, polarity or conclusions differ within the same scope.",
    ),
    "related": (
        "涉及相近主题，适用条件需要分别判断。",
        "The topics are related. Check the conditions separately.",
    ),
    "uncertain": (
        "缺少足够依据来确认两者一致。",
        "There is too little evidence to establish equivalence.",
    ),
    "unrelated": ("没有发现明确的共同对象。", "No clear shared subject was found."),
}


def setup_quotes(candidate: Candidate) -> tuple[str, ...]:
    """Contiguous conditions stated by the asker immediately before one exact question."""
    questions = {e for e in candidate.evidence if e.usage == "question" and e.role == "user"}
    if len(questions) != 1:
        return ()
    ask = questions.pop()
    if not ask.start:
        return ()
    boundary = ask.start
    quotes = []
    for e in sorted(set(candidate.evidence), key=lambda e: (e.end, e.start), reverse=True):
        if e.usage != "condition" or e.role != "user" or e.ref != ask.ref or e.end > boundary:
            continue
        if boundary - e.end > 8:
            break
        quotes.append(e.quote)
        boundary = e.start
    return tuple(reversed(quotes))


def prompt_conditions(candidate: Candidate) -> tuple[str, ...]:
    """Preserve quantities, case and order while normalizing trailing sentence marks."""
    return tuple(literal(quote).rstrip("。.") for quote in setup_quotes(candidate))


def scenario_key(candidate: Candidate) -> str:
    """Scope automatic keys without overwriting a manual separation or unresolved attribution."""
    facts = prompt_conditions(candidate)
    if not facts or candidate.knowledge_key != identity(candidate.subject, candidate.scope):
        return candidate.knowledge_key
    return identifier("premise", candidate.knowledge_key, *facts)


def _qualifiers(candidate: Candidate) -> frozenset[tuple[str, str]]:
    return frozenset(
        (name, duration_form(sentence))
        for name, items in (("condition", candidate.conditions), ("exception", candidate.exceptions))
        for sentence in items
    )


def _stripped(subject: str) -> str:
    return " ".join(_SCOPE_WORD.sub(" ", without_product_versions(normalized(subject))).split())


def _classification(
    kind: RelationKind, locale: Locale, *, reuse: bool = False, freeze: bool = False
) -> Relation:
    return Relation(kind=kind, reason=localized(locale, *_MATCH[kind]), reuse=reuse, freeze=freeze)


def _modality(text: str) -> str:
    if ADVICE.search(text):
        return "advice"
    if OBSERVATION.search(text):
        return "observation"
    return "reported"


def compare(old: Candidate, new: Candidate, *, locale: Locale = "zh-CN") -> Relation:
    """Call only within an authorized comparison domain. Never merge review histories."""
    same_subject = old.subject == new.subject and bool(old.subject)
    stripped = _stripped(old.subject)
    if same_subject and prompt_conditions(old) != prompt_conditions(new):
        return Relation(
            kind="scenario",
            reason=localized(
                locale,
                "提问给出的前提不同，请分别查看原文。",
                "The prompts use different assumptions. Check each source separately.",
            ),
            reuse=False,
            freeze=False,
        )
    if old.scope != new.scope and (same_subject or (stripped and stripped == _stripped(new.subject))):
        return _classification("scenario", locale)

    if not same_subject:
        before, after = features(old.question), features(new.question)
        if before.concepts & after.concepts or len(before.words & after.words) >= 2:
            return _classification("related", locale)
        return _classification("unrelated", locale)
    if ambiguous_scope(old.scope) or ambiguous_scope(new.scope):
        return _classification("uncertain", locale)
    if not new.answer:
        return _classification("same", locale, reuse=True)
    if not old.answer:
        return _classification("supplement", locale, reuse=True)
    if new.status == "incomplete":
        return _classification("uncertain", locale)
    if new.status == "conflict":
        return _classification(
            "correction" if new.correction else "conflict", locale, reuse=True, freeze=True
        )
    before, after = (literal(answer).rstrip("。.") for answer in (old.answer, new.answer))
    previous_qualifiers, next_qualifiers = _qualifiers(old), _qualifiers(new)
    same_text = before == after or duration_form(before) == duration_form(after)
    if same_text and previous_qualifiers == next_qualifiers:
        return _classification("same", locale, reuse=True)
    if {_modality(before), _modality(after)} == {"observation", "advice"}:
        return _classification("related", locale)
    if new.correction:
        return _classification("correction", locale, reuse=True, freeze=True)
    if _modality(before) != _modality(after):
        return _classification("related", locale)
    before_seq, after_seq = ordered_quantities(before), ordered_quantities(after)
    before_values, after_values = set(before_seq), set(after_seq)
    value_conflict = bool(
        before_values
        and after_values
        and before_values != after_values
        and (
            not (before_values & after_values)
            or {u for _, u in before_values - after_values}
            & {u for _, u in after_values - before_values}
        )
    )
    if (
        negated(before) != negated(after)
        or value_conflict
        or (before_values == after_values and before_seq != after_seq)
        or (_DIRECTION.findall(before) != _DIRECTION.findall(after) and before_values and after_values)
        or normalized(before) == normalized(after)
        and before != after
    ):
        return _classification("conflict", locale, reuse=True, freeze=True)
    if same_text and next_qualifiers < previous_qualifiers:
        return _classification("uncertain", locale)
    if same_text and previous_qualifiers < next_qualifiers:
        return _classification("supplement", locale, reuse=True)
    if (
        new.kind in {"fact", "observation"}
        and old.kind == new.kind
        and not (before_values & after_values)
    ):
        return _classification("conflict", locale, reuse=True, freeze=True)
    return _classification("uncertain", locale)
