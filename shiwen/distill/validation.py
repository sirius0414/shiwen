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
from .contract import Audit, CheckedArticle, Draft, Evidence, Item, Outline, Reading, Reduction
from .packets import Part, Request


class Rejection(GatewayError):
    """Only program-defined names and positions may be retained on a failed response."""

    def __init__(self, code: str, cause: str, field: str = ""):
        super().__init__(code)
        self.cause = cause
        self.field = field

    def detail(self, prefix: str = "") -> dict:
        return {"cause": self.cause, "field": ".".join(filter(None, (prefix, self.field)))}


def _check(
    ok: object, code: str = "invalid_output", cause: str = "invalid_field", field: str = ""
) -> None:
    if not ok:
        raise Rejection(code, cause, field)


def _ids(values: list[str], allowed: set[str], *, empty=False, field="refs") -> set[str]:
    ids = set(values)
    _check(
        (empty or ids) and len(ids) == len(values) and ids <= allowed,
        cause="invalid_reference",
        field=field,
    )
    return ids


def _prose(req: Request, text: str, limit: int, *, empty=False, field="text") -> None:
    if empty and text == "":
        return
    _check(len(text) <= limit and text.strip() and (req.stored or safe_for_model(text)), field=field)


_ROUTES = {
    "reusable": "candidate",
    "transient": "record",
    "project_only": "project",
    "missing_context": "need",
}


def _clean(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value.strip() for value in values))


def _item(req: Request, item: Item, units: dict[str, set[str]], core: set[str]) -> tuple[dict, bool]:
    source = req.payload
    names = _clean(item.units)
    refs = _clean(item.refs)
    # Repair swapped fields only when both complete typed sets prove the transposition.
    if names and refs and set(names) <= core and set(refs) <= units.keys():
        names, refs = refs, names
    # A single-part unit has just one possible source. Never invent a choice of speaker.
    if (
        len(names) == 1
        and names[0] in units
        and len(units[names[0]]) == 1
        and (not refs or refs == names)
    ):
        refs = list(units[names[0]])
    cited = _ids(refs, set(req.refs))
    linked = [u for u, parts in units.items() if parts & cited]
    # A missing unit index can be recovered from an exact citation. A mismatch
    # between independent turns, or a unit with no citation, needs a fresh decision.
    if not names or (
        set(names) < set(linked) and len({req.refs[r].line.turn for r in cited & core}) == 1
    ):
        names = linked
    own = _ids(names, set(units), field="units")
    _check(own == set(linked), cause="unit_mismatch", field="refs")
    saved = item.model_dump(by_alias=True)
    saved.update(
        route=_ROUTES[item.route],
        need=item.why if item.route == "missing_context" else "",
        units=names,
        refs=refs,
        copy=[],
    )
    _prose(req, item.focus, 240, empty=item.route == "transient", field="focus")
    _prose(req, item.why, 240 if saved["need"] else 360, field="why")
    if all(req.refs[ref].line.context_only for ref in cited & core):
        saved.update(route="record", need="")
    elif (
        item.verbatim
        and item.route == "reusable"
        and len(own) == 1
        and names[0] in source["eligible"]
        and cited == units[names[0]]
    ):
        saved["copy"] = [p["ref"] for u in source["core"] if u["id"] in own for p in u["parts"]]
    return saved, (names != item.units or refs != item.refs)


