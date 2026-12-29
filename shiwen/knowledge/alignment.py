"""Check the subject, direction and requested property of the actual supporting statement."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Literal, NamedTuple

from ..retrieval.terms import features, inflected_matches
from . import activity, applicability, distribution, premises
from .premises import FUNCTION as _FUNCTION
from .premises import WEAK as _WEAK
from .quantities import SMALL_COUNT_WORD
from .study_evidence import mention_only, spelling_report
from .text import calculation_request, normalized, question_focus

Alignment = Literal["support", "unlinked", "mismatch"]
Caution = Literal["direction", "object", "property", "language", "circumstance", "unlinked", "partial"]


class EvidenceFit(NamedTuple):
    alignment: Alignment
    caution: Caution | None = None


SUPPORTED = EvidenceFit("support")


def _pattern(text: str) -> re.Pattern[str]:
    return re.compile(text, re.IGNORECASE)


PURPOSE = re.compile(
    r"避免|防止|分散|减少|降低|提高|抑制|保护|确保|便于|保证|使得|从而|以便|为了|有助于"
    r"|\b(?:avoids?|prevents?|reduces?|lowers|(?<!the )(?<!a )lower|"
    r"increases?|improves?|protects?|ensures?|so that|helps?)\b",
    re.IGNORECASE,
)
CAUSAL = re.compile(
    r"因为|原因|由于|因此|所以|从而|导致|使得|以便|为了|有助于|"
    r"\b(?:because|since|therefore|consequently|thus|so that|due to|as a result|causes?|leads? to)\b",
    re.IGNORECASE,
)
_HAN = re.compile(r"[\u3400-\u9fff]")
_GLOSS = re.compile(r"[（(][\u3400-\u9fff]{1,24}[）)]")
_DEFINITION = _pattern(
    r"^(?:什么是.{1,42}|.{1,42}是什么|what (?:is|are) (?:a |an |the )?[\w -]{2,60})[?？]$"
)
_DEFINES_SUBJECT = _pattern(
    r"^(?:(?!这|那|它|此|其|该|一)[\u3400-\u9fff]{2,18}是(?:一种|指|一类|一个)"
    r"|(?:a|an|the) [a-z][a-z -]{1,36} (?:is|are|means) )"
)
_JOINS_QUESTION = _pattern(
    r"^(?:[它这那其该]|因此|由于|因为|为了|如果|若|在|用|把|将|先|请|可以|位于|只在|只有|"
    r"建议|推荐|可先|最好|只要|你|您|我|首先|优先|需要|必须|所需|"
    r"(?:they|it|this|that|these|those|you|we|if|when|because|since|so|to|by)\b)"
)
_INDEPENDENT_CLAIM = _pattern(
    r"^(?:[\u3400-\u9fff]{2,16}(?:可以|位于|属于|是|用来|负责|存放|放在|印有|有|每[天周月年日]|使用|采用|能够"
    r"|在(?=[^，。的]{1,15}(?:楼|室|场|厅|馆|街|巷)(?:[。！]|举办|召开|举行)))"
    r"|(?:the|a|an|my|our|your|their|his|her|its) "
    r"(?:(?!(?:a|an|the|from|of|for|to|on|in|over|by|with|under|at|as) )"
    r"[a-z][a-z-]* ){1,4}"
    r"(?:is|are|was|were|has|holds|can|(?:should|must|will|may) be|"
    r"[a-z]{3,}(?<!s)s|open|close|contain|include) [a-z0-9]"
    r"|[a-z-]+ [0-9]+ [a-z-]+s )"
)
_MECHANISM = _pattern(
    r"使(?!用|者)|通过|依靠|带来|改变|形成|转化|反射|吸收|阻挡|分散|"
    r"\b(?:generates?|transforms?|converts?|creates?|spreads?|absorbs?|reflects?|"
    r"blocks?|transmits?|deflects?|changes?|transfers?)\b"
)
_FOCUSED = _pattern(
    r"什么|如何|怎么|为什么|为何|怎样|作用|哪里|哪个|哪一|用途|何时|"
    r"\b(?:where|when|why|what|which|how|who)\b"
)
_SUFFIX = re.compile(r"(?<=[a-z]{5})(?:ive|ing|ed|ors?|ers?)$")
_NOUN = _pattern(r"\b(?:the|a|an|my|your|our|their|each) ([a-z][a-z-]+) ([a-z][a-z-]+)\b")
_SCOPED_NOUN = _pattern(
    r"\b(?:to|for|among|about|on|in|under) ([a-z][a-z-]+) ([a-z][a-z-]+)"
    r"(?=[,.?!]|$| (?:at|in|for|on|with|is|are)\b)"
)
_TOPIC = re.compile(
    r"^(?:请问|[将把对])?([\u3400-\u9fff]{2,14}?)(?=如何|怎样|怎么|什么|何时|有|是|能否|"
    r"应|要|放在|在哪|可以|为什么|为何|时|多久|应该|需要)"
)
_DISCARD = _pattern(
    r"(?:\b(?:instead of|rather than|apart from|excluding)|[,;] (?:but )?not) "
    r"(?:the |an? )?([a-z-]+(?: [a-z-]+){0,2})[?.,!]|"
    r"(?:不是|不再(?:说|问|用)|不讨论|不考虑)([\u3400-\u9fff]{2,12})(?=[，。？,])|"
    r"[，,]([\u3400-\u9fff]{2,12}?)(?:先|暂时?)?(?:不算|除外|不看|不考虑|不讨论)(?=[，。？,])"
)
_DESTINATION = r"(?:(?:走|移|转|搬|连|切换|行驶|去)?(?:到|至)|(?:前|通|运|驶|移|开|飞)往)"
_FLOW = _pattern(
    r"\bfrom (?:the )?([a-z0-9-]+(?: [a-z0-9-]+){0,2}) to "
    r"(?:the )?([a-z0-9-]+(?: [a-z0-9-]+){0,2}?)(?=[?.,!]|$| (?:in|at|with|during|for|by|on)\b)"
    r"|(?:从|由)([\u3400-\u9fffa-z0-9]{1,12}?)"
    + _DESTINATION
    + r"([\u3400-\u9fffa-z0-9]{1,12}?)(?=[，。？,]|时[，,要可应需]|$)"
    r"|([a-z0-9]+|[\u3400-\u9fff])\s*(?:→|->)\s*([a-z0-9]+|[\u3400-\u9fff])"
)
_WHY = _pattern(
    r"为什么|为何|作用|用途|用来做什么|"
    r"\b(?:why|what (?:causes|makes)|purpose|function of|used for|use of|what (?:do|does) .{2,70} do)\b"
)
_METHOD = _pattern(r"如何|怎样|怎么|^how (?:do|does|can|should|is|are|to|would)\b")
_TASK = _pattern(r"\b(?:should|must|could|can|would) (?:i|you|we)\b")
_ACTION_OBJECT = re.compile(
    r"(?:需要|应当|应该|何时|如何|怎样|怎么)([\u3400-\u9fff]{2})([\u3400-\u9fff]{2,8})[？?]$"
)
_TAP = re.compile(
    r"(?:请|先)?(?:点击|单击|双击|点按|轻点|按下|选择)([\u3400-\u9fff]{2,8}?)"
    r"(?:页面?|界面|窗口)(?:顶部|底部|左侧|右侧|上|中|内)?的"
    r"([\u3400-\u9fff]{2,8})(?:按钮|图标|选项|菜单项)[。！]?"
)
_CLICK = _pattern(
    r"(?:please )?(?:click|tap|press|select) (?:the )?([a-z-]{2,24}) (?:button|icon|option) "
    r"(?:(?:at the (?:top|bottom) of|on|in) the )([a-z-]+(?: [a-z-]+){0,2}) (?:page|screen|window)[.!]?"
)
_DIRECT_NOUN = re.compile(
    r"^(?![零一二三四五六七八九十两]|以后|之后|之前|完成|成功|失败)"
    r"[\u3400-\u9fff]{2,4}?(?=[。！]?$|并|然后|再进行)"
)
_PREDICATE_QUESTION = _pattern(
    r"^(?:what|which|who)(?: [a-z-]+){0,2} ([a-z-]{3,}s) the ([a-z-]+(?: [a-z-]+){0,2})\?$"
)
_PREDICATE_STATEMENT = _pattern(
    r"^(?:(?:an?|the) )?(?:[a-z-]+ ){1,3}([a-z-]{3,}s) the ([a-z-]+(?: [a-z-]+){0,2})[.!]?$"
)
_CLAUSE = re.compile(r"^(?:用来|先|是|应|要|需要|能|将|在|会|可以|[，,])")
_INTERACTION = _pattern(
    r"^(?:a|an) (?:[a-z-]+ ){1,3}(?!(?:has|is|weighs|costs) )"
    r"[a-z-]{3,}(?<!s)s (?:when|as|if|the [a-z-]+ of)\b"
    r"|^[\u3400-\u9fff]{2,8}时(?:就|便|可|能)"
)
_DIRECT_OBJECT = _pattern(
    r"\b(?:do|can|should|would|must|could) (?:i|you|we) ([a-z-]{3,}) "
    r"(?:the|my|our|your) ([a-z-]+(?: [a-z-]+){0,2})\?$"
)
_OBJECT_SLOT = _pattern(
    r"\b(?:do|did|can|should|could|must|would|will) "
    r"(?:the )?([a-z-]+) ([a-z-]{3,}) (?:a|an|the|our|their|your|my) "
    r"([a-z-]+(?: [a-z-]+){0,3})[?]$"
)
_WORD = _pattern(r"[a-z]+(?:-[a-z]+)*|[.,;!?]")
_DETERMINER = _pattern(r"an?|the|one|some|this|that|each|my|our|their|your|its|these|those")
_IMPERATIVE = _pattern(
    r"^(?:please |you (?:should|can|must) )?([a-z-]{3,}) "
    r"(?:the |an? |your |my |our )?([a-z-]+(?: [a-z-]+){0,2})"
    r"(?= (?:with|before|after|in|on|at|using|by|from|for|to|under) |[.!]|$)"
)
_PRONOUN = _pattern(r"^(?:it|this|that|them|these|those|one|both|each|either)\b|^[其这它该那]")
_PROCEDURE = _pattern(
    r"^(?:先|按(?!下)|依|沿|对|在|通过|利用)|然后|再|并|[，,\n]|后(?:再|将|用|可)|"
    r"\b(?:using|with|through|then|by|into|from|along|until|before|after|together|on|off)\b"
)


def _reversed(question: str, answer: str) -> bool:
    """Compare complete, ordered endpoints. Ignore a passage that covers both ways."""
    routes = list(_FLOW.finditer(question.casefold()))
    if len(routes) != 1:
        return False
    path = routes[0]
    start, end = (x for x in path.groups() if x)
    if start == end:
        return False
    answer = answer.casefold()
    if path[1]:
        answer = re.sub(
            r"(\bfrom (?:the )?[a-z0-9-]+(?: [a-z0-9-]+){0,2}), [a-z-]+ to ", r"\1 to ", answer
        )
        body = " " + re.sub(r"[^a-z0-9-]+", " ", answer) + " "
        body = body.replace(" from the ", " from ").replace(" to the ", " to ")
        template = " from {} to {} "
    elif path[3]:
        # Verbs following the destination may abut it without any separator.
        # Bound each endpoint by the independently delimited opposite origin.
        for route in _FLOW.finditer(answer):
            if (
                route[3]
                and min(len(start), len(route[3])) >= 2
                and end.startswith(route[3])
                and route[4].startswith(start)
                and route[3] != start
            ):
                end = route[3]
                break
        body = re.sub(_DESTINATION, "到", answer.replace("由", "从"))
        template = "从{}到{}"
    else:
        body = re.sub(r"\s*(?:→|->)\s*", "→", answer)
        template = "{}→{}"
    return template.format(end, start) in body and template.format(start, end) not in body


def _named_pairs(value: str) -> set[tuple[str, str]]:
    return {
        (a, b)
        for cue in (_NOUN, _SCOPED_NOUN)
        for a, b in cue.findall(value.casefold())
        if not _FUNCTION.fullmatch(a) and not _FUNCTION.fullmatch(b)
    }


def _retains_pair(text: str, modifier: str, head: str) -> bool:
    """A modifier may survive as a possessive or as a postposed complement."""
    return (
        f"{modifier} {head}" in text
        or f"{modifier}'s {head}" in text
        or f"{modifier}’s {head}" in text
        or any(f"{head} of {article}{modifier}" in text for article in ("", "the ", "a ", "an "))
    )


def _same_modifier(a: str, b: str) -> bool:
    base, longer = sorted((a, b), key=len)
    return (
        longer == base
        or len(base) >= 3
        and longer in {base + "er", base + "est", base.rstrip("e") + "er", base.rstrip("e") + "est"}
    )


def _same_head(a: str, b: str) -> bool:
    short, long = sorted((a, b), key=len)
    return (
        a == b
        or len(short) >= 3
        and long == short + "s"
        or bool(inflected_matches(frozenset((a,)), frozenset((b,))))
    )


def _new_target(question: str, answer: str) -> bool:
    """Compare the last noun in the same actor-action frame, allowing inflection."""
    asked = _OBJECT_SLOT.search(question.casefold())
    if not asked:
        return False
    actor, action, obj = asked.groups()
    phrase = obj.split()
    if any(_FUNCTION.fullmatch(t) or _WEAK.fullmatch(t) for t in phrase):
        return False
    words = _WORD.findall(answer.casefold())
    if action not in words or any(_same_head(phrase[-1], word) for word in words):
        return False
    start = words.index(action)
    if not start or actor not in words[:start]:
        return False
    for term in words[start + 1 : start + 4]:
        if _DETERMINER.fullmatch(term):
            continue
        return bool(term.isalpha() and not _FUNCTION.fullmatch(term) and not _PRONOUN.fullmatch(term))
    return False


def _substituted_noun(name: str, answer: str, predicate: str = "") -> bool:
    length = len(name)
    common = min(2, length - 1)
    if not 2 <= length < len(answer) or name in answer or _PRONOUN.match(name):
        return False
    other = answer[:length]
    return bool(
        re.fullmatch(r"[\u3400-\u9fff]+", other)
        and name[-common:] == other[-common:]
        and name.find("的") == other.find("的")
        and (
            _CLAUSE.match(answer[length:])
            or length >= 3
            and "的" not in name
            or len(predicate) >= 2
            and predicate[:2] == answer[length : length + 2]
        )
    )


def _control_matches(question: str, answer: str) -> bool | None:
    """Read a button's label separately from the verb used to press it."""
    if (button := _TAP.fullmatch(answer)) and (asked := _ACTION_OBJECT.search(question)):
        if (
            _METHOD.search(question)
            and not asked[1].startswith("在")
            and asked[2][-2:] == button[1][-2:]
        ):
            return asked[1] == button[2] and asked[2].endswith(button[1])
    elif (button := _CLICK.fullmatch(answer)) and (asked := _DIRECT_OBJECT.search(question)):
        page, obj = button[2].casefold(), asked[2].casefold()
        if obj.split()[-1] == page.split()[-1]:
            return asked[1].casefold() == button[1].casefold() and (
                obj == page or obj.endswith(" " + page)
            )
    return None


