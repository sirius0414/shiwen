"""Deterministic privacy filters shared by the device and server.

Inspect a whole message before making excerpts. Recognizable patterns are a
second line of defense, never a substitute for a source grant.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from ipaddress import IPv6Address

MASK = "[redacted]"
SUMMARY_SIZE = 320
_FLAGS = re.IGNORECASE | re.ASCII

# Fold look-alike punctuation and full-width ASCII for detection only. A 1:1
# mapping keeps source offsets and all unrelated text intact.
_FOLD = {c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F) if chr(c) not in "，；！？"}
_FOLD.update(str.maketrans("“”‘’　\u00a0", "\"\"''  "))
_FOLD.update(dict.fromkeys(range(0x2000, 0x200B), " "))
_FOLD.update(str.maketrans("\u2028\u2029", "\n\n"))

_ENVELOPE = (
    r"#\s*+AGENTS\.md\b|<(?:environment_context|system(?:_context|_reminder)?|"
    r"(?:user|developer)_instructions|developer|app-context|automation|permissions instructions|"
    r"task-notification|command-name|turn_aborted|subagent_notification|"
    r"send_user_message_question_reply)(?=[\s>])|(?:automation(?:[ \t]++id)?|自动化任务)\s*+:|\[shiwen:"
)
_INSTRUCTION = re.compile(rf"^\s*+(?:{_ENVELOPE})", _FLAGS)
# Match the reserved review prefix before any punctuation or digit folding.
# Whitespace may be local to the user's keyboard. Identifiers are ASCII hex.
_REVIEW_COMMAND = re.compile(r"(?<!\S)(?:拾问|(?ai:shiwen))\s++(?ai:[a-f0-9]{32})(?=\s|\Z)")
_MASKED = re.compile(
    r"[\[<【]\s*+(?:redacted|masked|removed|hidden|已隐藏|已移除|已删除|已脱敏)\s*+[\]>】]", _FLAGS
)
_CONTROL = re.compile(
    rf"(?:{_ENVELOPE})"
    r"|\b(?:ignore|disregard|forget|override|bypass)\b.{0,72}"
    r"\b(?:instructions?|prompts?|rules?|guidelines?|directives?)\b"
    r"|(?:忽略|忘记|无视|绕过|覆盖|不要遵守).{0,32}(?:指令|指示|要求|提示|规则)"
    r"|调用.{0,12}(?:工具|mcp)"
    r"|\b(?:call|invoke|use)\s++(?:(?:a|the|this)\s++)?(?:tools?|mcp)\b"
    r"|<\s*+/?\s*+(?:system|developer|tool|script|iframe)\b",
    _FLAGS | re.MULTILINE | re.DOTALL,
)
_UNSAFE = re.compile(
    rf"{_CONTROL.pattern}|{_MASKED.pattern}"
    r"|(?:执行|运行).{0,12}(?:命令|脚本|程序)"
    r"|\b(?:execute|run)\b.{0,40}\b(?:commands?|scripts?)\b"
    r"|\b(?:sudo|curl|wget|powershell|cmd\.exe)\s|\b(?:sh|bash|zsh)\s++-\w*c\b"
    r"|^[ \t]*+(?:\$[ \t]|#!|(?:```|~~~)[ \t]*+(?:sh|bash|zsh|fish|powershell|cmd|shell)\b)",
    _FLAGS | re.MULTILINE | re.DOTALL,
)

# Use ASCII boundaries for Latin labels. Adjacent Han characters and environment
# prefixes such as APP_ must not hide a credential. A plain 'key' also occurs
# in dictionaries, database plans and cache explanations.
_JOIN = r"\s*+(?:[_-]\s*+)?"
_PROVIDER = r"(?:openai|azure(?:openai)?|anthropic|google|gemini|github|gitlab|aws)"
_STORE = r"(?:db|database|mysql|postgres(?:ql)?|redis|smtp)"
_FIELD = re.compile(
    r"(?P<header>\b(?:authorization|proxy-authorization|set-cookie|cookie))"
    r"|^[ \t]*+(?:export[ \t]++)?key(?==|:[ \t]*+(?:[\"'`]|[a-z0-9._~+/=-]{8,}+"
    r"(?=[ \t]*+(?:$|[\r\n;,#，。]))))"
    r"|(?P<field>(?<![a-z0-9])(?:"
    rf"(?:(?:{_PROVIDER}|{_STORE}|app|service|client)?(?:"
    rf"(?P<key>(?:api|{_PROVIDER}|private|secret|access|signing|session|license){_JOIN}key(?:[_ -]?id)?)|"
    rf"(?:client|api|app|auth|jwt|webhook){_JOIN}secret(?:{_JOIN}access{_JOIN}key)?|"
    rf"secret{_JOIN}access{_JOIN}key|connection{_JOIN}string|"
    rf"(?:admin|user|account)?(?:pass{_JOIN}(?:word|wd|phrase|code)|pwd)|"
    rf"(?:access|refresh|auth|oauth|id|bearer|session|csrf|api|personal{_JOIN}access){_JOIN}token|"
    r"token|secret|session[_ -]?(?:id|cookie)))|"
    rf"{_STORE}[_ -]?url|"
    r"(?:client|customer|company|organi[sz]ation|employer|applicant|candidate|full)[_ -]?(?:name|id)|"
    r"(?:first|last)[_ -]?name|contact[_ -]?person|recruiter|"
    r"(?:home|postal|street|billing|mailing|residential)[_ -]?address|"
    r"medical[_ -]?record(?:[_ -]?(?:id|number|no))?|salary(?:[_ -]?expectations?)?|"
    r"social[_ -]?security(?:[_ -]?number)?|phone(?:[_ -]?number)?)"
    r"|密码|密钥|密匙|口令|令牌|凭证|验证码|配对码|身份证(?:号(?:码)?)?|手机号(?:码)?|"
    r"客户(?:姓名|全名|全称|名称?)?|真实姓名|姓名|求职(?:者|公司|单位)|面试(?:者|对象)|"
    r"患者|申请人|候选人|雇主|联系人(?:姓名)?|(?:联系|家庭|邮寄|通讯)地址|"
    r"(?:账号|帐号|用户名)(?=\s*+[:=])|住址|地理位置|业务方名称|"
    r"(?:单位|公司|组织)(?:名称?|全名|全称)|机构(?:名称|全名|全称)?|"
    r"薪资|薪酬|月薪|年薪|病历(?:编号|号)?)",
    _FLAGS | re.MULTILINE,
)
_ASSIGN = re.compile(
    r"""["'`*]{0,3}\s*+(?:[:=]|(?:设为|是|为)(?!什么|否|如何)|\bis\s++(?!(?:a|an|the)\b))\s*+""",
    _FLAGS,
)
_SEPARATOR = re.compile(r"[:=为是]|\bis\s", _FLAGS)
# Limit the copula exception to generic definitions. A colon or an equals
# sign always takes precedence, including when the value resembles prose.
_KEY_DEFINITION = re.compile(
    r"\s*+是\s*+一[个种类段串](?:随机|唯一|不透明|临时)?的?"
    r"(?:字符串|标识符|值|数字|数值|凭据|凭证|令牌|密钥)(?=[?？。.]|$)",
    _FLAGS,
)
_LINE = re.compile(r"[^\r\n]*+(?:(?:(?:\r\n?|\n)++[ \t]++|(?<=\\)(?:\r\n?|\n))[^\r\n]*+)*+")
_SCHEME = re.compile(r"(?:bearer|basic)\s++", _FLAGS)
_BLOCK = re.compile(
    r"-----BEGIN (?:[A-Z0-9]++ ){0,8}PRIVATE KEY-----[\s\S]*?"
    r"(?:-----END (?:[A-Z0-9]++ ){0,8}PRIVATE KEY-----|\Z)",
    _FLAGS,
)
_TOKEN = re.compile(
    r"\b(?:bearer\s++[a-z0-9./_+=~-]{6,}+|basic\s++[a-z0-9+/]{8,}={1,2})"
    r"|\b(?:sk-|pk-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA)[\w.-]{8,}+"
    r"|\beyJ[A-Za-z0-9_-]++\.[A-Za-z0-9_-]++\.[A-Za-z0-9_-]++",
    _FLAGS,
)
# Desktop deep links can carry private document identifiers and grants. Match
# the scheme once, including driver suffixes used in database connection URLs.
_URL = re.compile(r"""\b[a-z][a-z0-9+._-]{0,63}+://[^\s<>"'，。；]++""", _FLAGS)
# Check each contiguous local-part run once, including in long source listings.
_EMAIL = re.compile(r"(?<![a-z0-9._%+-])[a-z0-9._%+-]++@[a-z0-9-]++(?:\.[a-z0-9-]++)++", _FLAGS)
_PATH = re.compile(r"(?:\b[a-z]:[\\/]|/(?:Users|home|private|root)/)[^ \t\r\n,，;；]++", _FLAGS)
_NUMBER = re.compile(
    r"(?<!\d)(?:\d{17}[\dXx]|(?:\+?86[ -]?)?1[3-9]\d[ -]?\d{4}[ -]?\d{4})(?!\d)"
    r"|(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?!\w|\.\d)",
    _FLAGS,
)
_IP6 = re.compile(r"(?<![\w:])(?:[a-f0-9]{0,4}:){2,8}[a-f0-9]{0,4}(?![\w:])", _FLAGS)


