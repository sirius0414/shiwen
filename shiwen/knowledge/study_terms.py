"""Read literal terms and question subjects without inferring synonyms."""

from __future__ import annotations

import re
from collections.abc import Iterable

from ..privacy import safe_for_model
from .policy import discoverable
from .study import ASKS_MEANING
from .text import literal
from .types import Candidate, Evidence

_WORDS = re.compile(r"[\w][\w +./'’\-]{1,39}", re.UNICODE)
_QUOTES = re.compile(r"[「『《“\"\x60]([^」』》”\"\x60\n]{2,40})[」』》”\"\x60]")
_NOUN = re.compile(
    r"^(?:什么是|何为|怎样理解|如何理解|请解释|解释一下)\s*(.{2,32})$"
    r"|^(.{2,22}?)(?:是什么|是什么意思|用来做什么|的(?:含义|意义|定义|用途|作用|原理)是什么)$"
    r"|^([\u3400-\u9fff]{2,12}?)(?:如何|为何|怎么|为什么)(?:.{1,35})$"
    r"|^(?:what (?:is|are)|explain|define|what do we mean by)\s+(?:(?:an?|the)\s+)?(.{2,40})$"
    r"|^what (?:does|do)\s+(?:(?:an?|the)\s+)?(.{2,40}?)\s+mean$"
    r"|^how (?:does|do)\s+(?:(?:an?|the)\s+)?(.{2,40}?)\s+(?:work|function)$",
    re.IGNORECASE,
)
BILINGUAL = re.compile(
    r"^[“「《\"]?([^()（）]{2,42}?)[”」》\"]?\s*[(（]\s*"
    r"(?:(?:英文|中文|英语|汉语|English|Chinese)\s*[:：]?\s*)?"
    r"[“「《\"]?([^()（）]{2,40}?)[”」》\"]?\s*[)）]",
    re.IGNORECASE,
)
_GENERIC = re.compile(
    r"它|这些|那个|这个|上面|内容|什么|如何|这样|哪种|是否|我们|原因|例子|方法|结论"
    r"|(?:it|this|that|these|them|they|someone|something|why|when|here|there|"
    r"example|answer|condition|exception|meaning|purpose|result|process|the|are|and|how|what|of|is)",
    re.IGNORECASE,
)
_VAGUE = re.compile(
    r"^(?:我|你|请|怎么|为什么|如何|这[个种些]|那[个种些]|今天|昨天|刚才)"
    r"|^(?:this|that|these|those|my|your|how|when|why|the (?:role|purpose|effect) of)\s",
    re.IGNORECASE,
)
_HAN_TERM = re.compile(r"[\u3400-\u9fff]")
_FUNCTION_WORDS = frozenset(
    "这那哪它他她我你您人谁啥么何其之上下前后左右某该一二三四五六七八九十几多些"
    "是为把将被在的得地着了吧呢吗好对错先再也不有无与和或要能会可才都就来去做用看懂"
)
LABEL_SUFFIX = re.compile(
    r"(?:(?:这个|这一)(?:概念|术语|词)|一词|的(?:含义|概念|定义|意思)|\s+first)$", re.IGNORECASE
)
_MEANING_PREFIX = re.compile(
    r"^(?:the |an? )?(?:meaning|definition|sense|concept|idea) of ", re.IGNORECASE
)
_WORD_QUESTION = re.compile(
    r"^what (?:does|do|is meant by) the (?:word|term|expression|symbol) ", re.IGNORECASE
)
CLAUSE = re.compile(
    r"^(?:是|的|能否|有没有|它的|他人|对方|他(?:们)?的|现有|当前|现在|first$|"
    r"(?:that|how|what|which|who|whose|whether|for|to|with|about|not|without|if|unless|concept|term|knowledge)\b)"
    r"|如何|怎样|为什么|什么|哪[个种一]|怎么|是否|多少|还剩|必须|应该|才可以|需要|.{2}再|误区|误解|错误|不成立|的说法|[=<>]|"
    r"\b(?:is|are|if|then|before|after|should|must|can|will|means|needed|optional|never|not|no)\b",
    re.IGNORECASE,
)


