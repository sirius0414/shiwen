"""Conservative gates for a single history hint, separate from retrieval scores."""

import re
import unicodedata
from collections.abc import Mapping
from decimal import Decimal

from .terms import Features, folded
from .types import Document

_INTENTS = (
    ("urgent", r"紧急|直接给|线上故障|马上修|\burgent\b|\bincident\b|just (?:answer|solve)"),
    ("confirm", r"确认|复核|核实|只是检查|\b(?:confirm|verify|double.check)\b"),
    ("obsolete", r"过时|不再适用|旧版|已废弃|\b(?:obsolete|outdated|deprecated)\b"),
    ("prerequisite", r"前置|补基础|基础知识|prerequisite|background knowledge"),
    (
        "not_understood",
        r"没[有]?理解|不理解|不懂|看不懂|跳步|(?:do|did)n['’]t understand|confus(?:ed|ing)",
    ),
    (
        "application",
        r"不会[应使]?用|怎么应用|如何应用|don['’]t know how to apply|how .{0,10}apply|can(?:not|['’]t) apply",
    ),
    ("new_context", r"换[成到个]|新环境|换环境|what if|(?:new|different) (?:version|environment)"),
    ("deeper", r"进一步|详细|底层|深入|追问|推导过程|in detail|deeper|elaborate"),
    (
        "procedure",
        (
            r"请?帮我(?:执行|修改|改|调整|运行|创建|写|部署)|重复执行|再跑|操作步骤|"
            r"^(?:please )?(?:run|execute|change|install|deploy|edit|create)\b"
        ),
    ),
    ("forgot", r"忘[记了]|没想起|记不清|不记得|记不住|\bforgot(?:ten)?\b|can.t (?:recall|remember)"),
)
_INTENT_RULES = tuple((name, re.compile(expr)) for name, expr in _INTENTS)
_CLAUSE_BREAK = re.compile(
    r"[,，。;；:：！？!?]|\b(?:but|instead|rather|however)\b|而是|不过|但是|其实|只是"
)
_DECLINED = re.compile(
    r"(?:并非|并不|不是|不想|不需要|不要|不用|不必|不再|不打算|无需|无须|从未|未曾|并未|没|别)"
    r"[\u3400-\u9fff ]{0,10}$|"
    r"(?:\b(?:no|not|never|without)\b|\b[a-z]+n['’]t\b)(?:\s+[\w'’-]+){0,5}\s*$"
)
_OPENING = re.compile(r"^(?:请问[，,：: ]*|我(?:又)?忘了[，,：: ]+|I forgot[，,：: ]+)")
_ENV = {
    "production": r"(?<!预)生产|线上|(?<![a-z])prod(?:uction)?(?![a-z])",
    "test": r"测试|(?<![a-z])test(?:ing)?(?![a-z])",
    "staging": r"预发|预生产|(?<![a-z])staging(?![a-z])",
    "demo": r"演示|(?<![a-z])demo(?![a-z])",
    "dev": r"开发环境|(?<![a-z])dev(?:elopment)?(?![a-z])",
    "local": r"本机|本地|(?<![a-z])local(?![a-z])",
}
_OBJECT = {
    name: rf"(?<![a-z]){name}(?![a-z])"
    for name in (
        "nginx",
        "tomcat",
        "mysql",
        "sqlite",
        "redis",
        "windows",
        "linux",
        "macos",
        "mariadb",
        "mongodb",
        "elasticsearch",
        "kafka",
        "docker",
        "kubernetes",
    )
}
_OBJECT["postgresql"] = r"(?<![a-z])postgres(?:ql)?(?![a-z])"
_NEGATIVE = re.compile(
    r"不支持|不会|未执行|未完成|未启用|未生效|尚未|不再|不能|不可|无法|不要求|不需要|"
    r"不适用|不允许|不成立|并非|没有|禁止|无需|不是|无效|"
    r"\b(?:not|never|cannot|no|unsupported|forbidden|without)\b|n['’]t\b"
)
_VERSION = re.compile(
    r"(?<![a-z])(?:v|version)\s*([0-9]{1,8}(?:\.[0-9]{1,8}){0,4})"
    r"|第([零一二三四五六七八九十两\d]{1,8})版|(?<!\d)([0-9]{1,8}(?:\.[0-9]{1,8}){1,4})(?!\d)"
)
_QUANTITY = re.compile(
    r"(?<![0-9零一二三四五六七八九十两])([0-9]{1,16}(?:\.[0-9]{1,16})?|[零一二三四五六七八九十两]{1,8})\s*"
    r"(分钟|小时|毫秒|秒|天|%|ms|seconds?|secs?|s|minutes?|mins?|hours?|hrs?|days?|[kmgt]ib|[kmgt]b)"
    r"(?![a-z])"
)
_SUGGESTION = re.compile(r"建议|应当|考虑|提议|计划|拟将|打算|recommend|suggest|propos|should|planning")
_EXECUTED = re.compile(
    r"已经|已(?:将|把|修改|调整|生效|执行|改成|改为|完成|设置|启用)|实际值|applied|already|executed"
)
_DIRECTIONAL = re.compile(
    r"充分|必要|推出|蕴含|导致|前提|仅当|条件是|implies|necessary|sufficient|only if"
)
_DIGITS = {c: str(i) for i, c in enumerate("零一二三四五六七八九")}
_DIGITS["两"] = "2"
_MILLISECONDS = {
    **dict.fromkeys(("毫秒", "ms"), 1),
    **dict.fromkeys(("秒", "s", "sec", "secs", "second", "seconds"), 1_000),
    **dict.fromkeys(("分钟", "min", "mins", "minute", "minutes"), 60_000),
    **dict.fromkeys(("小时", "hr", "hrs", "hour", "hours"), 3_600_000),
    **dict.fromkeys(("天", "day", "days"), 86_400_000),
}


