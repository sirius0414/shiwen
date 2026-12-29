"""Reports that name an instance do not describe the sense of the name."""

from __future__ import annotations

import re

from .study import reply_context
from .study_evidence import _EXPLICIT_DEFINITION, _SPECIFIC_TEXT, DEFINITION_PREFIX, defines
from .text import literal
from .types import Candidate

_INDEFINITE = re.compile(r"^(?:a|an) ", re.IGNORECASE)
_SUBJECT = re.compile(
    r"^(?:它们?|这个词|这(?:一|个)术语|(?:it|they|this (?:term|word|expression))\b)", re.IGNORECASE
)
_COPULA = re.compile(r"^(?:就?是|(?:is|are|was|were)\s+)", re.IGNORECASE)
_LABEL = re.compile(
    r"的(?:最后|第[一二三四五六七八九十0-9]{1,3})?[一二三四五六七八九十两0-9]?[个条项]?"
    r"(?:名字|名称|称呼|题名|书名|片名|昵称|绰号|代号|口令|暗号|词语?|字样|名词|术语|"
    r"短语|说法|标题|题目|主题|话题|标签|答案|选项|内容|文字|字)$"
    r"|^(?:(?:one of|among) )?(?:(?:the|an?|some|those|other) )?"
    r"(?:(?!for |of |on |in |that |which )[a-z-]+ ){0,3}?"
    r"(?:names?|nicknames?|terms?|phrases?|expressions?|words?|titles?|"
    r"headings?|captions?|labels?|topics?|subjects?|answers?|items?|entries|entry|letters?)\b",
    re.IGNORECASE,
)
_ONE_RECORD = re.compile(
    r"[今昨明当][天夜晚]|[本上这那]次|[这那]一?[场段幅篇份册张本部件套封块]|刚才|"
    r"(?:时|期间|当天|过后|前后).{0,18}(?:展示|说出|看到|听到|念出|说过|讨论|发言)|"
    r"\b(?:yesterday|tonight|(?:last|this) (?:morning|evening|night|week|month|year))\b",
    re.IGNORECASE,
)
_PERSONAL = re.compile(
    r"[我你他她]们?[^，。]{0,12}(?:[写读记说听用挑选拿给][了过到出下]|(?:取|起|选)(?:了|过|定|的))|"
    r"\b(?:i|we|you|he|she|they) (?:(?:once|just|recently|finally|also|had|have) )?"
    r"(?:[a-z-]{3,}ed|chose|gave|saw|heard|said|wrote)\b",
    re.IGNORECASE,
)
_ALLOCATION = re.compile(
    r"^.{2,16}(?:给|为).{1,22}(?:临时|当场|随口|随手|刚刚).{0,4}(?:取|选|起|定|命名)|"
    r"^(?:(?:that|which) )?(?:(?:a|an|the|one|some) (?:[\w-]+ ){1,3})?"
    r"(?:[a-z-]+ed|given|gave|took|wrote|read|saw|said|heard|chosen) .{1,46}"
    r"\b(?:during|last|at this|at our)\b",
    re.IGNORECASE,
)
_FUNCTION = re.compile(
    r"标明|表达|说明|概述|代表|指代|代替|修饰|限定|引出|替代|补充|标注|"
    r"通常|一般|每[一本个张页]|往往|一[种类本篇]|"
    r"\b(?:that|which) (?:can |may )?[a-z-]{2,}s\b|\b(?:used (?:in place of|by an?|for)|"
    r"generally|usually|every|each|any|typically|designed to|referring to|meaning)\b",
    re.IGNORECASE,
)


def reports_name(card: Candidate, terms: tuple[str, ...]) -> bool:
    """Detect short, concrete reports only in a checked question and answer.

    A name can be the concept being taught. A word like "title", a possessive
    or a past participle in a definition is insufficient on its own.
    """
    if not terms or len(card.answer) > 180:
        return False
    answer, _ = reply_context(literal(card.answer))
    body = DEFINITION_PREFIX.sub("", answer, count=1).lstrip('“「『《" ')
    subject = max(
        (
            name
            for name in terms
            if body.startswith(name) or (name.islower() and body.startswith(name.capitalize()))
        ),
        key=len,
        default="",
    )
    if subject.isascii() and body[len(subject) : len(subject) + 1].isalnum():
        subject = ""
    if subject and _INDEFINITE.match(answer):
        return False
    tail = body[len(subject) :] if subject else _SUBJECT.sub("", body, count=1)
    tail = tail.strip('”」』》"、，,。！？.!? ')
    copula = _COPULA.match(tail)
    if not copula and (subject or tail != body.rstrip(".。!！ ")):
        return False
    predicate = tail[copula.end() :] if copula else tail
    label = _LABEL.search(predicate)
    if not label or _EXPLICIT_DEFINITION.search(predicate) or _FUNCTION.search(predicate):
        return False
    detail = predicate[label.end() :].lstrip()
    if not (
        _SPECIFIC_TEXT.search(predicate)
        or _ONE_RECORD.search(predicate)
        or _PERSONAL.search(predicate)
        or (subject and _ALLOCATION.search(detail or predicate))
    ):
        return False
    # An independently cited explanation still has priority.
    return not any(
        ref.usage == "reason" and any(defines(name, ref) for name in terms) for ref in card.evidence
    )
