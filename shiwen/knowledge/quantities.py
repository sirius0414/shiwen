"""Literal quantities, units and assertion forms shared by extraction and comparison."""

from __future__ import annotations

import re
from decimal import Decimal, localcontext
from string import ascii_letters, digits

from .text import literal

_SMALL_EN = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
)
_TENS_EN = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
# Noncapturing, suitable for embedding inside a fully attributed count slot.
# A surrounding parser must still verify the unit and rule out other values.
SMALL_COUNT_WORD = (
    rf"(?<![\w’'+−-])(?:{'|'.join(_SMALL_EN)}|(?:{'|'.join(_TENS_EN)})"
    rf"(?:[- ](?:{'|'.join(_SMALL_EN[1:10])}))?)(?![\w’'-])"
)
_CN_DIGITS = {ch: digit for digit, ch in enumerate("零一二三四五六七八九")}
_CN_DIGITS["两"] = 2
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_NUMERIC = re.compile(
    r"(?P<value>(?:[+−\-]?(?:[0-9]{1,3}(?:,[0-9]{3}){1,5}|[0-9]{1,18})(?:\.[0-9]{1,12})?"
    r"|负?[零一二三四五六七八九两十百千]{1,12}(?:点[零一二三四五六七八九]{1,12})?))"
    r"\s*(?P<unit>毫秒|分钟|小时|秒钟?|天|周|米|千米|克|千克|次|个|%|"
    r"(?:milliseconds?|ms|seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d|"
    r"weeks?|kilograms?|kg|bytes?|[kmgt]i?b)\b)?",
    re.IGNORECASE,
)
_TIME_FACTORS = {
    scale: aliases.split()
    for scale, aliases in [
        (1, "毫秒 millisecond milliseconds ms"),
        (1_000, "秒 秒钟 second seconds sec secs s"),
        (60_000, "分钟 minute minutes min mins"),
        (3_600_000, "小时 hour hours hr hrs h"),
        (86_400_000, "天 day days d"),
        (604_800_000, "周 week weeks"),
    ]
}
_FACTORS = {name: scale for scale, names in _TIME_FACTORS.items() for name in names}
_IDENTIFIER = ascii_letters + digits + "_."
_NEGATIVE = re.compile(
    r"(?<!只)不(?:是|可|能|需|允许|会|应|支持|存在|正确|要求|成立|满足|执行|使用|可用|应当|包含|等于)|"
    r"不得(?!不|已|而知)|禁止|无(?:法|效)|未(?:执行|完成|做|生效|启用)|并非|不行|(?:^|[，,。 ])否(?:$|[，,。 ])"
    r"|\b(?:no|not|never|cannot|false|forbidden|disabled|inactive|unsupported|invalid|incorrect)\b"
    r"|\b[a-z]+n['’]t\b",
    re.IGNORECASE,
)
_CONTRAST = re.compile(r"^(?:然而|不过|但是|但|(?:however|but)\b)[，,\s]*", re.IGNORECASE)
_PERMISSION_ZH = re.compile(
    r"^(?:只有|仅当|当|在)?([^。！？时，,]{2,100}时)[，,]?\s*才?"
    r"(?:可以|能|允许|不得(?!不|已|而知)|不能|不可|不允许)(\w{2,100})$"
)
_PERMISSION_EN = re.compile(
    r"^(.{1,80}?) (?:can(?:not)?|may|must)(?: not)? ([^,.;!?]{2,90} (?:when|if|while|after|before) .+)$",
    re.IGNORECASE,
)


