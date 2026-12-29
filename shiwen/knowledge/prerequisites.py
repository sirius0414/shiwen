"""Extract explicit study requirements, explanations and withdrawals."""

from __future__ import annotations

import re
from collections.abc import Sequence
from itertools import pairwise

from .study import definition_context, study_key
from .study_evidence import defines, mention_only
from .study_terms import CLAUSE, LABEL_SUFFIX, asked_terms, single_term, valid_term
from .text import literal
from .types import Candidate, Evidence

# Recognise a learning instruction, not an operating condition like "requires
# dry paper". Keep each capture in the same clause and preserve the noun's case.
_LEARN = r"(?:理解|掌握|了解|学习|熟悉|[弄搞]清楚?|懂得|弄懂|知道|认识|分清|明白)"
_EN_LEARN = (
    r"(?:understand|know(?:\s+about)?|learn(?:\s+about)?|grasp|master|"
    r"(?:be|become|get)\s+familiar\s+with|familiarize\s+yourself\s+with)"
)
# Explicit names before the verb are bounded by a clause and a noun marker.
# A direction to move an object ("先把尺子放好") has neither learning cue.
_TOPIC_FIRST = re.compile(
    r"(?:(?P<front>先[把将])|(?:^|[，,；;：:])\s*(?![\w /-]{0,28}先[把将]))"
    r"[“「《\"]?(?P<term>[\w /-]{2,30}?)[”」》\"]?"
    r"(?:(?:这个|这一)(?:概念|术语)|的(?:含义|定义|概念)|一词)"
    r"(?:得|要|需要|必须|应当|最好)?(?(front)|先)(?:[弄搞](?:清楚?|明白|懂)|理解|掌握)"
    r"(?=[，,。；;!！]|$)"
)
_BACKGROUND = (
    r"(?:(?:an?|the)\s+)?(?:(?:prior|basic|working|solid|good|clear)\s+)?"
    r"(?:(?:knowledge|understanding|grasp)\s+of|familiarity\s+with)"
)
_PREREQUISITE = re.compile(
    rf"(?:(?:前置|先修)(?:概念|知识)(?:是|为|包括)?|(?:先(?:要|需要|得|须)?|(?:前提|基础)[，,]?[是为]){_LEARN}"
    r"|(?:需要?|必须|应当|建议)(?:掌握|理解|熟悉|学习)"
    r"|先(?:要|得)?对(?=[\w /-]{2,30}有(?:一定|基本)?的?(?:了解|认识|理解|掌握))"
    r"|先具备(?=[\w /-]{2,30}的(?:基础|背景)知识)|首先[要应]学(?:习)?的(?:概念|术语)是"
    r"|(?P<understanding>(?:离不开|依赖于?|有赖于?)对)(?=[\w /-]{2,40}的(?:理解|掌握|了解|认识))"
    r"|\b(?:(?P<requirement>prerequisites?)(?P<concept>\s+(?:concepts?|knowledge))?"
    r"(?:\s+for\s+[\w -]{1,40}?(?=\s+(?:is|are|includes?)\b))?(?:\s+(?:is|are|includes?))?"
    rf"|first,?\s+(?:make\s+sure\s+(?:that\s+)?you\s+)?{_EN_LEARN}"
    r"|(?:start|begin)\s+by\s+(?:understanding|learning(?:\s+about)?|grasping)"
    r"|(?:start|begin)\s+with\s+(?:the\s+)?(?:basic\s+)?(?:concept|idea|basics)\s+of"
    rf"|(?:assumes?|requires?|presupposes?|presumes?|needs?|(?:must|should) have)\s+"
    rf"(?:{_BACKGROUND}|(?:that\s+)?"
    r"(?:you|readers?|students?)\s+(?:are|is)\s+familiar\s+with)"
    rf"|(?:start|begin)\s+with\s+{_BACKGROUND}"
    r"|(?:the\s+)?first\s+(?:concept|term)\s+to\s+(?:learn|understand|study)\s+is"
    rf"|(?:must|needs?\s+to|have\s+to|already|you\s+should)\s+{_EN_LEARN}"
    rf"|before\s+[\w -]{{1,48}},\s*make sure (?:that )?you\s+{_EN_LEARN}"
    rf"|before\s+[\w -]{{1,48}},\s*(?:{_EN_LEARN}|(?P<study>study)))\b)"
    r"[：:\s]*(?:何为|什么是|什么叫(?:作|做)?)?"
    r"(?:(?:(?:the|an?)\s+)?(?:term|word|concept)\s+(?=[“‘\"']))?"
    r"[“「『《‘\"']?(?P<term>[\w][\w +/’'\-]{1,54}?|[\u3400-\u9fff])[”」』》’\"']?"
    r"(?:(?:这个|这一)(?:概念|术语|词))?"
    r"(?=才能|再学习|然后|之后|\s+(?:before|so that|in order to|to (?:learn|understand|follow|read|study))\b|[。？！!？，,.;；:\n]|$)",
    re.IGNORECASE,
)
_SUBJECT_FIRST = re.compile(
    r"^(?:(?:(?:(?:an?|the)\s+)?(?:idea|concept|meaning|knowledge|understanding)\s+of"
    r"|learning(?:\s+about)?|knowing|understanding|grasping)\s+"
    r"(?P<term>[\w][\w +/’'\-]{1,47}?)\s+(?:(?:is|are)\s+"
    r"(?:(?:a\s+)?prerequisite|required|necessary|essential|needed)|"
    r"(?:(?:should|must)\s+)?comes?\s+first)\b"
    r"|(?P<noun>[\w][\w +/’'\-]{1,39}?)\s+(?:is|are)\s+(?:a\s+)?prerequisites?\s+"
    r"(?:for|to)\s+(?:understanding|learning|studying|grasping|interpreting)\b"
    rf"|(?:please\s+)?{_EN_LEARN}\s+(?P<trailing>[\w][\w +/’'\-]{{1,47}}?)\s+first(?=[.!?,;]|$)"
    r"|(?:理解|掌握|了解|熟悉)?[“「《‘\"]?(?P<subject>[\w /-]{2,32}?)[”」》’\"]?"
    r"(?:是|属于)(?:入门前提|(?:前置|先修)(?:知识|概念)))",
    re.IGNORECASE,
)
_LABEL_PREFIX = re.compile(
    r"^(?:(?:the|an?)\s+)?(?:(?:concept|idea|meaning|definition)\s+of\s+|term\s+)?", re.IGNORECASE
)
DENIED = re.compile(
    r"(?:不|未|没有|没必要|无须|无需|无关|并非|误解|误区|以为|错误|误传|有人说|有人认为|收回|撤回|否认)"
    r"[^，。？！,;；.\n]{0,14}$"
    r"|\b(?:not|never|without|no|cannot|[a-z]+n['’]t|optional|unnecessary|unneeded|"
    r"misconceptions?|myth|false|wrong|mistaken\w*|incorrect\w*|misleading|mistake|claims?|retract|"
    r"supposes?|supposedly)\b"
    r"[^，。？！,;；.\n]{0,65}$",
    re.IGNORECASE,
)
_OTHER_SCOPE = re.compile(
    r"(?:另[一外]|其他|别的|其它|不同的)[^，。,；;!?]{0,10}(?:课程?|班|场景|专业|项目|小组|章节)"
    r"|\b(?:other|another|separate|different|unrelated)\b[\w -]{0,32}"
    r"\b(?:classes|class|courses?|contexts?|teams?|groups?|projects?|lessons?|chapters?)\b",
    re.IGNORECASE,
)
_RETRACTED = re.compile(
    r"^[\s，,;；”」》\"'’]*(?:(?:其实|实际上|不过|但|并|这|说法|是|也|则|却|个|一|种){0,6}"
    r"(?:不用|不必|无需|无须|不需要|非必需|误解|误区|错误|不对|不成立|不正确|并非如此)"
    r"|(?:(?:but|yet|which|that|this|it|is|was|you|actually|really|a)\s+){0,6}"
    r"(?:optional|unnecessary|false|incorrect|wrong|myth|misconception|not|don['’]t|needn['’]t)\b)",
    re.IGNORECASE,
)
# A later standalone withdrawal may otherwise be discarded when selecting the
# main answer. Require explicit reference to the preceding requirement.
_WITHDRAWAL = re.compile(
    r"^(?:[这那](?:个)?(?:说法|要求|一点|个条件)?(?:其实|并)?(?:是(?:一[个种])?)?"
    r"(?:错误|误解|误区|不[对必]|不正确|不成立|多余)|(?:其实|实际上)(?:并)?不(?:用|必|需要))"
    r"|^(?:(?:but|actually|in fact)[, ]+)?(?:it|this|that)(?: requirement| claim| step)?"
    r"\s+(?:is|was)\s+(?:(?:really|actually|a|an)\s+){0,3}"
    r"(?:optional|unnecessary|false|incorrect|wrong|myth|misconception|not (?:needed|required|true))\b",
    re.IGNORECASE,
)
_APPOSITION = re.compile(
    r"^[，,]\s*(?:也?就是(?:说)?|即|是指|指的是|"
    r"which\s+(?:means?|describes?|refers to|(?:is|are) (?:the|an?))\s+)"
    r"[^。？！,.?!；;\n]{3,}",
    re.IGNORECASE,
)
_LEARNING_SCOPE = re.compile(
    r"理解|掌握|学习|读懂|认识|术语|概念|"
    r"\b(?:study(?:ing)?|understand(?:ing)?|learn(?:ing)?|interpret(?:ing)?|explain(?:ing)?|"
    r"knowledge of|concept of|term|lesson)\b",
    re.IGNORECASE,
)
_EXPLANATORY_QUESTION = re.compile(
    r"^(?:为什么|为何|如何理解|(?:why|what (?:is|are)|how does .+ work)\b)", re.IGNORECASE
)
_WAIVED = re.compile(
    r"^(?:[不否](?:[，。]|$)|不(?:一定|是|必|用|需|要求)|无需|无须|没(?:有)?必要)|"
    r"(?:这里|本次|此处|当前|并)不(?:需要|必|要求)|"
    r"^(?:no\b|not (?:really|necessarily)|you (?:do not|don't) (?:need|have to))",
    re.IGNORECASE,
)
_PRESUMED_KNOWLEDGE = re.compile(r"\b(?:assumes?|presupposes?|expects?|requires?)\b", re.IGNORECASE)