def valid_term(text: str, *, word_limit: int = 6) -> bool:
    return bool(
        text == text.strip()
        and _WORDS.fullmatch(text)
        and any(c.isalpha() for c in text)
        and len(text.split()) <= word_limit
        and not _VAGUE.search(text)
        and not _GENERIC.fullmatch(text)
        and discoverable(text)
        and safe_for_model(text)
    )


def single_term(text: str) -> bool:
    """One Han character needs an explicit learning cue or definition."""
    return bool(
        _HAN_TERM.fullmatch(text)
        and text not in _FUNCTION_WORDS
        and discoverable(text)
        and safe_for_model(text)
    )


def grounded(term: str, sources: Iterable[Evidence]) -> bool:
    """A proposed keyword must be directly locatable, including exact case."""
    if not valid_term(term):
        return False
    word = re.escape(term)
    if term[0].isascii() and term[0].isalnum():
        word = r"(?<![a-zA-Z0-9_])" + word
    if term[-1].isascii() and term[-1].isalnum():
        word += r"(?![a-zA-Z0-9_])"
    return any(
        ref.usage in {"question", "support", "reason", "condition", "exception"}
        and re.search(word, ref.quote)
        for ref in sources
    )


def labels(card: Candidate) -> tuple[str, ...]:
    """Prefer a phrase from the user's question over a model-selected keyword."""
    result = []
    question = literal(card.question).rstrip("?？!！。. ")
    for match in _QUOTES.finditer(question):
        if valid_term(match[1]):
            result.append(match[1])
        if len(result) == 3:
            break
    match = _NOUN.match(question)
    if match:
        noun = next(value for value in match.groups() if value)
        if valid_term(noun):
            result.append(noun)
    result.extend(alias for alias in card.aliases if grounded(alias, card.evidence))
    return tuple(dict.fromkeys(result))[:6]


def phrase_names(phrase: str) -> tuple[str, ...]:
    """Translations and verified initialisms must be present side by side."""
    pair = BILINGUAL.fullmatch(phrase)
    if pair:
        names = tuple(part.strip('「」『』《》“”"\x60 ') for part in pair.groups())
        if (
            all(valid_term(n) for n in names)
            and sum(n.isascii() for n in names) == 1
            and any(re.fullmatch(r"[\u3400-\u9fff]{2,22}", n) for n in names)
            and any(re.fullmatch(r"[a-zA-Z]+(?:[- ][a-zA-Z]+){0,5}", n) for n in names)
        ):
            return names
        for name, short in (names, names[::-1]):
            if (
                re.fullmatch(r"[A-Z]{3,6}", short)
                and re.fullmatch(r"[a-zA-Z]+(?:[- ][a-zA-Z]+){2,5}", name)
                and valid_term(name)
                and valid_term(short)
                and short == "".join(word[0].upper() for word in re.split("[- ]", name))
            ):
                return names
        return ()
    term = phrase.strip('「」『』《》“”"\x60 ')
    return (term,) if valid_term(term) or single_term(term) else ()


def asked_terms(question: str) -> tuple[str, ...]:
    match = ASKS_MEANING.fullmatch(question.rstrip("?？!！。. "))
    if not match:
        return ()
    noun = next(group.strip() for group in match.groups() if group)
    noun = re.sub(r"^(?:计量)?(?:单位|符号|单位符号)\s+(?=[a-zA-Zµ]{1,8}$)", "", noun)
    noun = _MEANING_PREFIX.sub("", noun.strip(), count=1)
    # A word processor and a term paper have substantive modifiers. Only
    # strip a metalinguistic prefix when the user explicitly asks for one.
    if _WORD_QUESTION.match(question):
        noun = re.sub(r"^the (?:word|term|expression|symbol) ", "", noun, flags=re.IGNORECASE)
    else:
        noun = re.sub(r"^(?:the|an?) ", "", noun, flags=re.IGNORECASE)
    return phrase_names(LABEL_SUFFIX.sub("", noun, count=1).strip())
