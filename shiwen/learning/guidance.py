"""Versioned, answer-free second cues and exact reformulations of cited answers."""

from __future__ import annotations

import re
from decimal import Decimal, localcontext
from sqlite3 import Connection, Row

from .exercise import _leaks, _plain, name_pair
from .premise import Setup

# Keep a released template and conversion rule stable. A new wording or
# conversion must use a new revision, leaving previous exercises intact.
_CUES = {
    "outline": (
        "Make two blanks. What is given, and what are you trying to find?",
        "先留两个空。已知什么？要找什么？",
    ),
    "units": (
        "Write down the quantity and its unit separately. Check the scale before filling in a value.",
        "把要找的量和单位分开写。先判断量级，再填数值。",
    ),
    "premise": (
        "Finish this sentence in your own words. This works only when ___, because ___.",
        "试着补全这句话。要让这个做法成立，先得满足___，原因是___。",
    ),
    "chain": (
        "Start with the outcome and work backwards. What connects it to the starting point?",
        "从结果往回推。中间哪一步把它和起点连了起来？",
    ),
    "contrast": (
        "Put the two cases side by side. Hold everything but one assumption fixed. What changes?",
        "并排写下两种情况。每次只换一个假设，看看结果有什么不同。",
    ),
    "test": (
        "Choose one check you can perform. What would you do if it passed? What if it failed?",
        "选一项能实际核实的条件。满足时怎么做？不满足时又怎么做？",
    ),
    "boundary": (
        "Try to break the rule. Which assumption can you remove while keeping the rest?",
        "试着让结论不再成立。保持其他情况不变，可以拿掉哪个假设？",
    ),
    "mapping": (
        "Pair the roles in the original example with those in a new one. Which role has no match?",
        "把原例和新例中的角色一一配对。有没有无法对应的角色？",
    ),
    "reconstruct": (
        "Imagine explaining it to a beginner. What would your opening sentence be?",
        "假设要讲给初学者听，你会用哪句话开头？",
    ),
}
_BY_KIND = {
    "recall": ("units", "premise", "outline"),
    "explain": ("chain", "premise"),
    "compare": ("contrast", "boundary"),
    "apply": ("test", "premise"),
    "counterexample": ("boundary", "contrast"),
    "transfer": ("mapping", "boundary"),
}
_CODES = {
    f"v1/{lang}/{kind}/{cue}/{variant}": (kind, _CUES[cue][index] if cue != "none" else None, variant)
    for kind, cues in _BY_KIND.items()
    for cue in (*cues, "reconstruct", "none")
    for index, lang in enumerate(("en", "zh-CN"))
    for variant in ("plain", "duration", "name")
    if cue != "units" or variant == "duration"
}


def valid(code: str | None, kind: str | None = None) -> bool:
    """A null code is genuine legacy history, never an instruction to regenerate it."""
    if code is None:
        return True
    return isinstance(code, str) and code in _CODES and (kind is None or _CODES[code][0] == kind)


def hint(code: str | None, kind: str) -> str | None:
    if code and valid(code, kind):
        return _CODES[code][1]
    return None


_SCALE = {
    unit: n
    for n, units in (
        (1, "毫秒 ms millisecond milliseconds"),
        (1_000, "秒 秒钟 s second seconds sec secs"),
        (60_000, "分钟 minute minutes min mins"),
        (3_600_000, "小时 hour hours hr hrs"),
    )
    for unit in units.split()
}
_TIME = re.compile(
    r"(?<![a-zA-Z0-9_.,+−-])([0-9]{1,9}(?:\.[0-9]{1,6})?)\s*"
    rf"({'|'.join(sorted(_SCALE, key=len, reverse=True))})(?![a-zA-Z0-9_²³/^]|每)"
)
_FIXED_UNIT = re.compile(
    r"换算|转换成|为单位|毫秒|分钟|小时|多少秒|几秒|命令|格式|配置|字符串|角秒|"
    r"\b(?:convert|in (?:milli)?seconds?|in minutes?|in hours?|"
    r"how many (?:ms|seconds?|minutes?|hours?)|format|command|literal|syntax|configuration)\b",
    re.IGNORECASE,
)


def _duration(text: str) -> str | None:
    # Equivalent quantities are not interchangeable in executable syntax,
    # identifiers, quoted strings, exact unit requirements or compound units.
    if re.search(
        r"[=<>\x60_\"“”{}()\[\]/\\]|--|\b(?:arc|square|cubic|literal|type)\b", text, re.IGNORECASE
    ):
        return None
    match = _TIME.search(text)
    if not match:
        return None
    before, after = text[: match.start()], text[match.end() :]
    if re.search(r"\d", before + after) or re.search(r"[一二两三四五六七八九十](?:分|小时)", before):
        return None
    amount, unit = match.groups()
    chinese = not unit.isascii()
    with localcontext(prec=36):
        millis = Decimal(amount) * _SCALE[unit]
        if millis <= 0:
            return None
        if _SCALE[unit] == 1000:
            value = millis
            suffix = "毫秒" if chinese else "ms"
        else:
            value = millis / 1000
            suffix = "秒" if chinese else ("second" if value == 1 else "seconds")
        return f"{before}{value.normalize():f} {suffix}{after}"


def _name(text: str) -> str | None:
    pair = name_pair(text)
    if pair:
        expansion, short, punctuation = pair
        return f"{short} ({expansion}){punctuation}"
    return None


_VARIANTS = {"duration": _duration, "name": _name}


def _variant(db: Connection, source: Row) -> str:
    answer = source["answer"]
    if len(answer) > 1_200 or _FIXED_UNIT.search(source["question"]):
        return "plain"
    for variant, convert in _VARIANTS.items():
        if convert(answer) is None:
            continue
        # Do not turn personal edits or an inferred paraphrase into a citation.
        if db.execute(
            """SELECT 1 FROM evidence e JOIN revisions r ON e.revision_id=r.id
               JOIN messages m ON m.id=r.message_id JOIN versions v ON v.id=e.version_id
               WHERE e.version_id=? AND e.usage='support' AND r.complete AND NOT v.manual
                 AND m.role='assistant' AND instr(substr(r.text,e.start+1,e.end-e.start),?) LIMIT 1""",
            (source["version_id"], answer),
        ).fetchone():
            return variant
    return "plain"


def choose(db: Connection, source: Row, kind: str, first: str, locale: str, setup: Setup) -> str:
    variant = _variant(db, source)
    for cue in (*_BY_KIND[kind], "reconstruct"):
        if cue == "units" and variant != "duration":
            continue
        if cue == "premise" and (
            setup.withheld
            or not any(s.strip() and s not in setup.quoted for s in source["conditions"].splitlines())
        ):
            continue
        text = _CUES[cue][int(locale == "zh-CN")]
        if _plain(text) != _plain(first) and not _leaks(text, source):
            return f"v1/{locale}/{kind}/{cue}/{variant}"
    return f"v1/{locale}/{kind}/none/{variant}"


def equivalents(code: str | None, kind: str, answer: str) -> list[str]:
    if code and valid(code, kind):
        convert = _VARIANTS.get(_CODES[code][2])
        if convert and (other := convert(answer)):
            return [other]
    return []


def alternative_name(source: Row) -> str | None:
    code = source["guidance"]
    if code and valid(code, source["kind"]) and _CODES[code][2] == "name":
        return _name(source["answer"])
    return None
