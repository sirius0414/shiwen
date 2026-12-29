"""Identify narrowly stated feature settings and the thing a limit applies to."""

from __future__ import annotations

import re
from collections.abc import Sequence

from ..retrieval.terms import inflected_matches

_SETTING = re.compile(
    r"^(?:(?:the |this |my )?([a-z-]{2,32}(?: [a-z-]{2,32}){0,2}) has "
    r"([a-z-]{2,32}(?: [a-z-]{2,32}){0,4}) (?:enabled|disabled|turned (?:on|off))"
    r"|(?:the |this )?([a-z-]{2,32}(?: [a-z-]{2,32}){0,4}) is "
    r"(?:enabled|disabled|turned (?:on|off)))\.?$",
    re.IGNORECASE,
)
_SETTING_ZH = re.compile(
    r"^(?:[\u3400-\u9fff]{2,16}?)?(?:已(?:经)?|未)(?:开启|关闭|启用|禁用|打开|停用)"
    r"([\u3400-\u9fff]{2,12})[。.]?$"
)
_GENERIC = frozenset(
    [
        "the",
        "this",
        "when",
        "automatic",
        "automatically",
        "auto",
        "mode",
        "system",
        "option",
        "feature",
        "with",
        "all",
    ]
)
_UNCERTAIN = re.compile(
    r"\b(?:and|or|for|if|not|never|either|maybe|probably|perhaps|before|after)\b"
    r"|是否|可能|如果|之前|曾经|也许|或者|不确定|并非|不再|尚未确定|[与及和]",
    re.IGNORECASE,
)
_OUTCOME_ZH = re.compile(r"会|是否|能否|可以|怎样|如何|怎么|为何|为什么")


def shared_setting(statement: str, question: str) -> bool:
    """Use settings only when the question refers back to the named feature."""
    if _UNCERTAIN.search(statement):
        return False
    if zh := _SETTING_ZH.fullmatch(statement):
        feature = zh[1]
        if feature in question:
            return True
        return bool(
            len(feature) >= 4
            and feature[:2] not in {"自动", "定时", "默认", "高级", "系统", "全局"}
            and feature[:2] in question
            and _OUTCOME_ZH.search(question)
        )
    match = _SETTING.fullmatch(statement)
    if not match:
        return False
    feature = (match[2] or match[3]).casefold()
    words = set(re.findall(r"[a-z-]+", question.casefold()))
    shared = (set(feature.split()) & words) - _GENERIC
    if not shared:
        return False
    if re.search(r"\b" + re.escape(feature) + r"\b", question, re.IGNORECASE):
        return True
    return len(shared) >= 2 or bool(match[1] and set(match[1].casefold().split()) <= words)


_OBJECT = r"(?:(?:the|my|our|your|a|an) )?([a-z][a-z-]{1,31}(?: [a-z][a-z-]{1,31}){0,3})"
_TARGETS = tuple(
    re.compile(rule, re.IGNORECASE)
    for rule in (
        # An explicitly named beneficiary or material at the edge of a question.
        rf"(?:for|on) {_OBJECT}, (?:what|which|where|when|how|should|can)\b[^,;.!?]{{2,160}}\?",
        rf"(?:what|which|where|when|how|should|can)\b[^,;.!?]{{2,150}} (?:for|on) {_OBJECT}\?",
        rf"how (?:can|do|should|must|could|would) (?:i|we|you) [a-z-]{{3,32}} {_OBJECT}\?",
        rf"how (?:are|is) {_OBJECT} [a-z-]{{2,30}}(?:ed|en)\?",
        rf"how (?:should|must|can) {_OBJECT} be [a-z-]{{2,30}}(?:ed|en)\?",
        r"(?:请问)?(?:对于|关于|针对)([\u3400-\u9fff]{2,10})[，,][^?？,，；;。]{1,80}[?？]",
        (
            r"(?:请问)?([\u3400-\u9fff]{2,10}?)(?:应当|应该|需要|应|该)?"
            r"(?:如何|怎样|怎么|用什么|适合用什么|选哪种|要用哪种)[\u3400-\u9fff]{1,14}[?？]"
        ),
        r"(?:请问)?(?:如何|怎样|怎么)(?:把|将|对|给)([\u3400-\u9fff]{2,10})(?:进行|做)[\u3400-\u9fff]{2,6}[?？]",
    )
)
_COMPOUND = re.compile(
    r"\b(?:and|or|not|except|instead|than|without|excluding|before|after|unless|replace|replacing|"
    r"change|changing|swap|switch|different|alternative|another|both|either|between|versus|vs|"
    r"avoid(?:ing)?|remove|removing|ignore|ignoring|skip|skipping|unlike)\b"
    r"|除外|除了|以外|不再|替换|取代|替代|代替|换成|改用|更换|不含|不适用|不考虑|相较|两者|[与和或及、]|排除|去掉|不用|非本|避免",
    re.IGNORECASE,
)
_OBJECT_LINK = re.compile(
    r"\b(?:for|on|to|in|from|by|of|with|if|when|while|at|is|are|be|use)\b", re.IGNORECASE
)