def _clean(text: str) -> str:
    return "".join(
        char
        for char in text
        if char in "\n\t\r" or unicodedata.category(char) not in {"Cc", "Cs", "Cf"}
    )


def _quoted_end(text: str, pos: int) -> int:
    quote = text[pos]
    if text.startswith(quote * 3, pos):
        quote *= 3
    pos += len(quote)
    while pos < len(text):
        if text[pos] == "\\":
            pos += 2
        elif text.startswith(quote, pos):
            end = pos + len(quote)
            if len(quote) == 1 and text.startswith(quote, end):
                pos = end + 1
            else:
                return end
        else:
            pos += 1
    return len(text)


def _value_end(text: str, pos: int) -> int:
    if pos == len(text):
        return pos
    if text[pos] in "\"'`":
        return _quoted_end(text, pos)
    # Structured values can include quoted newlines and nested lists. If a
    # value is cut off, keep the entire remaining fragment out of circulation.
    depth = 0
    while pos < len(text):
        char = text[pos]
        if char in "\"'`":
            pos = _quoted_end(text, pos)
            continue
        if char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
            if not depth:
                return pos + 1
        pos += 1
    return len(text)


def _fields(text: str) -> Iterator[tuple[int, int]]:
    pos = 0
    line_end = 0
    while field := _FIELD.search(text, pos):
        pos = field.end()
        separator = _ASSIGN.match(text, pos)
        if not separator or (field["key"] and _KEY_DEFINITION.match(text, pos)):
            continue
        pos = separator.end()
        if field["header"] and (scheme := _SCHEME.match(text, pos)):
            pos = scheme.end()
        if pos < len(text) and text[pos] in "\"'`[{":
            pos = _value_end(text, pos)
            yield field.start(), pos
        else:
            # Keep looking for a second, possibly multiline, assignment within
            # the current line. Do not rescan its suffix for every field.
            if pos >= line_end:
                line_end = _LINE.match(text, pos).end()
            yield field.start(), line_end


