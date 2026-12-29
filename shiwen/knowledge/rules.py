"""Local, extractive processing. Text alone never confirms an assertion."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from itertools import pairwise

from ..privacy import safe_for_model
from ..retrieval.terms import features
from . import activity
from .alignment import CAUSAL as _CAUSAL
from .alignment import PURPOSE as _PURPOSE
from .alignment import Alignment, definition_note, question_reply
from .compare import assertion_frame, compare, negated, ordered_quantities, without_contrast
from .concepts import explanations, named_prerequisite
from .policy import (
    ADVICE,
    CONDITION,
    CORRECTION,
    EXCEPTION,
    EXPLANATION,
    OBSERVATION,
    REQUIREMENT,
    SCOPE_LIMIT,
    allowed_for_practice,
    ambiguous_scope,
    answer_alignment,
    answer_caution,
    categorize,
    claim_kind,
    combined_scope,
    dependent_clause,
    discoverable,
    hint_for,
    identity,
    scope_of,
    scope_only,
    subject_of,
    unanswered,
    uncertain,
)
from .premises import named_subject, related_setup, resumed_topic
from .text import (
    classify,
    clean_list_prefix,
    part_key,
    prose_segments,
    question_focus,
    questions,
    span,
    validate_sources,
)
from .types import Analysis, Candidate, Evidence, Locale, Message

_NUMBERED = re.compile(r"^(?:[（(]?(\d{1,3})(?:[)）、]|[.:：](?!\d)))")
_OPTIONS = re.compile(
    r"(?:哪些|几种|两种|不同|可选|多种|备选).{0,12}(?:方法|方案|方式|选择|选项|做法|设置|配置)|"
    r"有哪些选择|有何选择|\b(?:options|alternatives|different ways|two ways|available methods)\b",
    re.IGNORECASE,
)
_QUANTITY = re.compile(r"\d|[零一二三四五六七八九十百千万两]+(?:秒|分钟|小时|天|次|米|个)")
_AMOUNT = re.compile(
    r"多久|多长|多大|几(?:分钟|秒|次|个)|多少|时长|期限|how (?:long|many|much)", re.IGNORECASE
)
_INDEXED_OBJECT = re.compile(
    r"^第(?P<ordinal>\d{1,7})(?:张|条|份|页|段|幅|个|帧|则)"
    r"(?:卡片|图片|记录|日志|消息|摘录|样本|插图|示例|条目|档案|照片)"
    r"|^(?:the )?(?:card|image|record|entry|message|sample|figure|example|photo|excerpt)"
    r" (?:number |#)?(?P<label>\d{1,7})\b"
    r"|\b(?:contains?|has|includes?|lists?) (?:an? )?(?:record|entry|image|figure|sample|card) "
    r"(?:number |#)(?P<member>\d{1,7})[.!]?$",
    re.IGNORECASE,
)
_SERIES_ORDINAL = re.compile(
    r"^(?:[\u3400-\u9fff]{0,4}(?:记录|图册|展板|样本|图表|附录|注释|图片|资料|条目))?"
    r"第(\d{1,7})(?:张|条|幅|件|页|盏|段|把|卷|份|本|个|枚|种|排|根|组|则|行|栏)(?=\w)"
    r"|^[\u3400-\u9fff]{0,4}(?:附页|附录|图注|背景|条目|资料|记录|注释|段落|说明|行号|页码|旁注)"
    r"(?:编号|序号|第|号)?\s*#?(\d{1,7})(?!\d)"
    r"|^(?:[a-z-]+ ){0,3}(?:page|note|line|entry|sheet|section|row|paragraph|appendix|caption|"
    r"panel|annotation|item|background) (?:number |#)?(\d{1,7})\b"
    r"|\b[a-z][a-z'-]{1,32} (?:number |#)(\d{1,7})[.!]?$",
    re.IGNORECASE,
)
_ASKS_FOR_ID = re.compile(
    r"第[几\d]|编号|序号|号码|哪(?:个|张|条|份|页|幅|帧)|"
    r"\b(?:number|index|identifier|id|which|(?:figure|record|entry|sample|image|card) #?\d+)\b",
    re.IGNORECASE,
)
_LIMIT = 700
_CLAUSE = re.compile(r"(?<!\d),|,(?!\d)|，")
_CONTINUES = re.compile(r"^(?:且|并且|或|以及|和|and\b|or\b)", re.IGNORECASE)
_FOLLOWS = re.compile(
    r"^(?:这(?:样|就|会|能|可以|是因为)|因此|因为|由于|所以|从而|"
    r"(?:this|that|thus|because|therefore|as a result|consequently|which)\b)",
    re.IGNORECASE,
)
_QUALIFICATION = re.compile(
    r"^(?:只有|仅当|仅在|前提是|适用条件|"
    r"(?:only|provided that|assuming|subject to|the (?:pre)?condition is)\b)"
    r"|只在.{1,50}才",
    re.IGNORECASE,
)
_ASKS_CONDITION = re.compile(
    r"(?:什么|哪些|哪个|何种|哪种).{0,6}(?:条件|前提|情形|情况|场景)|何时|什么时候|"
    r"(?:条件|前提|要求)(?:是|有)|(?:什么|哪些)要求|"
    r"\b(?:when|under which|under what|conditions?|prerequisites?|requirements?)\b",
    re.IGNORECASE,
)
_TIMING = re.compile(
    r"^(?:"
    r"(?P<zh>[^。！？；，,;\n]{2,90}(?<!然)(?<!随)(?<!最)后)"
    r"(?=[，,]?\s*(?:才(?:能|可以?|允许)|可以|方可|即可|便可)\w)"
    r"|(?P<leading>(?:once|after)\s+[^.,;!?\n]{3,90}),\s*[^.,;!?\n]{0,70}\b(?:can|may)\s+"
    r"|[^.,;!?\n]{0,70}\b(?:can|may)\s+[^.,;!?\n]{1,70}\s+"
    r"(?P<trailing>(?:once|after)\s+[^.,;!?\n]{3,90})[.!?]?$"
    r")",
    re.IGNORECASE,
)
_EXPLICIT_EXCEPTION = re.compile(r"例外|除外|\bexceptions?\b", re.IGNORECASE)
_ASKS_LIMIT = re.compile(
    r"例外|局限|限制|反例|适用边界|不适用|"
    r"\b(?:exceptions?|limits?|limitations?|counterexamples?|not (?:apply|applicable|suitable))\b",
    re.IGNORECASE,
)
_ASKS_CONSTRAINT = re.compile(
    r"局限|限制|约束|适用边界|\b(?:limits?|limitations?|constraints?)\b", re.IGNORECASE
)
_ASKS_ACTION = re.compile(
    r"如何|怎样|怎么|(?:该|应).{0,8}(?:哪里|哪儿)|"
    r"\b(?:how (?:do|does|can|should|to|would)|where (?:do|can|should))\b",
    re.IGNORECASE,
)
_SCOPE_NOTE = re.compile(
    r"^(?:(?:此(?:法|方法|操作)|该(?:方法|操作))?不适用于[\u3400-\u9fff]{2,16}"
    r"|(?:[a-z-]+ ){0,4}(?:(?:do|does) not apply to|(?:(?:is|are) )?not "
    r"(?:applicable to|suitable for|valid for)) [a-z-]+(?: [a-z-]+){0,4})[。.！!]?$",
    re.IGNORECASE,
)
_ACTION_INSTRUCTION = re.compile(
    r"^(?:请)?(?:把|将|用|先|沿|向|[\u3400-\u9fff]{1,3}(?:在|到|入|进|向|回))"
    r"|^(?:please )?(?!(?:the|this|these|those|it|a|an|we|they|that|there|here) )"
    r"[a-z]{2,20} (?!(?:is|was|are|were|has|have|can|should|will|not) )[a-z]",
    re.IGNORECASE,
)
_NECESSITY = re.compile(
    r"(?<!不)需要|必须|前提是|要求具备|依赖于|\b(?:needs?|requires?|must have|has to)\b",
    re.IGNORECASE,
)
_WHY = re.compile(
    r"为什么|为何|怎么会|原因|原理|机制|\b(?:why|cause|reason|mechanism)\b", re.IGNORECASE
)
_EFFECT = re.compile(
    r"(?:能力|效率|程度|速度|频率|速率|强度|系数)(?:很|较|非常|更|相对)?[强弱高低快慢大小]"
    r"|\b(?:poorly|efficiently|readily|slowly|rapidly|weakly|strongly|unevenly|faster|slower)\b",
    re.IGNORECASE,
)
_PREAMBLE = re.compile(
    r"^(?:好问题|这个问题(?:很好|很有意思)|简单来说|简而言之|举个例子|"
    r"(?:(?:that's |this is )?(?:a )?(?:good|great) question|in brief|in short|for example))"
    r"[。.!！:：,，]*$",
    re.IGNORECASE,
)
_MARKER_ONLY = re.compile(
    r"^(?:(?:更正|修正|勘误|纠正)(?:一下)?|"
    r"(?:我|之前|刚才|前面|上面|上一条|的|回答|答复|结论){0,6}(?:有误|说错了?|写错了?)|"
    r"correction|errata|(?:(?:the|my|an?) )?(?:(?:earlier|previous|last) )?"
    r"(?:answer|response|statement) was (?:wrong|incorrect))[。.！!：:\s]*$",
    re.IGNORECASE,
)
_RULE_START = re.compile(
    r"(?:仅当|只有)(?=[^。！？\n]{1,120}(?:才|时(?:方可|可|应|允许)))"
    r"|\b(?:Only (?:when|if)|Provided that)\b(?=[^!?\n]{1,120},)"
)
_HEADER_LEAD = re.compile(
    r"(?:(?:[这那](?:里|些)?|以[上下]|[上下]面)(?:是|为)"
    r"(?:一[页段篇行][\w，, ]{0,80}|\w{1,48}的)?"
    r"|(?:[这那上下]一?|本)(?:页|段|行|篇|文|节)(?:介绍|描述|概述|记录|说明|列出)"
    r"(?:一[种个组项])?)"
    r"|(?:this|that|the following|here) (?:is|are) (?:a |an |the )?"
    r"|(?:a|an|the) (?:page|line|section|paragraph|summary|excerpt|list) (?:of|about) ",
    re.IGNORECASE,
)
_RULE_ZH = re.compile(
    r"(?:仅当|只有)[^。！？\n]{1,120}?(?:时[，,]?(?:方可|允许|可以|可|应)|才(?:允许|可以|能|会|可)?+)"
    r"[\u3400-\u9fff]{2,80}。"
)
_RULE_EN = re.compile(
    r"(?:Only (?:when|if)|Provided that) [^,.!?;\n]{3,120},\s*"
    r"(?:[a-zA-Z][\w'-]+ (?:the|a|an|your|its) "
    r"|(?:you|we|they|it|the [\w'-]+) (?:may|can|must) )"
    r"[\w'-]+(?: [\w'-]+){0,12}\."
)
_GUARDED_RULE = re.compile(
    r"第[一二三四五六七八九十\d]+[章节]|[否未禁勿不无]|警告|"
    r"\b(?:warning|avoid|without|chapter)\b",
    re.IGNORECASE,
)
_INDEFINITE = re.compile(r"(?<![第只仅零一二三四五六七八九十百千万两\d])一个(?=[\u3400-\u9fff])")
_ALTERNATIVE = re.compile(r"\s+instead(?=[.!?]?$)", re.IGNORECASE)
_INTRODUCES_LIST = re.compile(
    r"(?:(?:前提|条件|例外)(?:是|为|包括|如下|[：:])|(?:只|仅)(?:适用|适合|限))"
    r"|(?:例外|除外|\ban exception)$"
    r"|\b(?:only (?:for|on|to)|except|excluding|exceptions? (?:are|include))\b",
    re.IGNORECASE,
)
_CONTINUATION = re.compile(
    r"^(?:举例|比如|例如|也就是说|换句话说|"
    r"(?:for (?:example|instance)|in (?:fact|particular|other words|short|brief))\b)",
    re.IGNORECASE,
)
_ALTERNATE_CONTEXT = re.compile(
    r"^(?:for|in|on|under|at|during|with)\s+"
    r"(?!(?:this|that|these|those|the same)\b)"
    r"(?:(?:a|an|the)\s+)?(?P<subject>[\w-]{2,})(?:,\s*|\s+)\S",
    re.IGNORECASE,
)
_DIFFERENT_ACTION = re.compile(
    r"(?:采用|使用|改用|按|沿)(?:的是|了)?(?:不同|另一|相反|反向)"
    r"|(?:时|则)[，,]?(?:请|应|要)?改(?!变|善|进|造|良|装|版)"
    r"|\b(?:uses?|takes?|follows?|requires?|runs?|goes?)\b[^.,!?;\n]{0,28}"
    r"\b(?:the reverse|the opposite|a different|another)\b",
    re.IGNORECASE,
)
_TRIGGER = re.compile(
    r"^(?:如果|若|只要|一旦|当.+时|在.+时|仅当|"
    r"(?:if|when|once|provided that|only (?:in|for|when|if)|for .+ only)\b)",
    re.IGNORECASE,
)
_EXCLUDED_ACTION = re.compile(
    r"^(?:就|则|也|仍)?(?:不(?:能|支持|可|允许|适用|得|要|应)|无法|请勿|严禁|禁止|除外|另行)"
    r"|^(?:(?:you|it|they|we|the [\w-]+)\s+)?"
    r"(?:cannot|never|(?:do|does|must|should|may|can) not|(?:do|does|must|should|ca)n['’]t)\b"
    r"|\binstead(?!\s+of\b)\b",
    re.IGNORECASE,
)
_SCOPED_SWITCH = re.compile(
    r"^(?:(?:只有|仅有|仅在|只在|只对|仅对|若|如果)[^，,。！？\n]{1,64}[，,]?改用"
    r"|only [^,.!?\n]{1,64}\bswitch(?:es)? to\b)",
    re.IGNORECASE,
)
_OTHER_TRIGGER = re.compile(r"^(?:若|如果|遇(?:到|上)|另有|一旦|当.+时|在.+时)")
_OTHER_ACTION = re.compile(
    r"^(?:则|就)?(?:应(?:当)?|请|需(?:要)?|得|要|可以)?"
    r"(?:改(?:用|由|走|为|到|作|成|沿|按|发|选|从)|换(?:用|成)|转而|另(?:换|走|用|作|行)"
    r"|暂停|中止|停止|延后|暂缓|推迟|保留原|维持原)"
)
_STATED_EXCEPTION = re.compile(
    r"^(?:例外(?:是|为|有|包括|[：:])|(?:an? |the |one |another )?exception (?:is|would be)\b)",
    re.IGNORECASE,
)
_NAMED_CONDITION = re.compile(r"^(?:对于|针对)[^，,。！？\n]{2,60}(?=[，,](?:应|需|请|则|可|要|必须))")
_CONTRAST_WITH_MAIN = re.compile(
    r"^except (?:for|when|where|if|during) [^,;.!?\n]{2,100},\s*"
    r"(?:which|whose|who|where|when|if|while|in which case|in that case|at which point) "
    r"[^,;.!?\n]{2,100},\s*"
    r"(?P<main>(?!(?:which|and|or|if|unless|when|only|except)\b)[a-z]+ [^,;.!?\n]{4,120})[.!]?$",
    re.IGNORECASE,
)


def _guarded_exception(text: str) -> bool:
    """A trigger and its negative or alternate action must be quoted together."""
    if len(text) > _LIMIT:
        return False
    if _SCOPED_SWITCH.match(text) or _STATED_EXCEPTION.match(text):
        return True
    clauses = _CLAUSE.split(clean_list_prefix(text), maxsplit=2)
    if len(clauses) == 1 and "则" in text:
        clauses = text.split("则", maxsplit=2)
    if len(clauses) != 2:
        return False
    trigger, action = (c.strip() for c in clauses)
    if _OTHER_TRIGGER.match(trigger) and (
        _OTHER_ACTION.match(action)
        or trigger.startswith("另有")
        and trigger.endswith("时")
        and re.match(r"先|则|应|需|请", action)
    ):
        return True
    return bool(EXCEPTION.search(text) and _TRIGGER.match(trigger) and _EXCLUDED_ACTION.search(action))


def _exception_only(line: Evidence, support: Sequence[Evidence]) -> bool:
    """The guard of a separate exception is not a premise of the main claim."""
    return (
        line.role == "assistant"
        and bool(support)
        and line not in support
        and _guarded_exception(line.quote)
    )


def _attribute(item: Evidence, usage: str) -> Evidence:
    if usage == "exception" and _guarded_exception(item.quote):
        return item.model_copy(update={"usage": usage})
    # A quoted recommendation can be withdrawn in the very next clause.
    # Keep its scope, attribution and denial together for study prompts.
    if usage == "condition" and (
        item.role == "user" and item.usage == "context" or named_prerequisite(item.quote)
    ):
        return item.model_copy(update={"usage": usage})
    if usage == "condition" and (scope := _NAMED_CONDITION.match(item.quote)):
        if not CONDITION.search(item.quote[scope.end() :]):
            return item.model_copy(
                update={"end": item.start + scope.end(), "quote": scope[0], "usage": usage}
            )
        return item.model_copy(update={"usage": usage})
    if usage == "condition" and (timing := _TIMING.match(clean_list_prefix(item.quote))):
        # Keep the complete action as the answer, and only its stated timing
        # as the qualification. Both offsets refer to the original wording.
        quote = next(group for group in timing.groups() if group)
        start = item.start + item.quote.index(quote)
        if CONDITION.search(item.quote[: start - item.start]) or CONDITION.search(
            item.quote[start - item.start + len(quote) :]
        ):
            return item.model_copy(update={"usage": usage})
        return item.model_copy(
            update={"start": start, "end": start + len(quote), "quote": quote, "usage": usage}
        )
    if usage in {"condition", "exception"} and _CLAUSE.search(item.quote):
        # Narrow a clearly delimited clause, keeping the complete source sentence
        # as support. An ambiguous list stays intact.
        markers = CONDITION if usage == "condition" else EXCEPTION
        clauses = _CLAUSE.split(item.quote)
        matching = [
            c.strip()
            for c in clauses
            if markers.search(c) or usage == "condition" and scope_of(c) != "unspecified"
        ]
        if len(matching) == 1 and not any(_CONTINUES.match(c.strip()) for c in clauses[1:]):
            quote = matching[0]
            # A predicate may introduce a comma-separated list. Stopping at the
            # first noun would drop the rest of the requirements or exclusions.
            if (
                quote == clauses[0].strip()
                and (REQUIREMENT.search(quote) or _INTRODUCES_LIST.search(quote))
                and not any(EXCEPTION.search(c) for c in clauses[1:])
            ):
                return item.model_copy(update={"usage": usage})
            start = item.start + item.quote.index(quote)
            if len(quote) >= 4 and not quote.lower().rstrip(" .") in {"however", "except", "unless"}:
                return item.model_copy(
                    update={
                        "start": start,
                        "end": start + len(quote),
                        "quote": quote,
                        "usage": usage,
                    }
                )
    return item.model_copy(update={"usage": usage})


def _assign(parts: Sequence[Evidence], sentences: Sequence[Evidence]) -> list[list[Evidence]]:
    """Allow explicit labels, unique lexical matches and attached qualifications."""
    if len(parts) == 1:
        return [list(sentences)]
    buckets: list[list[Evidence]] = [[] for _ in parts]
    # An explicit answer number owns its whole paragraph until the next number
    # or message. An exception can mention the subject of a different question.
    lexical = len(parts) * len(sentences) <= 50_000
    terms = [features(item.quote) for item in parts] if lexical else []
    scopes = [scope_of(item.quote) for item in parts] if lexical else []
    amounts = [bool(_AMOUNT.search(item.quote)) for item in parts] if lexical else []
    previous = None
    reply = None
    owner = None
    for line in sentences:
        if reply != line.ref:
            previous = None
            owner = None
            reply = line.ref
        n = _NUMBERED.match(line.quote)
        if n:
            owner = int(n[1]) - 1
        if owner is not None:
            if 0 <= owner < len(parts):
                buckets[owner].append(line)
            continue
        if not lexical:
            continue
        current_scope = scope_of(line.quote)
        wordset = features(line.quote)
        quantity = bool(_QUANTITY.search(line.quote))
        scores = []
        for query, scope, amount in zip(terms, scopes, amounts, strict=True):
            scope_weight = 0
            if scope != "unspecified" and current_scope != "unspecified":
                scope_weight = 6 if scope == current_scope else -6
            scores.append(
                len(query.words & wordset.words)
                + 2 * len(query.concepts & wordset.concepts)
                + (4 if quantity and amount else 0)
                + scope_weight
            )
        best = max(scores)
        if best > 0 and scores.count(best) == 1:
            idx = scores.index(best)
        elif previous is not None and (CONDITION.search(line.quote) or EXCEPTION.search(line.quote)):
            idx = previous
        else:
            previous = None
            continue
        buckets[idx].append(line)
        previous = idx
    return buckets


def _sentences(messages: Sequence[Message], amendment: Message | None = None) -> list[Evidence]:
    rows: list[Evidence] = []
    for message in dict.fromkeys(messages):
        if message.role == "assistant":
            rows.extend(prose_segments(message))
        elif message is amendment:
            rows.extend(prose_segments(message, "correction"))
    return rows


def user_context(question: Message, parts: Sequence[Evidence] | None = None) -> tuple[Evidence, ...]:
    """Keep a directly relevant setup on the same authorized question revision."""
    if parts is None:
        _, parts = questions(question)
    target = parts[0] if len(parts) == 1 and parts[0].ref == question.ref else None
    declared = []
    for piece in prose_segments(question, "context"):
        if classify(piece.quote) != "context":
            continue
        if (
            CONDITION.search(piece.quote)
            or scope_of(piece.quote) != "unspecified"
            or (
                target
                and 0 <= target.start - piece.end <= 8
                and not question.text[piece.end : target.start].strip()
                and question.text[piece.end : target.start].count("\n") < 2
                and resumed_topic(piece.quote) is None
                and not CORRECTION.search(piece.quote)
                and related_setup(piece.quote, target.quote)
                and discoverable(piece.quote)
                and safe_for_model(piece.quote)
            )
        ):
            declared.append(piece)
    return tuple(declared)


def local_setup(question: Message, parts: Sequence[Evidence]) -> Evidence | None:
    """Keep one local premise immediately before the sole question."""
    if len(parts) != 1 or parts[0].start <= 0 or parts[0].ref != question.ref:
        return None
    target = parts[0]
    previous: Evidence | None = None
    for item in prose_segments(question, "condition"):
        if item.end > target.start:
            break
        previous = item
    if previous is None:
        return None
    text = previous.quote
    gap = question.text[previous.end : target.start]
    kind = classify(text)
    local = (
        not question.text[: previous.start].strip()
        and question.complete
        and kind in {"context", "request"}
        and activity.local_condition(text, target.quote)
        and (kind != "context" or not related_setup(text, target.quote))
    )
    if (
        len(gap) > 8
        or gap.strip()
        or gap.count("\n") >= 2
        or not local
        and (kind != "context" or resumed_topic(text) is None)
        or not discoverable(text)
        or not safe_for_model(text)
        or CONDITION.search(text)
        or CORRECTION.search(text)
        or scope_of(text) != "unspecified"
    ):
        return None
    return previous


def _retain_topic(card: Candidate, context: Evidence | None) -> Candidate:
    if (
        not context
        or context.role != "user"
        or context.usage != "condition"
        or context.ref != card.evidence[0].ref
        or not 0 <= card.evidence[0].start - context.end <= 8
        or resumed_topic(context.quote) is None
        and not activity.local_condition(context.quote, card.question)
    ):
        return card
    # This is local evidence. It never enters the request or the set
    # of statement IDs a model may cite. It can only restrict a ready claim.
    limits = tuple(dict.fromkeys((context.quote, *card.conditions)))
    status = card.status
    if status in {"reference", "ready"}:
        caution = answer_caution(
            card.question, card.answer, conditions=limits, exceptions=card.exceptions
        )
        if caution:
            # A limit withheld from generation cannot be settled by sending the
            # identical question for model verification. Keep it for local review.
            local = resumed_topic(context.quote) is None
            status = "reference" if local or caution == "partial" else "uncertain"
    return card.model_copy(
        update={
            "evidence": _distinct((*card.evidence, context)),
            "conditions": limits,
            "status": status,
            "reviewable": card.reviewable and status == "ready",
            "hint": card.hint if status == "ready" else "",
        }
    )


def _distinct(items: Sequence[Evidence]) -> tuple[Evidence, ...]:
    return tuple(dict.fromkeys(items))


def _quotes(items: Sequence[Evidence]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(item.quote for item in items))


def _conditions(lines: Sequence[Evidence], support: Sequence[Evidence]) -> tuple[Evidence, ...]:
    anchors = []
    for line in lines:
        if unanswered(line.quote) or question_reply("", line.quote) or _exception_only(line, support):
            continue
        # A relative clause inside a fronted exception qualifies the alternate
        # behaviour, not the ordinary action following the second comma.
        contrast = _CONTRAST_WITH_MAIN.fullmatch(clean_list_prefix(line.quote))
        if contrast and not CONDITION.search(contrast["main"]):
            continue
        # In a causal explanation "must" may describe a consequence. Preserve
        # the full explanation without relabeling its consequence as a premise.
        markers = {m.group().lower() for m in CONDITION.finditer(line.quote)}
        if (
            markers
            and markers <= {"必须", "must"}
            and re.search(
                r"(?:因为|由于|\bbecause\b)[^，,]{1,140}[，,][^，,]{0,80}(?:必须|\bmust\b)"
                r"|(?:因此|所以|导致|从而|\b(?:therefore|as a result)\b).{0,80}(?:必须|\bmust\b)",
                line.quote,
                re.IGNORECASE,
            )
        ):
            markers.clear()
        if (
            markers
            or _NAMED_CONDITION.match(line.quote)
            or named_prerequisite(line.quote)
            or _TIMING.match(clean_list_prefix(line.quote))
        ):
            anchors.append(_attribute(line, "condition"))
        elif scope_of(line.quote) != "unspecified":
            item = _attribute(line, "condition")
            if line not in support or item.quote != line.quote or scope_only(line.quote):
                anchors.append(item)
    return tuple(anchors)


_DENIAL = re.compile(
    r"不(?:会|能|支持|可|允许|要求|需要|要|应)|无法|请勿|严禁|禁止|cannot|not|never|[a-z]+n['’]t",
    re.IGNORECASE,
)


def _alternatives(lines: Sequence[Evidence]) -> set[Evidence]:
    """Look for a change of setting immediately after an explicit scope restriction."""
    result = set()
    for prior, line in pairwise(lines):
        if (
            prior.ref != line.ref
            or line.role != "assistant"
            or not 0 <= line.start - prior.end <= 2
            or max(len(line.quote), len(prior.quote)) > _LIMIT
            or not SCOPE_LIMIT.search(prior.quote)
            or _NUMBERED.match(line.quote)
            or _FOLLOWS.match(line.quote)
            or _CONTINUATION.match(line.quote)
            or CORRECTION.search(line.quote)
        ):
            continue
        # Keep the subject of the alternative, even when a comma separates
        # it from the action. The prior scope never carries to another reply.
        context = _ALTERNATE_CONTEXT.match(line.quote)
        if _DIFFERENT_ACTION.search(line.quote) or (
            context and context["subject"].casefold() not in prior.quote.casefold()
        ):
            result.add(line)
    return result


def _exceptions(lines: Sequence[Evidence], support: Sequence[Evidence]) -> tuple[Evidence, ...]:
    """A standalone negative answer need not qualify a separate assertion."""
    if len(lines) == len(support) == 1:
        [line] = lines
        [claim] = support
        if (
            (line.ref, line.start, line.end) == (claim.ref, claim.start, claim.end)
            and not CONDITION.search(line.quote)
            and all(_DENIAL.fullmatch(m.group()) for m in EXCEPTION.finditer(line.quote))
        ):
            return ()
    other = _alternatives(lines)
    return tuple(
        line.model_copy(update={"usage": "exception"})
        if line in other
        else _attribute(line, "exception")
        for line in lines
        if not unanswered(line.quote)
        and not question_reply("", line.quote)
        and (line in other or EXCEPTION.search(line.quote) or _exception_only(line, support))
    )


def _serial_objects(lines: Sequence[Evidence]) -> dict[Evidence, str]:
    """A run of the same secondary statement about differently numbered objects."""
    if len(lines) < 3:
        return {}
    groups: dict[str, dict[Evidence, str]] = defaultdict(dict)
    runs: dict[tuple[str, str], list[tuple[int, Evidence, str, str]]] = defaultdict(list)
    for position, line in enumerate(lines):
        if len(line.quote) > _LIMIT:
            continue
        known = _INDEXED_OBJECT.search(line.quote)
        if not (match := known or _SERIES_ORDINAL.search(line.quote)):
            continue
        group = next(i for i, text in enumerate(match.groups(), 1) if text)
        index = match[group]
        amounts = ordered_quantities(line.quote)
        if len(amounts) == 1 and not amounts[0][1] and not CORRECTION.search(line.quote):
            frame = assertion_frame(line.quote)
            if known:
                groups[frame][line] = index
            elif not negated(line.quote):
                # Verify the local object type and a contiguous sequence before
                # comparing the repeated templates of intervening descriptions.
                prefix = line.quote[: match.start(group)]
                if group == 1:
                    prefix += line.quote[match.end(group)]
                runs[(line.ref, prefix)].append((position, line, index, frame))
    objects = {
        line: index
        for group in groups.values()
        if len(set(group.values())) > 1
        for line, index in group.items()
    }
    # Unknown object names require stronger evidence than a single number
    # change: a contiguous, forward sequence in one source, with no units.
    for run in runs.values():
        if len(run) >= 3 and all(
            b[0] == a[0] + 1 and int(b[2]) == int(a[2]) + 1 for a, b in pairwise(run)
        ):
            patterns = Counter(item[3] for item in run)
            if len(patterns) == 1 or len(run) >= 8 and min(patterns.values()) >= 2:
                objects.update((line, index) for _, line, index, _ in run)
    return objects


def _terms(text: str) -> set[str]:
    """Lexical cues for choosing between quotations, never for rewriting a claim."""
    return {
        word
        for word in features(text).words
        if len(word) >= (3 if word.isascii() else 2)
        and word not in {"this", "that", "these", "those", "which", "they", "with", "when", "only"}
    }


def _repeated_context(lines: Sequence[Evidence]) -> dict[str, str]:
    """Find a dominant, unqualified running header within a single reply."""
    if len(lines) < 4:
        return {}
    lengths = Counter(line.ref for line in lines)
    repeated = Counter((line.ref, line.quote) for line in lines if line.role == "assistant")
    return {
        ref: text
        for (ref, text), count in repeated.items()
        if count >= 3
        and count * 2 > lengths[ref]
        and len(text) <= _LIMIT
        and not any(
            p.search(text)
            for p in (CONDITION, EXCEPTION, CORRECTION, ADVICE, OBSERVATION, _CAUSAL, _PURPOSE)
        )
        # A singular classifier before a noun can be an indefinite article.
        and not _QUANTITY.search(_INDEFINITE.sub("", text))
        and not negated(text)
        and discoverable(text)
        and scope_of(text) == "unspecified"
    }


def _shared_prefix(text: str, header: str) -> str:
    marker = _RULE_START.search(text)
    if not marker or not marker.start():
        return ""
    prefix = text[: marker.start()]
    return prefix if header.startswith(prefix) else ""


def _rule_span(line: Evidence, header: str) -> Evidence:
    """A shared subject, section label or unfinished predicate is not a cut header."""
    prefix = _shared_prefix(line.quote, header)
    if not prefix or not _HEADER_LEAD.fullmatch(prefix):
        return line
    start = len(prefix)
    rule = line.quote[start:]
    if (
        not (_RULE_ZH.fullmatch(rule) or _RULE_EN.fullmatch(rule))
        or _GUARDED_RULE.search(line.quote)
        or any(p.search(line.quote) for p in (CORRECTION, EXCEPTION, ADVICE, OBSERVATION))
        or negated(line.quote)
        or scope_of(line.quote) != "unspecified"
    ):
        return line
    return line.model_copy(update={"start": line.start + start, "quote": rule})


_TIME_QUERY = re.compile(r"何时|什么时候|^when\b", re.IGNORECASE)
_SHORT_ACTION = re.compile(
    r"(?:仅当|只有)[^，,。！？]{2,64}时[，,]?才(?:能|可|允许)?([\u3400-\u9fff]{2,6})[。！]?"
    r"|only (?:when|if) [^,;.!?]{3,90},\s*(?:you (?:can|may) )?"
    r"([a-z-]+ (?:the|a|an) [a-z-]+(?: [a-z-]+)?)[.!]?",
    re.IGNORECASE,
)


def _action_limits(lines: Sequence[Evidence], question: str) -> dict[Evidence, Evidence]:
    """A short timing clause can repeat an action without its destination."""
    if len(question) > _LIMIT or len(lines) > 32 or not _TIME_QUERY.search(question_focus(question)):
        return {}
    cues = _terms(question)
    limits = {}
    for primary, qualifier in pairwise(lines):
        if (
            primary.ref != qualifier.ref
            or not 0 <= qualifier.start - primary.end <= 2
            or len(primary.quote) > _LIMIT
            or CONDITION.search(primary.quote)
            or EXCEPTION.search(primary.quote)
            or not (match := _SHORT_ACTION.fullmatch(qualifier.quote))
            or not cues & _terms(primary.quote)
        ):
            continue
        action = (match[1] or match[2]).casefold()
        _, found, tail = primary.quote.casefold().partition(action)
        if (
            found
            and re.search(r"\w", tail)
            and (match[1] or re.match(r" (?:on|in|into|to|at|under|inside|behind) ", tail))
        ):
            limits[qualifier] = primary
    return limits


_DETACHED_LIMIT = re.compile(
    r"(?:only (?:for|after|during|in|at|on|with|when|if) [^,.!?;]{2,85}"
    r"|(?:仅限|仅适用于|仅在|仅当)[^，。！？；]{2,40})[。.！!]?",
    re.IGNORECASE,
)


def _action_lost_to_exclusion(question: str, text: str) -> bool:
    """A detached exclusion alone cannot explain how to carry out an action."""
    return bool(
        _ASKS_ACTION.search(question)
        and not (_ASKS_LIMIT.search(question) or EXCEPTION.search(question))
        and _SCOPE_NOTE.fullmatch(clean_list_prefix(text))
        and not re.search(
            r"建议|改用|应当|需要|可用|另行|可以|换用|\b(?:instead|and|but|then)\b", text, re.IGNORECASE
        )
    )


def _select_support(
    lines: Sequence[Evidence], question: str = "", *, headers: dict[str, str] | None = None
) -> Evidence:
    if len(lines) == 1:
        return lines[0]
    for index in reversed(range(len(lines))):
        marker = lines[index]
        if not CORRECTION.search(marker.quote):
            continue
        if _MARKER_ONLY.fullmatch(clean_list_prefix(marker.quote)) and index + 1 < len(lines):
            later = lines[index + 1]
            if later.ref == marker.ref and not dependent_clause(later.quote):
                return later
        return marker

    objects = _serial_objects(lines)
    alternatives = _alternatives(lines)
    focus = question_focus(question)
    asks_why = bool(_WHY.search(question))
    asks_condition = bool(_ASKS_CONDITION.search(focus)) and not asks_why
    asks_limit = bool(_ASKS_LIMIT.search(question))
    asks_constraint = bool(_ASKS_CONSTRAINT.search(question))
    asks_amount = bool(_AMOUNT.search(question))
    if headers is None:
        headers = _repeated_context(lines)
    # A contrast may precede the main explanation. A pronoun at the start
    # of that explanation need not refer to the preceding caveat.
    first = next(
        (
            line
            for line in lines
            if line not in objects
            and headers.get(line.ref) != line.quote
            and not _EXPLICIT_EXCEPTION.search(line.quote)
            and not dependent_clause(line.quote)
        ),
        lines[0],
    )
    # Keep work bounded on transcripts with thousands of small statements.
    cues = (
        _terms(question)
        if question and len(question) <= _LIMIT and (len(lines) <= 32 or headers)
        else set()
    )
    elaborates = _action_limits(lines, question)

    def score(line: Evidence) -> tuple[int, int]:
        if line.role == "assistant" and question_reply(question, clean_list_prefix(line.quote)):
            return -2, 0
        if len(line.quote) > _LIMIT:
            return -1, 0
        value = clean_list_prefix(line.quote)
        if len(lines) <= 32 and (note := definition_note(question, value)):
            return (1, 0) if note == "mention" else (0, 0)
        if named_prerequisite(value) or scope_only(value):
            return -1, 0
        if line in objects or _PREAMBLE.fullmatch(value):
            return 0, 0
        if headers.get(line.ref) == line.quote:
            return 0, 0
        if asks_constraint and _NECESSITY.search(value) and not EXCEPTION.search(value):
            return 5, 0
        if asks_limit and (line in alternatives or EXCEPTION.search(value)):
            return 4, 0
        if _CONTRAST_WITH_MAIN.fullmatch(value):
            return 3, int(bool(cues & _terms(value)))
        if line in elaborates or _guarded_exception(value):
            return 1, 0
        if line in alternatives or _EXPLICIT_EXCEPTION.search(value):
            return 1, 0
        if asks_condition and _TIMING.match(value) and not EXCEPTION.search(value):
            return 5, 0
        if asks_condition and CONDITION.search(value) and not EXCEPTION.search(value):
            return 4, 0
        if dependent_clause(value):
            return -1, 0
        if asks_amount and _QUANTITY.search(value):
            return 4, 0
        if (
            _QUALIFICATION.search(value)
            or SCOPE_LIMIT.search(value)
            or REQUIREMENT.search(value)
            and not _CAUSAL.search(value)
        ):
            return 1, 0
        if EXCEPTION.search(value) and not EXPLANATION.search(value):
            return 1, 0
        if line != first and _FOLLOWS.search(value):
            return 1, 0
        related = bool(cues and not cues.isdisjoint(_terms(value)))
        if (
            asks_why
            and (line == first or related)
            and (
                _PURPOSE.search(value) or _CAUSAL.search(value) or re.search(r"是.{2,80}的结果", value)
            )
        ):
            return 4, int(related)
        if asks_why and line != first and CONDITION.search(value):
            return 1, 0
        return 2 + int(related), int(bool(EXPLANATION.search(value)))

    selected = max(lines, key=score)
    if _action_lost_to_exclusion(question, selected.quote):
        actions = (
            line
            for line in lines
            if line.ref == selected.ref
            and line.role == "assistant"
            and not (EXCEPTION.search(line.quote) or CONDITION.search(line.quote))
            and _ACTION_INSTRUCTION.match(clean_list_prefix(line.quote))
            and score(line)[0] >= 2
        )
        return max(actions, key=score, default=selected)
    return selected


def numbered_options(question: str, lines: Sequence[Evidence]) -> bool:
    """Only a complete ordered list explicitly requested as alternatives is a set."""
    return bool(
        2 <= len(lines) <= 12
        and _OPTIONS.search(question)
        and len({s.ref for s in lines}) == 1
        and all(
            (m := _NUMBERED.match(s.quote))
            and int(m[1]) == n
            and clean_list_prefix(s.quote)
            and not CORRECTION.search(s.quote)
            for n, s in enumerate(lines, 1)
        )
    )


def _numbered_paragraphs(lines: Sequence[Evidence]) -> bool:
    """A single ordered reply may describe several steps or independent methods."""
    if len({s.ref for s in lines}) != 1 or not _NUMBERED.match(lines[0].quote):
        return False
    count = 0
    for line in lines:
        if label := _NUMBERED.match(line.quote):
            count += 1
            if int(label[1]) != count or not clean_list_prefix(line.quote):
                return False
    return count >= 2


def _claim_alignment(
    question: str,
    answer: str,
    lines: Sequence[Evidence],
    *,
    conditions: Sequence[str] = (),
    exceptions: Sequence[str] = (),
) -> Alignment:
    """An ordered procedure is kept in full and is never an individual exercise."""
    if len(lines) > 1 and (
        _action_lost_to_exclusion(question, answer)
        or _DETACHED_LIMIT.fullmatch(answer)
        and _ASKS_ACTION.search(focus := question_focus(question))
        and not (_ASKS_LIMIT.search(focus) or _ASKS_CONDITION.search(focus))
    ):
        regular = _select_support(lines, question)
        if (
            _ACTION_INSTRUCTION.match(clean_list_prefix(regular.quote))
            and not (EXCEPTION.search(regular.quote) or CONDITION.search(regular.quote))
            and any(
                line.ref == regular.ref and clean_list_prefix(line.quote) == answer for line in lines
            )
        ):
            return "unlinked"
    if 1 < len(lines) <= 32 and definition_note(question, answer) == "mention":
        regular = _select_support(lines, question)
        if regular.quote != answer and not definition_note(question, regular.quote):
            return "unlinked"
    if len(lines) > 1 and _numbered_paragraphs(lines):
        answer = "\n".join(line.quote for line in lines)
        # A later step may restore the object left implicit in the first.
        if (
            len(answer) <= _LIMIT
            and answer_alignment(question, answer) == "unlinked"
            and any(answer_alignment(question, line.quote) == "support" for line in lines)
        ):
            return "support"
    return answer_alignment(question, answer, conditions=conditions, exceptions=exceptions)


def _list_reference(card: Candidate, lines: Sequence[Evidence], scopes: Sequence[str]) -> Candidate:
    """Keep every step and its explanation. Do not teach one as the whole answer."""
    answer = "\n".join(line.quote for line in lines)
    separate = len(set(scopes)) > 1
    scope = scope_of(card.question) if separate else card.scope
    support = tuple(_attribute(s, "support") for s in lines)
    extra = tuple(
        e
        for e in card.evidence[1:]
        if e.usage != "reason" or e.role != "assistant" or e.ref != lines[0].ref
    )
    return card.model_copy(
        update={
            "answer": answer,
            "reason": "\n".join(e.quote for e in extra if e.usage == "reason"),
            "kind": claim_kind(card.question, answer),
            "scope": scope,
            "knowledge_key": identity(card.subject, scope),
            "status": "uncertain"
            if card.status == "uncertain" or separate or len(answer) > _LIMIT
            else "reference",
            "hint": "",
            "reviewable": False,
            "evidence": _distinct((card.evidence[0], *support, *extra)),
        }
    )


_POLARITY = re.compile(
    r"(?P<deny>禁止|不得|不允许|不能|不可以|不可)"
    r"|\b(?P<modal>can(?:not| not|['’]t)|may not|must (?:not|never)|will not|do not|does not|"
    r"disabled|inactive|forbidden|prohibited)\b",
    re.IGNORECASE,
)
_AFFIRMATIVE = {
    "cannot": ("can", "may"),
    "can not": ("can", "may"),
    "can't": ("can", "may"),
    "can’t": ("can", "may"),
    "may not": ("may", "can"),
    "must not": ("must", "can", "may"),
    "must never": ("must", "can", "may"),
    "forbidden": ("allowed", "permitted"),
    "prohibited": ("allowed", "permitted"),
    "will not": ("will",),
    "disabled": ("enabled",),
    "inactive": ("active",),
}


def _plain_assertion(text: str) -> str:
    value = without_contrast(clean_list_prefix(text).strip().rstrip("。."))
    value = re.sub(r"^yet ", "", value, flags=re.IGNORECASE)
    value = re.sub(r"(?<!不)(允许|可以)(全程|始终)(?=[\u3400-\u9fff])", r"\2\1", value)
    # Only sentence-initial function words change case after a conjunction.
    # Case-sensitive identifiers inside the assertion remain untouched.
    return re.sub(r"^(?:The|A|An|If|When|In|On|It|They|We|You) ", lambda m: m[0].lower(), value)


def _positive_forms(value: str) -> tuple[str, ...]:
    """Only test a literal reversal. Preserve actors, quantities and all qualifications."""
    match = _POLARITY.search(value)
    if not match or _POLARITY.search(value, match.end()):
        return ()
    head, tail = value[: match.start()], value[match.end() :]
    if match["deny"]:
        return tuple(head + token + tail for token in ("可以", "允许", "能", "可", "必须"))
    token = match["modal"].lower()
    if token in {"do not", "does not"}:
        verb = re.match(r" ([a-z]{2,32})\b", tail)
        if not verb:
            return ()
        word = verb[1]
        if token == "does not":
            word += "es" if word.endswith(("ch", "sh", "ss", "x", "o")) else "s"
        return (head + word + tail[verb.end() :],)
    return tuple(head + positive + tail for positive in _AFFIRMATIVE[token])


def _opposing_claims(lines: Sequence[Evidence]) -> list[Evidence]:
    """Compare whole statements across lines, or both clauses of a single line."""
    statements: dict[str, Evidence] = {}
    for line in lines:
        if len(line.quote) <= _LIMIT:
            statements.setdefault(_plain_assertion(line.quote), line)
    disputed = []
    for value, line in statements.items():
        if not _POLARITY.search(value):
            continue
        for other in _positive_forms(value):
            if other in statements:
                disputed.extend((line, statements[other]))
        # Never carry a separated action into another sentence. Its trigger
        # could be on the opposite side of that sentence's comma.
        pair = _CLAUSE.split(value, maxsplit=2)
        if len(pair) == 2:
            a, b = (_plain_assertion(c) for c in pair)
            if a in _positive_forms(b) or b in _positive_forms(a):
                disputed.append(line)
    return [_attribute(s, "support") for s in disputed]


def _guard_replies(
    card: Candidate,
    lines: Sequence[Evidence],
    *,
    object_labels: Sequence[tuple[Evidence, str]] = (),
) -> Candidate:
    """Check independently authored replies, including evidence a proposal omitted."""
    lines = tuple(line for line in lines if line.role == "assistant")
    if card.status == "incomplete" or not lines:
        return card
    scopes = tuple(scope_of(line.quote) for line in lines)
    scope = combined_scope(card.scope, *scopes)
    mixed = ambiguous_scope(scope)
    if scope != card.scope:
        card = card.model_copy(update={"scope": scope, "knowledge_key": identity(card.subject, scope)})
    withheld = tuple(
        _attribute(line, "context")
        for line, declared in zip(lines, scopes, strict=True)
        if uncertain(line.quote) or mixed and declared != "unspecified"
    )
    if withheld and card.status not in {"missing", "conflict"}:
        card = card.model_copy(
            update={
                "status": "uncertain",
                "reviewable": False,
                "hint": "",
                "evidence": _distinct((*card.evidence, *withheld)),
            }
        )
    if len(lines) == 1:
        if card.answer and _opposing_claims(lines):
            return card.model_copy(update={"status": "conflict", "reviewable": False, "hint": ""})
        return card
    if (
        card.answer
        and card.correction
        and len({line.ref for line in lines}) == 1
        and len({line.quote for line in lines}) > 1
    ):
        # A proposal may cite the initial claim and omit the following correction.
        # Keep every distinct source span available for adjudication.
        quoted = {(e.ref, e.start, e.end) for e in card.evidence}
        others = tuple(_attribute(s, "context") for s in lines if (s.ref, s.start, s.end) not in quoted)
        card = card.model_copy(
            update={
                "status": "conflict",
                "reviewable": False,
                "hint": "",
                "evidence": _distinct((*card.evidence, *others)),
            }
        )
    if card.answer and card.status != "conflict" and numbered_options(card.question, lines):
        # A menu of alternatives isn't a series of corrections. Retain the exact
        # values and labels, without teaching any one of them as the sole answer.
        return _list_reference(card, lines, scopes)
    sources: dict[str, list[Evidence]] = defaultdict(list)
    seen: dict[tuple[str, str], Evidence] = {}
    objects = _serial_objects(lines)
    # A page boundary can leave one or two members of a longer verified
    # sequence. Only spans on this page can participate in comparisons.
    objects.update(object_labels)
    if (
        not card.answer
        or _ASKS_FOR_ID.search(card.question)
        or any(e in objects for e in card.evidence if e.usage == "support")
    ):
        objects = {}
    anchors = _opposing_claims(lines)
    for line in lines:
        sources[line.ref].append(line)
        if len(line.quote) > _LIMIT:
            continue
        value = clean_list_prefix(line.quote)
        # The adverb can describe another situation. It cannot reconcile
        # different quantities stated for the same subject and action.
        frame = assertion_frame(_ALTERNATIVE.sub("", value))
        # An ancillary list can name multiple objects. Keep their identifiers
        # distinct, but compare all measurements for the same object as before.
        prior = seen.setdefault((frame, objects.get(line, "")), line)
        if prior is line or len(frame) < 4:
            continue
        previous = clean_list_prefix(prior.quote)
        before, after = ordered_quantities(previous), ordered_quantities(value)
        if (
            (negated(previous) != negated(value) or before != after)
            and before[:-1] == after[:-1]
            and scope_of(previous) == scope_of(value)
        ):
            anchors.extend((_attribute(prior, "support"), _attribute(line, "support")))
    conflict = bool(anchors)
    if len(sources) == 1 and not conflict:
        # Numbering alone does not prove alternatives. Check for contradictory
        # claims above before treating the paragraphs as a single reference.
        if card.answer and card.status != "conflict" and _numbered_paragraphs(lines):
            return _list_reference(card, lines, scopes)
        return card
    claims: dict[str, Candidate] = {}
    for group in sources.values():
        support = _select_support(group, card.question)
        answer = clean_list_prefix(support.quote)
        scope = scope_of(answer)
        if scope == "unspecified":
            scope = card.scope
        assertion = card.model_copy(
            update={
                "answer": answer,
                "scope": scope,
                "kind": claim_kind(card.question, answer),
                "correction": bool(CORRECTION.search(answer)),
                "status": "reference",
            }
        )
        anchors.append(_attribute(support, "support"))
        if len(sources) > 1 and (reason := _explanation(group, support, card.question)):
            anchors.append(_attribute(reason, "reason"))
        prior = claims.setdefault(scope, assertion)
        if prior is not assertion and compare(prior, assertion).freeze:
            conflict = True
    if not conflict and len(claims) == 1:
        return card
    return card.model_copy(
        update={
            "status": "conflict" if conflict or card.status == "conflict" else "uncertain",
            "reviewable": False,
            "hint": "",
            "evidence": _distinct((*card.evidence, *anchors)),
        }
    )


def _explanation(
    lines: Sequence[Evidence],
    supporting: Evidence | None,
    question: str = "",
    *,
    headers: dict[str, str] | None = None,
) -> Evidence | None:
    if not supporting or supporting.role != "assistant" or len(lines) < 2:
        return None
    if headers is None:
        headers = _repeated_context(lines)
    secondary = _serial_objects(lines)
    alternatives = _alternatives(lines)
    claim = clean_list_prefix(supporting.quote)
    extension = None
    for line in lines:
        if (
            line == supporting
            or line.ref != supporting.ref
            or headers.get(line.ref) == line.quote
            or question_reply(question, clean_list_prefix(line.quote))
            or len(line.quote) > _LIMIT
            or line in secondary
            or line in alternatives
        ):
            continue
        text = clean_list_prefix(line.quote)
        if (
            EXCEPTION.search(text)
            or CORRECTION.search(text)
            or named_prerequisite(text)
            or _QUALIFICATION.search(text)
            or SCOPE_LIMIT.search(text)
            or REQUIREMENT.search(text)
            and not _CAUSAL.search(text)
            or not discoverable(text)
        ):
            continue
        if _CAUSAL.search(text) or (_FOLLOWS.search(text) and EXPLANATION.search(text)):
            return line
        if (
            extension
            or not 0 <= line.start - supporting.end <= 2
            or not _WHY.search(question)
            or _QUANTITY.search(text)
            or CONDITION.search(text)
            or claim_kind(question, text) != "principle"
            or not (EXPLANATION.search(text) or _EFFECT.search(text))
        ):
            continue
        # An unmarked sentence must continue both the question's subject and
        # a distinct mechanism named by the answer. Preserve its wording.
        common = _terms(claim) & _terms(text)
        if len(common) >= 2:
            asked = _terms(question)
            if common & asked and common - asked:
                extension = line
    return extension


def _candidate(
    part: Evidence,
    lines: Sequence[Evidence],
    *,
    complete: bool,
    locale: Locale,
    prompt_scope: str,
    ambiguous: bool,
    override_id: str | None = None,
    preconditions: Sequence[Evidence] = (),
    procedure: Sequence[Evidence] = (),
) -> Candidate:
    question = clean_list_prefix(part.quote)
    evidence = [part]
    headers = _repeated_context(lines)
    supporting = _select_support(lines, question, headers=headers) if lines else None
    attached = False
    if supporting and supporting.ref in headers:
        rule = _rule_span(supporting, headers[supporting.ref])
        if rule is not supporting:
            evidence.append(_attribute(supporting, "context"))
            lines = [rule if line is supporting else line for line in lines]
            supporting = rule
        else:
            # An intact subject shared with a repeated title may be essential
            # to the rule. Keep it as a whole reference, never a bare exercise.
            attached = bool(_shared_prefix(supporting.quote, headers[supporting.ref]))
    answer = clean_list_prefix(supporting.quote) if supporting else ""
    corrections = [_attribute(line, "correction") for line in lines if CORRECTION.search(line.quote)]
    conditions = [
        *(_attribute(line, "condition") for line in preconditions),
        *_conditions(lines, (supporting,) if supporting else ()),
    ]
    exceptions = _exceptions(lines, (supporting,) if supporting else ())
    reason = _explanation(lines, supporting, question, headers=headers)
    if supporting:
        evidence.append(
            _attribute(supporting, "support" if supporting.role == "assistant" else "correction")
        )
    if corrections:
        evidence.extend(_attribute(line, "context") for line in lines if line != supporting)
    if reason:
        evidence.append(_attribute(reason, "reason"))
    if conditions:
        evidence.extend(
            _attribute(line, "reason") for line in explanations(lines) if line != supporting
        )
    evidence.extend((*conditions, *exceptions, *corrections))
    category, domain, scene = categorize(question, answer, locale)
    subject = subject_of(question)
    scope = combined_scope(scope_of(question), prompt_scope, scope_of(answer))
    kind = claim_kind(question, answer)
    limits = _quotes(conditions)
    alternatives = _quotes(exceptions)
    match = _claim_alignment(
        question,
        answer,
        procedure or lines,
        conditions=limits,
        exceptions=alternatives,
    )
    # An explicit learning instruction can stand as a reference even if the
    # adjacent claim omits its subject. It cannot make that claim practiceable
    # or override an incompatible object, property or direction.
    lesson = (
        match == "unlinked"
        and supporting
        and any(piece.ref == supporting.ref and named_prerequisite(piece.quote) for piece in conditions)
    )
    unsafe = (
        ambiguous
        or ambiguous_scope(scope)
        or (supporting is not None and headers.get(supporting.ref) == supporting.quote)
        or match != "support"
        and not lesson
        or any(len(line.quote) > _LIMIT or uncertain(line.quote) for line in (*lines, *preconditions))
    )
    # The standalone Chinese pronoun guard treats 它为 as unresolved.
    # Only an unambiguous preceding identification can account for 它.
    check = question
    if question.startswith("它为") and any(
        p.ref == part.ref and 0 <= part.start - p.end <= 8 and named_subject(p.quote, question)
        for p in preconditions
    ):
        check = question[1:]
    if not complete:
        status = "incomplete"
    elif not answer:
        status = "missing"
    elif corrections and any(item.quote != corrections[-1].quote for item in lines):
        status = "conflict"
    elif unsafe or uncertain(check):
        status = "uncertain"
    elif (
        allowed_for_practice(question, answer, kind, conditions=limits, exceptions=alternatives)
        and match == "support"
        and not corrections
        and not attached
        and not named_prerequisite(answer)
    ):
        status = "ready"
    else:
        status = "reference"
    candidate = Candidate(
        part_id=override_id or part_key(part),
        knowledge_key=identity(subject, scope),
        subject=subject,
        scope=scope,
        question=question,
        answer=answer,
        reason=reason.quote if reason else "",
        conditions=limits,
        exceptions=alternatives,
        hint=hint_for(question, locale) if status == "ready" else "",
        kind=kind,
        status=status,
        reviewable=status == "ready",
        evidence=_distinct(evidence),
        domain=domain,
        scene=scene,
        topic=category.id,
        correction=bool(corrections),
        origin="rules",
        locale=locale,
    )
    return _guard_replies(candidate, lines)


def analyze_turn(
    question: Message,
    answers: Sequence[Message] = (),
    *,
    context: Sequence[Message] = (),
    locale: Locale = "zh-CN",
) -> Analysis:
    """Extract only directly attributable answers from one authorized branch."""
    validate_sources(question, answers, context)
    kind, parts = questions(question)
    correction_ref = None
    material = list(answers)
    if not parts and CORRECTION.search(question.text):
        prior = next((message for message in reversed(context) if message.role == "user"), None)
        if prior:
            _, preceding = questions(prior)
            if len(preceding) == 1:
                correction_ref = part_key(span(question, 0, len(question.text), "correction"))
                parts = preceding
                material.insert(0, question)
    if not parts:
        return Analysis(
            kind=kind, status="no_knowledge" if question.complete else "incomplete", parts=()
        )

    lines = _sentences(material, question if correction_ref else None)
    buckets = _assign(parts, lines)
    unassigned = len(lines) != sum(map(len, buckets))
    complete = question.complete and all(item.complete for item in material if item.role == "assistant")
    declared = user_context(question, parts)
    prompt_scope = scope_of("\n".join(line.quote for line in declared))
    output = tuple(
        _candidate(
            item,
            group,
            complete=complete,
            locale=locale,
            prompt_scope=prompt_scope,
            ambiguous=unassigned,
            override_id=correction_ref,
            preconditions=declared,
        )
        for item, group in zip(parts, buckets, strict=True)
    )
    if not correction_ref and (topic := local_setup(question, parts)):
        output = (_retain_topic(output[0], topic),)
    missing = tuple(item.part_id for item in output if not item.answer)
    if not complete:
        status = "incomplete"
    elif len(missing) == len(output):
        status = "need_context"
    elif missing or unassigned:
        status = "partial"
    else:
        status = "ok"
    return Analysis(
        kind=kind,
        status=status,
        parts=output,
        pending=missing,
        issues=("unassigned_answer",) if unassigned else (),
    )
