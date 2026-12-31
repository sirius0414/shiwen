"""Reject missing coverage, cross-unit evidence, and unsupported response fields."""

from __future__ import annotations

import re
import unicodedata

from pydantic import ValidationError

from ..gateway import GatewayError
from ..knowledge.policy import dependent_clause, unanswered
from ..knowledge.quantities import negated, quantities
from ..knowledge.text import classify
from ..privacy import contains_mask, safe_for_model
from .contract import Draft, Reading
from .packets import Request


def _check(ok: object, code: str = "invalid_output") -> None:
    if not ok:
        raise GatewayError(code)


def _ids(values: list[str], allowed: set[str], *, empty=False) -> set[str]:
    ids = set(values)
    _check((empty or ids) and len(ids) == len(values) and ids <= allowed)
    return ids


def _prose(req: Request, text: str, limit: int, *, empty=False) -> None:
    if empty and text == "":
        return
    _check(len(text) <= limit and text.strip() and (req.stored or safe_for_model(text)))


_ROUTES = {
    "reusable": "candidate",
    "transient": "record",
    "project_only": "project",
    "missing_context": "need",
}


def _read(req: Request, obj: Reading) -> dict:
    src = req.payload
    _check(obj.packet == src["packet"])
    if obj.overflow:
        return {"overflow": True}
    units = {u["id"]: {p["ref"] for p in u["parts"]} for u in src["core"]}
    core = set().union(*units.values())
    refs = set(req.refs)
    covered: set[str] = set()
    _check(len(obj.items) <= 48 and len(obj.changes) <= 32)
    output = obj.model_dump(by_alias=True)
    for saved, item in zip(output["items"], obj.items, strict=True):
        own = _ids(item.units, set(units))
        covered.update(own)
        cited = _ids(item.refs, refs)
        _check(all(cited & units[u] for u in own))
        _check((cited & core) <= set().union(*(units[u] for u in own)))
        saved["route"] = _ROUTES[item.route]
        saved["need"] = item.why if item.route == "missing_context" else ""
        _prose(req, item.focus, 240, empty=item.route == "transient")
        _prose(req, item.why, 240 if saved["need"] else 360)
        # The model can suggest direct reuse. Only the original pair supplies the references.
        saved["copy"] = []
        if all(req.refs[ref].line.context_only for ref in cited & core):
            saved.update(route="record", need="")
            continue
        if (
            item.verbatim
            and item.route == "reusable"
            and len(own) == 1
            and item.units[0] in src["eligible"]
            and cited == units[item.units[0]]
        ):
            saved["copy"] = [p["ref"] for u in src["core"] if u["id"] in own for p in u["parts"]]
    _check(covered == set(units), "incomplete")
    for change in obj.changes:
        origin = _ids(change.source, core)
        target = _ids(change.target, refs, empty=True)
        # A reply may narrow its own advice, but cannot erase its only source.
        _check(origin != target or change.kind == "limit")
        _prose(req, change.effect, 360)
    return output