def small_count(value: str) -> int | None:
    """Parse one canonical count from 0 to 99. Never infer articles, ordinals or units."""
    if not 1 <= len(value) <= 13:
        return None
    if value.isascii():
        if re.fullmatch(r"0|[1-9][0-9]?", value):
            return int(value)
        if not re.fullmatch(SMALL_COUNT_WORD, value.lower()):
            return None
        tens, _, last = value.lower().replace("-", " ").partition(" ")
        if tens in _SMALL_EN:
            return _SMALL_EN.index(tens)
        return (_TENS_EN.index(tens) + 2) * 10 + (_SMALL_EN.index(last) if last else 0)
    if value in _CN_DIGITS:
        return _CN_DIGITS[value]
    if not re.fullmatch(r"[二三四五六七八九]?十[一二三四五六七八九]?", value):
        return None
    tens, _, last = value.partition("十")
    return _CN_DIGITS.get(tens, 1) * 10 + _CN_DIGITS.get(last, 0)


def _chinese_number(value: str) -> int | None:
    result = 0
    last = None
    for char in value:
        if char in _CN_DIGITS:
            if last is not None and last != 0:
                return None
            last = _CN_DIGITS[char]
        elif char in _CN_UNITS:
            result += (last if last is not None else 1) * _CN_UNITS[char]
            last = None
        else:
            return None
    return result + (last or 0)


def _quantity(match: re.Match[str]) -> tuple[Decimal, str] | None:
    raw = match["value"].removeprefix("负")
    unit = match["unit"] or ""
    if raw[0] in _CN_DIGITS or raw[0] in _CN_UNITS:
        whole, _, fraction = raw.partition("点")
        parsed = _chinese_number(whole) if unit else None
        if parsed is None:
            return None
        digits = "".join(str(_CN_DIGITS[char]) for char in fraction)
        sign = "-" if match["value"].startswith("负") else ""
        number = Decimal(f"{sign}{parsed}.{digits}")
    else:
        number = Decimal(raw.replace("−", "-").replace(",", ""))
    if unit in _FACTORS:
        # The accepted literal can have 18 whole and 12 fractional digits.
        # Keep all of them through conversion, independent of application defaults.
        with localcontext(prec=48):
            return number * _FACTORS[unit], "ms"
    return number, unit


def ordered_quantities(text: str) -> tuple[tuple[Decimal, str], ...]:
    return tuple(value for match in _NUMERIC.finditer(literal(text)) if (value := _quantity(match)))


def quantities(text: str) -> frozenset[tuple[Decimal, str]]:
    return frozenset(ordered_quantities(text))


def duration_form(text: str) -> str:
    """Normalize recognized elapsed durations to milliseconds in an otherwise literal sentence."""

    def canonical(match: re.Match[str]) -> str:
        # Durations in identifiers, version numbers or exponential notation
        # are ambiguous. Do not rewrite a numeric suffix as a standalone time.
        if match.start() and match.string[match.start() - 1] in _IDENTIFIER:
            return match[0]
        value = _quantity(match)
        if value and value[1] == "ms":
            with localcontext(prec=48):
                return f" {value[0].normalize():f}ms "
        return match[0]

    return " ".join(_NUMERIC.sub(canonical, literal(text)).split())


def negated(text: str) -> bool:
    return bool(_NEGATIVE.search(text))


def without_contrast(text: str) -> str:
    return _CONTRAST.sub("", text)


def assertion_frame(text: str) -> str:
    """Find repeated sentence forms whose quantities or polarity need comparing."""

    def mask(match: re.Match[str]) -> str:
        value = _quantity(match)
        return f" # {value[1]} " if value is not None else match[0]

    frame = _NUMERIC.sub(mask, literal(text)).rstrip("。.")
    # Contrast markers do not establish a different premise. Match only if
    # the action and the circumstance also coincide, retaining their case.
    clause = without_contrast(frame)
    if permission := _PERMISSION_ZH.fullmatch(clause):
        return f"{permission[1]} | {permission[2]}"
    if permission := _PERMISSION_EN.fullmatch(clause):
        subject = re.sub(r"^The ", "the ", permission[1])
        return f"{subject} | {permission[2]}"
    frame = re.sub(r"(?<!只)不(?=是|支持|可|应|允许|需|能|会|适用|包含|等于)", "", frame)
    frame = re.sub(r"\b(?:not|never)\b", "", frame, flags=re.IGNORECASE)
    return " ".join(frame.split())
