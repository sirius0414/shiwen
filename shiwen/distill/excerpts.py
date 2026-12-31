"""Conservative recovery of verbatim prose beside detachable, local-only material."""

from __future__ import annotations

import re

from ..knowledge.policy import CONDITION, CORRECTION, EXCEPTION
from ..knowledge.quantities import negated
from ..privacy import MASK, blocks_excerpts, contains_mask, masked_field, safe_for_model

# Ingest can consume the closing parenthesis of a URL. Never infer its
# destination or keep its label. Match the entire reference, not a bare mask.
_LINK = re.compile(r"!?\[[^\[\]\r\n]{1,160}\][ \t]*\([ \t]*\[redacted\]\)?")
_FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")
_SHELL = re.compile(r"(?:sh|bash|zsh|shell|console|fish|powershell|cmd|terminal)", re.IGNORECASE)
_OUTPUT = re.compile(r"(?:text|plaintext|output|log)", re.IGNORECASE)
_LABEL = re.compile(
    r"(?:[>*#-]+[ \t]*)?(?:示例(?:命令|代码|输出)?|命令示例|参考(?:资料|链接|来源)?|来源|相关链接|"
    r"(?:运行|执行)(?:下面|以下|示例)(?:的)?命令|(?:command |shell |code )?examples?|"
    r"sample output|sources?|references?|links?)[:： *]*",
    re.IGNORECASE,
)
_CRITICAL = re.compile(
    r"纠正|撤回|补充|改口|相反|不对|改正|也不|否定|不能|不应|不得|并非|无效|仅限|仅在|前提|例外|"
    r"\b(?:withdraw|retract|rather than|no|without|only|caveat|unless|warning|erratum)\b",
    re.IGNORECASE,
)
_REQUEST = re.compile(
    r"链接|网址|命令|脚本|凭证|密钥|账号|联系方式|日志|报错|输出结果|代码怎么写|"
    r"\b(?:url|links?|commands?|scripts?|credentials?|password|address|logs?|error message)\b",
    re.IGNORECASE,
)
_DEPENDS = re.compile(
    r"(?:上述|以上|以下|下面|前面|上面|这个|该)(?:的)?(?:代码|内容|示例|命令|链接|输出|日志)|"
    r"(?:见|点击|打开|访问)(?:此|该|下面的)?链接|如下[：:]|"
    r"\b(?:(?:code|command|output|link|example) (?:above|below)|see (?:the )?(?:link|example))\b",
    re.IGNORECASE,
)
_EXPLAINS = re.compile(
    r"因为|原因|作用|原理|因此|在于|取决于|意味着|区别|本质|导致|用于|表示|先决|防止|"
    r"\b(?:because|means|explains?|causes?|prevents?|depends?|therefore|whereas|refers to)\b",
    re.IGNORECASE,
)
_COMPLETE = re.compile(r"[。！？!?]|[.](?:[)\]\"'”*]*\s|[)\]\"'”*]*$)")
_SEPARATOR = re.compile(r"(?:\r?\n[ \t]*){2,}")
_SENTENCE_END = re.compile(r"[。！？.!?][”’\"')）*]*$")


def _critical(text: str) -> bool:
    return negated(text) or any(
        test.search(text) for test in (CORRECTION, CONDITION, EXCEPTION, _CRITICAL)
    )


def _fences(text: str) -> list[tuple[int, int]] | None:
    """Recognize balanced blocks. An ambiguous fence cannot excuse an unsafe line."""
    blocks = []
    marker = ""
    start = pos = 0
    shell = output = False
    for line in text.splitlines(keepends=True):
        end = pos + len(line)
        match = _FENCE.fullmatch(line.rstrip("\r\n"))
        if match:
            run, tag = match.groups()
            if not marker:
                start, marker = pos, run
                shell = bool(_SHELL.fullmatch(tag.strip()))
                output = bool(_OUTPUT.fullmatch(tag.strip()))
            elif run.startswith(marker) and not tag.strip():
                if shell or (output and contains_mask(text[start:end])):
                    blocks.append((start, end))
                elif not safe_for_model(text[start:end]):
                    return None
                marker = ""
            else:
                return None
        pos = end
    return None if marker else blocks


def _omit_paragraph(text: str, start: int, end: int) -> tuple[int, int] | None:
    block = text[start:end]
    if masked_field(block):
        return start, end
    links = list(_LINK.finditer(block))
    if not links or len(links) != block.count(MASK):
        return None
    # Check each original span beside a reference. The full message was
    # already checked for instructions and unmasked sensitive fields.
    for fragment in block.split(MASK):
        if fragment.strip() and not safe_for_model(fragment):
            return None
    after = _LINK.sub("", block[links[0].start() :])
    if not after.strip(" \t\r\n，。；、()（）.,;:*+-"):
        prefix = block[: links[0].start()].rstrip()
        if _SENTENCE_END.search(prefix) and not _critical(block[links[0].start() :]):
            return start + links[0].start(), end
    # Embedded references take their paragraph with them. Never drop
    # qualifications, corrections or steps from the answer.
    if _critical(block) or re.search(r"(?m)^\s*(?:\d+[.、)]|第.{1,4}步)", block):
        return None
    return start, end


def _caption(line: str, before_example: bool) -> bool:
    if _LABEL.fullmatch(line):
        return True
    # A short introductory label directly before a standalone example is
    # not evidence. Keep qualifiers and numbered steps out of this exception.
    return bool(
        before_example
        and line.endswith((":", "："))
        and len(line) <= 64
        and not _COMPLETE.search(line)
        and not _critical(line)
        and not re.search(r"\d|步骤|第.{1,3}步|[?？]", line)
        and safe_for_model(line)
    )


def prose(question: str, text: str) -> tuple[tuple[int, str], ...]:
    """Return non-overlapping source ranges or refuse the entire reply."""
    if safe_for_model(text):
        return ((0, text),)
    if not text.strip() or blocks_excerpts(text) or _REQUEST.search(question):
        return ()
    fences = _fences(text)
    if fences is None:
        return ()
    removed = []
    cursor = 0
    for left, right in [*fences, (len(text), len(text))]:
        if left != right:
            block = text[left:right]
            if _critical(block):
                return ()
            removed.append((left, right))
        boundaries = [(m.start(), m.end()) for m in _SEPARATOR.finditer(text, cursor, left)]
        for end, following in [*boundaries, (left, right)]:
            if end > cursor and contains_mask(text[cursor:end]):
                span = _omit_paragraph(text, cursor, end)
                if not span:
                    return ()
                removed.append(span)
            cursor = following
    if not removed or len(removed) > 48:
        return ()
    # Drop an adjacent standalone caption. Preserve source offsets even
    # when several independent excerpts originate in the same message.
    ranges = []
    examples = {start for start, _ in fences}
    cursor = 0
    for left, right in [*sorted(removed), (len(text), len(text))]:
        chunk = text[cursor:left].rstrip()
        if right != left and _caption(chunk.rsplit("\n", 1)[-1].strip(), left in examples):
            chunk = chunk.rpartition("\n")[0].rstrip()
        if chunk.strip():
            start = cursor + len(chunk) - len(chunk.lstrip())
            body = chunk.lstrip()
            if (
                not safe_for_model(body)
                or _DEPENDS.search(body)
                or body.endswith((":", "：", "…", "..."))
            ):
                return ()
            ranges.append((start, body))
        cursor = right
    if not any(
        _COMPLETE.search(value) and len(value) >= 12 and (not fences or _EXPLAINS.search(value))
        for _, value in ranges
    ):
        return ()
    return tuple(ranges)
