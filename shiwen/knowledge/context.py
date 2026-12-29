"""Local evidence reconciliation. History never becomes a model input."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import islice, pairwise

from ..privacy import safe_for_model
from ..retrieval.terms import features
from .compare import ordered_quantities
from .concepts import labels as concept_labels
from .policy import (
    CONDITION,
    CORRECTION,
    EXCEPTION,
    ambiguous_scope,
    answer_caution,
    categorize,
    dependent_clause,
    identity,
    scope_of,
    subject_of,
    uncertain,
    without_comparisons,
)
from .premises import inline_topic, named_subject, resumed_topic
from .rules import _attribute, _distinct, _quotes, analyze_turn, numbered_options
from .text import identifier, part_key, prose_segments, questions, span, validate_sources
from .types import Analysis, Candidate, Evidence, Locale, Message

_REFERENCE = re.compile(
    r"上(?:面|文|述|一(?:轮|次|种|个|项|条|步|版))|前(?:者|面|文|述|一(?:种|项|个|轮|条))|"
    r"后者|那(?:种|个|项|条|一|么|样)|刚才|先前|之前|这种(?:做法|方案|方法|情况|限制)|"
    r"这个(?:做法|方案|方法|情况|限制|条件|呢)|它(?:的|们|是|在|有|能|还|为何|为什么|怎么|如何|适用|呢)|"
    r"第[一二三四五六七八九十\d]+(?:种|个|项|条|步|点|套|款|个方案)|"
    r"\b(?:as (?:above|before)|previous (?:one|version|answer|method|step|case|approach)|"
    r"(?:the )?(?:first|second|third|fourth|fifth|last|other) (?:one|method|step|case|approach|option|question)|"
    r"the (?:former|latter)|(?:this|that|those|these) (?:approach|method|option|rule|one|case|step|limit)|"
    r"(?:does|can|will|would|is|was|could|should|if) (?:it|that|this|they)|"
    r"what about (?:it|that|this|them)|your (?:last|earlier|previous) answer)\b",
    re.IGNORECASE,
)
_LIMIT = re.compile(
    r"^(?:还要补充|补充(?:一点|条件|说明)?[，,：:]?|前提是|仅当|仅限|除非|例外是|更准确地说)|"
    r"^(?:one more condition|a clarification|to clarify|only (?:if|when)|unless|the exception is)\b",
    re.IGNORECASE,
)
_ORDINAL = re.compile(
    r"第([一二三四五六七八九十]|\d{1,3})(?:种|个|项|条|步|点|套|款|问)|"
    r"\b(first|second|third|fourth|fifth|last) (?:one|method|step|case|approach|option|question)\b"
    r"|(前者|后者|\bformer\b|\blatter\b)",
    re.IGNORECASE,
)
_LABEL = re.compile(
    r"^(?:[（(]?(\d{1,3}|[一二三四五六七八九十])(?:[)）、]|[.．:：](?!\d))|"
    r"第([一二三四五六七八九十]|\d{1,3})(?:种|个|项|条|步|点|套|款)|"
    r"(?:option|method|step|approach)\s+(\d{1,3})\b)",
    re.IGNORECASE,
)
_NUMBERS = {word: n for n, word in enumerate("一二三四五六七八九十", 1)}
_NUMBERS.update({word: n for n, word in enumerate(("first", "second", "third", "fourth", "fifth"), 1)})
_MULTIPLE = re.compile(
    r"分别|两种|多个|两项|其一|其二|或者|两者|另一个|另一种|多种|"
    r"\b(?:both|either|or|multiple|several|two (?:ways|methods|options))\b",
    re.IGNORECASE,
)
_BARE_VALUE = re.compile(
    r"^(?:更正|修正|勘误|说错了|correction|errata)[,，:：\s]*(?:应为|应该是|改为|是|should be|it is)?"
    r"\s*[-+−]?(?:\d+(?:\.\d+)?|[零一二三四五六七八九十百千万两]+)\s*"
    r"(?:毫秒|秒钟?|分钟|小时|天|周|米|千米|克|千克|次|个|%|[a-z]+)[。.!！]?$",
    re.IGNORECASE,
)
_QUESTION_NUMBER = re.compile(
    r"第[一二三四五六七八九十\d]+(?:个问题|个提问|问)|"
    r"\b(?:first|second|third|fourth|fifth|last) question\b",
    re.IGNORECASE,
)
_EXPLICIT_METHOD = re.compile(
    r"(?:上述|这个|那个|这种|那种|刚才的)(?:方法|做法|方案|步骤)"
    r"|\b(?:this|that|the previous) (?:method|approach|step)\b",
    re.IGNORECASE,
)
_GENERIC = frozenset(
    [
        "之前",
        "先前",
        "刚才",
        "上次",
        "上一",
        "上面",
        "前面",
        "说错",
        "有误",
        "更正",
        "应该",
        "改为",
        "需要",
        "条件",
        "适用",
        "是在",
        "this",
        "that",
        "not",
        "only",
        "should",
        "be",
        "could",
        "correction",
        "for",
        "from",
        "was",
        "were",
        "have",
        "had",
        "will",
        "would",
        "can",
        "seconds",
        "minutes",
        "hours",
        "days",
        "answer",
        "earlier",
        "previous",
        "first",
        "last",
        "one",
        "because",
        "use",
        "using",
        "time",
        "used",
        "时间",
        "已经",
        "这个",
        "就是",
        "可以",
    ]
)


@dataclass(frozen=True, slots=True)
class ContextTurn:
    """A whole earlier question and only its own direct replies, supplied by the controller."""

    question: Message
    answers: tuple[Message, ...] = ()


_NAMED_PAIR = re.compile(
    r"[\u3400-\u9fff]{2,24}[和与及、][\u3400-\u9fff]{2,28}[，,]\s*(?:为什么|为何|怎么|怎样|如何)$"
)
_EVENT = re.compile(r"(?:^|[，,。！？])(?:把|将|在|为什么|为何|怎样|如果|若)[\u3400-\u9fff]{2,32}$")
_DISCUSSION = re.compile(
    r"提[到过]|说|问|回答|版本|方法|方案|计划|建议|讨论|解释|讲|上次|那个|那些|这些"
    r"|[你我他她按与和比]之前|之前(?:的|那|这|提出|用过|也|还是|同样)"
)


def _refers(text: str) -> bool:
    if _ORDINAL.search(text):
        return True
    text = without_comparisons(text)
    for match in _REFERENCE.finditer(text):
        # Within one clause, a coordinated pair can supply its own plural
        # referent. A time boundary can also belong to an event in this turn.
        if match[0] in {"它们", "之前"}:
            left = text[max(0, match.start() - 64) : match.start()]
            right = text[match.end() : match.end() + 12]
            if not _DISCUSSION.search(left + match[0] + right):
                if match[0] == "它们" and _NAMED_PAIR.search(left):
                    continue
                if (
                    match[0] == "之前"
                    and _EVENT.search(left)
                    and re.match(r"[\u3400-\u9fff]{2}", right)
                ):
                    continue
        return True
    return False


def may_refer(text: str) -> bool:
    """Conservative lexical prefilter, also suitable during ingestion."""
    return bool(
        _refers(text)
        or CORRECTION.search(text)
        or any(_LIMIT.match(s.lstrip()) for s in text.splitlines())
    )


def _local_subject(card: Candidate) -> bool:
    """An immediately identified subject belongs to the prompt, never an earlier reply."""
    if not card.evidence or card.correction:
        return False
    if inline_topic(card.question):
        return True
    prompt = card.evidence[0]
    return any(
        e.ref == prompt.ref
        and e.role == "user"
        and e.usage == "condition"
        and 0 <= prompt.start - e.end <= 8
        and (named_subject(e.quote, card.question) or resumed_topic(e.quote) is not None)
        for e in card.evidence[1:]
    )


def context_reasons(
    question: Message, answers: Sequence[Message], analysis: Analysis
) -> tuple[str, ...]:
    """Return bounded reasons for reading a near neighbor, never the neighbor itself."""
    if analysis.kind == "request":
        return ()
    text = question.text.strip()
    reasons = []
    if _refers(text) and not (len(analysis.parts) == 1 and _local_subject(analysis.parts[0])):
        reasons.append("reference")
    if CORRECTION.search(text):
        reasons.append("correction")
    if _LIMIT.match(text):
        reasons.append("qualification")
    if any(answer.role == "assistant" and CORRECTION.search(answer.text) for answer in answers):
        reasons.append("reply_correction")
    if reasons and any(not item.answer for item in analysis.parts):
        reasons.append("missing")
    if reasons and any(item.status == "conflict" for item in analysis.parts):
        reasons.append("conflict")
    return tuple(reasons)


def _hold(card: Candidate) -> Candidate:
    subject = identifier("unresolved", card.part_id)
    return card.model_copy(
        update={
            "subject": subject,
            "knowledge_key": identity(subject, card.scope),
            "reviewable": False,
            "hint": "",
            "status": card.status
            if card.status in {"missing", "incomplete", "conflict"}
            else "uncertain",
        }
    )


def _number(name: str) -> int:
    return int(name) if name.isdigit() else _NUMBERS.get(name.lower(), 0)


def _select(text: str, count: int) -> int | None:
    labels = [next(v for v in match.groups() if v).lower() for match in _ORDINAL.finditer(text)]
    if len(labels) != 1 or count < 2:
        return None
    label = labels[0]
    if label in {"前者", "former", "后者", "latter"}:
        if count != 2:
            return None
        return 0 if label in {"前者", "former"} else 1
    n = count if label == "last" else _number(label)
    return n - 1 if 1 <= n <= count else None


def _overlaps(text: str, prior: Candidate) -> bool:
    before = features(prior.question + "\n" + prior.answer).words
    overlap = (features(text).words & before) - _GENERIC
    return any(len(word) >= 2 and word.isalpha() for word in overlap)


def _compatible(previous: str, current: str) -> bool:
    return current == previous or current == "unspecified" or previous == "unspecified"


@dataclass(frozen=True, slots=True)
class _Premise:
    result: Analysis
    lines: tuple[Evidence, ...]


def _echoed_method(card: Candidate, premise: _Premise) -> bool:
    """Link an explicit follow-up to a repeated term, without endorsing the earlier claim."""
    if (
        len(premise.result.parts) != 1
        or len(premise.lines) != 1
        or card.status not in {"ready", "reference"}
        or card.correction
        or not _EXPLICIT_METHOD.search(card.question)
        or _ORDINAL.search(card.question)
        or CORRECTION.search(card.question)
    ):
        return False
    prior = premise.result.parts[0]
    if (
        prior.status != "uncertain"
        or prior.correction
        or ambiguous_scope(prior.scope)
        or uncertain(prior.question)
        or prior.answer != premise.lines[0].quote
        or answer_caution(prior.question, prior.answer) != "unlinked"
    ):
        return False
    shared = (features(prior.answer).words & features(card.answer).words) - _GENERIC
    return any(word.isalpha() and len(word) >= (5 if word.isascii() else 2) for word in shared)


def _prepare(turn: ContextTurn, locale: Locale) -> _Premise | None:
    """Parse once per turn. Defer an oversized set intact, never truncate its tail."""
    if not (
        turn.question.role == "user"
        and all(r.role == "assistant" for r in turn.answers)
        and all(r.complete and safe_for_model(r.text) for r in (turn.question, *turn.answers))
    ):
        return None
    sentences = (s for reply in turn.answers for s in prose_segments(reply, "context"))
    lines = tuple(islice(sentences, 129))
    _, parts = questions(turn.question)
    if len(lines) > 128 or not 1 <= len(parts) <= 12:
        return None
    return _Premise(analyze_turn(turn.question, turn.answers, locale=locale), lines)


def _choose(
    text: str, history: Sequence[_Premise], locale: Locale, continuation: Candidate | None = None
) -> tuple[Candidate, tuple[Evidence, ...]] | None:
    """Use only a unique immediate referent or an explicitly numbered alternative."""
    if not history:
        return None
    prior, lines = history[0].result, history[0].lines
    numbered = _ORDINAL.search(text)
    if len(prior.parts) > 1:
        if numbered and _QUESTION_NUMBER.search(text):
            idx = _select(text, len(prior.parts))
            if idx is None:
                return None
            selected = prior.parts[idx]
        else:
            matched = [c for c in prior.parts if _overlaps(text, c)]
            if numbered or len(matched) != 1:
                return None
            selected = matched[0]
    else:
        selected = prior.parts[0]
    if selected.status in {"incomplete", "conflict"}:
        return None
    if not selected.answer:
        # A named subject can clarify a pronoun, even when it has no known answer.
        if not numbered and concept_labels(selected) and not _refers(selected.question):
            return selected, (selected.evidence[0],)
        return None
    if uncertain(selected.answer):
        return None
    if _refers(selected.question) and not _local_subject(selected):
        base = _choose(selected.question, history[1:], locale)
        if not base:
            return None
        selected = _followup(selected, *base, locale)
    elif selected.status == "uncertain":
        option = (
            numbered and numbered_options(selected.question, lines) and not uncertain(selected.question)
        )
        if not option and not (continuation and _echoed_method(continuation, history[0])):
            return None

    if len(prior.parts) == 1:
        labels = [(s, m) for s in lines if (m := _LABEL.match(s.quote))]
        if numbered:
            if [_number(next(v for v in m.groups() if v)) for _, m in labels] != list(
                range(1, len(labels) + 1)
            ):
                return None
            idx = _select(text, len(labels))
            if idx is None:
                return None
            # A label delimits the current option up to, but not including, the next label.
            start = lines.index(labels[idx][0])
            end = lines.index(labels[idx + 1][0]) if idx + 1 < len(labels) else len(lines)
            window = lines[start:end]
            if len(window) > 4 or any(uncertain(s.quote) or CORRECTION.search(s.quote) for s in window):
                return None
            if numbered_options(selected.question, lines):
                declared = scope_of(selected.question)
                scope = scope_of(window[0].quote)
                if not _compatible(declared, scope):
                    return None
                if scope == "unspecified":
                    scope = declared
                selected = selected.model_copy(
                    update={"scope": scope, "knowledge_key": identity(selected.subject, scope)}
                )
            return selected, (selected.evidence[0], *window)
        if len(labels) > 1 or _MULTIPLE.search(selected.question + "\n" + selected.answer):
            return None
        claims: dict[str, list[str]] = {}
        for line in lines:
            if not dependent_clause(line.quote):
                claims.setdefault(line.ref, []).append(line.quote)
        if len({tuple(group) for group in claims.values()}) > 1:
            return None
    return selected, selected.evidence


def _context(evidence: Sequence[Evidence]) -> tuple[Evidence, ...]:
    return _distinct([_attribute(e, "context") for e in evidence])


def _followup(
    card: Candidate, prior: Candidate, anchors: Sequence[Evidence], locale: Locale
) -> Candidate:
    if not _compatible(prior.scope, card.scope):
        return _hold(card)
    scope = prior.scope if card.scope == "unspecified" else card.scope
    # Stable across replays and distinct for different options or preceding questions.
    subject = identifier(
        "followup", prior.knowledge_key, *(e.quote for e in anchors), subject_of(card.question)
    )
    topic, domain, _ = categorize(card.question, "\n".join(e.quote for e in anchors), locale)
    return card.model_copy(
        update={
            "subject": subject,
            "knowledge_key": identity(subject, scope),
            "scope": scope,
            "reviewable": False,
            "hint": "",
            "evidence": _distinct((*card.evidence, *_context(anchors))),
            "topic": topic.id if card.topic == "general" else card.topic,
            "domain": domain if card.topic == "general" else card.domain,
            "status": "reference" if card.status == "ready" else card.status,
        }
    )


def _amendment(
    question: Message, prior: Candidate, anchors: Sequence[Evidence], *, correction: bool
) -> Candidate | None:
    """A later user assertion contests a claim. It cannot become an assistant answer."""
    raw = question.text.strip()
    if (
        not prior.answer
        or prior.status == "uncertain"
        or not question.complete
        or not safe_for_model(question.text)
        or len(raw) > 700
    ):
        return None
    segments = tuple(prose_segments(question))
    if (
        not segments
        or question.text[: segments[0].start].strip()
        or question.text[segments[-1].end :].strip()
    ):
        return None
    if any(question.text[a.end : b.start].strip() for a, b in pairwise(segments)):
        return None
    if not _compatible(prior.scope, scope_of(raw)):
        return None
    if correction and not (_overlaps(raw, prior) or _refers(raw)):
        old_units = [unit for _, unit in ordered_quantities(prior.answer) if unit]
        new_units = [unit for _, unit in ordered_quantities(raw) if unit]
        if not _BARE_VALUE.fullmatch(raw) or len(old_units) != 1 or old_units != new_units:
            return None
    if not correction and not (CONDITION.search(raw) or EXCEPTION.search(raw)):
        return None
    line = span(question, 0, len(question.text), "correction")
    # A correction still addresses the original user's stated premise.
    # Do not recast a prior assistant's qualification as part of the correction.
    prompt = prior.evidence[0]
    premises = tuple(
        e
        for e in prior.evidence[1:]
        if e.role == "user"
        and e.ref == prompt.ref
        and e.usage == "condition"
        and e.quote in prior.conditions
    )
    background = _context([e for e in anchors[1:] if e not in premises])
    conditions = (*premises, _attribute(line, "condition")) if CONDITION.search(raw) else premises
    exceptions = (_attribute(line, "exception"),) if EXCEPTION.search(raw) else ()
    return prior.model_copy(
        update={
            "part_id": part_key(line),
            "answer": raw,
            "reason": "",
            "correction": True,
            "conditions": _quotes(conditions),
            "exceptions": _quotes(exceptions),
            "status": "conflict",
            "reviewable": False,
            "hint": "",
            "aliases": (),
            "evidence": _distinct((prompt, line, *conditions, *exceptions, *background)),
        }
    )


def _direct_correction(card: Candidate, question: Message, answers: Sequence[Message]) -> bool:
    """Two current replies already anchor a disagreement to this question."""
    if not (
        card.correction
        and card.status == "conflict"
        and not _refers(question.text)
        and card.evidence
        and card.evidence[0].ref == question.ref
        and card.evidence[0].usage == "question"
    ):
        return False
    direct = {a.ref: a.text for a in answers if a.role == "assistant" and a.complete}
    supports = set()
    corrections = set()
    for e in card.evidence:
        if e.role != "assistant" or e.ref not in direct or direct[e.ref][e.start : e.end] != e.quote:
            continue
        if e.usage == "support":
            supports.add(e.ref)
        if e.usage in {"support", "correction"} and CORRECTION.search(e.quote):
            corrections.add(e.ref)
    return len(supports) >= 2 and bool(supports & corrections)


def resolve_context(
    question: Message,
    answers: Sequence[Message],
    analysis: Analysis,
    *,
    history: Sequence[ContextTurn] = (),
    locale: Locale = "zh-CN",
) -> Analysis:
    """History is ordered nearest first. Never promote a missing or disputed response."""
    if len(history) > 2:
        raise ValueError("context_limit")
    if not context_reasons(question, answers, analysis):
        return analysis
    sources = [m for t in history for m in (t.question, *t.answers)]
    validate_sources(question, answers, sources)
    if len({m.ref for m in sources}) != len(sources) or {m.ref for m in sources} & {
        m.ref for m in (question, *answers)
    }:
        history = ()
    premises = []
    for turn in history:
        premise = _prepare(turn, locale)
        if not premise:
            break
        premises.append(premise)
    if not analysis.parts and analysis.kind == "context":
        selected = _choose(question.text, premises, locale)
        if selected and (CORRECTION.search(question.text) or _LIMIT.match(question.text.strip())):
            correction = _amendment(
                question, *selected, correction=bool(CORRECTION.search(question.text))
            )
            if correction:
                return analysis.model_copy(update={"parts": (correction,), "status": "ok"})
        return analysis

    def resolve(card: Candidate) -> Candidate:
        if _direct_correction(card, question, answers) or _local_subject(card):
            return card
        reference = _refers(card.question) or card.correction and _refers(card.answer)
        if not reference and not card.correction and not CORRECTION.search(card.question):
            return card
        selected = _choose(card.question, premises, locale, card)
        if not selected:
            return _hold(card) if reference else card
        prior, anchors = selected
        if not _compatible(prior.scope, card.scope):
            return _hold(card) if reference else card
        if (
            card.correction
            and card.answer
            and prior.answer
            and prior.status != "uncertain"
            and (card.subject == prior.subject or reference and _overlaps(card.answer, prior))
        ):
            return card.model_copy(
                update={
                    "subject": prior.subject,
                    "knowledge_key": prior.knowledge_key,
                    "scope": prior.scope,
                    "status": "incomplete" if card.status == "incomplete" else "conflict",
                    "reviewable": False,
                    "hint": "",
                    "evidence": _distinct((*card.evidence, *_context(anchors))),
                }
            )
        return _followup(card, prior, anchors, locale) if reference else card

    return analysis.model_copy(update={"parts": tuple(resolve(c) for c in analysis.parts)})