def _control_setting(question: str, conditions: Sequence[str], exceptions: Sequence[str]) -> bool:
    action = _ACTION_OBJECT.search(question)
    if not action or exceptions or not 1 <= len(conditions) <= 2:
        return False
    matched = False
    for item in conditions:
        limit = re.fullmatch(r"(?:仅|只)适用于([\u3400-\u9fff]{2,16})[。！]?", item)
        if not limit:
            return False
        if re.match(rf"^(?:在)?{limit[1]}(?:下|时|中)?[，,](?:如何|怎样|怎么)", question):
            matched = True
        elif limit[1] != action[2]:
            return False
    return matched


def _changed_object(question: str, answer: str) -> Alignment | None:
    """A shared noun or verb cannot identify a different, explicitly named object."""
    for group in _DISCARD.finditer(question):
        excluded = next(x for x in group.groups() if x)
        if excluded.casefold() in _DISCARD.sub(" ", answer.casefold()):
            return "mismatch"
    if _HAN.search(question):
        reply = re.sub(r"^(?:请|应|先)?[将把对]", "", answer)
        target = _ACTION_OBJECT.search(question)
        if target and target[2].startswith(("哪", "谁", "什", "几", "多", "何")):
            target = None
        topic = _TOPIC.match(question)
        if target and target[1] in reply:
            action, noun = target.groups()
            before, _, after = reply.partition(action)
            if (
                len(noun) == 2
                and noun not in reply
                and (
                    _DIRECT_NOUN.match(after)
                    or re.match(r"^(?:请|应|先)?[将把][\u3400-\u9fff]{2}(?:沿|用|向|在|按|从)", answer)
                )
                and not _PRONOUN.match(after)
            ):
                return "mismatch"
            if (
                topic
                and topic[1] not in reply
                and before.startswith("给")
                and len(before) == len(topic[1]) + 1
                and not _PRONOUN.match(before[1:])
            ):
                return "mismatch"
        if (
            topic
            and question[topic.end() :].startswith(("如何", "怎样", "怎么"))
            and (stated := _TOPIC.match(reply))
            and reply[stated.end() :].startswith(("需要", "可以", "应该"))
            and not set(topic[1]) & set(stated[1])
            and not _PRONOUN.match(stated[1])
            and not _shares_content(question, reply)
        ):
            return "unlinked"
        if (
            topic
            and _substituted_noun(topic[1], reply, question[topic.end() :])
            or target
            and target[1] in reply
            and _substituted_noun(target[2], reply)
            and _control_matches(question, answer) is not True
        ):
            return "unlinked"
        return None
    if (
        (asked_action := _DIRECT_OBJECT.search(question))
        and (action := _IMPERATIVE.match(answer))
        and action[1].casefold() == asked_action[1].casefold()
        and not _WEAK.match(asked_action[2])
        and not _PRONOUN.match(action[2])
        and not _shares_content(asked_action[2], action[2])
    ):
        return "mismatch"
    if _new_target(question, answer):
        return "mismatch"
    if (
        (request := _PREDICATE_QUESTION.fullmatch(question))
        and (claim := _PREDICATE_STATEMENT.fullmatch(answer))
        and request[2].casefold() == claim[2].casefold()
        and not _same_head(request[1].casefold(), claim[1].casefold())
    ):
        # A shared object is insufficient when the action itself may have changed.
        return "unlinked"
    asked, cited = _named_pairs(question), _named_pairs(answer)
    folded = answer.casefold()
    if any(
        not _retains_pair(folded, modifier, head)
        and (
            _same_head(head, other_head)
            and not _same_modifier(modifier, other)
            or modifier == other
            and modifier.endswith(("ed", "ing"))
            and not _same_head(head, other_head)
        )
        for modifier, head in asked
        for other, other_head in cited
    ):
        return "unlinked"
    return None


