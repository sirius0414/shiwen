"""Compare a quoted claim to its own settings, limits and relevant setup."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from ..retrieval.terms import features, inflected_matches
from .applicability import contradicts_limits, excluded_scope, shared_setting
from .quantities import SMALL_COUNT_WORD, assertion_frame, negated, ordered_quantities, small_count


def _pattern(text: str) -> re.Pattern[str]:
    return re.compile(text, re.IGNORECASE)


WEAK = _pattern(
    r"\b(?:and|also|that|this|these|those|which|what|where|how|who|when|why|we|they|you|"
    r"our|your|before|after|with|without|then|for|must|should|can|could|would|will|was|were|"
    r"first|second|third|one|two|three|four|five|six|seven|eight|nine|ten|only|instead|"
    r"same|other|using|use)\b|[\d零一二三四五六七八九十百千万两]+(?:次|个|天|秒|分钟|年)?|"
    r"如何|何时|为什么|怎么|应该|可以|什么时候|什么|需要|有何|怎么样|怎样|哪些|哪一|"
    r"适用|使用|作用|条件|例外|如下|如果|然后|请问|之前|之后|的是"
)
FUNCTION = _pattern(
    r"and|or|on|of|to|in|by|after|as|is|are|was|were|what|which|if|will|should|can|may|must|"
    r"does|did|do|for|with|than|has|have|not|then|instead|this|that|use|over|before|above|under|"
    r"the|an|their|each|your|my|our|among|about|other|these|from|at|its|off|up|around|through|"
    r"across|toward|onto|into|without|along|out|down|next|near|throughout|outside"
)
_PREMISE = _pattern(
    r"^(?:(?:(?:only )?(?:after|before|if|when|under|during|for|in|at|given|once|unless)\b|"
    r"(?:如果|若|仅当|当|在|只要|一旦))[^?？,，;；]{1,120}|[^?？,，;；]{2,80}[时前后])$"
)
_AFTER = _pattern(r"\b(?:after|before) \d[\d.]* [a-z]{1,16}(?=[.?!]?$)")
_NUMBERED = _pattern(
    r"^(?:(?:in|for|at|on) )?([a-z][a-z-]{2,} \d{1,6})\b|^(第\s*\d{1,6}\s*[\u3400-\u9fff])"
)
_CLAUSE_BREAK = re.compile(r"[，,](?!\d{3}(?:\D|$))\s*")
_TIME_POSITION = _pattern(r"^(?:before|after)\b|[前后]$")


def split_setting(text: str) -> tuple[str, str] | None:
    """Separate the setting for comparison only. Keep the original evidence intact."""
    if not ("," in text or "，" in text or any(c.isdigit() for c in text)):
        return None
    if mark := _CLAUSE_BREAK.search(text):
        opening, claim = text[: mark.start()].strip(), text[mark.end() :]
        if claim and _PREMISE.fullmatch(opening):
            return opening, claim
    if end := _AFTER.search(text):
        return end[0], text[: end.start()].rstrip() + text[end.end() :]
    if label := _NUMBERED.match(text):
        return label[1] or label[2], text[label.end() :].lstrip(" ,，")
    return None


def compare_setting(first: str, second: str) -> Literal["same", "circumstance", "direction"] | None:
    """Compare values in matching slots. No result means the roles are ambiguous."""
    left, right = first.casefold(), second.casefold()
    if left == right:
        return "same"
    # A numbered heading may appear with a preposition only in the prompt.
    if (a := _NUMBERED.fullmatch(left)) and (b := _NUMBERED.fullmatch(right)):
        left, right = a[1] or a[2], b[1] or b[2]
    if assertion_frame(left) == assertion_frame(right):
        if ordered_quantities(left) != ordered_quantities(right) or negated(left) != negated(right):
            return "circumstance"
        return "same"
    if (
        _TIME_POSITION.search(left)
        and _TIME_POSITION.search(right)
        and _TIME_POSITION.sub("", left) == _TIME_POSITION.sub("", right)
    ):
        return "direction"
    return None


# Restrict categorical checks to self-contained statements that explicitly
# select or exclude a target. A reason or a time limit is not a replacement.
_ONLY_TARGET = _pattern(
    r"^(?:(?:仅|只)(?:适用于|限于?|用于|对)|"
    r"(?:(?:this|it|the [a-z-]+) )?(?:only (?:applies to|works for|for|at|in|on|during|when)|"
    r"(?:applies|works|valid) only (?:for|to|on)) (?:the )?)"
    r"([\u3400-\u9fff]{2,16}|[a-z-]{1,32}(?: [a-z-]{1,32}){0,5})[。.!！]?$"
)
_CITED = _pattern(
    r"规定|注明|要求|说明|写着|只[能许应用]|不(?:再|能|可|得)|应当|不可|[0-9]|"
    r"[一二三四五六七八九十]+(?:个|件|只|本|次|种|份|张|组)|"
    r"\b(?:states?|says?|asks?|reads?|lists?|specif(?:y|ies)|requires?|only|not|no|never|"
    r"each|per|with|without)\b"
)
_COUNTED = re.compile(
    r"(?<=[\u3400-\u9fff])(?:\d{1,3}|[一二三四五六七八九十两]+)(?:个|件|只|本|张|份)(?=[\u3400-\u9fff])"
)
_COUNTED_NAME = _pattern(
    rf"({SMALL_COUNT_WORD}) (?!hundred\b|thousand\b|million\b)"
    r"([a-z-]{2,32}(?: [a-z-]{2,32}){1,2}?)(?=[.,;!?]|$| (?:on|in|at|for|and|or)\b)"
    r"|(?<![第负零一二三四五六七八九十百千万两\d])([一二三四五六七八九十两]{1,3})"
    r"[枚把袋颗台支盒片辆根卷套块幅条瓶枝张只件个]"
    r"([\u3400-\u9fff]{3,8})(?=[，。；！？]|$)"
)
INLINE_SETUP = _pattern(
    r"^([^。\n?!]{1,160}[.。][‘’”'」』\"])\s*((?:how|what|which|why|where|when|who)\b.+|"
    r"[^？!。]{1,132}[？?])$"
)
_PICK = _pattern(
    r"\b(?:use|choose|select|apply) (?:the |an? )?([a-z-]{2,32})(?=[.?!，。’”]|\s+(?:for|on|to)\b|$)"
    r"|(?:选用|选择|使用|采用)([\u3400-\u9fff]{2,8})(?=[，。？！’”]|$)"
)


_PRONOUN_QUESTION = _pattern(
    r"^(?:(?:why|how|where|when|what) (?:does|is|can|will|would|has|did) it\b"
    r"|(?:why|how|what) (?:is|are|do) its\b|它(?:的|为何|为什么|怎么|如何|有|会|能))"
)
_NAMED_SUBJECT = _pattern(
    r"^(?:the|this|that) [a-z-]+(?: [a-z-]+){0,2} is (?:a|an) ([a-z-]+(?: [a-z-]+){0,2})[.]?$"
    r"|^[\u3400-\u9fff]{2,12}是(?:一[只个种根条台枚颗本支艘辆座件架])?([\u3400-\u9fff]{2,10})[。]?$"
)
_AMBIGUOUS = _pattern(
    r"[和或及与、]|还有|不|其他|可能|以前|上述|"
    r"\b(?:or|and|nor|with|of|from|for|in|on|not|other|another|but|also|maybe|possibly|"
    r"former|latter|previous)\b"
)
_PER_UNIT = _pattern(r"\b(?:per|(?:in|for) each) ([a-z][a-z-]{2,30})[?]?$")


_RESUMED_TOPIC = _pattern(
    r"(?:(?:说回|回到|继续聊|再说说?|改聊|换成|关于)([\u3400-\u9fffA-Za-z0-9 ]{2,36})[。.]"
    r"|(?:back to|returning to|getting back to|switching to|turning to|now to|(?:now )?about|regarding) "
    r"((?:[a-z0-9'-]+ ){0,7}[a-z0-9'-]{2,36})\."
    r"|(?:changing the subject|new topic)\.|(?:换个话题|换一个话题|另一个话题)[。.])"
)
_TOPIC_REFERENCE = _pattern(
    r"^(?:上(?:文|次|个)|前(?:面|者|一)|后者|第[一二三四五六七八九十\d]|刚才|之前|它|那|这)"
    r"|^(?:it|them|that|this|these|those|previous|another|earlier|first|second|third|"
    r"former|latter|last|other|subject|topic|question)\b"
)


def resumed_topic(statement: str) -> str | None:
    """Return a local topic, an unnamed topic break, or no break at all."""
    if len(statement) > 96 or not (match := _RESUMED_TOPIC.fullmatch(statement)):
        return None
    name = (match[1] or match[2] or "").strip().casefold()
    name = re.sub(r"^(?:the|a|an) ", "", name)
    if _TOPIC_REFERENCE.search(name):
        # "Back to the second option" still needs its numbered antecedent.
        return None
    return "" if _AMBIGUOUS.search(name) else name


def inline_topic(question: str) -> tuple[str, str] | None:
    """An in-sentence topic marker remains inside the existing question span."""
    if match := re.match(r"^([^,，:：。！？?!\n]{2,95})[,，:：]\s*(\S.+)$", question):
        topic = resumed_topic(match[1].rstrip() + ".")
        if topic is not None:
            return topic, match[2]
    return None


def topic_caution(topic: str, question: str, answer: str) -> Literal["object", "partial"] | None:
    """A named transition is context, not a substantive answer or an implied operation."""
    prompt, claim = question.casefold().rstrip("?？"), answer.casefold()
    if not _PRONOUN_QUESTION.match(prompt):
        return None if topic and topic in prompt and topic in claim else "partial"
    if not topic or topic not in claim:
        return "object"
    if topic.isascii():
        target = re.search(r"\b" + re.escape(topic) + r"\b", claim)
        if not target:
            return "object"
        asked = re.fullmatch(r"(?:how|why|when) (?:does|did|can|will|would) it ([a-z-]+)", prompt)
        if asked:
            # A shared name may only modify a different subject. For a simple
            # action require the corresponding predicate or a direct object.
            tail = claim[target.end() :]
            actor = re.match(r" ([a-z-]+)", tail)
            if actor and not _same_action(actor[1], asked[1]):
                return "partial"
            if not actor and not any(
                _same_action(w, asked[1]) for w in claim[: target.start()].split()
            ):
                return "partial"
    elif asked := re.fullmatch(r"它(?:如何|怎么|为何|为什么)(?:会|能)?([\u3400-\u9fff]{2,6})", prompt):
        rest = claim.partition(topic)[2]
        if asked[1] not in claim or not rest.startswith(
            (asked[1], "通过", "借助", "依靠", "利用", "靠", "由", "在", "会", "能")
        ):
            return "partial"
    return None


def named_subject(statement: str, question: str) -> str | None:
    """Only an explicit singular identification can supply 'it' within this prompt."""
    if not _PRONOUN_QUESTION.match(question) or _AMBIGUOUS.search(statement):
        return None
    if match := _NAMED_SUBJECT.fullmatch(statement):
        return (match[1] or match[2]).casefold()
    return None


def _anchors(text: str) -> frozenset[str]:
    words = features(WEAK.sub(" ", _COUNTED.sub("", text))).words
    return frozenset(
        w
        for w in words
        if w.isalpha() and len(w) >= (3 if w.isascii() else 2) and not FUNCTION.fullmatch(w)
    )


_ONGOING = _pattern(
    r"^(?:the|a|an) ([a-z-]+(?: [a-z-]+){0,2}) "
    r"(?:([a-z-]{3,}s|is [a-z-]{3,}ing) ([a-z-]{3,}ly)|([a-z-]{3,}ly) ([a-z-]{3,}s))[.]?$"
    r"|^([\u3400-\u9fff]{2,10}?)(持续|不停|连续|一直|反复|频繁|长时间|间断|间歇|偶尔)(?:地)?([\u3400-\u9fff]{2,5})。?$"
)
_PROCESS = _pattern(r"^(?:why|how) (?:does|is|can|will|would|might|did) (?:the |a |an )?")
_ZH_PROCESS = re.compile(r"为什么|为何|如何|怎样|怎么")


def _activity(text: str) -> tuple[str, str, str] | None:
    """A single actor, action and manner. Exclude appearances and adjectival complements."""
    if not (m := _ONGOING.fullmatch(text.casefold())):
        return None
    if m[6]:
        return m[6], m[8], m[7]
    verb = m[2] or m[5]
    if verb in {"looks", "seems", "appears", "remains", "feels", "sounds", "smells", "tastes"}:
        return None
    return m[1], verb, m[3] or m[4]


def _same_action(verb: str, other: str) -> bool:
    return verb in (other, other + "s") or bool(
        inflected_matches(frozenset({verb}), frozenset({other}))
    )


def unconfirmed_manner(first: str, question: str, answer: str) -> bool:
    """Different qualifiers can coexist. They do not automatically imply a conflict."""
    if not (left := _activity(first)):
        return False
    actor, action, manner = left
    if (other := _activity(answer)) and (actor, action) == other[:2]:
        return other[2] != manner
    claim = answer.casefold().rstrip("。.")
    if _denied_action(actor, claim):
        return True
    # In a direct question about the stated action, repeating just its
    # subject cannot support a description of that action.
    prompt = question.casefold().rstrip("?？")
    if actor.isascii():
        verb = action.removeprefix("is ")
        if prompt.startswith("how ") and (match := _PROCESS.match(prompt)):
            subject, _, asked = prompt[match.end() :].rpartition(" ")
            if subject == actor and _same_action(verb, asked) and actor in claim:
                return not any(_same_action(verb, word) for word in claim.split())
        return False
    return bool(
        re.fullmatch(actor + "(?:如何|怎样|怎么)" + action, prompt)
        and actor in claim
        and action not in claim
    )


def _ongoing_subject(statement: str, question: str) -> bool:
    """Match the actor of an ongoing action, not just a noun in the surrounding text."""
    if not (activity := _activity(statement)):
        return False
    actor = activity[0]
    if actor.isascii():
        prompt = _PROCESS.match(question)
        if not prompt:
            return False
        clause = question[prompt.end() :].casefold().rstrip("?？!.")
        if not clause.startswith(actor + " "):
            return False
        # A bare word between this actor and the verb can extend the subject,
        # as in "the wheel" and "the wheel cover".
        tail = clause[len(actor) :].split()
        return len(tail) == 1 or bool(
            len(tail) > 1
            and (
                FUNCTION.fullmatch(tail[1])
                or tail[1].endswith("ly")
                or tail[0] in {"get", "become", "keep", "stay", "start", "remain", "begin"}
            )
        )
    if not (marker := _ZH_PROCESS.search(question)):
        return False
    if marker.start():
        return question[: marker.start()] == actor
    tail = question[marker.end() :].removesuffix("？").removesuffix("?")
    if not tail.startswith(actor):
        return False
    predicate = tail[len(actor) :]
    return len(predicate) == 2 or predicate.startswith(("会", "能", "要", "有", "总是", "经常"))


def _repeated_counted_name(statement: str, question: str) -> bool:
    """Require the whole named item in order, not two scattered words near a number."""
    for match in _COUNTED_NAME.finditer(statement):
        name = match[2] or match[4]
        if small_count(match[1] or match[3]) is None or len(_anchors(name)) < 2:
            continue
        if match[1]:
            if re.search(r"\b" + re.escape(name) + r"\b", question, re.IGNORECASE):
                return True
        elif name in question:
            return True
    return False


def related_setup(statement: str, question: str) -> bool:
    """A nearby fact needs a specific shared referent, not a number or a function word."""
    if len(statement) > 220 or len(question) > 700:
        return False
    # A classifier can separate an otherwise identical verb and object.
    # Elide it for overlap only, keeping the exact count in the evidence.
    if (
        shared_setting(statement, question)
        or resumed_topic(statement)
        or named_subject(statement, question)
        or _ongoing_subject(statement, question)
    ):
        return True
    left, right = _anchors(statement), _anchors(question)
    shared = left & right
    if (unit := _PER_UNIT.search(question)) and re.search(
        r"\bhow (?:many|much)\b", question, re.IGNORECASE
    ):
        name = unit[1].casefold()
        plural = name + ("es" if name.endswith(("s", "x", "z", "ch", "sh")) else "s")
        return bool(
            (shared - {name})
            and (name in left or plural in left or inflected_matches(left, frozenset((name,))))
        )
    votes = len(shared) + inflected_matches(left, right)
    return bool(
        votes >= 3
        or votes
        and _CITED.search(statement)
        or len(shared) >= 2
        and _repeated_counted_name(statement, question)
    )


_DO_NOT = _pattern(r"^(.{2,80}?) (?:do|does)(?: not|n['’]t) ([a-z]{2,32})( .{1,100})$")
_PREDICATE = _pattern(r"^ ([a-z]{2,32})( .{1,100})$")


_DENY_ACTION = _pattern(r"(?:(?:does|is)(?: not|n['’]t)|never) ([a-z-]{2,40})$")
_DENY_ACTION_ZH = re.compile(r"(?:不再|不会|没有|未|不)([\u3400-\u9fff]{2,5})$")


def _denied_action(actor: str, claim: str) -> str | None:
    english = actor.isascii()
    if english:
        claim = re.sub(r"^(?:the|a|an) ", "", claim)
        actor += " "
    pattern = _DENY_ACTION if english else _DENY_ACTION_ZH
    if claim.startswith(actor) and (match := pattern.fullmatch(claim[len(actor) :])):
        return match[1]
    return None


def _denies_activity(left: str, right: str) -> bool:
    if not (activity := _activity(left)) or not (denied := _denied_action(activity[0], right)):
        return False
    return _same_action(activity[1].removeprefix("is "), denied)


def _denied(left: str, right: str) -> bool:
    if match := _DO_NOT.fullmatch(left):
        if not right.startswith(match[1]):
            return False
        verb = _PREDICATE.fullmatch(right[len(match[1]) :])
        return bool(
            verb
            and verb[2] == match[3]
            and (
                verb[1] == match[2] or inflected_matches(frozenset((verb[1],)), frozenset((match[2],)))
            )
        )
    before, end, after = left.partition("不")
    return bool(end and len(before) >= 2 and len(after) >= 2 and before + after == right)


def contradicted(statement: str, answer: str) -> bool | None:
    """Return an explicit decision only for matching, independently attributable relations."""
    opposite = negated(statement) != negated(answer)
    prior, cited = _PICK.search(statement), _PICK.search(answer)
    if (
        prior
        and cited
        and not (_PICK.search(statement, prior.end()) or _PICK.search(answer, cited.end()))
    ):
        # A prohibition of one choice does not itself rule out a different choice.
        same = (prior[1] or prior[2]).casefold() == (cited[1] or cited[2]).casefold()
        return opposite if same else not (negated(statement) or negated(answer))
    left, right = statement.casefold().rstrip("。."), answer.casefold().rstrip("。.")
    if _denied(left, right) or _denied(right, left) or _denies_activity(left, right):
        return True
    if assertion_frame(left) == assertion_frame(right):
        return opposite or ordered_quantities(left) != ordered_quantities(right)
    return None


def incompatible_scope(
    target: str, conditions: Sequence[str], exceptions: Sequence[str], *, question: str = ""
) -> bool:
    """Compare direct objects, audience or place to explicit stated exceptions."""
    if any(excluded_scope(question, target, item) for item in exceptions):
        return True
    limits = frozenset(m[1].casefold() for item in conditions if (m := _ONLY_TARGET.fullmatch(item)))
    return contradicts_limits(question, target, limits, exceptions)
