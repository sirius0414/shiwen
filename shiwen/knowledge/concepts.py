"""Shared entry points for cited concepts and study prompts."""

from __future__ import annotations

import re

from ..privacy import contains_mask, safe_for_model
from .definitions import comparison_terms, explained_terms
from .policy import EXPLANATION, ambiguous_scope, discoverable, subject_of
from .prerequisites import explanations, named_prerequisite, prerequisites
from .study import definition_context, study_key
from .study_evidence import mention_only
from .study_terms import asked_terms, grounded, labels
from .text import classify, identifier, literal
from .types import Candidate

__all__ = [
    "comparison_terms",
    "explained_terms",
    "explanations",
    "grounded",
    "independent_study_evidence",
    "labels",
    "mention_only",
    "named_prerequisite",
    "prerequisites",
    "study_key",
    "unanswered",
    "unattended_boundary",
]

_THIS_SUBJECT = re.compile(
    r"^(?:why|how) does this (?P<head>[a-z][a-z-]{2,})\s+"
    r"(?!to |from |with |into |on |at |the |a |an |for |by |in |as |of )[a-z][\w -]{1,90}[?？.]?$",
    re.IGNORECASE,
)
_DEPENDENT_HEAD = re.compile(
    r"one|approach|method|step|version|rule|option|case|thing|idea|answer|process|question|"
    r"technique|example|principle|procedure|result|way|problem|issue|solution|point|condition|"
    r"work|fail|happen|look|help|mean|matter|take|make|cause|affect|seem|change|apply|compare|differ|relate|"
    r"not|even|always|never|sometimes|often|still|really|keep|also|\w+ly",
    re.IGNORECASE,
)
_LIMIT = re.compile(
    r"仅当|仅限|只有|除非|不适用|例外|限定于|前提是|"
    r"\b(?:only if|provided that|limited to|unless|except|does not apply|requires?)\b",
    re.IGNORECASE,
)
_DESCRIBED_EVENT = re.compile(
    r"^(?!这[个种些]|那[个种些]|以前|之前|上次|它|他|她|按上文|按照上文)"
    r"[\u3400-\u9fff]{6,72}(?:[，,][\u3400-\u9fff]{4,72}){0,2}"
    r"[，,](?:为什么|为何)[\u3400-\u9fff]{5,36}[？?]$"
)
_COMPARISON = re.compile(
    r"^(?:in [\w -]{2,32},\s*)?why (?:can|do|does|is|are) (?:a|an|the) "
    r"[a-z][a-z -]{16,116} (?:at|with|under) the same [a-z-]{3,20} as before[?？]$",
    re.IGNORECASE,
)


def independent_study_evidence(card: Candidate) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Read a standalone learning instruction or an unambiguous definition.

    A context hold stays in force for the claim, its summary and practice. Only
    these two kinds of directly cited sentences can inform a study suggestion.
    """
    empty: tuple[tuple[str, ...], tuple[str, ...]] = ((), ())
    comparison = _COMPARISON.fullmatch(card.question)
    context = card.question.removesuffix("?").removesuffix("？")
    if comparison:
        context = context[: -len(" as before")]
    if (
        card.status != "uncertain"
        or card.origin != "rules"
        or card.correction
        or ambiguous_scope(card.scope)
        or not discoverable(context)
        or not safe_for_model(card.question)
    ):
        return empty
    questions = [e for e in card.evidence if e.role == "user"]
    replies = [e for e in card.evidence if e.role == "assistant"]
    if (
        len(questions) != 1
        or questions[0].usage != "question"
        or questions[0].quote != card.question
        or len({e.ref for e in replies}) != 1
        or not any(e.usage == "support" and e.quote == card.answer for e in replies)
        or not all(safe_for_model(e.quote) for e in replies)
    ):
        return empty
    # The only withheld span is a one-sentence answer naming the subject
    # via a pronoun immediately after a direct definition question.
    if (
        card.answer.startswith("它是")
        and card.subject == subject_of(card.question)
        and {e.usage for e in replies} == {"support", "context"}
        and all(e.quote == card.answer for e in replies)
        and discoverable(card.answer[2:])
        and not named_prerequisite(card.answer)
        and not mention_only(card.answer)
        and len(card.answer) >= 8
    ):
        # Context-qualified replies require usable evidence on both sides.
        question, restriction = definition_context(literal(card.question))
        return (
            (tuple(t for t in asked_terms(question) if len(t) > 1), ())
            if restriction is None
            else empty
        )
    subject = _THIS_SUBJECT.fullmatch(card.question)
    standalone = (
        (comparison or _DESCRIBED_EVENT.fullmatch(card.question))
        and len(card.answer) >= 8
        and not named_prerequisite(card.answer)
        and not mention_only(card.answer)
    )
    if (
        (standalone or (subject and not _DEPENDENT_HEAD.fullmatch(subject["head"])))
        and card.subject == identifier("unresolved", card.part_id)
        and all(
            e.usage in {"support", "reason", "condition"} and discoverable(e.quote) for e in replies
        )
        and any(e.usage == "condition" and named_prerequisite(e.quote) for e in replies)
    ):
        return (), prerequisites(card)
    return empty


def unattended_boundary(card: Candidate) -> str:
    """Prompt only about a short, explicit limit that has no accompanying explanation."""
    if (
        card.reason
        or EXPLANATION.search(card.answer)
        or card.kind not in {"method", "principle", "fact"}
    ):
        return ""
    for line in (*card.exceptions, *card.conditions):
        if (
            4 <= len(line) <= 76
            and _LIMIT.search(line)
            and not EXPLANATION.search(line)
            and not named_prerequisite(line)
            and discoverable(line)
            and safe_for_model(line)
            and any(ref.quote == line and ref.role == "assistant" for ref in card.evidence)
        ):
            return line
    return ""


def unanswered(card: Candidate, *, masked: bool = False) -> str:
    """Return only a safe, cited question. Masked replies need separate proof of prior need."""
    if masked:
        if (
            card.status not in {"ready", "reference", "uncertain"}
            or not contains_mask(card.answer)
            or not any(
                e.role == "assistant" and e.usage == "support" and contains_mask(e.quote)
                for e in card.evidence
            )
        ):
            return ""
    elif card.status != "missing" or card.answer:
        return ""
    if (
        len(card.question) <= 140
        and classify(card.question) == "question"
        and discoverable(card.question)
        and safe_for_model(card.question)
        and any(
            e.role == "user" and e.usage == "question" and card.question in e.quote
            for e in card.evidence
        )
    ):
        return card.question
    return ""