def _shares_content(question: str, answer: str) -> bool:
    """Ignore shared labels, timing words and bare counts when matching content."""
    q, a = features(_WEAK.sub(" ", question)), features(_WEAK.sub(" ", answer))
    left = frozenset(word for word in q.words if len(word) > 1)
    right = frozenset(word for word in a.words if len(word) > 1)
    if left & right or q.concepts & a.concepts or inflected_matches(left, right):
        return True
    stems = {_SUFFIX.sub("", word) for word in left if word.isascii()}
    return any(_SUFFIX.sub("", word) in stems for word in right if word.isascii()) or any(
        term.isascii()
        and len(term) >= 6
        and any(len(head) >= 4 and term.endswith(head) for head in right)
        for term in left
    )


# Only explicit requests for one property qualify. "Why is the sky blue?"
# asks for an explanation, not for a colour. A reply need not echo a noun.
_ASK = {
    "color": _pattern(r"什么颜色|哪种颜色|颜色是|\b(?:what|which) colou?r\b"),
    "shape": _pattern(r"什么形状|形状是|\b(?:what|which) shape\b"),
    "material": _pattern(
        r"(?:什么|哪种)(?:材料|材质)|(?:材质|材料)是|\b(?:made (?:of|from)|(?:what|which) material)\b"
    ),
    "length": _pattern(
        r"(?:长度|直径|高度|宽度)(?:是|为|有|多少)|多(?:宽|高|远)|"
        r"\b(?:how (?:wide|tall|far)|(?:height|diameter|length|width) of)\b"
    ),
    "duration": _pattern(r"多久|多长时间|时长|\b(?:duration|how long (?:will|does|did|should|can))\b"),
    "time": _pattern(r"何时|什么时候|几点|\bwhen\b"),
    "place": _pattern(r"哪(?:里|儿|一?[张本栏页侧处格段面])|什么位置|\bwhere\b"),
    "person": _pattern(r"谁|\bwho\b"),
}
_NUMBER = (
    r"(?:[\d零一二三四五六七八九十百千万两]+|\b(?:one|two|three|four|five|six|seven|eight|"
    r"nine|ten|eleven|twelve|(?:thir|four|fif|six|seven|eigh|nine)teen|"
    r"(?:twen|thir|for|fif|six|seven|eigh|nine)ty)\b)\s*"
)
_MEASURE = _pattern(_NUMBER + r"(?:[a-z][a-z-]{1,20}s\b|[\u3400-\u9fff]{1,3}(?=[，。！？]|$))")
_CIRCUMSTANCE = _pattern(
    r"^[\u3400-\u9fff]{2,24}(?:时|后)(?:应|要|需|须|必须|请|记得|得|要先)"
    r"|\b(?:in|on|at|near|above|below|inside|outside|under|behind|beside) "
    r"(?:the|an?|their|our|your) (?:[a-z-]+ ){0,3}[a-z-]+[.!]?$"
)
_STATES = {
    "color": _pattern(
        r"颜色|色调|[红橙黄绿蓝紫黑白青灰褐粉银金]色(?=的?[，。！、]|$)|"
        r"\bcolou?r\b|\b(?:red|yellow|green|blue|pink|purple|black|white|grey|gray|brown|orange)\b"
        r"(?=[,.!?]|$| (?:with|and|or)\b)"
    ),
    "shape": _pattern(r"形状|[方圆角边锥柱]形|\b(?:shape|round|square|oval|rectangular|triangular)\b"),
    "material": _pattern(r"材质|用.{1,30}制成|\b(?:made (?:of|from)|material)\b"),
    "weight": _pattern(
        r"重量|重达|千克|公斤|\b(?:weighs?|weight (?:is|of)|kilograms?|kilos?|pounds?)\b"
    ),
    "length": _pattern(
        _NUMBER
        + r"(?:[毫厘千公]米|米|公里|(?:(?:kilo|centi|milli)?met(?:res?|ers?)|miles?|feet|inches?)\b)"
        + r"|\b(?:feet|metres?|meters?|inches?) (?:long|tall|wide)\b"
    ),
    "duration": _pattern(
        _NUMBER + r"(?:秒|分钟|小时|天|周|(?:seconds?|minutes?|hours?|days?|weeks?)\b)"
    ),
    "time": _pattern(
        r"每[天周日月年]|上午|下午|早上|傍晚|中午|点钟|\d{1,2}:\d{2}|"
        r"\b(?:at noon|midnight|morning|afternoon|evening|night|every|daily|weekly)\b|"
        r"\b(?:year|month|week|day|tomorrow|noon|midday|sunrise|sunset|"
        r"(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b|"
        r"\b\d{1,2}\s*(?:am|pm|o'clock)\b"
    ),
    "place": _pattern(
        r"(?:位于|放在|存放|在.{1,15}(?:楼|层|室|场|厅|馆|街|巷|[上下里]面?[。！]))|"
        r"^(?:near|in|on|at|by|inside|outside|under|above|behind|below)\b|"
        r"\b(?:attached|connected|fastened) to (?:the|a|an)\b|"
        r"\b(?:located|kept|stored|placed|held|is|are) (?:in|on|at|under|inside|beside|behind|past|outside)\b"
    ),
    "direction": _pattern(r"朝[内外上下左右]|\b(?:inwards?|outwards?|clockwise|counterclockwise)\b"),
}
_INDIRECT = _pattern(
    r"为什么|如何|怎么办|取决于|根据|如果|若|仅当|当.+时|"
    r"\b(?:why|because|depends? on|if|unless|provided|only when|by using)\b"
)
_DESCRIPTION = _pattern(
    r"是|为|呈|涂|制成|[色形]的?[。！]?$|"
    r"\b(?:is|are|looks?|seems?|weighs?|measures?|made|has|have)\b"
)