def _read(req: Request, obj: Reading, *, partial: bool = False) -> dict:
    src = req.payload
    _check(obj.packet.strip() == src["packet"], cause="wrong_packet", field="packet")
    if obj.overflow:
        return {"overflow": True}
    units = {u["id"]: {p["ref"] for p in u["parts"]} for u in src["core"]}
    core = set().union(*units.values())
    _check(len(obj.items) <= 48 and len(obj.changes) <= 32, field="items")
    output = {"packet": src["packet"], "items": [], "changes": [], "overflow": False}
    bad = set()
    failures = []
    fixes = []
    for i, item in enumerate(obj.items, 1):
        try:
            saved, repaired = _item(req, item, units, core)
        except Rejection as error:
            if not partial:
                raise
            implicated = (set(_clean(item.units)) & units.keys()) | {
                u for u, parts in units.items() if parts.intersection(_clean(item.refs))
            }
            bad.update(implicated or units.keys())
            failures.append(error.detail(f"items.{i}"))
            continue
        if repaired:
            fixes.append(f"items.{i}.refs")
        output["items"].append(saved)
    for i, change in enumerate(obj.changes, 1):
        prefix = f"changes.{i}"
        source, target = _clean(change.source), _clean(change.target)
        origin = _ids(source, core, field=prefix + ".source")
        targets = _ids(target, set(req.refs), empty=True, field=prefix + ".target")
        if origin == targets and change.kind != "limit":
            # An amendment inside one part has no distinct earlier target. It
            # must still be checked against every potentially affected topic.
            target = []
        _prose(req, change.effect, 360, field=prefix + ".effect")
        if source != change.source or target != change.target:
            fixes.append(prefix + ".refs")
        output["changes"].append(change.model_dump() | {"source": source, "target": target})
    covered = {u for item in output["items"] for u in item["units"]}
    if missing := units.keys() - covered - bad:
        bad.update(missing)
        failures.append({"cause": "missing_units", "field": "items"})
    if bad:
        _check(partial, "incomplete", "missing_units", "items")
        # Do not split a verdict spanning a retained and an invalid unit.
        while True:
            affected = {
                u for item in output["items"] if bad.intersection(item["units"]) for u in item["units"]
            }
            if affected <= bad:
                break
            bad.update(affected)
        output["items"] = [v for v in output["items"] if not bad.intersection(v["units"])]
        output.update(
            error="incomplete"
            if not (bad & covered) and all(f["cause"] == "missing_units" for f in failures)
            else "invalid_output",
            failed=[u for u in units if u in bad],
            diagnosis=failures[0],
        )
    if fixes:
        output["fixed"] = fixes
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
_PREMISE = re.compile(
    r"如果|若是|假如|仅当|取决于|前提|当[^。！？\n]{1,80}时|\b(?:if|assuming|provided|when)\b",
    re.IGNORECASE,
)
_EXCLUSION = re.compile(
    r"除非|除外|例外|不适用|除.{1,30}以外|\b(?:except|unless|excluding)\b", re.IGNORECASE
)
_CAUTION = re.compile(
    r"不代表|不保证|未必|不一定|并非|难以保证|\b(?:not necessarily|no guarantee)\b", re.IGNORECASE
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


def _spaced(text: str, *, literal: bool) -> tuple[str, list[int]]:
    """Normalize line endings and runs of spaces without removing a word boundary."""
    starts = []
    normalized = []
    for token in re.finditer(r"\r\n|." if literal else r"\r\n| +|.", text, re.DOTALL):
        piece = token[0]
        normalized.append("\n" if piece == "\r\n" else " " if piece.startswith(" ") else piece)
        starts.append(token.start())
    return "".join(normalized), [*starts, len(text)]


def locate(part: Part, quote: str) -> tuple[int, int]:
    source = part.text
    at = source.find(quote)
    if at >= 0:
        _check(source.find(quote, at + 1) < 0, "unsupported_claim", "ambiguous_quote", "quote")
        return part.start + at, part.start + at + len(quote)
    literal = any(char in source or char in quote for char in ("`", "\t"))
    plain, offsets = _spaced(source, literal=literal)
    target, _ = _spaced(quote, literal=literal)
    at = plain.find(target)
    _check(at >= 0, "unsupported_claim", "missing_quote", "quote")
    _check(plain.find(target, at + 1) < 0, "unsupported_claim", "ambiguous_quote", "quote")
    return part.start + offsets[at], part.start + offsets[at + len(target)]


def _meaning(text: str, quotes: list[str], sentences: list[str]) -> None:
    support = " ".join(quotes)
    # These are necessary conditions, not a fact check.
    _check(
        set(_NUMBER.findall(text)) <= set(_NUMBER.findall(support)),
        "unsupported_claim",
        "unsupported_number",
        "text",
    )
    _check(quantities(text) <= quantities(support), "unsupported_claim", "unsupported_quantity", "text")
    _check(negated(text) == negated(support), "unsupported_claim", "changed_negation", "text")
    _check(
        not _LIMIT.search(support) or _LIMIT.search(text), "unsupported_claim", "missing_limit", "text"
    )
    words, originals = _words(text), _words(support)
    if (
        words
        and originals
        and any("\u3400" <= w <= "\u9fff" for w in words)
        == any("\u3400" <= w <= "\u9fff" for w in originals)
    ):
        _check(words & originals, "unsupported_claim", "unrelated_claim", "text")
    for quote, sentence in zip(quotes, sentences, strict=True):
        _check(
            not sentence.strip().endswith(("?", "？")), "unsupported_claim", "quoted_question", "quote"
        )
        _check(
            not negated(sentence) or negated(quote), "unsupported_claim", "changed_negation", "quote"
        )
        for marker in (_LIMIT, _PREMISE, _EXCLUSION, _CAUTION):
            _check(
                not marker.search(sentence) or (marker.search(text) and marker.search(quote)),
                "unsupported_claim",
                "missing_limit",
                "text",
            )


def _locate(req: Request, part: Part, quote: str) -> tuple[int, int]:
    """A selector is local to this request. It cannot address unseen text or another ref."""
    if not req.passages:
        return locate(part, quote)
    options = [p for p in req.passages.values() if p.ref == part.ref]
    if not options:
        return locate(part, quote)
    if quote.strip().startswith("@") and re.fullmatch(r"@[0-9]+", quote.strip()):
        block = req.passages.get(quote.strip())
        _check(block is not None and block.ref == part.ref, cause="invalid_reference", field="quote")
        return block.start, block.end
    # A provider can still return a verbatim quotation. Accept it only inside a
    # visible interval. A window never licenses text in the gap between passages.
    start, end = locate(part, quote)
    cursor = start
    for block in options:
        if block.start <= cursor < block.end:
            cursor = block.end
    _check(cursor >= end, "unsupported_claim", "missing_quote", "quote")
    return start, end


def _outline(req: Request, obj: Outline) -> dict:
    _check(obj.outline == req.payload["outline"], cause="wrong_packet", field="outline")
    if obj.overflow:
        return {"overflow": True}
    pool = {it["id"] for it in req.payload["items"]}
    for topic in obj.topics:
        members = _ids(topic.members, pool, field="members")
        pool.difference_update(members)
        _prose(req, topic.subject, 160, field="subject")
        _check(not contains_mask(topic.subject), field="subject")
    _check(not pool, "incomplete", "missing_units", "members")
    return obj.model_dump()


def _reduce(req: Request, obj: Reduction) -> dict:
    _check(obj.selection == req.payload["selection"], cause="wrong_packet", field="selection")
    if obj.overflow:
        return {"overflow": True}
    values = obj.keep + obj.unrelated + obj.uncertain
    assigned = _ids(values, set(req.passages), field="passages")
    _check(assigned == set(req.passages), "incomplete", "missing_units", "passages")
    return {"omit": obj.unrelated}


def _audit(req: Request, obj: Audit) -> dict:
    _check(obj.audit == req.payload["audit"], cause="wrong_packet", field="audit")
    if obj.overflow:
        return {"overflow": True}
    values = obj.consistent + obj.limitation + obj.conflict + obj.unclear
    assigned = _ids(values, set(req.passages), field="passages")
    _check(assigned == set(req.passages), "incomplete", "missing_units", "passages")
    return {
        "accepted": not (obj.limitation or obj.conflict or obj.unclear),
        "conflict": bool(obj.conflict),
    }


def _segment(req: Request, obj: Evidence) -> dict:
    _check(req.payload["segment"] == obj.segment, cause="wrong_packet", field="segment")
    if obj.overflow:
        return {"overflow": True}
    _check(
        len(obj.selections) == len(req.refs) and {s.ref for s in obj.selections} == set(req.refs),
        "incomplete",
        "missing_units",
        "selections",
    )
    marked = {}
    for item in obj.selections:
        part = req.refs[item.ref]
        _check(
            len(item.quotes) <= 10 and (item.relation == "relevant") == bool(item.quotes),
            field="quotes",
        )
        spans = []
        for quote in item.quotes:
            _prose(req, quote, 1000, field="quotes")
            start, end = _locate(req, part, quote)
            spans.append([start, end])
        marked[part.ref] = {"relation": item.relation, "spans": spans}
    return {"marked": marked}


def _claim(
    req: Request, item: dict, claim, refs: set[str], partial: bool, direct: set[str]
) -> set[str]:
    _prose(req, claim.text, 850)
    _check(not contains_mask(claim.text), "unsupported_claim", "unrelated_claim", "text")
    if claim.kind == "answer":
        _check(
            not _ACK.fullmatch(claim.text.strip()) and not unanswered(claim.text),
            "unsupported_claim",
            "unrelated_claim",
            "text",
        )
    _check(1 <= len(claim.evidence) <= 10, field="evidence")
    roles = set()
    excerpts = []
    cited = set()
    spans = set()
    for index, (saved, e) in enumerate(zip(item["evidence"], claim.evidence, strict=True), 1):
        ref = e.ref.strip()
        _check(
            ref in refs and (req.editorial or ref not in cited),
            cause="invalid_reference",
            field=f"evidence.{index}.ref",
        )
        part = req.refs[ref]
        _prose(req, e.quote, 640, field=f"evidence.{index}.quote")
        try:
            start, end = _locate(req, part, e.quote)
            _check(
                (ref, start, end) not in spans, cause="invalid_reference", field=f"evidence.{index}.ref"
            )
            spans.add((ref, start, end))
        except Rejection as exc:
            exc.field = f"evidence.{index}.quote"
            raise
        roles.add(part.line.role)
        excerpts.append(Part(ref, part.line, start, end))
        cited.add(ref)
        saved.pop("quote")
        saved.update(
            ref=ref, start=part.line.offset + start, end=part.line.offset + end, role=part.line.role
        )
    _check(
        roles
        == {"assistant": {"assistant"}, "personal": {"user"}, "both": {"user", "assistant"}}[
            claim.basis
        ],
        "unsupported_claim",
        "wrong_basis",
        "basis",
    )
    if req.editorial:
        # Verify both halves of a split sentence together only when their source
        # offsets touch exactly. Keep the individual citations for navigation.
        joined = []
        for piece in sorted(excerpts, key=lambda p: (p.line.mid, p.start, p.end)):
            if (
                joined
                and piece.line == joined[-1].line
                and piece.start == joined[-1].end
                and not piece.line.omitted
            ):
                piece = Part(piece.ref, piece.line, joined.pop().start, piece.end)
            joined.append(piece)
        excerpts = joined
    _meaning(
        claim.text,
        [p.text for p in excerpts],
        [_sentence(p.line.text, p.start, p.end) for p in excerpts],
    )
    if (partial or req.editorial) and claim.kind == "answer" and direct & cited:
        _check(
            any(req.refs[r].line.role == "assistant" for r in direct & cited),
            "unsupported_claim",
            "missing_direct",
            "evidence",
        )
    return cited


def _write(req: Request, obj: Draft | CheckedArticle) -> dict:
    src = req.payload
    _check(obj.candidate.strip() == src["candidate"], cause="wrong_packet", field="candidate")
    if obj.overflow:
        return {"overflow": True}
    refs = set(req.refs)
    direct = {p["ref"] for p in src["direct"]}
    events = {e["id"]: e for e in src["must_check"]}
    _check(
        len(obj.checks) == len(events) and {e.id for e in obj.checks} == set(events),
        "incomplete",
        "missing_change",
        "checks",
    )
    published = obj.status in ("draft", "method", "reference")
    applied = []
    for check in obj.checks:
        event = events[check.id]
        cited = _ids(check.refs, refs)
        _check(
            set(event["source"]) <= cited and direct & cited, "incomplete", "missing_change", "checks"
        )
        if check.result == "unresolved":
            _check(not published, "unsupported_claim", "missing_change", "checks")
        if check.result == "applied":
            applied.append(event)
    _prose(req, obj.reason, 480, field="reason")
    _check(len(obj.need) <= 8 and (obj.status != "missing_context" or obj.need))
    for gap in obj.need:
        _prose(req, gap, 320, field="need")
    _check(not obj.practice or (src["practice_allowed"] and obj.status == "draft"))
    if not published:
        _check(not (obj.claims or obj.title or obj.question))
        return obj.model_dump() | {"status": _ROUTES.get(obj.status, obj.status)}
    _check(not obj.need and not src["gaps"] and 1 <= len(obj.claims) <= 12)
    _prose(req, obj.title, 128, field="title")
    _prose(req, obj.question, 400, field="question")
    _check(not contains_mask(obj.title) and not contains_mask(obj.question), "unsupported_claim")
    _check(
        standalone(obj.title) and standalone(obj.question),
        "unsupported_claim",
        "unclear_subject",
        "title",
    )
    _check(
        not _DEPENDENT.search(obj.question.strip()), "unsupported_claim", "unclear_subject", "question"
    )
    partial = any(part.line.omitted for part in req.refs.values())
    if partial:
        _check(not any(claim.kind == "step" for claim in obj.claims), "unsupported_claim")
    output = obj.model_dump()
    has_answer = False
    used = set()
    for index, (item, claim) in enumerate(zip(output["claims"], obj.claims, strict=True), 1):
        try:
            cited = _claim(req, item, claim, refs, partial, direct)
        except Rejection as exc:
            exc.field = f"claims.{index}." + exc.field
            raise
        if claim.kind == "answer" and direct & cited:
            has_answer = True
        used.update(cited)
    _check(has_answer, "unsupported_claim", "missing_direct", "claims")
    _check(
        all(set(e["source"]) & used for e in applied), "unsupported_claim", "missing_change", "checks"
    )
    if req.editorial:
        form = "concept" if obj.status == "draft" else obj.status
        if form == "method" and len(obj.claims) == 1 and obj.claims[0].kind == "answer":
            form = "reference"
        output.update(form=form, status="reference" if form == "reference" else "draft")
    return output


def validate(req: Request, value: dict, *, partial: bool = False) -> dict:
    try:
        if "audit" in req.payload:
            return _audit(req, Audit.model_validate(value))
        if "selection" in req.payload:
            return _reduce(req, Reduction.model_validate(value))
        if "outline" in req.payload:
            return _outline(req, Outline.model_validate(value))
        if "segment" in req.payload:
            return _segment(req, Evidence.model_validate(value))
        if req.stage == "draft":
            if not req.payload["must_check"]:
                value = {"checks": [], **value}
            return _write(req, (CheckedArticle if req.editorial else Draft).model_validate(value))
        return _read(req, Reading.model_validate(value), partial=partial)
    except (ValidationError, KeyError, ValueError, TypeError, ArithmeticError, RecursionError):
        raise Rejection("invalid_output", "invalid_field", "response") from None


def checkpoint(req: Request, value: dict) -> dict:
    if req.legacy:
        return validate(req, value)
    try:
        return validate(req, value, partial=True)
    except Rejection as exc:
        return {"error": exc.code, "diagnosis": exc.detail()}