def intent(value: str) -> str:
    """A declined explanation or a denial of forgetting is not an affirmative cue."""
    for name, rule in _INTENT_RULES:
        for cue in rule.finditer(value):
            prefix = value[max(0, cue.start() - 72) : cue.start()]
            if not _DECLINED.search(_CLAUSE_BREAK.split(prefix)[-1]):
                return name
    return "unknown"


def _literal(s: str) -> str:
    """Keep signs, case, exponents and word order intact when checking evidence."""
    value = unicodedata.normalize("NFC", s).strip()
    return value[:-1].rstrip() if value.endswith(("?", "？")) else value


def _labels(value: str, groups: Mapping[str, str]) -> set[str]:
    return {key for key, pattern in groups.items() if re.search(pattern, value)}


def _conflict(past: set, present: set) -> bool:
    return bool(past and present and past != present)


def _versions(s: str) -> set[str]:
    return {_DIGITS.get(part, part) for m in _VERSION.findall(s) for part in m if part}


def _quantities(s: str) -> set:
    values = set()
    for raw, unit in _QUANTITY.findall(s):
        value = _DIGITS.get(raw, raw)
        if "十" in value:
            tens, _, ones = value.partition("十")
            value = _DIGITS.get(tens, tens or "1") + _DIGITS.get(ones, ones or "0")
        if unit in _MILLISECONDS and value.isascii() and len(value) <= 16:
            values.add((Decimal(value) * _MILLISECONDS[unit], "ms"))
        else:
            values.add((value, unit))
    return values


def differences(query: Features, doc: Document) -> tuple[str, ...]:
    now = query.value
    old = folded(doc.text + " " + doc.conditions)
    differences = []
    if doc.blocked:
        differences.append("blocked")
    for kind, taxonomy in (("environment", _ENV), ("object", _OBJECT)):
        if _conflict(_labels(now, taxonomy), _labels(old, taxonomy)):
            differences.append(kind)

    if _conflict(_versions(now), _versions(old)):
        differences.append("version")
    if _conflict(_quantities(now), _quantities(old)):
        differences.append("quantity")
    if bool(_NEGATIVE.search(now)) != bool(_NEGATIVE.search(old)):
        differences.append("negation")
    if (
        (doc.conditions and _literal(doc.conditions) not in _literal(query.original))
        or any(bool(_labels(old, group)) != bool(_labels(now, group)) for group in (_ENV, _OBJECT))
        or bool(_versions(old)) != bool(_versions(now))
        or bool(_quantities(old)) != bool(_quantities(now))
        or bool(_SUGGESTION.search(old)) != bool(_SUGGESTION.search(now))
        or bool(_EXECUTED.search(old)) != bool(_EXECUTED.search(now))
        or (now != folded(doc.text) and (_DIRECTIONAL.search(now) or _DIRECTIONAL.search(old)))
    ):
        differences.append("conditions")
    return tuple(differences)


def classify(
    query: Features, doc: Document, reason: str, word_similarity: float
) -> tuple[str, tuple[str, ...], bool, bool]:
    diff = differences(query, doc)
    literal = _literal(query.original)
    exact = literal == _literal(doc.text)
    phrase = _OPENING.sub("", literal, count=1)
    repeated = exact or phrase == _literal(doc.text)
    known_alias = (
        doc.verified
        and doc.doc_type == "version"
        and folded(phrase) != folded(doc.text)
        and any(
            phrase == _literal(alias) for alias in doc.aliases if alias.rstrip().endswith(("?", "？"))
        )
    )
    if "blocked" in diff:
        relation = "needs_review"
    elif reason == "new_context" or {"environment", "version", "object"} & set(diff):
        relation = "different_context"
    elif diff:
        relation = "needs_review"
    elif reason == "deeper":
        relation = "deeper"
    elif repeated or known_alias:
        relation = "same"
    elif word_similarity >= 0.78:
        relation = "needs_review"
    else:
        relation = "related"
    informative = len(query.words) >= 2 and len(query.value) >= 4
    notify = relation == "same" and informative and reason in {"unknown", "forgot"}
    reuse = notify and exact and doc.doc_type == "version" and doc.verified and bool(doc.body.strip())
    return relation, diff, notify, reuse