def limit_target(question: str) -> str:
    """Identify one bounded object, preserving modifiers and avoiding substituted items."""
    if len(question) > 320 or _COMPOUND.search(question):
        return ""
    for pattern in _TARGETS:
        if found := pattern.fullmatch(question):
            label = found[1].casefold()
            if not _OBJECT_LINK.search(label):
                return label
    return ""


# A location or an addressee can be an object of an exception even when
# the direct object of the verb is something else. Keep the whole noun phrase.
_EXCLUSION = re.compile(
    r"(?:(?:(?:此法|该方法|此方法|上述方法|这种方法)?不适用于|例外[是为：:])"
    r"([\u3400-\u9fff]{2,16})|([\u3400-\u9fff]{2,16})(?:除外|不在此列)"
    r"|(?:(?:this|it|(?:this|the) (?:rule|method|approach|procedure|advice)) )?"
    r"(?:except (?:for |during |at |in |on )?|excluding |not (?:for|on) |does not apply to "
    r"|(?:is )?not (?:applicable to|suitable for|valid for) )"
    + _OBJECT
    + r"|"
    + _OBJECT
    + r" (?:is|are) (?:excluded|not (?:suitable|eligible) for (?:this|the) (?:method|procedure|rule)))"
    r"[。.!！]?",
    re.IGNORECASE,
)
_ASKS_EXCLUSION = re.compile(
    r"例外|不适用|不适合|反例|除外|不包括|不应该|局限|哪些.*不能|"
    r"\b(?:exceptions?|limitations?|counterexamples?|excluded|unsuitable|ineligible|"
    r"doesn't|don't|shouldn't|cannot|not|unless|excluding)\b",
    re.IGNORECASE,
)
_EN_SLOT = re.compile(
    r"\b(?:for|on|to|at|in|during|inside|under|within) "
    r"(?:(?:my|our|your|the|an?) )?([a-z-]{2,32}(?: [a-z-]{2,32}){0,3}?)"
    r"(?=[,?]| (?:at|in|during|inside|within)\b)",
    re.IGNORECASE,
)
_ZH_EDGE = re.compile(
    r"^(?:请问|请教)?(?:在|对于|关于|面向|针对|给|向|替|为|把|将)?$"
    r"|(?:在|对于|关于|面向|针对|给|向|替|为|把|将|位于)$"
)
_ZH_QUESTION = re.compile(
    r"^(?:期间|之内|当中|里面|[内时里中])?(?:[，,?？]|应|该|要|谁|怎样|怎么|如何|能否|可否|可以|需要"
    r"|使用|用什么|有何|选哪|是否|什么|为什么|何时|哪[一类种些里]|请问|进行|办理|发放|安排|准备)"
)


def _same_object(left: str, right: str) -> bool:
    if left == right:
        return True
    if not left.isascii() or not right.isascii():
        return False
    before, _, a = left.rpartition(" ")
    after, _, b = right.rpartition(" ")
    if before != after or min(len(a), len(b)) < 3:
        return False
    if min(len(a), len(b)) == 3:
        base, form = sorted((a, b), key=len)
        return not base.endswith(("is", "us", "ss")) and form == base + (
            "es" if base.endswith(("ch", "sh", "x", "z")) else "s"
        )
    return bool(inflected_matches(frozenset((a,)), frozenset((b,))))