def _educational(match: re.Match[str], before: str, question: str | None) -> bool:
    """Require context for cues that could refer to a tool or operating state."""
    cue = match.string[match.start() : match.start("term")].lower().strip()
    phrase = match["term"]
    if match["requirement"] and question is not None:
        if match["concept"] or _LEARNING_SCOPE.search(match[0]):
            return True
        return bool(
            re.fullmatch(r"prerequisites?\s*[:：]", cue)
            and (_LEARNING_SCOPE.search(question) or _EXPLANATORY_QUESTION.search(question))
            and not re.match(r"(?:an?\s+|\d)", phrase, re.IGNORECASE)
        )
    if cue.startswith("already"):
        return bool(_PRESUMED_KNOWLEDGE.search(before))
    if match["study"]:
        return bool(re.search(r"\b(?:explanation|lesson|concept|understand|learning)\b", cue))
    if cue.endswith(("know", "grasp", "知道")):
        return bool(_LEARNING_SCOPE.search(phrase) or _LEARNING_SCOPE.search(before))
    return not (cue.endswith("掌握") and phrase.startswith("好"))


def _subject(match: re.Match[str], before: str, question: str | None) -> str:
    """Strip grammatical wrappers only. Never infer a term absent from the quote."""
    if match.re is _SUBJECT_FIRST:
        phrase = match["term"] or match["noun"] or match["subject"] or match["trailing"]
    elif match.re is _TOPIC_FIRST:
        phrase = match["term"]
    else:
        if not _educational(match, before, question):
            return ""
        phrase = match["term"]
        if match["understanding"]:
            phrase = re.sub(r"的(?:理解|掌握|了解|认识)$", "", phrase)
        elif match[0].startswith(("先对", "先要对", "先得对")):
            phrase = re.sub(r"有(?:一定|基本)?的?(?:了解|认识|理解|掌握)$", "", phrase)
        elif match[0].startswith("先具备"):
            phrase = re.sub(r"的(?:基础|背景)知识$", "", phrase)
        elif meaning := re.fullmatch(r"what (.+) means", phrase, re.IGNORECASE):
            phrase = meaning[1]
    term = _LABEL_PREFIX.sub("", phrase.strip(" '’"), count=1)
    term = LABEL_SUFFIX.sub("", term, count=1).strip()
    if single_term(term):
        cue = match.string[match.start() : match.start("term")]
        if re.search(r"(?:先(?:要|需要|得|须)?(?:学习|理解|了解|认识|掌握)|(?:先修|前置)概念)", cue):
            return term
        return ""
    words = 8 if re.search(r"\bbetween .+ and .+", term, re.IGNORECASE) else 6
    return term if not CLAUSE.search(term) and valid_term(term, word_limit=words) else ""


