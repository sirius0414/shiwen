"""Choose a short, attributable setup for an exercise without quoting its solution."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from sqlite3 import Connection, Row

from pydantic import ValidationError

from ..knowledge.activity import alternative_step, local_condition
from ..knowledge.compare import ordered_quantities, setup_quotes
from ..knowledge.policy import discoverable
from ..knowledge.premises import related_setup
from ..knowledge.text import clean_list_prefix
from ..knowledge.types import Candidate
from ..privacy import safe_for_model
from ..retrieval.terms import features

_SETTING = re.compile(
    r"(?:(?:in|for|on) (?:the )?|在|仅限)?(?:production|development|staging|test|demo|local|"
    r"windows|macos|linux|生产|开发|预发布|测试|演示|本地)(?:环境|环境下| environment)?[。.]?",
    re.IGNORECASE,
)
_SOLUTION = re.compile(
    r"答案|解答|结论|正确选项|结果(?:是|为)|即为|等于|所以|因此|故而|"
    r"\b(?:answer|solution|correct option|result is|equals?|therefore|hence)\b|[=⇒→?？]",
    re.IGNORECASE,
)
_PROBABILITY = re.compile(r"概率|几率|\b(?:probability|chance|odds)\b", re.IGNORECASE)
_DERIVE = re.compile(r"推导|推演|\bderive\b", re.IGNORECASE)
_FORMULA = re.compile(
    r"公式|等于|之比|比值|除以|乘以|正弦|正切|余弦|[=⇒→÷×+*/]|"
    r"\b(?:formula|ratio|divide|multiply|sine|cosine|tangent)\b",
    re.IGNORECASE,
)
_VARIABLE = re.compile(
    r"([\u3400-\u9fff]{2})(?=度?固定|不变|变[长短大小高低]|增大|减小|升高|降低)"
    r"|\b([a-z]{3,20}) (?=(?:is |remains? )?(?:fixed|constant|increases?|decreases?)\b)",
    re.IGNORECASE,
)
_RATIO = re.compile(
    r"[零一二三四五六七八九两十百千\d]+分之[零一二三四五六七八九两十百千\d]+|"
    r"\d+\s*[/⁄]\s*\d+|\d+(?:\.\d+)?\s*%|\b0\.\d+"
)


def _fold(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def _discloses(question: str, answer: str, given: str) -> bool:
    """Compare novel words and quantities, retaining input counts for a fraction problem."""
    plain = _fold(given)
    clauses = re.split(r"[。！？；，,;!?\n]|[.](?:\s|$)", answer)
    if any(fact and fact in plain for fact in map(_fold, clauses)):
        return True
    # A count of available objects may also be a numerator in the result. A
    # quoted fraction, probability or percentage is no longer just a count.
    if _PROBABILITY.search(question) and _RATIO.search(answer):
        if _RATIO.search(given) or _PROBABILITY.search(given):
            return True
        answer = next(part for part in reversed(clauses) if _RATIO.search(part))
        answer = _RATIO.sub(" ", answer)
    if set(ordered_quantities(given)).intersection(ordered_quantities(answer)):
        return True
    terms = features(given).words - features(question).words
    # A derivation may use the same named variables as the initial observation.
    # Only exempt standalone fixed/changing variables, never a supplied formula.
    if _DERIVE.search(question) and _FORMULA.search(answer) and not _FORMULA.search(given):
        variables = {match[0].strip().casefold() for match in _VARIABLE.finditer(given)}
        terms = terms - variables
    if not terms.intersection(features(answer).words):
        return False
    if alternative := alternative_step(given, question, answer):
        return _fold(alternative) in plain or bool(terms.intersection(features(alternative).words))
    return True


def usable_setup(
    question: str,
    answer: str,
    conditions: tuple[str, ...],
    exceptions: tuple[str, ...],
    setup: tuple[str, ...],
) -> bool:
    """Check the actual user quotations, never a model's paraphrase or a generated hint."""
    if not setup:
        return True
    if len(setup) > 3 or sum(map(len, setup)) > 440 or not answer.strip():
        return False
    given = "\n".join(setup)
    if any(
        not line
        or len(line) > 220
        or line not in conditions
        or line in exceptions
        or _SOLUTION.search(line)
        or not safe_for_model(line)
        or not discoverable(line)
        or not (
            _SETTING.fullmatch(line) or related_setup(line, question) or local_condition(line, question)
        )
        for line in setup
    ):
        return False
    hidden = [*exceptions, *(line for line in conditions if line not in setup)]
    plain = _fold(given)
    if not plain or any(fact and fact in plain for fact in map(_fold, hidden)):
        return False
    return not _discloses(question, answer, given)