_MOVEMENT = _pattern(
    r"^([\u3400-\u9fff]{2,10}?)(?:会|应)?(?:如何|怎样|怎么)(?:移动|变化|运动)[？?]$"
    r"|^how (?:does|will|did|would) (?:the )?([a-z-]+(?: [a-z-]+){0,2}) (?:move|change|respond)\?$"
)
_DISPLACEMENT = _pattern(
    r"(?:[上下左右前后](?:升|降|移|行|进|退)|向[上下前后左右东西南北](?:移|移动|行进))"
    r"|\b(?:moves?|rises?|falls?|shifts?|drops?)(?: (?:by|up|down|back|forward|left|right))?\b"
)


def _motion(question: str, answer: str) -> bool:
    """A displacement can answer a movement question. A size alone cannot."""
    asked = _MOVEMENT.fullmatch(question)
    if not asked:
        return False
    actor = (asked[1] or asked[2]).casefold()
    claim = answer.casefold().removeprefix("the ")
    return claim.startswith(actor) and bool(_DISPLACEMENT.match(claim[len(actor) :].lstrip()))


def _wrong_property(question: str, answer: str, explains: bool) -> bool:
    """A positive incompatible cue is required. An unknown answer type is not an error."""
    if _INDIRECT.search(answer):
        return False
    focus = question_focus(question)
    requested = {name for name, pattern in _ASK.items() if pattern.search(focus)}
    if len(requested) > 1:
        return False
    stated = {name for name, pattern in _STATES.items() if pattern.search(answer)}
    # The target of a measured property matters more than a number elsewhere
    # in the same reply. An unlabelled value alone is insufficient evidence.
    if (
        requested & {"duration", "material", "length"}
        and not requested & stated
        and _MEASURE.search(answer)
        and "time" not in stated
        and not CAUSAL.search(answer)
    ):
        return True
    if (
        requested
        and not stated
        and next(iter(requested)) in {"shape", "color"}
        and re.search(r"\b[a-z-]{3,}s (?:the|a|an)\b", answer, re.IGNORECASE)
        and _INDEPENDENT_CLAIM.match(answer)
    ):
        return True
    if len(stated) != 1:
        return False
    given = stated.pop()
    if given == "length" and _motion(question, answer):
        return False
    if not requested:
        # A bare description of appearance or size does not by itself
        # explain an action or show how to perform a task.
        return bool(
            not explains
            and not _STATES[given].search(question)
            and (given not in {"shape", "color", "material"} or _DESCRIPTION.search(answer))
            and (
                _WHY.search(question)
                and given in {"place", "length", "color", "weight", "shape", "material"}
                or (_METHOD.search(question) or _TASK.search(question))
                and (
                    given in {"length", "weight", "color", "shape", "material"}
                    or given == "place"
                    and _DESCRIPTION.search(answer)
                )
            )
            and not _PROCEDURE.match(answer)
        )
    wanted = requested.pop()
    if wanted == given or _INDIRECT.search(question):
        return False
    if wanted == "person":
        return given in {"color", "weight", "material", "shape"} and bool(
            _INDEPENDENT_CLAIM.match(answer)
        )
    if wanted in {"duration", "time"} and given in {"time", "duration"}:
        return False
    return bool(
        _INDEPENDENT_CLAIM.match(answer)
        or _JOINS_QUESTION.match(answer)
        or given == "length"
        or wanted in {"shape", "color", "material"}
        and given in {"shape", "color", "material", "place"}
    )


