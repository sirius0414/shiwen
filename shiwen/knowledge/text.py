"""Source spans and language-neutral identifiers for redacted messages."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterator, Sequence
from hashlib import sha256
from typing import Literal

from ..retrieval.terms import folded
from .types import SPLIT_VERSION, Evidence, Locale, Message, MessageKind


def identifier(namespace: str, *parts: str | int) -> str:
    encoded = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
    return f"{namespace}_{sha256(encoded).hexdigest()[:32]}"


def localized(locale: Locale, zh: str, en: str) -> str:
    return zh if locale == "zh-CN" else en


def normalized(text: str) -> str:
    return folded(text).rstrip("！？…")


def literal(text: str) -> str:
    """Keep distinctions such as variable case, exponents and mathematical signs."""
    return unicodedata.normalize("NFC", text).strip()


def validate_sources(question: Message, answers: Sequence[Message], context: Sequence[Message]) -> None:
    if question.role != "user":
        raise ValueError("expected_user_message")
    seen = {question.ref: question}
    for message in (*answers, *context):
        if seen.setdefault(message.ref, message) != message:
            raise ValueError("ambiguous_revision")


def span(message: Message, start: int, end: int, usage: str) -> Evidence:
    return Evidence(
        ref=message.ref,
        role=message.role,
        start=start,
        end=end,
        quote=message.text[start:end],
        usage=usage,
    )


# Mask code for segmentation only. Every output quote is taken from the unmodified text.
_BOUNDARY = re.compile(r"[。？！?!；;\r\n]+|\.(?=\s|$)")
_INLINE = re.compile(r"\x60+[^\x60\n]*\x60+|https?://\S+", re.IGNORECASE)
_LIST = re.compile(r"^\s*(?:[-*•]\s+|(?:[（(]?\d{1,3}(?:[)）、]|[.:：](?!\d)))\s*)")
_COMPOUND = re.compile(
    r"(?:(?:[，,、]\s*)?(?:以及|还有|并且|另外|同时|并|和)|[，,]\s*)(?=(?:为什么|何时|如何|"
    r"什么时候|哪一种|怎样|有没有|能否|是否|多少|怎么))"
    r"|(?:,\s*+|(?<!\s)\s++(?:and|also)\s++)(?=(?:why|when|how|which|what|where|can|does|is|are)\b)",
    re.IGNORECASE,
)
_WHEN = re.compile(r"\bwhen\s+", re.IGNORECASE)
_WHEN_BRIEF = re.compile(
    r"when\s+(?:(?:working|operating|running|playing)\s+)?"
    r"(?:online|offline|indoors|outdoors|connected|disconnected|paused|idle|enabled|disabled|"
    r"in (?:edit|editing|read-only|offline|online) mode)",
    re.IGNORECASE,
)
_WHEN_SUBJECT = re.compile(
    r"^when\s+(?!(?:is|am|are|was|were|has|have|had|do|did|does|may|might|can|could|"
    r"will|would|should|shall|must|to|not|why|where|how|what|who|which)\b)"
    r"(?P<subject>[\w'-]+)\s+(?P<rest>[^,;?!]+)$",
    re.IGNORECASE,
)
_FINITE = re.compile(
    r"^(?:[\w'-]+\s+){0,4}(?:is|am|are|was|were|has|have|had|can|could|will|would|"
    r"should|must|[a-z-]{2,}(?:es|s|ed))\b",
    re.IGNORECASE,
)
_INTERROGATIVE = re.compile(
    r"[?？]|(?:哪里|为何|几种|什么|为啥|为什么|怎样|如何|怎么|多少|何时|能否|是否|可否|有没有|"
    r"哪种|哪些|解释一下|请解释|讲讲|说明一下|请说明|吗[。！]?$)"
    r"|^(?:please\s+)?(?:how|what|why|when|where|which|does|do|explain|describe|"
    r"can|could|should|would|is|are|compare|tell me about)\b",
    re.IGNORECASE,
)
_REQUEST = re.compile(
    r"^(?:麻烦|请|帮我|把|帮忙|给我|替我|现在就|修改|生成|运行|执行|写一|查一下|整理|"
    r"展示|创建|删除|调整|改一下|添加|去掉|请你|继续|优化|更新|翻译|找出|画一)"
    r"|^(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?(?:make|fix|run|change|create|"
    r"delete|remove|write|update|install|add|generate|set|show|translate|list|find|move|"
    r"deploy|implement|open|download|summarize|look up|calculate|derive|deduce)\b",
    re.IGNORECASE,
)
_OPERATION = re.compile(
    r"^(?:请|麻烦|能否|可以|你能|能不能|能)[你否]?(?:帮忙|帮我|替我|把|修改|生成|执行|运行|"
    r"安装|删除|创建|写|调整|下载|查一下|查询|读取|部署|翻译|给我写)"
    r"|^(?:帮我|替我|请把|请你把|运行|执行|部署|安装|创建|删除|生成|下载|提交|修改|调整|把)"
    r"|^(?:请)?将(?!来|要|会|于)[^。！？\n]{1,64}(?:改|设|调整|移|放|放入|整理|变更|换|删除|转|写|保存|记录|添加|更新|导出|发给|列出)"
    r"|^(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?(?:make|fix|run|change|create|"
    r"delete|remove|write|update|install|add|generate|set|translate|move|deploy|implement|"
    r"download|look up|show me|find me)\b",
    re.IGNORECASE,
)
# A completed setup can introduce an independent question about placement.
# Restrict this to bare, bounded scenarios with an explicit interrogative.
_PLACEMENT = re.compile(
    r"^(?:把|将)[^，,。！？\n]{1,56}(?:成|完|好|后|了|放在|摆在|移到)"
    r"[^，,。！？\n]{0,48}(?:[，,][^，,。！？\n]{1,48}){0,2}[，,]\s*"
    r"(?:我|[\u3400-\u9fff]{2,8})?(?:应当|应该|该|应)"
    r"[^，,。！？\n]{1,58}(?:哪里|哪儿|哪一边|哪一侧|什么位置|哪个位置)[？?]$"
)
_AFTER_ACTION = re.compile(
    r"^(?:把|将)[^，,。！？?：:「」“”\n]{2,64}(?:后|时|完|好|前)[，,]\s*"
    r"(?:接下来|然后)?(?:我|我们)?(?:应该|应当|该)?(?:怎样|怎么|如何|可否|能否|何时|哪种|为什么)"
    r"[^，,。！？?「」“”\n]{1,64}[？?]$"
)
_QUOTED_OPERAND = re.compile(
    r'“[^”\n]{1,180}”|「[^」\n]{1,180}」|『[^』\n]{1,180}』|《[^》\n]{1,180}》|"[^"\n]{1,180}"'
    r"|‘[^’\n]{1,180}’|(?<!\w)'[^'\n]{1,180}'(?!\w)"
)
_DIRECT_ACTION = re.compile(
    r"帮忙|帮我|替我|给我|麻烦|请|你|执行|运行|安装|删除|部署|修改|更改|更新|上传|下载|"
    r"查询|调取|查一下|告诉我|看看|给出|保存|复制|另存|改名|重命名|改成|转成|生成|提交|发送|翻译"
)
# A short imperative can ask for a meaning. Keep assignments and code
# creation out of knowledge extraction, even if phrased as a polite question.
_DEFINE = re.compile(
    r"^(?:(?:(?:can|could|would) you )?(?:please )?define\s+|请你?定义(?:一下)?|定义一下)"
    r"\s*([^\n]+)$",
    re.IGNORECASE,
)
_DEFINITION_ACTION = re.compile(
    r"^(?:定义(?:一个|变量|常量|函数|类名|名为)|(?:请你?)?定义(?:一个|一组|新的|并|好))"
    r"|(?:(?:^|\s)(?:my|our|your|new|named|called|as|set|using|then|for me)\b)"
    r"|\b(?:a|an|the)\s+(?:class|function|method|macro|type|variable|enum|constant|interface|"
    r"procedure|table|schema|parameter|command|route|file|rule)\b"
    r"|\b(?:class|function|method|variable|constant|macro|enum|command|array|interface)"
    r"\s+[A-Za-z_]\w*(?:\s+(?:to|that|with|and|in|for)\b|\s*[.?!]?$)"
    r"|变量.+为|名为|命名|(?:变量|常量|函数|类|方法|接口|数组|宏|结构体)\s*[a-z_]"
    r"|并(?:执行|使用|运行|赋|初始)|赋初值|[=:：{}<>\x60]",
    re.IGNORECASE,
)
_TERM = re.compile(r"""^[“‘「《'"]?(?:[\w][\w +/\-’']{1,53}|[\u3400-\u9fff])[”’」》'"]?[.。！!？?]?$""")
_DERIVATION = re.compile(
    r"^(?:(?:请(?:你)?|能否|可以|能不能)?(?:详细|分步|逐步|完整|具体)?(?:推导|证明)"
    r"(?:一下|出)?[^。！？\n]{2,112}(?:公式|关系|结论|定理|性质|不等式|等式|表达式|原理|过程)"
    r"|(?:please )?(?:derive|prove|deduce) (?:the |a |an )?"
    r"[^.?!\n]{0,120}\b(?:formula|relation(?:ship)?|result|identity|equation|theorem|inequality|expression)"
    r"(?: [a-z '-]{1,96})?)[.。？?]?$",
    re.IGNORECASE,
)
_QUANTITY_DERIVATION = re.compile(
    r"^(?:(?:请你?|能否|可以|能不能)?(?:详细|分步|逐步|完整|具体)?推导(?:一下|出)?"
    r"[\u3400-\u9fffA-Za-z0-9 ]{1,80}的"
    r"(?:(?:总|平均|最大|最小|剩余|净)[\u3400-\u9fff]{1,6}|[\u3400-\u9fff]{1,5}[量值率度积比长时速])"
    r"|(?:(?:can|could|would) you )?(?:please )?"
    r"(?:show (?:me )?how to (?:calculate|derive|estimate|compute)|derive|deduce) "
    r"(?:how (?:much|many|long|far)|(?:the |an? )?(?:total|average|mean|remaining|combined|"
    r"maximum|minimum|[a-z-]{2,24} of))(?: [a-z0-9'-]{1,28}){1,14})[。？.?]?$",
    re.IGNORECASE,
)
_DERIVATION_ACTION = re.compile(
    r"并|然后|写入|保存|提交|修改|上传|下载|发送|导出|数据表|"
    r"\b(?:then|edit|export|update|save|upload|download|email|share|spreadsheet|"
    r"database|command|install|delete|modify|change|execute|running|publish)\b",
    re.IGNORECASE,
)
_FORMULA_QUERY = re.compile(
    r"^(?:what (?:is|are) (?:the |an? )?(?:formula|equation|expression)s? (?:for|of) "
    r"|.{1,84}?(?:公式|表达式)(?:是什么|怎么写|怎样表示|如何表示))",
    re.IGNORECASE,
)
_DERIVE_QUERY = re.compile(
    r"^(?:(?:如何|怎样|怎么|能否|可否|能用|请问如何).{0,32}推导"
    r"|(?:how (?:do|can) (?:i|we)|(?:can|could|would) you) (?:please )?derive "
    r"(?:the |an? )?(?:[a-z-]{2,24} of|formula|equation|expression|ratio|total|average|mean)\b)",
    re.IGNORECASE,
)
_DETAILED = re.compile(
    r"分步|逐步|详细|一步步|步骤|过程|"
    r"\b(?:in detail|step[ -]by[ -]step|each step|all steps|show (?:the )?work)\b",
    re.IGNORECASE,
)
_ARTIFACT = re.compile(
    r"代码|脚本|程序|文件|报告|文档|执行|生成|写出|给我|"
    r"\b(?:file|script|code|program|report|document|write|generate|send|create|run)\b",
    re.IGNORECASE,
)
_MARKER = re.compile(r"^\s*(?:\x60{3,}|~{3,})")
_BLOCK = re.compile(r"^\s*>")
_FULL_STOP = re.compile(r"^\s*\d{1,3}\.$")


def _spaces(match: re.Match[str]) -> str:
    return " " * len(match.group())


def prose_segments(message: Message, usage: str = "support") -> Iterator[Evidence]:
    """Preserve offsets, ignoring fenced code and block quotes as independent statements."""
    offset = 0
    fence = ""
    for line in message.text.splitlines(keepends=True):
        marker = _MARKER.match(line)
        if marker:
            delimiter = marker.group().strip()
            if not fence:
                fence = delimiter
            elif delimiter.startswith(fence):
                fence = ""
        elif not fence and not _BLOCK.match(line):
            masked = _INLINE.sub(_spaces, line)
            if usage == "question" and message.split_version >= 3:
                # A question mark inside a quoted operand must not split
                # an edit request before the corresponding closing quote.
                masked = _QUOTED_OPERAND.sub(_spaces, masked)
            elif message.role == "assistant" and ("?" in masked or "？" in masked):
                # A question mark in a quoted title belongs to that title.
                # Only segmentation uses the mask; citations keep the original.
                masked = _QUOTED_OPERAND.sub(
                    lambda m: _spaces(m) if "?" in m[0] or "？" in m[0] else m[0], masked
                )
            start = 0
            for boundary in _BOUNDARY.finditer(masked):
                end = boundary.end()
                if _FULL_STOP.fullmatch(line[start:end]):
                    continue
                yield from _trimmed(message, offset + start, offset + end, usage)
                start = end
            if start < len(line):
                yield from _trimmed(message, offset + start, offset + len(line), usage)
        offset += len(line)


def _trimmed(message: Message, start: int, end: int, usage: str) -> Iterator[Evidence]:
    raw = message.text[start:end]
    start += len(raw) - len(raw.lstrip())
    end -= len(raw) - len(raw.rstrip())
    if start < end and re.search(r"\w", message.text[start:end]):
        yield span(message, start, end, usage)


def clean_list_prefix(text: str) -> str:
    return _LIST.sub("", text, count=1).strip()


def may_join_premise(text: str) -> bool:
    """Cheap prefilter for a possible change of the old question boundaries."""
    if "," in text and _WHEN.search(text):
        return True
    return any(
        _BOUNDARY.search(match.group()) or _COMPOUND.search(match.group())
        for pattern in (_QUOTED_OPERAND, _INLINE)
        for match in pattern.finditer(text)
    )


def _when_premise(lead: str, *, brief: bool = True) -> bool:
    """Recognize a finite clause or an unambiguous short setting."""
    clean = clean_list_prefix(lead)
    if brief and _WHEN_BRIEF.fullmatch(clean):
        return True
    clause = _WHEN_SUBJECT.fullmatch(clean)
    if not clause:
        return False
    subject = clause["subject"].casefold()
    rest = clause["rest"]
    if subject in {"the", "a", "an", "my", "our", "your", "its", "their", "this", "that"}:
        # An article alone cannot stand for the subject of the clause.
        noun = rest.split(maxsplit=1)
        if len(noun) == 1:
            return False
        rest = noun[1]
    return bool(_FINITE.match(rest) or subject in {"i", "we", "they", "you"})


_ACTION_QUERY = re.compile(
    r"^(?:how|where)\s+(?:do|does|did|can|could|would|will|should|must|to|is|are)\b",
    re.IGNORECASE,
)


def question_focus(text: str) -> str:
    """Ignore a temporal adjunct only for intent scoring, never for evidence or IDs."""
    if len(text) > 700 or not (marker := _WHEN.search(text)):
        return text
    if marker.start() == 0:
        lead, sep, body = text.partition(",")
        if not sep or not _ACTION_QUERY.match(body.lstrip()):
            return text
        main = body.lstrip()
        setting = lead
    else:
        main = text[: marker.start()].rstrip()
        if not _ACTION_QUERY.match(main) or re.search(
            r"(?:\b(?:and|or|tell|know|find out|decide|determine|check|predict)|,)$",
            main,
            re.IGNORECASE,
        ):
            return text
        setting = text[marker.start() :].rstrip("?.!")
    if _when_premise(setting) or re.fullmatch(
        r"when\s+[a-z-]{2,}ing\b[^,;?!]*", setting, re.IGNORECASE
    ):
        return main
    return text


def calculation_request(text: str) -> Literal["formula", "derive", "steps"] | None:
    """Distinguish a formula request from a request for explicit reasoning steps."""
    if _FORMULA_QUERY.match(text):
        return "formula"
    if not (
        _DERIVATION.fullmatch(text) or _QUANTITY_DERIVATION.fullmatch(text) or _DERIVE_QUERY.match(text)
    ):
        return None
    if _ARTIFACT.search(text):
        return None
    return "steps" if _DETAILED.search(text) else "derive"


def classify(text: str, *, split_version: int = SPLIT_VERSION) -> MessageKind:
    text = clean_list_prefix(text)
    if _DERIVATION.fullmatch(text):
        return "request" if _ARTIFACT.search(text) else "question"
    if _QUANTITY_DERIVATION.fullmatch(text):
        return "request" if _ARTIFACT.search(text) or _DERIVATION_ACTION.search(text) else "question"
    definition = _DEFINE.fullmatch(text)
    if definition:
        noun = definition[1].strip()
        if _DEFINITION_ACTION.search(text) or not _TERM.fullmatch(noun) or len(noun.split()) > 7:
            return "request"
        return "question"
    if text.startswith("定义") and _DEFINITION_ACTION.match(text):
        return "request"
    if _OPERATION.search(text):
        prompt = _QUOTED_OPERAND.sub(" ", _INLINE.sub(" ", text)) if split_version >= 3 else text
        if not re.search(r"为什么|怎么|如何|原理|解释|why\b|how\b", prompt, re.IGNORECASE):
            if (
                _PLACEMENT.fullmatch(text) or (split_version >= 3 and _AFTER_ACTION.fullmatch(text))
            ) and not _DIRECT_ACTION.search(text):
                return "question"
            return "request"
    if _INTERROGATIVE.search(_INLINE.sub(" ", text)):
        return "question"
    return "request" if _REQUEST.search(text) else "context"


def questions(message: Message) -> tuple[MessageKind, tuple[Evidence, ...]]:
    result: list[Evidence] = []
    kind: MessageKind = "context"
    for item in prose_segments(message, "question"):
        classification = classify(item.quote, split_version=message.split_version)
        if classification == "question":
            start = item.start
            prompt = item.quote
            if message.split_version >= 3:
                prompt = _QUOTED_OPERAND.sub(_spaces, _INLINE.sub(_spaces, prompt))
            for delimiter in _COMPOUND.finditer(prompt):
                end = item.start + delimiter.start()
                lead = message.text[start:end]
                if (
                    message.split_version >= 2
                    and delimiter[0].startswith(",")
                    and _when_premise(lead, brief=message.split_version >= 3)
                ):
                    continue
                if classify(lead, split_version=message.split_version) == "question":
                    yieldable = list(_trimmed(message, start, end, "question"))
                    if yieldable:
                        result.extend(yieldable)
                        start = item.start + delimiter.end()
            result.extend(_trimmed(message, start, item.end, "question"))
        elif classification == "request":
            kind = "request"
    return ("question", tuple(result)) if result else (kind, ())


def part_key(evidence: Evidence) -> str:
    return identifier("part", evidence.ref, evidence.start, evidence.end)
