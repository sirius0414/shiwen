"""Match a definition to its question and separate possible senses."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..privacy import safe_for_model
from .policy import discoverable
from .prerequisites import DENIED, named_prerequisite, prerequisite_labels
from .study import (
    ASKS_MEANING,
    abbreviated_subject,
    answer_subject,
    compatible_reply,
    definition_context,
    reply_context,
    study_key,
    subject_context,
)
from .study_evidence import (
    DEFINITION_PREFIX,
    MEANS,
    StudySource,
    defines,
    definition_tail,
    mention_only,
    study_source,
)
from .study_terms import BILINGUAL, CLAUSE, asked_terms, phrase_names, single_term, valid_term
from .text import literal
from .types import Candidate, Evidence

_NAMED_ALIAS = re.compile(
    r"^(?P<term>[\w][\w '-]{1,39})[,，]\s*(?:亦称|也称|又称|又叫|又名|简称|"
    r"also (?:called|known as|referred to as)\s+(?:(?:the|an?)\s+)?)"
    r"[“「《\"]?(?P<alias>[\w][\w '-]{1,39}?)[”」》\"]?(?: in (?:English|Chinese))?"
    r"(?:[,，](?P<definition>.+)|[。.])$",
    re.IGNORECASE,
)
_ALIAS_INTRO = re.compile(
    r"^(?:(?:亦称|也称|又称|也叫|又叫|又名|简称|即)|"
    r"(?:(?:also\s+)?(?:called|known as|referred to as)|another name is)\s+(?:(?:an?|the)\s+)?)",
    re.IGNORECASE,
)
_TERMINOLOGY = re.compile(
    r"(?:叫什么(?:名字)?|称(?:作|为)什么|怎么称呼|用什么(?:词|术语)(?:描述|表达)|"
    r"\b(?:called|known as)|\bwhat (?:do (?:we|you) call|is the (?:name|term) for)\b.*)$",
    re.IGNORECASE,
)
_NAMING = re.compile(
    r"^(?P<definition>[^.!?。！？]{6,180}?)(?:"
    r"\s+(?:is|are) (?:called|known as|referred to as)\s+(?:(?:the|an?)\s+)?|"
    r"(?:称作|称为|叫作|叫做|构成(?:了)?(?:它们|二者|两者|其)?的?))"
    r"[“「《\"]?(?P<term>[\w][\w '-]{1,39}?)[”」》\"]?[。.]?$",
    re.IGNORECASE,
)
_SYMBOL = re.compile(
    r"^(?P<symbol>[a-zA-Zµ]{1,8})(?:\s*是(?P<name>[\u3400-\u9fff]{2,12})的(?:单位)?符号"
    r"[，,](?:表示|等于|代表|相当于)[^。？！]{3,}|"
    r" is (?:the )?(?:SI )?symbol for (?:an? )?(?P<english>[a-zA-Z-]{3,32}), "
    r"(?:equal to|representing|equivalent to|denoting|which (?:is|equals)) [^?!]{3,})"
)
_ANSWER_SUBJECT = re.compile(
    r"^[“「《\"]?([\w][\w +/’'\-]{1,39}?|[\u3400-\u9fff])[”」》\"]?[，,]?"
    rf"(?={MEANS}|是(?!否|不|在|什么)|\s+(?:means?|denotes?|signif(?:y|ies)|refers? to|is|are)\s+)",
    re.IGNORECASE,
)
_PRONOUN = re.compile(
    r"(?:this|that|these|they|those|it|its purpose|this term|the term|word|concept|"
    r"它们?|这个词|这个术语|这个概念|这里|意思|含义|定义|答案)",
    re.IGNORECASE,
)
_DEFINITION_HEAD = re.compile(
    r"^[“「《\"]?([\w][\w +/’'\-]{1,39}?)[”」》\"]?[，,]?"
    rf"(?={MEANS}|是(?:一[种个项]|用来)|"
    r"\s+(?:means?|denotes?|signif(?:y|ies)|refers? to|describes?|measures?|is (?:an?|the)|are (?:the|a))\s+)",
    re.IGNORECASE,
)
_COPULA_SUBJECT = re.compile(
    r"^[“「《\"]?([\u3400-\u9fff]{2,16}?)[”」》\"]?[，,]?是(?!否|不|在|这里|本|第|什么)"
)
_FUNCTION_QUESTION = re.compile(
    r"^(?:what (?:is|are) the (?:purpose|role|function) of (.+)|"
    r"what (?:does|do) (.+?) do|what (?:is|are) (.+?) used for|"
    r"(?:怎么理解|怎么解释|请说明)(.{1,32})|(.{1,32}?)有什么作用)$",
    re.IGNORECASE,
)
_FUNCTION_PREDICATE = re.compile(
    r"^\s+(?:carr(?:y|ies)|(?:support|receive|transfer|direct|protect|separate|control|hold|show|"
    r"measure|connect|guide|move|regulate|serve|provide|indicate)s?)\s+\S.{3,}$",
    re.IGNORECASE,
)
_QUESTION_SETTING = re.compile(
    r"^(?:(?:in|within|during|when studying) [^?,，]{2,55}[,，]|"
    r"(?:在)?[\w -]{2,24}?(?:中|里|上|课上|领域)(?:[，,]|的)?)\s*(?P<body>.+)$",
    re.IGNORECASE,
)
_EN_MODIFIER = re.compile(r"^(?:(?P<field>[a-zA-Z][\w-]{1,25}(?: [\w-]{1,26}){0,2})\s+)?$")
_CN_MODIFIER = re.compile(r"^(?:(?:在)?(?P<field>[\w -]{2,24}?)(?:中|里|上)的)?$")
_POSSESSIVE_CN = re.compile(r"(?P<owner>[\u3400-\u9fff]{2,18})的(?P<head>[\u3400-\u9fff]{2,12})")
_POSSESSIVE_EN = re.compile(r"(?P<owner>[a-z-]{3,24})['’]s (?P<head>[a-z-]{3,24})")
_QUOTATION = {"“": "”", "「": "」", "『": "』", '"': '"'}
_NAME_PART = re.compile(r"(?:(?:word|term|expression|symbol) |名词|术语|词语)(.+)", re.IGNORECASE)


def quoted_fragment(question: str, names: tuple[str, ...]) -> str:
    """A term inside a longer quoted name cannot stand for that entire name.

    Quoting the whole expression puts even an apparent label such as “word”
    inside its boundary. Quoting just the subject, or repeating a label in
    the reply, does not establish this boundary.
    """
    if not names or not any(mark in question for mark in _QUOTATION):
        return ""
    short, _ = definition_context(literal(question))
    match = ASKS_MEANING.fullmatch(short.rstrip("?？!！。. "))
    if not match:
        return ""
    subject = next(value.strip() for value in match.groups() if value)
    subject = re.sub(r"^(?:the|an?) ", "", subject, flags=re.IGNORECASE)
    if not subject or _QUOTATION.get(subject[0]) != subject[-1]:
        return ""
    name = subject[1:-1].strip()
    part = _NAME_PART.fullmatch(name)
    if part and part[1] in names and valid_term(name) and valid_term(part[1]):
        return study_key(part[1])
    return ""


@dataclass(frozen=True, slots=True)
class _Question:
    """The literal question and its subject with any field qualifier removed."""

    literal: str
    short: str
    restriction: tuple[str, ...] | None
    terms: tuple[str, ...]
    short_terms: tuple[str, ...]

    @classmethod
    def read(cls, card: Candidate) -> _Question:
        question = literal(card.question)
        short, restriction = definition_context(question)
        terms = asked_terms(question)
        core = terms if short == question.rstrip("?？!！。. ") else asked_terms(short)
        return cls(question, short, restriction, terms, core)


def _cited_answer(card: Candidate) -> bool:
    return any(
        ref.role == "assistant" and ref.usage == "support" and ref.quote == card.answer
        for ref in card.evidence
    )


_NON_ALIAS = re.compile(r"^\s*(?:(?:is|are) not\b|不是|并非)", re.IGNORECASE)


def _named_pair(body: str) -> tuple[str, ...]:
    if symbol := _SYMBOL.match(body):
        names = symbol["symbol"], symbol["name"] or symbol["english"]
        return names if all(valid_term(name) for name in names) else ()
    pair = BILINGUAL.match(body)
    if pair and definition_tail(body[pair.end() :]):
        # Same-language glosses, examples and contrasts are not aliases.
        # Require a naming phrase in the aside and a separate predicate.
        primary, other = (part.strip() for part in pair.groups())
        if marker := _ALIAS_INTRO.match(other):
            alias = other[marker.end() :].strip()
            definition = body[pair.end() :]
            if _NON_ALIAS.match(definition):
                return ()
            names = primary, alias
            if all(valid_term(n) and not CLAUSE.search(n) for n in names):
                return names
            return ()
        return phrase_names(pair[0])
    alias = _NAMED_ALIAS.fullmatch(body)
    if not alias:
        return ()
    primary, definition = alias["term"].strip(), alias["definition"]
    if not definition:
        # The description may precede a final alternative name.
        named = _ANSWER_SUBJECT.match(primary)
        if not named:
            return ()
        primary, definition = named[1].strip(), primary[named.end() :]
    if not definition_tail(definition):
        return ()
    if _NON_ALIAS.match(definition):
        return ()
    names = primary, alias["alias"].strip()
    return names if all(valid_term(n) and not CLAUSE.search(n) for n in names) else ()


def _definition_subjects(query: _Question, ref: Evidence, checked: str) -> tuple[str, ...]:
    if ref.role != "assistant" or ref.usage not in {"support", "reason"}:
        return ()
    body = literal(ref.quote)
    head = DEFINITION_PREFIX.sub("", body, count=1).lstrip()
    pair = BILINGUAL.match(head)
    if pair:
        if definition_tail(head[pair.end() :]) and (body == checked or not mention_only(body)):
            return phrase_names(pair[0])
        return ()
    mixed = re.match(r"^([A-Za-z][A-Za-z -]{1,39}?)\s*(?=是指|是|表示|指的是)", head)
    if mixed and valid_term(mixed[1]) and defines(mixed[1], ref, checked=checked):
        return (mixed[1],)
    single = _ANSWER_SUBJECT.match(head)
    if (
        single
        and single_term(single[1])
        and defines(single[1], ref, checked=checked)
        and any(name == single[1] or name.endswith("的" + single[1]) for name in query.short_terms)
    ):
        return (single[1],)
    name = _DEFINITION_HEAD.match(head)
    # In a copular definition the predicate may itself contain a defining
    # verb. Keep that predicate as context, never as part of a longer alias.
    copula = _COPULA_SUBJECT.match(head)
    if copula and name and copula.end(1) < name.end(1):
        name = None
    if not name:
        name = copula
        # A bare copula can also give an incidental fact. Require an explicit
        # term introduction or independent mention in the question.
        if not name or (head == body and name[1] not in query.literal):
            return ()
    term = name[1]
    if CLAUSE.search(term) or not valid_term(term) or not defines(term, ref, checked=checked):
        return ()
    return (term,)


def explained_terms(
    card: Candidate, terms: tuple[str, ...]
) -> tuple[tuple[str, ...], tuple[str, ...] | None]:
    """Return supported subjects and an optional required field of study."""
    if study_source(card) is None:
        return (), None
    return _explained_terms(card, terms, _Question.read(card))


def _explained_terms(
    card: Candidate, terms: tuple[str, ...], query: _Question
) -> tuple[tuple[str, ...], tuple[str, ...] | None]:
    if len(card.answer) < 6 or mention_only(card.answer):
        return (), None
    if named_prerequisite(card.answer) and prerequisite_labels(
        [e for e in card.evidence if e.usage == "support" and e.quote == card.answer], card.question
    ):
        # An instruction to study a term does not explain the term, even
        # when it repeats the very subject the user asked to have defined.
        return (), None
    question = query.literal
    if _TERMINOLOGY.search(question.rstrip("?？!！。. ")):
        # A name at the end of a definition is evidence only when a naming
        # question requested it and the assertion is present in the source.
        naming = _NAMING.fullmatch(literal(card.answer))
        if (
            naming
            and valid_term(naming["term"])
            and not CLAUSE.search(naming["term"])
            and not DENIED.search(naming["definition"])
            and _cited_answer(card)
        ):
            return (naming["term"],), None
    short, restriction = query.short, query.restriction
    found = list(query.terms)
    if restriction is not None and (
        ASKS_MEANING.fullmatch(short) or ASKS_MEANING.fullmatch(question.rstrip("?？!！。. "))
    ):
        found.extend(query.short_terms)
        if not compatible_reply(restriction, card.answer, tuple(found)):
            return (), None
    else:
        restriction = None
    if found:
        # A direct question gives a subject to a short fragment or a pronoun.
        # It cannot override a different subject explicitly named by the reply.
        body, lead = reply_context(literal(card.answer))
        if lead and not restriction:
            if not compatible_reply(lead, card.answer, tuple(found)):
                return (), None
            restriction = lead
        body = DEFINITION_PREFIX.sub("", body, count=1)
        if BILINGUAL.fullmatch(body.rstrip(".。!！ ")) or body.rstrip(".。!！ ") in found:
            # A bare heading or an alternative spelling has no explanation.
            return (), None
        paired = _named_pair(body)
        if not paired and _NAMED_ALIAS.fullmatch(body):
            return (), None
        if paired:
            requested = set(map(study_key, found))
            if not requested.intersection(map(study_key, paired)) and not (
                re.fullmatch(r"[A-Z][a-z]{3,}", paired[0]) and paired[0].lower() in requested
            ):
                return (), None
            if _cited_answer(card):
                found.extend(paired)
        match = _ANSWER_SUBJECT.match(body)
        subject = match[1].strip() if match else ""
        if subject and subject not in found:
            short_subject, context = subject_context(subject)
            if context:
                if restriction and context[0] != restriction[0]:
                    return (), None
                if not compatible_reply(context, card.answer, (subject,)):
                    return (), None
                subject, restriction = short_subject, context
        if restriction and subject and subject not in found:
            subject = answer_subject(subject, restriction, found)
        if subject and not _PRONOUN.fullmatch(subject):
            names = {name for name in found if subject.casefold() == name.casefold()}
            if not names:
                if (
                    not restriction
                    and valid_term(subject)
                    and any(
                        e.usage == "support" and defines(subject, e, checked=card.answer)
                        for e in card.evidence
                    )
                ):
                    extra = abbreviated_subject(found, subject)
                    if extra:
                        if not compatible_reply(extra, card.answer, (subject,)):
                            return (), None
                        return (subject,), extra
                # A reply can define the named concept within a longer request.
                # Do not infer that it also defined the entire phrase.
                if not (
                    (re.fullmatch(r"[\u3400-\u9fff]{2,18}", subject) or single_term(subject))
                    and any(subject in name for name in found)
                ):
                    return (), None
                found = []
            elif not any(study_key(subject) == study_key(name) for name in names):
                # A sentence can capitalize a word, and a reply can restore
                # the spelling of a mixed-case name. Never guess a unit.
                if len(subject) < 4 or not any(name.islower() for name in names):
                    return (), None
                if not any(subject == name.capitalize() for name in names):
                    if not re.fullmatch("[A-Za-z]{2,}[A-Z][a-z]+", subject):
                        return (), None
                    found = [term for term in found if term not in names]
    found = [name for name in found if len(name) != 1]
    for ref in card.evidence:
        found.extend(_definition_subjects(query, ref, card.answer))
        found.extend(term for term in terms if defines(term, ref, checked=card.answer))
    # Do not manufacture a proper name from sentence-initial capitalization.
    # Lowercase prose may refer to a capitalized definition, never the reverse.
    lowercase = {s for s in found if s.islower() and s in question}
    found = [s for s in found if not (s.istitle() and s.lower() in lowercase)]
    found.extend(s.lower() for s in tuple(found) if re.fullmatch("[A-Z][a-z]{3,}", s))
    return tuple(dict.fromkeys(found)), restriction


def _asked_head(question: str, names: tuple[str, ...]) -> tuple[str, bool]:
    """Use only the object of a direct question about meaning or function."""
    if function := _FUNCTION_QUESTION.fullmatch(question):
        phrase = next(s for s in function.groups() if s)
        names = phrase_names(re.sub(r"^(?:an?|the)\s+", "", phrase, flags=re.IGNORECASE))
    if len(names) != 1 or len(names[0]) < 2 or CLAUSE.search(names[0]):
        return "", False
    return names[0], bool(function)


def _supporting_head(question: str, answer: str, noun: str, function: bool) -> bool:
    """Both the term and any modifier need separate, literal evidence."""
    body = DEFINITION_PREFIX.sub("", answer, count=1).lstrip()
    # Do not reinterpret arbitrary compound suffixes as independent terms.
    # A modifier in an answer must recur outside the requested noun itself.
    if noun.isascii():
        prefix = _EN_MODIFIER
        mark = re.search(r"(?<!\w)" + re.escape(noun) + r"(?!\w)", body[:100])
        if not mark and len(noun) >= 4 and noun.islower():
            mark = re.match(re.escape(noun.capitalize()) + r"(?!\w)", body)
    else:
        prefix = _CN_MODIFIER
        mark = re.search(re.escape(noun), body[:100])
    if not mark:
        return False
    before = body[: mark.start()].rstrip('“「『《"\x60')
    matched = prefix.fullmatch(before)
    if not matched:
        return False
    if field := matched["field"]:
        rest = question.replace(noun, " ")
        if field.isascii():
            if not re.search(r"(?<!\w)" + re.escape(field) + r"(?!\w)", rest, re.IGNORECASE):
                return False
        elif field not in rest:
            return False
    tail = body[mark.end() :].lstrip('”」』》"\x60')
    return definition_tail(tail) or bool(function and _FUNCTION_PREDICATE.match(tail))


def _possessive_head(noun: str, answer: str) -> str:
    """A repeated possessive phrase can name a possible sense, never an alias."""
    pair = _POSSESSIVE_CN.fullmatch(noun) or _POSSESSIVE_EN.fullmatch(noun)
    if not pair or noun.count("的") > 1:
        return ""
    owner, head = pair["owner"], pair["head"]
    if not all(valid_term(part) and not CLAUSE.search(part) for part in (head, owner)):
        return ""
    body = DEFINITION_PREFIX.sub("", answer, count=1).lstrip()
    subjects = [noun]
    if noun.isascii():
        subjects.extend(f"{head} of {article} {owner}" for article in ("a", "an", "the"))
    return head if any(body.startswith(s) and definition_tail(body[len(s) :]) for s in subjects) else ""


def comparison_terms(card: Candidate, known: tuple[str, ...]) -> tuple[str, ...]:
    """Possible senses for inspection only. No implication of coverage."""
    if study_source(card) is None:
        return ()
    return _comparison_terms(card, known, _Question.read(card))


def _comparison_terms(card: Candidate, known: tuple[str, ...], query: _Question) -> tuple[str, ...]:
    question = query.literal.rstrip("?？!！。. ")
    restriction = query.restriction
    noun, function = _asked_head(query.short, query.short_terms)
    if not noun and (setting := _QUESTION_SETTING.fullmatch(question)):
        body = setting["body"]
        names = query.short_terms if body == query.short else asked_terms(body)
        noun, function = _asked_head(body, names)
    if not noun or noun not in question:
        return ()
    if noun in known and not ("的" in noun or "'s " in noun or "’s " in noun):
        return ()
    answer = literal(card.answer)
    if (
        mention_only(answer)
        or named_prerequisite(answer)
        or not discoverable(answer)
        or not safe_for_model(answer)
        or not any(
            e.role == "user" and e.usage == "question" and e.quote == card.question
            for e in card.evidence
        )
        or not _cited_answer(card)
    ):
        return ()
    if restriction and not compatible_reply(restriction, answer, (noun,)):
        return ()
    body, lead = reply_context(answer)
    if lead and not restriction:
        return ()
    if (head := _possessive_head(noun, body)) and head not in known:
        return (head,)
    if noun in known:
        return ()
    return (noun,) if _supporting_head(question, body, noun, function) else ()


def study_definitions(
    card: Candidate | StudySource, terms: tuple[str, ...], needs: tuple[str, ...]
) -> tuple[tuple[str, ...], tuple[str, ...] | None, tuple[str, ...]]:
    """Read one question once. Keep possible senses out of coverage."""
    source = card if isinstance(card, StudySource) else study_source(card)
    if source is None:
        return (), None, ()
    card = source.card
    query = _Question.read(card)
    subjects, restriction = _explained_terms(card, terms, query)
    required = {study_key(term) for term in needs}
    known = tuple(term for term in subjects if study_key(term) not in required)
    alternatives = () if needs else _comparison_terms(card, known, query)
    return known, restriction, alternatives