def direct_attribute(question: str) -> bool:
    """Asking for a property need not be a lesson about a process."""
    if _INDIRECT.search(question) or _METHOD.search(question) or _WHY.search(question):
        return False
    return any(_ASK[k].search(question) for k in ("color", "shape", "material", "length", "duration"))


def compact_explanation(question: str, answer: str) -> bool:
    """Allow a terse Han statement only with a substantive cue from the request."""
    if len(_HAN.findall(answer)) < 4:
        return False
    if _WHY.search(question) and (CAUSAL.search(answer) or PURPOSE.search(answer)):
        return True
    if not _METHOD.search(question):
        return False
    asked = set(_HAN.findall(_WEAK.sub("", question)))
    given = set(_HAN.findall(_WEAK.sub("", answer)))
    return (
        len(asked & given) >= 2
        and bool(given - asked)
        and (_shares_content(question, answer) or bool(_PROCEDURE.search(answer)))
    )


def _missing_target(question: str, answer: str) -> bool:
    """A second, unattributed instruction alone cannot explain a different task."""
    if _PROCEDURE.search(answer) or _PRONOUN.match(answer):
        return False
    if (
        _METHOD.search(question)
        and _DIRECT_OBJECT.search(question)
        and (instruction := _IMPERATIVE.fullmatch(answer.rstrip(".!")))
        and not _PRONOUN.match(instruction[2])
    ):
        return True
    if (
        (task := _ACTION_OBJECT.fullmatch(question))
        and not _WEAK.search(task[1])
        and (len(task[2]) == 2 or answer.startswith(("把", "将")))
    ):
        return not set(task[2]) & set(answer)
    return False


_UNLINKED_SUBJECT = _pattern(
    r"^(?:(?:[a-z-]+|\d+) )??[a-z-]{3,}(?<!s)s (?P<verb>[a-z-]{3,}) "
    r"(?:[a-z0-9-]+ ){1,6}[a-z0-9-]+[.!]?$"
)
_DESCRIPTION_ONLY = _pattern(
    r"\b(?:is|are|was|were) [a-z-]{3,}ing (?:for|at|in|on) "
    r"|(?:由|用)[\u3400-\u9fff]{2,10}(?:标出|表示|标记|标明)"
)
_SCOPE_STATEMENT = _pattern(
    r"^(?:(?:this|that|it)(?: (?:rule|method|procedure|approach))? "
    r"(?:applies|holds|works|is valid) only (?:for|to|in|under|on|when|if|with) [^,;.!?]+[.!]?"
    r"|(?:这|这条|此|该|上述)(?:规则|方法|步骤|做法|结论)?(?:仅|只)适用于[^，。！？；]+[。！]?)$"
)
_TRANSLATION = _pattern(
    r"译成|翻译|怎么说|怎么称呼|怎么表达|\b(?:translate|translation|term for|word for|say in)\b"
)
_NOUN_REPLY = _pattern(r"^(?:a|an|the) (?:[a-z-]+ ){0,4}[a-z-]+[.!]?$")