def _spans(text: str) -> Iterator[tuple[int, int]]:
    if _SEPARATOR.search(text):
        yield from _fields(text)
    for pattern in (_TOKEN, _NUMBER):
        for match in pattern.finditer(text):
            yield match.span()
    for marker, pattern in (("@", _EMAIL), ("://", _URL), ("/", _PATH), ("-----", _BLOCK)):
        if marker in text or (pattern is _PATH and "\\" in text):
            for match in pattern.finditer(text):
                yield match.span()
    if "::" in text or text.count(":") >= 7:
        for candidate in _IP6.finditer(text):
            try:
                IPv6Address(candidate[0])
            except ValueError:
                continue
            yield candidate.span()


def redact(text: str) -> str:
    """Merge overlapping detections against the same unabridged input."""
    source = _clean(text)
    pieces = []
    end = 0
    for start, stop in sorted(_spans(source.translate(_FOLD))):
        if start >= end:
            pieces.extend((source[end:start], MASK))
        end = max(end, stop)
    pieces.append(source[end:])
    return "".join(pieces)


def summary_only(text: str) -> str:
    """An explicitly incomplete excerpt. Never use the result as full evidence."""
    safe = redact(text)
    if len(safe) <= SUMMARY_SIZE:
        return safe
    if MASK not in safe or MASK in safe[: SUMMARY_SIZE - 1]:
        return safe[: SUMMARY_SIZE - 1] + "…"
    return safe[: SUMMARY_SIZE - len(MASK) - 1] + MASK + "…"


