"""Organize visible answers by purpose, keeping each claim tied to one version."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from typing import Literal

from .concepts import named_prerequisite, prerequisites
from .policy import claim_kind, discoverable
from .text import classify, clean_list_prefix, identifier, literal, localized
from .types import Candidate, ClaimKind, Locale, Record, SectionKind, TopicSection, WikiEntry

_HEADINGS: dict[SectionKind, tuple[str, str]] = {
    "principles": ("概念与原理", "Concepts and principles"),
    "methods": ("方法与建议", "Methods and suggestions"),
    "scenarios": ("适用场景与限制", "Conditions and limits"),
    "observations": ("观察与案例", "Observations and examples"),
    "open": ("未解与待核对的问题", "Open questions and claims to check"),
}
_EXAMPLE = re.compile(
    r"^(?:例如|举例|比如|以.{1,25}为例|案例[一二三\d]|for (?:example|instance)\b|in this example\b)",
    re.IGNORECASE,
)
_FOCUS = re.compile(
    r"(?:为什么|为何)([^，。、；？\n]{2,18}?)(?:会|能|让|是|有|比|导致|使|看起来)"
    r"|^([^，。、；？\n]{2,13}?)(?:怎样|如何|为何|为什么|的(?:优点|特点|条件|局限|缺点))"
    r"|^(?:why|how|when) (?:does|do|can|will|would) (?:an? |the )?"
    r"([A-Za-z][\w'’ -]{1,38}?) (?:work|affect|cause|look|form|appear|make|"
    r"change|occur|happen|help|matter|separate|preserve|prevent|reduce|improve|increase|decrease)\b",
    re.IGNORECASE,
)
_VAGUE = re.compile(
    r"^(?:[我你它]|请|这个|这些|这样|这种|之前|上面|什么|哪个|如何|怎么|为何|"
    r"(?:it|this|that|these|they|my|your|our|we|you|he|she|someone|people|the following)\b)",
    re.IGNORECASE,
)
_DEFINITION = re.compile(
    r"^(?:是指|指的是|是由|是|指|表示|意味着|means? |is (?:an? )?|are |refers? to )"
    r"([^，。！？；,;!?.\n]{3,48})[。.]?$",
    re.IGNORECASE,
)
_RISKY = re.compile(
    r"不|绝|无|没|尚|可能|应|仅|猜|必须|[<>≠=0-9]|"
    r"\b(?:no|not|never|cannot|may|might|always|must|if|would|only|unless|without)\b",
    re.IGNORECASE,
)


class Reading(Record):
    """Small reading cues. The article body stays in the source versions."""

    knowledge_id: str
    kind: ClaimKind
    origin: Literal["rules", "model", "manual"]
    section: SectionKind
    verbatim: bool
    source_count: int
    context_question: str = ""
    question_key: str = ""
    focus: str = ""
    definition: str = ""
    boundary: str = ""


def _section(card: Candidate, usable: bool) -> SectionKind:
    if not usable or named_prerequisite(card.answer) and prerequisites(card):
        return "open"
    if card.kind == "observation" or _EXAMPLE.match(card.answer):
        return "observations"
    if card.conditions or card.exceptions or card.scope not in {"", "unspecified"}:
        return "scenarios"
    if card.kind in {"advice", "method"}:
        return "methods"
    return "principles"


def _focus(question: str, terms: Sequence[str]) -> str:
    for term in terms:
        if term in question and not _VAGUE.match(term) and not term.endswith("时"):
            return term
    match = _FOCUS.search(question)
    if not match:
        return ""
    phrase = next(word for word in match.groups() if word).strip()
    return phrase if not _VAGUE.match(phrase) and not phrase.endswith("时") else ""


def _definition(card: Candidate, focus: str) -> str:
    """Keep a whole short predicate only for a literal, unqualified definition."""
    if not focus or card.kind != "principle" or _RISKY.search(card.answer):
        return ""
    answer = re.sub(r"^(?:an? |the )", "", card.answer, count=1, flags=re.IGNORECASE)
    head = answer[: len(focus)]
    if head != focus and not (focus.islower() and head == focus.capitalize()):
        return ""
    match = _DEFINITION.fullmatch(answer[len(focus) :].lstrip())
    return match[1] if match else ""


def reading(entry: WikiEntry, terms: Sequence[str], usable: bool) -> Reading:
    card = entry.candidate
    if entry.manual:
        # A revision may replace advice with an observation, or vice versa.
        # Reclassify only for display. The stored decision is untouched.
        card = card.model_copy(update={"kind": claim_kind(card.question, card.answer)})
    section = _section(card, usable)
    primary = {e.ref for e in card.evidence if e.usage == "question"}
    prior = tuple(
        dict.fromkeys(
            e.quote
            for e in card.evidence
            if e.usage == "context"
            and e.role == "user"
            and e.ref not in primary
            and classify(e.quote) == "question"
        )
    )
    context = " → ".join(reversed(prior)) if len(prior) <= 2 else ""
    quotes = [e.quote for e in card.evidence if e.usage == "support" and e.role == "assistant"]
    verbatim = bool(card.answer) and (
        any(card.answer in (quote, clean_list_prefix(quote)) for quote in quotes)
        or "\n".join(quotes) == card.answer
    )
    focus = definition = boundary = ""
    if section != "open" and discoverable(card.question) and discoverable(card.answer):
        focus = _focus(card.question, terms)
        if section == "principles" and verbatim and not entry.manual:
            definition = _definition(card, focus)
        if section == "scenarios":
            if card.scope not in {"", "unspecified"}:
                boundary = card.scope
            elif len(card.conditions) == 1 and card.conditions[0] != card.answer:
                boundary = card.conditions[0].strip().rstrip("，,。.")
            if len(boundary) > 52 or "\n" in boundary or not discoverable(boundary):
                boundary = ""
    return Reading(
        knowledge_id=entry.knowledge_id,
        kind=card.kind,
        origin="manual" if entry.manual else card.origin,
        section=section,
        verbatim=verbatim,
        source_count=len({e.ref for e in card.evidence}),
        context_question=context if len(context) <= 240 else "",
        question_key=identifier("question", literal(card.question), *prior),
        focus=focus,
        definition=definition,
        boundary=boundary,
    )


def sections_for(items: Sequence[Reading], locale: Locale) -> tuple[TopicSection, ...]:
    """Keep separate versions for distinct conditions next to the same exact question."""
    by_kind: dict[str, dict[str, list[str]]] = defaultdict(dict)
    for item in items:
        by_kind[item.section].setdefault(item.question_key, []).append(item.knowledge_id)
    return tuple(
        TopicSection(
            kind=kind,
            title=localized(locale, *heading),
            knowledge_ids=tuple(k for group in by_kind[kind].values() for k in group),
        )
        for kind, heading in _HEADINGS.items()
        if kind in by_kind
    )


def _names(names: Sequence[str], locale: Locale) -> str:
    if locale == "zh-CN":
        quoted = [f"「{name}」" for name in names]
        return "、".join(quoted[:-1]) + ("和" if len(names) > 1 else "") + quoted[-1]
    quoted = [f"“{name}”" for name in names]
    if len(quoted) == 1:
        return quoted[0]
    return ", ".join(quoted[:-1]) + (" and " if len(quoted) == 2 else ", and ") + quoted[-1]


def _section_guide(kind: SectionKind, names: list[str], locale: Locale) -> str:
    zh, en = _HEADINGS[kind]
    if not names:
        return localized(locale, zh, en.lower())
    terms = _names(names[:2], locale)
    return localized(locale, f"{terms}的{zh}", f"{en.lower()} for {terms}")


def _lead(items: Sequence[Reading], locale: Locale) -> str:
    boundaries: dict[str, str] = {}
    for item in items:
        if item.boundary:
            first = boundaries.setdefault(item.question_key, item.boundary)
            if first != item.boundary:
                return localized(
                    locale,
                    f"同一问题涉及不同条件，可以对照「{first}」与「{item.boundary}」两种情况。",
                    f"Compare the answers to the same question under “{first}” and “{item.boundary}”.",
                )
    grouped = {
        kind: list(dict.fromkeys(item.focus for item in items if item.section == kind and item.focus))
        for kind in _HEADINGS
        if any(item.section == kind for item in items)
    }
    if len(grouped) > 1:
        start = next(iter(grouped))
        finish = next(reversed(grouped))
        first = _section_guide(start, grouped[start], locale)
        last = _section_guide(finish, grouped[finish], locale)
        return localized(
            locale, f"先读{first}，再看{last}。", f"Start with the {first}, then explore the {last}."
        )
    topics = next(iter(grouped.values()))[:3]
    if len(topics) > 1:
        terms = _names(topics, locale)
        return localized(locale, f"这里汇集了关于{terms}的提问。", f"These questions explore {terms}.")
    for item in items:
        if item.definition:
            return localized(
                locale,
                f"关于「{item.focus}」的解释用到了「{item.definition}」。",
                f"The explanation of “{item.focus}” uses the phrase “{item.definition}”.",
            )
    kind = next(iter(grouped))
    if not topics and len(items) == 1:
        return ""
    title = _section_guide(kind, topics, locale)
    return localized(locale, f"本页整理了{title}。", f"These notes cover {title}.")


def summary_for(items: Sequence[Reading], locale: Locale) -> str:
    """A reading guide based solely on the displayed questions and their evidence."""
    supported = [item for item in items if item.section != "open"]
    if not supported:
        return localized(
            locale,
            "这些问题还需核对依据，暂时没有可整理的结论。",
            "These questions still need evidence or clarification.",
        )
    text = _lead(supported, locale)
    if len(supported) != len(items):
        text += localized(
            locale,
            "待核对的问题单独列在文末。",
            " Questions to check are listed separately at the end.",
        )
    return text.strip()