def _different_scripts(question: str, answer: str) -> bool:
    return bool(_HAN.search(_GLOSS.sub("", question))) != bool(_HAN.search(_GLOSS.sub("", answer)))


def _common_name(question: str, answer: str) -> bool:
    left = features(_WEAK.sub(" ", question)).words
    right = features(_WEAK.sub(" ", answer)).words
    return any(
        w.isascii() and w.isalpha() and len(w) >= 3 and not _FUNCTION.fullmatch(w) for w in left & right
    )


def _implicit_reply(question: str, answer: str, reason: bool, mechanism: bool) -> EvidenceFit:
    """Partial support keeps a reference without teaching a guess as a fact."""
    if _DEFINITION.fullmatch(question) and (
        _DEFINES_SUBJECT.match(answer)
        or re.match(r"^what is an? ", question, re.IGNORECASE)
        and _INDEPENDENT_CLAIM.match(answer)
    ):
        return EvidenceFit("mismatch", "object")
    if _missing_target(question, answer):
        return EvidenceFit("unlinked", "unlinked")
    # A detached goal clause names a possible outcome, without necessarily
    # attributing that outcome to the process in the question.
    if (
        _WHY.search(question)
        and not mechanism
        and (
            re.match(r"^(?:为了|以便|in order to )", answer, re.IGNORECASE)
            or answer.lower().startswith("to ")
            and not PURPOSE.search(answer[3:])
        )
    ):
        return EvidenceFit("support", "partial")
    if reason or mechanism or not _FOCUSED.search(question):
        return SUPPORTED
    if (_WHY.search(question) or _METHOD.search(question)) and _INTERACTION.match(answer):
        return SUPPORTED
    if _JOINS_QUESTION.match(answer):
        return SUPPORTED
    clause = _UNLINKED_SUBJECT.match(answer)
    if _INDEPENDENT_CLAIM.match(answer) or clause and not _FUNCTION.fullmatch(clause["verb"]):
        return EvidenceFit("unlinked", "unlinked")
    if _HAN.search(answer):
        if len(answer) > 44:
            return EvidenceFit("unlinked", "unlinked")
        if _WHY.search(question) or _METHOD.search(question):
            common = set(_HAN.findall(_WEAK.sub("", question))) & set(_HAN.findall(answer))
            if not common and not _PROCEDURE.search(answer):
                return EvidenceFit("support", "partial")
    elif len(answer.split()) > 14:
        return EvidenceFit("unlinked", "unlinked")
    elif (
        _NOUN_REPLY.fullmatch(answer)
        and not _DEFINITION.fullmatch(question)
        and not _INTERACTION.match(answer)
    ):
        return EvidenceFit("support", "partial")
    return SUPPORTED


_ASKS_MEANING = _pattern(
    r"(?:(?:在[^,，]{1,24}|in [^,，]{1,46})[,，]\s*)?"
    r"(?:(?:什么是|何为).{1,42}|.{1,42}是什么(?:意思)?"
    r"|(?:what (?:is|are)|define) [\w -]{2,58}|what (?:does|do) [\w -]{2,50} mean)[?？。.]?"
)
# A generic definition can describe where something appears. Require the
# report itself to be about use of a label, a lesson or a reading assignment.
_REPORT = _pattern(
    r"[本该这那上下]一?[章节课次]|[这那]个词|一词|提[过到及]|讲义|词表|"
    r"(?:需要|要|应|先)(?:先)?(?:学|掌握|熟悉|理解|了解)|预习|学习|课上|稍后|以后|之后|后续|"
    r"\b(?:the (?:word|term|phrase)|next|later|future|today|this|our|learn|study|understand|"
    r"memorize|cover(?:ed)?|mention(?:ed)?|listed|introduced|printed|will be)\b"
    r"|^(?:[\w'-]+ ){1,4}appears? (?:on|in|at)\b"
)
_DISCUSSION = _pattern(
    r"(?:(?:这里|此处)?(?:还有|另有|补充)(?:一[个条点])?(?:补充)?(?:说明|备注|提示)"
    r"|(?:之后|稍后|以后)(?:再)?(?:详述|展开|补充|说明)"
    r"|(?:后文|稍后|以后|之后)(?:会|将|再)?(?:详细)?(?:介绍|讨论|解释|讲解)[\w -]{1,24}"
    r"|(?:[\w'-]+ ){1,5}(?:is|are) (?:explained|discussed|covered) (?:later|soon)"
    r"|more(?: details)? (?:later|soon)"
    r"|(?:here is )?(?:one more|another|a further) (?:note|remark|point|thing))[。.!！]?"
)


def definition_note(question: str, answer: str) -> Literal["mention", "announcement"] | None:
    """Distinguish a term's meaning from a note about the lesson that mentions it."""
    if not _ASKS_MEANING.fullmatch(question) or re.search(
        r"第.{1,5}[行段章节页]|(?:课文|文章|段落|本章)的|"
        r"\b(?:first|second|last|next|previous|this) (?:word|chapter|page|lesson|line|topic)\b",
        question,
        re.IGNORECASE,
    ):
        return None
    if _DISCUSSION.fullmatch(answer):
        return "announcement"
    if spelling_report(answer):
        return "mention"
    return "mention" if _REPORT.search(answer) and mention_only(answer) else None


_ASK_BACK = re.compile(
    r"^(?:(?:could|can|would|will) you |please )?(?:clarify|tell me) "
    r"(?:whether|if|which|what|how|when|where|who|why)\b"
    r"|^(?:i|we) (?:first )?need to (?:know|confirm|check|clarify) "
    r"(?:whether|if|which|what|how|when|where|who|why)\b"
    r"|^(?:do|did) you mean\b"
    r"|^(?:请(?:你|先)?(?:说明|明确|告诉我)|我(?:还)?需要(?:先)?(?:知道|确认|了解)|你(?:说|指)的是)"
    r"[^。！？；\n]{0,80}(?:你|您|指的是|想要|用的|所说|说的)[^。！？；\n]{0,48}"
    r"(?:哪|什么|怎么|是否|还是|几)",
    re.IGNORECASE,
)
_ECHO = re.compile(
    r"^(?:(?:your )?question(?: is)?|you (?:ask(?:ed)?|said)|(?:你|您)(?:问|说)的是?|(?:你的)?问题是?)"
    r"\s*[:：]?\s*",
    re.IGNORECASE,
)
_INVERTED = re.compile(
    r"^(?:who|what|when|why|where|how|which) (?:do|does|did|can|should|is|are|would|could|will) "
    r"|(?:在哪里|在哪儿|哪一个|哪一种|什么呢|吗|么呢)$",
    re.IGNORECASE,
)
_PLEASANTRY = re.compile(
    r"^(?:(?:that(?:'s| is)|this is|it is) (?:an? )?(?:good|interesting|great) question|"
    r"(?:这|那)是(?:一)?个(?:很)?(?:有趣的|好)问题)[.!。！]?$",
    re.IGNORECASE,
)