_PROJECT = re.compile(
    r"(?:本|此|这个|这套|该|当前(?:的)?|我们(?:的)?)\s*(?:项目|仓库|代码库|工程|应用)"
    r"|\b(?:this|our|current)\s+(?:project|repo|repository|codebase|app|application)\b",
    re.IGNORECASE,
)
_LOOKUP = re.compile(
    r"是否|吗[?？。. ]*$|什么|哪个|哪一|哪种|多少"
    r"|\b(?:is|are|has|have|does|do|can|which|what)\b",
    re.IGNORECASE,
)
_EXPLANATION = re.compile(
    r"为什么|为何|原因|怎么|怎样|如何|方法|原理|步骤|一般|通常|如果|当.+时|因为|所以|通过|首先|例如|区别|判断"
    r"|\b(?:why|how|because|if|when|unless|first|generally|usually|compare|steps?|example|means?)\b",
    re.IGNORECASE,
)
_DANGLING = re.compile(
    r"^(?:但是|不过|然后|那么|所以|如何|这个|那个|为什么|but|however|then|why|this|that)[?？.!。 ]*$"
    r"|^(?:但是|不过|那么|然后|所以)[，, ]*(?:为什么|怎么|如何|这个|那个|它)"
    r"|^(?:but|then|however|so)[, ]+(?:why|how|what|which|it|that)\b"
    r"|上述|前面那个|as (?:above|before)\b",
    re.IGNORECASE,
)
_DEPENDENT = re.compile(
    r"^(?:好[，,。 ]|是的|对[，,。]|如前|它|这样|以上|该项目|这个|那个|第[一二三四]个|是[。！]|不[，。])"
    r"|^(?:yes|no|it|they|this|that|above|these|those|as (?:above|mentioned))\b",
    re.IGNORECASE,
)
_ACK = re.compile(
    r"^(?:好的?|可以|是|是的|对|不是|不对|没错|没有|成功|完成|已完成|已处理|"
    r"ok(?:ay)?|done|sure|correct|yes|no|confirmed|completed|understood)[。！.! ]*$",
    re.IGNORECASE,
)
_LIMIT = re.compile(
    r"只有|仅(?:在|限|当)|除非|只(?:能|在|对|适用于)|前提|必须|不适用|例外|"
    r"\b(?:only|unless|except|must|provided|requires?)\b",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"(?<!\d)[+-]?\d+(?:[.,]\d+)*(?:[%％])?")
_SIGNAL = re.compile(r"[\u3400-\u9fff]|[^\W\d_]{3,}", re.UNICODE)


def standalone(text: str) -> bool:
    clean = text.strip().lstrip("#>*- ").strip()
    return (
        len(clean) > 1
        and not _DANGLING.search(clean)
        and not _PROJECT.search(clean)
        and any(ch.isalnum() for ch in clean)
    )


def project_lookup(question: str, answer: str) -> bool:
    """A short, scoped fact cannot become a general lesson by dropping the project name."""
    return bool(
        len(question) <= 160
        and len(answer) <= 180
        and _PROJECT.search(question)
        and _LOOKUP.search(question)
        and not _EXPLANATION.search(question + "\n" + answer)
        and not re.search(r"[\n\r`]", answer)
        and (_PROJECT.search(answer) or _ACK.fullmatch(answer.strip()) or len(answer) <= 28)
    )


def can_quote(question: str, answer: str) -> bool:
    return (
        standalone(question)
        and standalone(answer)
        and classify(question) == "question"
        and not _ACK.fullmatch(answer.strip())
        and not dependent_clause(answer)
        and not unanswered(answer)
        and not _DEPENDENT.search(question.strip())
        and not _DEPENDENT.search(answer.strip())
        and len(question.splitlines()) == 1
        and question.count("?") + question.count("？") <= 1
        and not answer.strip().endswith(("…", "...", "?", "？"))
    )


def _words(text: str) -> set[str]:
    return set(_SIGNAL.findall(unicodedata.normalize("NFKC", text).casefold()))


_STOP = re.compile(r"(?:[\n。！？!?;；]|\.(?=\s|$))")


def _sentence(text: str, start: int, end: int) -> str:
    """Inspect both sides of the quote in the original, including across packet edges."""
    left = 0
    for boundary in _STOP.finditer(text):
        if boundary.end() <= start:
            left = boundary.end()
        elif boundary.end() >= end:
            return text[left : boundary.end()]
    return text[left:]


def _meaning(text: str, quotes: list[str], sentences: list[str]) -> None:
    support = " ".join(quotes)
    # These are necessary conditions, not a fact check.
    _check(set(_NUMBER.findall(text)) <= set(_NUMBER.findall(support)), "unsupported_claim")
    _check(quantities(text) <= quantities(support), "unsupported_claim")
    _check(negated(text) == negated(support), "unsupported_claim")
    _check(not _LIMIT.search(support) or _LIMIT.search(text), "unsupported_claim")
    words, originals = _words(text), _words(support)
    if (
        words
        and originals
        and any("\u3400" <= w <= "\u9fff" for w in words)
        == any("\u3400" <= w <= "\u9fff" for w in originals)
    ):
        _check(words & originals, "unsupported_claim")
    for quote, sentence in zip(quotes, sentences, strict=True):
        _check(not sentence.strip().endswith(("?", "？")), "unsupported_claim")
        _check(not negated(sentence) or negated(quote), "unsupported_claim")
        _check(not _LIMIT.search(sentence) or _LIMIT.search(text), "unsupported_claim")