# Preserve the whole phrase. Its owner, recipient and time/place can
# each be a separate restriction, even when another restriction matches.
_EN_ARGUMENT = re.compile(
    r"(?:\b[a-z-]{2,32}(?:['’]s|s['’])"
    r"|\b(?:how|where|when|why) (?:do|can|should|must|could|would) (?:i|we|you) [a-z-]{3,32}"
    r"|\b(?:which|what) [a-z-]{2,32} [a-z-]{3,31}s"
    r"|\b(?:when|while) [a-z-]{2,29}ing) "
    r"(?:(?:my|our|your|the|an?) )?([a-z-]{2,32}(?: [a-z-]{2,32}){0,3}?)"
    r"(?=[,?]| (?:at|in|during|inside|within|for|to|on|be|should|can|must)\b)",
    re.IGNORECASE,
)
_ZH_ACTION = re.compile(
    r"(?:如何|怎样|怎么|何时|应该|需要|应当|正在|当|在|每当)"
    r"(?!(?:位于|来自|避免|不用|放弃|排除|不是|不选|没有|无需|离开|告别))"
    r"[\u3400-\u9fff]{2}$"
)
_REPLACEMENT = re.compile(
    r"(?:^|[\u3400-\u9fff])(?:取代|替换|替代|代替|改用|换成|不再)"
    r"|\b(?:after (?:replacing|switching|changing)|unlike|instead of)\b",
    re.IGNORECASE,
)
_INSTEAD = re.compile(r"^([^,.?!]{3,160}) instead of [^,?.!]{2,100}\?$", re.IGNORECASE)
_ZH_ACTION_END = re.compile(r"^(?:[时前后]|期间)?(?:[？?，,]|应该|需要|如何|怎样|怎么)")


_ZH_ROLE = re.compile(r"(?:给|向|为|把|将|替|针对|面向|轮到)$")
_ZH_NEGATIVE = re.compile(r"(?:[不未没无]|不再|无需|不用|拒绝)[\u3400-\u9fff]{0,5}$")
_ZH_FOLLOWING = re.compile(
    r"^(?:分配|分发|分装|送到|送往|提供|领取|发放|发送|推送|通知|寄送|分送|交给|办理|"
    r"进行|登记|标注|编号|标记|分组|排队|上课|做|颁发|送上|申请|开放|发[给送到]|写[上入])"
)


# A marked object need not end the sentence. Limit medial matches to
# unambiguous application and cleaning steps, bounded by the next clause.
_APPLY_TO = re.compile(r"(?:^|[，,])(?:给|为|向)(?:[\u3400-\u9fff]{2,10}的)?$")
_COATING = re.compile(
    r"^(?:喷|撒|挤|抹|涂|刷|淋|铺|覆)(?:上|一层)?[\u3400-\u9fff]{1,6}(?:时|前|后)[，,]"
)
_CLEANING = re.compile(r"(?:^|[，,])(?:清除|擦去|去除|清理|拂去|擦掉)(?:[\u3400-\u9fff]{2,10}的)?$")
_RESIDUE = re.compile(
    r"^(?:表面的?|上的?)?(?:灰尘|浮尘|积尘|污渍|水渍|污垢|油污|污迹)(?:时|前|后)[，,]"
)


def _handling(before: str, after: str) -> bool:
    return bool(
        (_APPLY_TO.search(before) and _COATING.match(after))
        or (_CLEANING.search(before) and _RESIDUE.match(after))
    )


def _chinese_argument(before: str, after: str) -> bool:
    if _ZH_NEGATIVE.search(before) or after.startswith(("不", "未", "除外")):
        return False
    if _handling(before, after):
        return True
    if _ZH_ACTION.search(before) and _ZH_ACTION_END.match(after):
        return True
    if _ZH_ROLE.search(before) and _ZH_FOLLOWING.match(after):
        return True
    return bool(
        (_ZH_EDGE.search(before) or before.endswith(("的", ",", "，"))) and _ZH_QUESTION.match(after)
    )


def _mentioned(question: str, excluded: str) -> bool:
    """Require explicit boundaries on both sides of the excluded argument."""
    if excluded.isascii():
        if _OBJECT_LINK.search(excluded):
            return False
        return any(
            _same_object(slot[1].casefold(), excluded)
            for pattern in (_EN_SLOT, _EN_ARGUMENT)
            for slot in pattern.finditer(question)
        )
    return any(
        _chinese_argument(question[: m.start()], question[m.end() :])
        for m in re.finditer(re.escape(excluded), question)
    )