def question_reply(question: str, answer: str) -> bool:
    """Separate the speaker's inquiry from an assertion about it."""
    text = answer.strip()
    if not text:
        return False
    # A title previously cut at a question mark can leave only the
    # closing delimiter and a tail. This cannot stand alone as a claim.
    if text[0] in "”’」』》" and text[0] not in question:
        return True
    if text.endswith(("?", "？")) or _ASK_BACK.match(text) or _PLEASANTRY.fullmatch(text):
        return True
    if text[-1] not in ".。！!’”」》" and _INVERTED.search(text):
        return True
    if question and abs(len(question) - len(text)) <= 28:
        quoted = _ECHO.sub("", text).strip("“”‘’「」『』《》\"'")
        return normalized(question) == normalized(quoted)
    return False


def _main_claim(
    question: str, answer: str, domain: Callable[[str], str], *, fixed_setting: bool = False
) -> EvidenceFit:
    """Assess the quoted claim, independently of model approval or learning history."""
    if not answer or max(len(question), len(answer)) > 700:
        return EvidenceFit("unlinked", "unlinked")
    if question_reply(question, answer):
        return EvidenceFit("unlinked", "partial")
    if problem := activity.conflict(question, answer):
        return EvidenceFit("mismatch", problem)
    if _reversed(question, answer):
        return EvidenceFit("mismatch", "direction")
    # A repeated condition can mask an unrelated action. Match quantities
    # in that condition only, never against the result of the operation.
    if (
        (asked := premises.split_setting(question))
        and (given := premises.split_setting(answer))
        and _FOCUSED.search(asked[1])
        and (setting := premises.compare_setting(asked[0], given[0]))
    ):
        if setting != "same":
            return EvidenceFit("mismatch", setting)
        if given[1]:
            question, answer = asked[1], given[1]
    if changed := _changed_object(question, answer):
        return EvidenceFit(changed, "object")
    if _different_scripts(question, answer) and not _common_name(question, answer):
        # An explicit translation can be kept for reading without certifying it.
        return EvidenceFit("support" if _TRANSLATION.search(question) else "unlinked", "language")
    explanation = bool(CAUSAL.search(answer) or PURPOSE.search(answer))
    mechanism = bool(_MECHANISM.search(answer))
    if (
        (_METHOD.search(question) or _WHY.search(question) or _TASK.search(question))
        and _SCOPE_STATEMENT.fullmatch(answer)
        and not (explanation or mechanism)
    ):
        return EvidenceFit("unlinked", "circumstance")
    if not fixed_setting and _wrong_property(question, answer, explanation or mechanism):
        return EvidenceFit("mismatch", "property")
    if (
        _WHY.search(question)
        and not (explanation or mechanism)
        and (
            _DESCRIPTION_ONLY.search(answer)
            or _CIRCUMSTANCE.search(answer)
            and (_HAN.search(answer) or _INDEPENDENT_CLAIM.match(answer))
        )
    ):
        return EvidenceFit("unlinked", "circumstance")
    if _shares_content(question, answer):
        return SUPPORTED
    if not _JOINS_QUESTION.match(answer):
        left, right = domain(question), domain(answer)
        if left != right:
            if "general" not in {left, right} and "computing" in {left, right}:
                return EvidenceFit("mismatch", "object")
            if (
                (left != "general" or right == "computing")
                and _INDEPENDENT_CLAIM.match(answer)
                and mechanism
                and not explanation
            ):
                return EvidenceFit("unlinked", "unlinked")
    return _implicit_reply(question, answer, explanation, mechanism)


def _different_claim(statement: str, question: str, answer: str) -> bool:
    """A declared relation can be evidence against a reply, never proof of a reply."""
    if premises.resumed_topic(statement) is not None or not premises.related_setup(statement, question):
        return False
    decision = premises.contradicted(statement, answer)
    return bool(_changed_object(statement, answer)) if decision is None else decision


def _target_name(question: str) -> str:
    if target := applicability.limit_target(question):
        return target
    if not (_METHOD.search(question) or _TASK.search(question)):
        return ""
    if match := _DIRECT_OBJECT.search(question):
        return match[2].casefold()
    if match := _TOPIC.match(question):
        return match[1]
    if match := _ACTION_OBJECT.search(question):
        return match[2]
    return ""


_ARITHMETIC = _pattern(
    r"相加|相减|乘以|相乘|除以|相除|之和|之积|之比|平方(?!米|千米|厘米|毫米|英尺)|"
    r"立方(?!米|厘米|毫米)|倍数|求和|求导|积分|代入|开方|正比|反比|"
    r"\b(?:divid(?:e|ed|ing)|multipl(?:y|ied|ying))\b.{0,84}\bby\b|"
    r"\b(?:subtract(?:ed|ing)?|add(?:ed|ing)?)\b.{0,84}\b(?:from|to|and|together)\b|"
    r"\b(?:squared|cubed|sum of|ratio of|product of|substitut(?:e|ing)|integrat(?:e|ing))\b|"
    rf"\b(?:equals?|is) (?!{SMALL_COUNT_WORD})[a-z]{{3,}} (?:times|per) (?!per\b|each\b)[a-z]"
)
_SYMBOLIC = _pattern(
    r"[\w)]\s*[×÷*+^]\s*[\w(]|"
    r"[a-zα-ω][²³]|[a-zα-ω]\s*=\s*[a-zα-ω]{2,5}\b|"
    r"=\s*\w+\s*/\s*[\w(]|\d\s*/\s*\d+\s*="
)
_NEGATED_MATH = _pattern(r"并非|不(?:是|等于|能|要|应)|\b(?:not|never|cannot|incorrect)\b")
_STEP_LINK = _pattern(
    r"(?:先|由|根据|从).{2,120}(?:再|然后|代入|从而|可得|得到|推出)|"
    r"\b(?:first|from|start with|begin with|given)\b.{2,120}\b(?:then|next|thus|finally|therefore)\b"
)