def _write(req: Request, obj: Draft) -> dict:
    src = req.payload
    _check(obj.candidate == src["candidate"])
    if obj.overflow:
        return {"overflow": True}
    refs = set(req.refs)
    direct = {p["ref"] for p in src["direct"]}
    events = {e["id"]: e for e in src["must_check"]}
    _check(len(obj.checks) == len(events) and {e.id for e in obj.checks} == set(events), "incomplete")
    applied = []
    for check in obj.checks:
        event = events[check.id]
        cited = _ids(check.refs, refs)
        _check(set(event["source"]) <= cited and direct & cited, "incomplete")
        if check.result == "unresolved":
            _check(obj.status != "draft", "unsupported_claim")
        if check.result == "applied":
            applied.append(event)
    _prose(req, obj.reason, 480)
    _check(len(obj.need) <= 8 and (obj.status != "missing_context" or obj.need))
    for gap in obj.need:
        _prose(req, gap, 320)
    _check(not obj.practice or (src["practice_allowed"] and obj.status == "draft"))
    if obj.status != "draft":
        _check(not (obj.claims or obj.title or obj.question))
        return obj.model_dump() | {"status": _ROUTES.get(obj.status, obj.status)}
    _check(not obj.need and not src["gaps"] and 1 <= len(obj.claims) <= 12)
    _prose(req, obj.title, 128)
    _prose(req, obj.question, 400)
    _check(not contains_mask(obj.title) and not contains_mask(obj.question), "unsupported_claim")
    _check(standalone(obj.title) and standalone(obj.question), "unsupported_claim")
    _check(not _DEPENDENT.search(obj.question.strip()), "unsupported_claim")
    partial = any(part.line.omitted for part in req.refs.values())
    if partial:
        _check(not any(claim.kind == "step" for claim in obj.claims), "unsupported_claim")
    output = obj.model_dump()
    has_answer = False
    used = set()
    for item, claim in zip(output["claims"], obj.claims, strict=True):
        _prose(req, claim.text, 850)
        _check(not contains_mask(claim.text), "unsupported_claim")
        if claim.kind == "answer":
            _check(
                not _ACK.fullmatch(claim.text.strip()) and not unanswered(claim.text),
                "unsupported_claim",
            )
        _check(1 <= len(claim.evidence) <= 10)
        roles = set()
        quotes, sentences = [], []
        cited = set()
        for saved, e in zip(item["evidence"], claim.evidence, strict=True):
            _check(e.ref in refs and e.ref not in cited)
            part = req.refs[e.ref]
            _prose(req, e.quote, 640)
            pos = part.text.find(e.quote)
            _check(pos >= 0 and part.text.find(e.quote, pos + 1) == -1, "unsupported_claim")
            roles.add(part.line.role)
            quotes.append(e.quote)
            start = part.start + pos
            sentences.append(_sentence(part.line.text, start, start + len(e.quote)))
            cited.add(e.ref)
            saved.pop("quote")
            origin = part.line.offset + start
            saved.update(start=origin, end=origin + len(e.quote), role=part.line.role)
        _check(
            roles
            == {"assistant": {"assistant"}, "personal": {"user"}, "both": {"user", "assistant"}}[
                claim.basis
            ],
            "unsupported_claim",
        )
        _meaning(claim.text, quotes, sentences)
        if claim.kind == "answer" and direct & cited:
            if partial:
                _check(
                    any(req.refs[r].line.role == "assistant" for r in direct & cited),
                    "unsupported_claim",
                )
            has_answer = True
        used.update(cited)
    _check(has_answer and all(set(e["source"]) & used for e in applied), "unsupported_claim")
    return output


def validate(req: Request, value: dict) -> dict:
    try:
        if req.stage == "draft":
            if not req.payload["must_check"]:
                value = {"checks": [], **value}
            return _write(req, Draft.model_validate(value))
        return _read(req, Reading.model_validate(value))
    except (ValidationError, KeyError, ValueError, TypeError, ArithmeticError, RecursionError):
        raise GatewayError("invalid_output") from None