def excluded_scope(question: str, target: str, exception: str) -> bool:
    """Find the entire excluded group, never an unqualified substring of an exception."""
    if len(exception) > 180 or not (match := _EXCLUSION.fullmatch(exception.strip())):
        return False
    if _ASKS_EXCLUSION.search(question):
        return False
    excluded = next(value for value in match.groups() if value).casefold()
    if len(question) > 320:
        return False
    # Do not match an earlier or rejected object merely because it is
    # mentioned in a substitution. Require the final request to name one.
    lead, separator, request = question.replace("，", ",").rpartition(",")
    if separator and _REPLACEMENT.search(lead):
        question = request.strip()
        target = limit_target(question)
    elif replacement := _INSTEAD.fullmatch(question):
        question = replacement[1] + "?"
        target = limit_target(question)
    if _COMPOUND.search(question):
        # Avoiding marks or replacing a label is a separate action. Check
        # only an explicitly handled object in the completed setup clause.
        if not separator or excluded.isascii() or _COMPOUND.search(lead) or excluded in request:
            return False
        return any(
            _handling(lead[: m.start()], lead[m.end() :] + ",")
            for m in re.finditer(re.escape(excluded), lead)
        )
    if target and _same_object(target, excluded):
        return True
    return bool(question) and _mentioned(question, excluded)


# Each group describes one dimension. Only compare values on a shared
# subject. E.g. a blue form can be a paper form. A weekday class and a
# weekend class are different sessions.
_CONTRASTS = (
    ("断网", "联网"),
    ("离线", "在线"),
    ("断网", "在线"),
    ("离线", "联网"),
    ("单人", "双人"),
    ("单人", "多人"),
    ("工作日", "周末"),
    ("初赛", "复赛", "决赛"),
    ("纸质", "电子"),
    ("室内", "室外"),
    ("只读", "编辑"),
    ("白天", "夜间"),
    ("春季", "夏季", "秋季", "冬季"),
    ("长", "短"),
    ("大", "小"),
    ("offline", "online"),
    ("edit", "read-only"),
    ("editing", "read-only"),
    ("weekdays", "weekends"),
    ("weekday", "weekend"),
    ("indoor", "outdoor"),
    ("morning", "evening", "afternoon"),
    ("small", "large"),
    ("long", "short"),
    ("plain", "striped"),
    ("paper", "digital", "metal", "linen", "silk", "wooden", "plastic"),
)
_OPPOSITES = {
    key: frozenset(value for group in _CONTRASTS if key in group for value in group if value != key)
    for key in {word for group in _CONTRASTS for word in group}
}
_UNCLEAR = re.compile(
    r"有没有|是否|尚不确定|可能|前后|切换|转为|从.{1,30}到|改用|改成|变为|不在|不属于|并非|不是|"
    r"\b(?:either|whether|maybe|possibly|switch|changing|changed|instead|rather|convert|between)\b",
    re.IGNORECASE,
)
_POSSESSION = re.compile(
    r"^(已有|持有|没有|未持有)([\u3400-\u9fff]{2,12}?)(?:的([\u3400-\u9fff]{2,6}))?$"
)
_POSSESSION_EN = re.compile(r"(?:([a-z-]+) )?(with|without) (?:an? |the )?([a-z-]+(?: [a-z-]+){0,2})")
_ACCESS = {"持有": "未持有", "未持有": "持有", "已有": "没有", "没有": "已有"}
_ZH_TAIL = re.compile(
    r"^(?:状态下|情况下|下|的情况下|的时候|时|期间)?(?:[，,?？]|$|应|该|要|怎样|如何|怎么|可否|能否)"
)


def _opposite_access(question: str, limit: str) -> bool:
    """Possession must concern the same named item and actor."""
    if m := _POSSESSION.fullmatch(limit):
        opposite = _ACCESS[m[1]]
        if re.search(r"(?<!未)" + m[1] + m[2], question):
            return False
        actor = m[3]
        person = r"(?:我|我们)?(?:目前|现在|已经|还)?"
        if actor and re.search(
            r"(?:向|给|针对|为|面向|替)"
            + opposite
            + m[2]
            + "的"
            + actor
            + r"(?=分配|办理|发送|准备|安排|发放|颁发|提供|登记|注册|[？?，,])",
            question,
        ):
            return True
        if actor and actor not in {"用户", "人员", "访客", "人"}:
            person = actor + r"(?:目前|现在)?"
        return bool(
            re.search(
                r"(?:^|[，,])(?:如果|若|当)?" + person + opposite + m[2] + r"(?:时|的情况下)?[，,？?]",
                question,
            )
        )
    if m := _POSSESSION_EN.fullmatch(limit):
        actor = m[1] or ""
        person = r"(?:i|we|you)"
        if actor and actor not in {"users", "people", "visitors"}:
            person = actor
        item = r"(?:an? |the )?" + re.escape(m[3]) + r"(?=[?,]|$)"
        verb = r" [a-z-]+(?: in| out| up)? "
        if m[2] == "with":
            lead = person + r" (?:have|has) no |" + person + verb + "without "
            opposite = "without"
        else:
            lead = person + r" (?:have|has) |" + person + verb + "with "
            opposite = "with"
        return bool(
            not re.search(r"\b" + m[2] + " " + item, question)
            and re.search(
                r"\b(?:" + lead + "|" + (actor or person) + " " + opposite + " )" + item, question
            )
        )
    return False