_TRANSFORMATION = _pattern(
    r"[,，;；]\s*(?:(?:再|经|通过)?(?:移项|化简|代入|约分|通分|展开)(?:后)?(?:可得|得到|推出|可求得)"
    r"|(?:then )?(?:rearranging|simplifying|substituting|expanding|factoring)(?: the (?:terms|equation))? "
    r"(?:gives|yields|leads to)\b)"
)
_FINAL_EXPRESSION = _pattern(
    r"公式|表达式|算式|最终(?:结果|答案)|\b(?:formula|expression|equation|final (?:answer|result))\b"
)
_MATH_REQUEST_WORDS = _pattern(
    r"推导|表达式|关系|公式|详细|步骤|"
    r"\b(?:formula|equation|derive|expression|step|detail|show|calculate|compute|please)\b"
)
_POSSESSIVE = _pattern(r"\b([a-z-]{3,}) of (?:the |an? )?([a-z-]{3,})\b")
_STATED_PROPERTY = re.compile(r"^([\u3400-\u9fff]{2,10})的([\u3400-\u9fff]{2,4})(?:等于|为|是)")


def _missing_calculation(question: str, answer: str) -> bool:
    """Do not drill a final value as a formula or a lone formula as a worked explanation."""
    request = calculation_request(question)
    if not request:
        return False
    if _NEGATED_MATH.search(answer):
        return True
    expression = _SYMBOLIC.search(answer) or _ARITHMETIC.search(answer)
    sequence = _STEP_LINK.search(answer) or answer.count("=") >= 2
    if transform := _TRANSFORMATION.search(answer):
        initial, result = answer[: transform.start()], answer[transform.end() :]
        # A stated operation on a concrete relation is a step. Promising a
        # final formula does not itself supply the requested expression.
        if _FINAL_EXPRESSION.search(question) and not (
            _ARITHMETIC.search(result) or _SYMBOLIC.search(result)
        ):
            return True
        sequence = sequence or _ARITHMETIC.search(initial) or _SYMBOLIC.search(initial)
    if request == "steps" and not sequence:
        return True
    if not expression and not (request != "formula" and sequence and CAUSAL.search(answer)):
        return True
    # A different object can have the same requested property and its own
    # valid formula. The arithmetic symbols alone do not identify the object.
    ask = _MATH_REQUEST_WORDS.sub(" ", question)
    if (prop := _STATED_PROPERTY.match(answer)) and prop[2] in ask and prop[1] not in ask:
        return True
    if pair := _POSSESSIVE.search(ask.casefold()):
        for stated in _POSSESSIVE.finditer(answer.casefold()):
            if pair[1] == stated[1] and not _same_head(pair[2], stated[2]):
                return True
    return not _shares_content(ask, answer)


def _topic_fit(topic: str, question: str, answer: str, claim: EvidenceFit) -> EvidenceFit:
    caution = premises.topic_caution(topic, question, answer)
    if caution == "object":
        return EvidenceFit("unlinked", "object")
    if caution and not claim.caution:
        return EvidenceFit("support", "partial")
    return claim


def assess(
    question: str,
    answer: str,
    domain: Callable[[str], str],
    *,
    conditions: Sequence[str] = (),
    exceptions: Sequence[str] = (),
) -> EvidenceFit:
    """Use only the supplied quotation and its own qualified evidence."""
    if len(question) <= 700 and (shift := premises.inline_topic(question)):
        local_topic, question = shift
    else:
        local_topic = None
    measure = distribution.assess(question, answer, conditions)
    if measure == "mismatch":
        return EvidenceFit("mismatch", "circumstance")
    claim = _main_claim(question, answer, domain, fixed_setting=measure == "setting")
    if not answer or claim.alignment == "mismatch" or max(len(question), len(answer)) > 700:
        return claim
    if not claim.caution:
        note = definition_note(question, answer)
        if note == "announcement":
            claim = EvidenceFit("unlinked", "partial")
        elif note or _missing_calculation(question, answer):
            claim = EvidenceFit("support", "partial")
    control = _control_matches(question, answer)
    if not claim.caution and control is False:
        claim = EvidenceFit("support", "object")
    if local_topic is not None:
        claim = _topic_fit(local_topic, question, answer, claim)
    if (inline := premises.INLINE_SETUP.fullmatch(question)) and _different_claim(
        inline[1], inline[2], answer
    ):
        return EvidenceFit("mismatch", "circumstance")
    if not (conditions or exceptions):
        return claim
    if premises.incompatible_scope(
        _target_name(question), conditions, exceptions, question=question
    ) or any(item != answer and _different_claim(item, question, answer) for item in conditions):
        return EvidenceFit("mismatch", "circumstance")
    # An omitted or unconfirmed setting cannot justify a new exercise.
    if (
        not claim.caution
        and control
        and (action := _ACTION_OBJECT.search(question))
        and _substituted_noun(action[2], answer)
        and not _control_setting(question, conditions, exceptions)
    ):
        return EvidenceFit("support", "circumstance")
    for item in conditions:
        if (
            item != answer
            and (problem := activity.conflict(question, answer, premise=item))
            and (
                premises.related_setup(item, question)
                or activity.local_condition(item, question)
                or problem == "direction"
                and activity.calls_for_transfer(item, question)
            )
        ):
            return EvidenceFit("mismatch", problem)
        if (topic := premises.resumed_topic(item)) is not None:
            claim = _topic_fit(topic, question, answer, claim)
            continue
        if (
            not claim.caution
            and premises.unconfirmed_manner(item, question, answer)
            and not (CAUSAL.search(answer) or PURPOSE.search(answer) or _MECHANISM.search(answer))
        ):
            return EvidenceFit("support", "partial")
        if subject := premises.named_subject(item, question):
            found = (
                re.search(r"\b" + re.escape(subject) + r"\b", answer.casefold())
                if subject.isascii()
                else subject in answer
            )
            if not found and _INDEPENDENT_CLAIM.match(answer):
                return EvidenceFit("unlinked", "object")
            # A stand-alone exercise would lose what "it" refers to.
            return claim if claim.caution else EvidenceFit("support", "partial")
    return claim