def prerequisite_labels(lines: Sequence[Evidence], question: str | None = None) -> tuple[str, ...]:
    # Quotes can have more than one role and are not stored in sentence order.
    # Index adjacent retractions once, including up to four separating spaces.
    cancelled = {
        (line.ref, line.start - gap)
        for line in lines
        if line.role == "assistant" and _WITHDRAWAL.search(line.quote)
        for gap in range(5)
    }
    labels = []
    for evidence in lines:
        if evidence.role != "assistant" or evidence.usage not in {
            "support",
            "reason",
            "condition",
            "exception",
        }:
            continue
        if _OTHER_SCOPE.search(evidence.quote) or (evidence.ref, evidence.end) in cancelled:
            continue
        reverse = _SUBJECT_FIRST.match(evidence.quote) or _TOPIC_FIRST.search(evidence.quote)
        matches = (reverse,) if reverse else _PREREQUISITE.finditer(evidence.quote)
        for match in matches:
            before = evidence.quote[max(0, match.start() - 92) : match.start()]
            after = evidence.quote[match.end() : match.end() + 92]
            if DENIED.search(before) or _RETRACTED.search(after) or after.startswith(("?", "？")):
                continue
            if _APPOSITION.match(after) and not mention_only(after):
                continue
            label = _subject(match, before, question)
            if label and label not in labels:
                labels.append(label)
                if len(labels) == 3:
                    return tuple(labels)
    return tuple(labels)