_CONNECTION = re.compile(r"(断网|联网|在线|离线)(?:状态|模式|环境)?")
_ZH_MODE = re.compile(r"(?:编辑|只读)模式")
_ZH_INFIX = re.compile(r"(?:^|怎样|如何|怎么|可否|能否|要|应|应该|可以)在$")
_ZH_TIME = re.compile(
    r"^(?:状态下|环境下|情况下|模式下|的情况下|的时候|时|期间|下)(?=[\u3400-\u9fff，,？?])"
)


def _explicit_setting(question: str, phrase: str) -> bool:
    """Keep an inline 'when offline' separate from an offline document."""
    if match := _CONNECTION.fullmatch(phrase):
        state = match[1]
    elif _ZH_MODE.fullmatch(phrase):
        state = phrase
    else:
        return False
    for mark in re.finditer(state, question):
        before, after = question[: mark.start()], question[mark.end() :]
        if (_ZH_INFIX.search(before) or not before) and _ZH_TIME.match(after):
            return True
    return False


def _matching_suffix(target: str, phrase: str) -> bool:
    """A material limit can still apply after a size adjective."""
    words = target.split()
    n = len(phrase.split())
    if n < 2 or len(words) <= n or len(words) > n + 2:
        return False
    return _same_object(" ".join(words[-n:]), phrase)


def _contains_scope(question: str, target: str, phrase: str) -> bool:
    if phrase == target or phrase == question or _explicit_setting(question, phrase):
        return True
    if phrase.isascii():
        if _matching_suffix(target, phrase) or _mentioned(question, phrase):
            return True
        return bool(
            re.search(r"\b(?:when|while|on|during|in|at) " + re.escape(phrase) + r"(?=[?,])", question)
        )
    for match in re.finditer(re.escape(phrase), question):
        before = question[: match.start()]
        if (
            not _ZH_NEGATIVE.search(before)
            and (_ZH_EDGE.search(before) or before.endswith(("的", "，", ",")))
            and _ZH_TAIL.match(question[match.end() :])
        ):
            return True
    return False


def _alternatives(limit: str) -> tuple[str, ...]:
    # Keep the object intact, including any intervening modifiers.
    if limit.isascii():
        key, space, rest = limit.partition(" ")
        tail = space + rest
    else:
        key = limit[:2] if limit[:2] in _OPPOSITES else limit[:1]
        tail = limit[len(key) :]
        if len(key) == 1 and len(tail) != 1:
            return ()
    if key in {"只读", "编辑"} and tail != "模式":
        return ()
    if key in {"edit", "editing", "read-only"} and tail != " mode":
        return ()
    return tuple(other + tail for other in _OPPOSITES.get(key, ()))


def contradicts_limits(
    question: str, target: str, limits: frozenset[str], exceptions: Sequence[str]
) -> bool:
    if not limits or _ASKS_EXCLUSION.search(question):
        return False
    ctx = question.casefold()
    clear = bool(ctx and len(ctx) <= 320 and not _UNCLEAR.search(ctx))
    # Only a possession check may treat "without" as an explicit premise.
    access = clear and not _COMPOUND.search(re.sub(r"\bwithout\b", "", ctx))
    for limit in limits:
        if access and _opposite_access(ctx, limit):
            return True
        if _COMPOUND.search(limit):
            continue
        if any(excluded_scope("", limit, exception) for exception in exceptions):
            return True
        others = _alternatives(limit)
        if not others:
            continue
        if not limits.isdisjoint(others):
            return True
        if not clear or _COMPOUND.search(ctx) or _contains_scope(ctx, target, limit):
            continue
        if any(_contains_scope(ctx, target, other) for other in others):
            return True
    return False