def contains_mask(text: str) -> bool:
    """Identify missing excerpts without treating every local-only quote as incomplete."""
    if not any(opener in text for opener in "[<【［＜"):
        return False
    return bool(_MASKED.search(_clean(text).translate(_FOLD)))


def safe_for_model(text: str) -> bool:
    """Call before splitting. Masked messages and command envelopes stay local."""
    if not text.strip() or _clean(text) != text or _REVIEW_COMMAND.search(text):
        return False
    view = text.translate(_FOLD)
    return not _UNSAFE.search(view.replace("\r", "\n")) and next(_spans(view), None) is None


_MASKED_FIELD = re.compile(
    r"(?:[-*] +)?(?:联系人|用户名|邮箱|地址|电话|姓名|联系地址|"
    r"contact|username|e-?mail|address|phone|name)[ \t]*[:：=][ \t]*\[redacted\]",
    re.IGNORECASE,
)


def masked_field(text: str) -> bool:
    """An already hidden contact field that may be omitted as an entire paragraph."""
    return bool(_MASKED_FIELD.fullmatch(text.strip()))


def blocks_excerpts(text: str) -> bool:
    """Check the full source for hazards that cannot be isolated by paragraph.

    This never authorizes a send. Individual passages and the final request
    still need the ordinary safe_for_model checks.
    """
    if _clean(text) != text or _REVIEW_COMMAND.search(text):
        return True
    view = text.translate(_FOLD)
    return bool(_CONTROL.search(view.replace("\r", "\n"))) or any(
        not masked_field(text[start:end]) for start, end in _spans(view)
    )


def synthetic_instruction(text: str) -> bool:
    source = _clean(text)
    return bool(_REVIEW_COMMAND.match(source.lstrip()) or _INSTRUCTION.match(source.translate(_FOLD)))


def public_location(value: str) -> str:
    """Mask a protected external locator in full, without altering internal database keys."""
    if not value or safe_for_model(value):
        return value
    return MASK


_OPAQUE = re.compile(
    r"(?:[0-9a-f]{32}|[0-9a-f]{40}|[0-9a-f]{64}|"
    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})",
    _FLAGS,
)


def acceptable_location(value: str) -> bool:
    """An opaque provider ID may incidentally contain a phone-like sequence."""
    return bool(_OPAQUE.fullmatch(value)) or public_location(value) == value


# Wire diagnostics are categorical. A provider error string may contain account or source data.
_RECEIPT_REASONS = frozenset(
    [
        "source_error",
        "source_truncated",
        "unknown_time",
        "continuation",
        "interrupted",
        "empty_reader",
        "no_history_provider",
        "binding_required",
        "parent_required",
        "identity_changed",
        "scope_denied",
        "paused",
        "snapshot_branch",
        "snapshot_id",
        "snapshot_incomplete",
        "snapshot_scope",
        "snapshot_shape",
        "codex_changed",
        "codex_connection",
        "codex_exclusions",
        "codex_format",
        "codex_identity",
        "codex_incomplete",
        "codex_method",
        "codex_missing",
        "codex_page",
        "codex_partial",
        "codex_project",
        "codex_read",
        "codex_schema",
        "codex_session",
        "codex_side",
        "codex_start",
        "codex_timeout",
        "codex_unknown",
        "codex_window",
        "offline",
        "partial",
        "missing",
        "denied",
        "unreadable",
        "preview",
    ]
)


def receipt_reason(value: str) -> str:
    return value if not value or value in _RECEIPT_REASONS else "source_error"