def explanations(lines: Sequence[Evidence]) -> tuple[Evidence, ...]:
    """Keep replies that explain or withdraw a learning prerequisite."""
    named = prerequisite_labels(lines)
    definitions = (
        definition
        for label in named
        if (definition := next((line for line in lines if defines(label, line)), None))
    )
    reversals = (
        later
        for line, later in pairwise(lines)
        if later.role == "assistant"
        and _WITHDRAWAL.search(later.quote)
        and line.ref == later.ref
        and 0 <= later.start - line.end <= 4
        and named_prerequisite(line.quote)
    )
    return (*definitions, *reversals)


def prerequisites(card: Candidate) -> tuple[str, ...]:
    # An answer can reject the proposed requirement and quote a different
    # context where it does apply. Do not generalize that exception.
    waived = _WAIVED.search(card.answer)
    labels = prerequisite_labels(card.evidence, card.question)
    if not labels:
        return ()
    short, _ = definition_context(literal(card.question))
    requested = {study_key(term) for term in asked_terms(short)}
    return tuple(
        label
        for label in labels
        if study_key(label) not in requested
        if not (waived and label.casefold() in card.question.casefold())
        and not any(defines(label, ref) for ref in card.evidence)
    )


def named_prerequisite(text: str) -> bool:
    return bool(_PREREQUISITE.search(text) or _SUBJECT_FIRST.match(text) or _TOPIC_FIRST.search(text))
