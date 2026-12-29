"""Check an explicit equal share or fixed measure against the quoted data.

This is a veto, never a source of answers. Require one allocation, its full
quantity, and a matching object and recipient. Abstain on ranges, multi-step
instructions, partial allocations, mixed measures, or uncertain attributions.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from fractions import Fraction
from typing import Literal, NamedTuple

from .quantities import SMALL_COUNT_WORD, small_count

# No floating point rounding. Ambiguous abbreviations such as m are omitted.
_UNITS = {
    label: (dimension, factor)
    for dimension, factor, labels in (
        ("length", 1, "毫米 mm millimeter millimeters millimetre millimetres"),
        ("length", 10, "厘米 cm centimeter centimeters centimetre centimetres"),
        ("length", 1000, "米 meter meters metre metres"),
        ("length", 1_000_000, "千米 公里 km kilometer kilometers kilometre kilometres"),
        ("volume", 1, "毫升 ml milliliter milliliters millilitre millilitres"),
        ("volume", 1000, "升 liter liters litre litres"),
        ("mass", 1, "毫克 mg milligram milligrams"),
        ("mass", 1000, "克 gram grams"),
        ("mass", 1_000_000, "千克 公斤 kg kilogram kilograms"),
        ("duration", 1, "毫秒 millisecond milliseconds ms"),
        ("duration", 1000, "秒 秒钟 second seconds"),
        ("duration", 60_000, "分钟 minute minutes"),
        ("duration", 3_600_000, "小时 hour hours"),
    )
    for label in labels.split()
}
_HAN = r"[\u3400-\u9fff]"
_WORD = r"[a-z][a-z-]{0,23}"
_NAME = rf"{_WORD}(?: {_WORD}){{0,2}}"
_COUNT = rf"(?:[1-9][0-9]{{0,8}}|{SMALL_COUNT_WORD}|[一二两三四五六七八九十]{{1,3}})"
_NUMBER = re.compile(rf"([0-9]{{1,9}}(?:\.[0-9]{{1,6}})?|{_COUNT})\s*(.*)")
_UNIT = re.compile(r"(秒钟|[\u3400-\u9fff]?[米克升秒]|分钟|小时|公里|公斤|[a-z]+(?: |$))")
_UNCLEAR = re.compile(
    r"大约|约为|至少|至多|最多|最少|剩[下余]|先|分批|轮流|不含|保留|除了?|舍去|每轮|另外|重新|改为|改变|之前|原来|超过|不等|[+*/=~≈±]"
    r"|\b(?:about|roughly|approximately|round(?:ed)?|at least|at most|first|then|remaining|leftover|"
    r"before|after|now|except|extra|another|initially|without|not|never|instead|change|different|per)\b"
)
_EQUAL = re.compile(r"平均|平分|均分|等分|均匀|\b(?:equally|evenly|equal)\b")


class _Amount(NamedTuple):
    value: Fraction
    dimension: str
    item: str


def _count(text: str) -> int | None:
    return int(text) if text.isascii() and text.isdecimal() else small_count(text)


def _amount(phrase: str) -> _Amount | None:
    if not (m := _NUMBER.fullmatch(phrase)):
        return None
    n = Fraction(m[1]) if m[1].isascii() and m[1][0].isdigit() else _count(m[1])
    if n is None:
        return None
    name = m[2]
    if unit := _UNIT.match(name):
        metric = _UNITS.get(unit[0].strip())
        if metric:
            item = name[unit.end() :].removeprefix("of ")
            if not item or re.fullmatch(rf"{_HAN}{{1,8}}|{_NAME}", item):
                return _Amount(Fraction(n) * metric[1], metric[0], item)
            return None
    if re.fullmatch(rf"{_HAN}{{1,10}}|{_NAME}", name):
        return _Amount(Fraction(n), "count", name)
    return None


def _same_name(left: str, right: str) -> bool:
    if left == right:
        return True
    if not (left and right and left.isascii() and right.isascii()):
        return False
    singular, plural = sorted((left, right), key=len)
    if singular.endswith(("s", "x", "z", "sh", "ch")):
        return plural == singular + "es"
    if re.search(r"[^aeiou]y$", singular):
        return plural == singular[:-1] + "ies"
    return plural == singular + "s"


def _different(total: _Amount, part: _Amount, count: int) -> bool:
    return (
        total.dimension == part.dimension
        and _same_name(total.item, part.item)
        and total.value != part.value * count
    )


_ZH = re.compile(
    rf"^(?:(?:我|我们)?(?:应该|应当|该)?(?:如何|怎样|怎么)(?:把|将)?|把|将|现有|共有|有)?"
    rf"(?P<goods>[^，,。？?]{{1,30}}?)(?:平均分配?|均分|平分|平均分装|等分)(?:给|成|为|到|在|至|入)?"
    rf"(?P<count>{_COUNT})(?:个)?(?P<group>{_HAN}{{1,8}}?)(?:中|里)?"
    r"(?:[，,](?:每|各|应该|应当|如何|怎么|怎样)[^，,。？?]{1,24})?$"
)
_EN = re.compile(
    rf"(?:(?:how (?:do|can|should|could) (?:i|we|you)|how to) (?:evenly |equally )?(?:divide|split|share|distribute|allocate) "
    rf"|(?:if )?)(?P<goods>[a-z0-9 .-]{{2,66}}?)(?: (?:is|are) (?:divided|split|shared|distributed|allocated))?"
    rf" (?:equally |evenly )?(?:between|among|into|across) (?P<count>{_COUNT}) (?:equal )?"
    rf"(?P<group>{_NAME})(?: equally| evenly)?(?:, how (?:many|much) [a-z -]{{1,62}})?"
)
_STOCK = re.compile(
    r"(?:(?:我|我们|这里)?(?:一共|总共|共)?有|(?:we|i) have |there (?:are|is) )(.{2,62})"
)
_PORTION = (
    re.compile(
        rf"(?:给|向)?每(?:个)?(?P<group>{_HAN}{{1,8}}?)(?:可|应|能|可以|应该)?"
        r"(?:分到|分得|发放|得到|获得|领取|装入|放入|分配到?|发给|发|分|装|放|有)(?P<part>.{2,34})"
    ),
    re.compile(
        rf"(?:give|assign|allocate) each (?P<group>{_NAME}) (?P<part>(?:[0-9]|{SMALL_COUNT_WORD}).{{1,62}})"
    ),
    re.compile(rf"each (?P<group>{_NAME}) (?:gets|receives|contains|holds|has) (?P<part>.{{2,62}})"),
    re.compile(
        rf"(?:give|put|place|pour|assign|allocate) (?P<part>.{{2,62}}) (?:to|in|into) each (?P<group>{_NAME})"
    ),
)


def _shares(statement: str, answer: str, context: str) -> bool:
    if not _EQUAL.search(statement) or (
        statement.isascii()
        and not re.search(
            r"\b(?:evenly|equally)\b|\binto [a-z0-9 -]{1,21} equal (?:groups|parts|portions|shares|lots|pieces)$",
            statement,
        )
    ):
        return False
    match = _ZH.fullmatch(statement) or _EN.fullmatch(statement)
    if not match or not (count := _count(match["count"])):
        return False
    goods = match["goods"].removeprefix("the ")
    total = _amount(goods)
    if not total and (known := _STOCK.fullmatch(context)):
        total = _amount(known[1])
        if not total or (
            goods not in {"它们", "them", "it", total.item}
            and not (total.item[:1] in "张枚个颗只本支条根件盒份" and total.item[1:] == goods)
        ):
            return False
    if not total:
        return False
    for form in _PORTION:
        if (portion := form.fullmatch(answer)) and _same_name(
            match["group"].removesuffix(" evenly").removesuffix(" equally"), portion["group"]
        ):
            part = _amount(portion["part"])
            if part:
                return _different(total, part, count)
    return False


_FIXED = re.compile(
    rf"(?:the )?({_NAME}(?: of (?:a |the )?{_NAME})?) (?:is fixed at|must remain|must be|must stay at) (.{{2,40}})"
    rf"|({_HAN}{{2,16}}?)(?:固定为|必须为|规定为|固定在)(.{{2,24}})"
)
_SET = re.compile(
    rf"(?:set|keep|adjust) (?:the )?({_NAME}(?: of (?:a |the )?{_NAME})?) (?:at|to) (.{{2,40}})"
    rf"|(?:把|将)?({_HAN}{{2,16}}?)(?:设为|设置为|调整为|固定为|保持在)(.{{2,24}})"
)


_Setting = Literal["mismatch", "setting"]
_SETTING_QUERY = re.compile(
    rf"(?:我(?:们)?(?:应该)?)?(?:怎样|如何|怎么)(?:设置|调整|设定|保持)({_HAN}{{2,16}})"
    rf"|how (?:should|do|can) (?:i|we|you) (?:set|adjust|keep) (?:the )?({_NAME}(?: of (?:a |the )?{_NAME})?)"
)


def _fixed(premise: str, question: str, answer: str) -> _Setting | None:
    fact = _FIXED.fullmatch(premise)
    action = _SET.fullmatch(answer)
    asked = _SETTING_QUERY.fullmatch(question)
    if not fact or not action or not asked:
        return None
    target = fact[1] or fact[3]
    if target != (action[1] or action[3]) or target != (asked[1] or asked[2]):
        return None
    stated = _amount(fact[2] or fact[4])
    chosen = _amount(action[2] or action[4])
    if not stated or not chosen or stated.item or chosen.item:
        return None
    return "setting" if stated == chosen else "mismatch"


def assess(question: str, answer: str, conditions: Sequence[str]) -> _Setting | None:
    """Recognize contradictions and distinguish a setting instruction from a description."""
    if len(conditions) > 1 or not (0 < len(answer) <= 160 and 0 < len(question) <= 280):
        return None
    premise = conditions[0] if conditions else ""
    q = question.casefold().rstrip("？?")
    if len(premise) > 180 or not (
        _EQUAL.search(q) or premise or "固定" in q or "must " in q or "fixed " in q
    ):
        return None
    a = answer.casefold().rstrip("。.")
    prior = premise.casefold().rstrip("。.")
    if _UNCLEAR.search(f"{q} {a} {prior}"):
        return None
    if _shares(q, a, prior) or (prior and re.search(r"每|各|\beach\b", q) and _shares(prior, a, "")):
        return "mismatch"
    if prior:
        return _fixed(prior, q, a)
    if match := re.fullmatch(r"(.{2,95})[,，]([^,，]{1,90})", q):
        return _fixed(match[1].removeprefix("if ").removeprefix("如果"), match[2], a)
    return None