@dataclass(frozen=True, slots=True)
class Setup:
    quoted: tuple[str, ...] = ()
    withheld: bool = False
    # Set only when the complete message is exhausted by these exact quotes
    # and the question. No other source or field can inherit this exception.
    source: tuple[str, str] | None = None


def read_setup(db: Connection, item: Row) -> Setup:
    """Validate against the authorized version's own revision, not a thread or topic search."""
    if not item["conditions"]:
        return Setup()
    row = db.execute(
        """SELECT v.anchor_id,v.candidate,r.text,r.complete,m.role,m.head,m.scope_id,m.id
           FROM versions v JOIN revisions r ON r.id=v.anchor_id JOIN messages m ON m.id=r.message_id
           WHERE v.id=? AND v.knowledge_id=? AND EXISTS (
             SELECT 1 FROM evidence e WHERE e.version_id=v.id AND e.revision_id=v.anchor_id
               AND (e.usage='condition' OR (e.usage='question' AND e.start>0)))""",
        (item["version_id"], item["knowledge_id"]),
    ).fetchone()
    if row is None:
        return Setup()
    blocked = Setup(withheld=True)
    anchor = row["anchor_id"]
    if (
        row["role"] != "user"
        or row["scope_id"] != item["scope_id"]
        or not row["complete"]
        or row["head"] != anchor
    ):
        return blocked
    try:
        card = Candidate.model_validate_json(row["candidate"])
    except ValidationError:
        return blocked
    quotes = setup_quotes(card)
    expected = {
        (e.start, e.end, e.usage, e.quote)
        for e in card.evidence
        if e.ref == anchor and e.role == "user" and e.usage in {"question", "condition"}
    }
    text = row["text"]
    actual = {
        (start, end, usage, text[start:end])
        for start, end, usage in db.execute(
            """SELECT start,end,usage FROM evidence WHERE version_id=? AND revision_id=?
               AND usage IN ('question','condition')""",
            (item["version_id"], anchor),
        )
    }
    questions = [(a, b, quote) for a, b, usage, quote in actual if usage == "question"]
    if (
        expected != actual
        or len(questions) != 1
        or clean_list_prefix(questions[0][2]) != item["question"]
        or card.question != item["question"]
        or any(end > len(text) for _, end, _, _ in actual)
    ):
        return blocked
    if not quotes:
        return Setup()
    boundary = questions[0][0]
    for word in reversed(quotes):
        matches = [
            start
            for start, end, usage, quote in actual
            if usage == "condition"
            and quote == word
            and 0 <= boundary - end <= 8
            and not text[end:boundary].strip()
        ]
        if len(matches) != 1:
            return blocked
        boundary = matches[0]
    visible = usable_setup(
        item["question"],
        item["answer"],
        tuple(item["conditions"].splitlines()),
        tuple(item["exceptions"].splitlines()),
        quotes,
    )
    source = None
    if (
        visible
        and questions[0][2] == item["question"]
        and not text[:boundary].strip()
        and not text[questions[0][1] :].strip()
    ):
        source = row["id"], text
    return Setup(quotes, withheld=not visible, source=source)
