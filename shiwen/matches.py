"""Reconcile chronological question links, independently of claims and study records."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher
from sqlite3 import Connection
from statistics import median

from . import retrieval
from .db import digest, one, prefs, val
from .knowledge.policy import scope_of, subject_of
from .knowledge.premises import compare_setting
from .knowledge.quantities import SMALL_COUNT_WORD, ordered_quantities, small_count
from .privacy import safe_for_model
from .retrieval.policy import classify, intent
from .retrieval.terms import Features, features, folded, inflected_matches

_FRAMING = frozenset(
    [
        "when",
        "where",
        "which",
        "could",
        "would",
        "should",
        "about",
        "please",
        "explain",
        "need",
        "like",
        "want",
        "know",
        "help",
        "make",
        "from",
        "these",
        "that",
        "this",
        "those",
        "your",
        "their",
        "again",
        "give",
        "some",
        "difference",
        "between",
        "with",
        "more",
        "into",
    ]
)

_REWORDING = re.compile(
    r"换(?:一?[个种](?:说法|问法|表述|措辞)|句话说)"
    r"|\b(?:in other words|to rephrase|put another way)\b"
)
_SELF_REPORT = re.compile(
    r"(?:^|[,。!?;:])\s*(?:但|其实|不过|抱歉|可是)?"
    r"(?:我(?:之前|已经|刚才|又|还|也|都|确实|有点|完全|真的|实在){0,4}"
    r"(?:把[^,。!?;:]{1,12})?(?:忘[记了]|没想起|记不清|不记得|记不住)"
    r"|(?:又|有点)?(?:忘了|没想起|记不清|不记得|记不住)"
    r"|(?:but |sorry )?i(?:['’]ve| have| had)?(?: (?:already|just|really|completely|totally)){0,3} "
    r"(?:forgot(?:ten)?|can['’]t (?:recall|remember))\b)"
)
_WHY = re.compile(r"为什么|为何|怎么会|\bwhy\b")
_CAUSE = re.compile(r"为什么|为何|怎么会|\b(?:why|what causes?)\b")
_ASK = re.compile(
    r"为什么|为何|怎么会|怎么|怎样|如何|什么|是否|多少|能否"
    r"|第?[一二三四五六七八九十两\d]+(?:个|次|种)|几(?:个|次|种)"
    r"|\b(?:how many|how much|what causes?|will|its)\b"
)
_ATTRIBUTE = re.compile(r"^what (do|does|did|is|are|was|were) (?:an? |the )?([a-z][a-z -]{2,128})$")
_GIVEN = re.compile(r"^(?:已知|给定|假设|if |given (?:that )?|assume (?:that )?)")
_COUNT = re.compile(
    r"(?:[零一二三四五六七八九十百万两]|千(?![克米]))+|[0-9]+(?:\.[0-9]+)?|" + SMALL_COUNT_WORD,
    re.IGNORECASE,
)
_SETTING = re.compile(
    r"\b(?:when|if|under|in|on|at|during|before|after|using|with|without) (?!detail\b)[^,.!?]{1,512}(?=,|$)"
    r"|^[^,。!?]{2,48}(?:前|后|时|情况下|期间|条件下)(?=,)"
    r"|(?:如果|假如|假设|若|在)[^,。!?]{1,48}(?=,)"
    r"|(?:当|在|使用|用|通过)[^,。!?]{1,24}?(?=时|下|中|期间|更|会|能|容易|如何|怎么|为何|为什么|怎样)"
    r"|(?:\d{3,4}年(?:代)?|[春夏秋冬][季天])"
    r"|^[\u3400-\u9fff]{1,8}(?:地区|区域|[市区县镇省州村])(?=的)"
)
_ELABORATE = re.compile(
    r"再(?:展开|解释|分析|讲讲)|具体(?:解释|说明|讲讲)|更具体|接着问"
    r"|\b(?:(?:how|why) exactly|expand on|go into more detail|walk me through)\b"
)
_DERIVATION = re.compile(
    r"(?:^|[, :。])(?:请|能否?|可否|可以|如何|怎么)[^,。!?不没无]{0,24}(?:推导|推演|证明)"
    r"|\b(?:(?:can|could|would) you |please |how (?:do|can) (?:i|we) )(?:derive|prove)\b"
)
_STEPS = re.compile(
    r"(?:^|[, :。])(?:请|能否?|可以|可否)(?:给出|写出|说明|解释|展示|列出)"
    r"[^,。!?不没无]{0,48}(?:公式|算式|推理|如何算|怎么(?:样)?算|这样算|计算过程|计算步骤)"
    r"|(?:^|[,.!:;] )(?:(?:can|could|would) you |please )?(?:show|explain|give|provide|write)"
    r"(?: me)? (?:the |a |an )?(?:formula|equation|derivation|proof|reasoning|calculation|"
    r"how to (?:calculate|derive|compute|prove))\b"
)
_ASKED_FOR_STEPS = re.compile(
    r"公式|算式|推理|推导|证明|计算过程|计算步骤|(?:如何|怎样|怎么)(?:来)?计算"
    r"|\b(?:formula|equation|proof|derivation|calculation|reasoning|derive|prove)\b"
    r"|\bhow (?:to |(?:do|can|should|could) (?:i|we|you) )(?:calculate|compute)\b"
)
_INTRO = re.compile(
    r"^(?:请|请你|能否)?(?:再|更)?(?:深入|具体|详细|进一步)(?:解释|讲|说|分析)?(?:一点|一些|一下)?[, :]+"
    r"|^(?:(?:can|could|would) you |please )?(?:explain in detail|elaborate)[,: ]+"
    r"|^(?:can|could|would) you (?:please )?(?:show|tell|teach) me "
    r"|^what(?: is|['’]s) the (?:best|easiest|right|correct) way to "
    r"|^(?:请|能否|能不能|麻烦)(?:你)?(?:告诉我|给我解释一下|帮我解释)"
)
_METHOD = re.compile(
    r"^(?:how (?:to|(?:do|can|should|could) (?:i|we|you))|what(?: is|['’]s) the \w+ way to) "
    r"([a-z]{3,}) (?:an? |the |my )?(.+)"
)
_NO_CHANGE = re.compile(
    r"\bwithout (?:changing|modifying|altering) (?:the |my )?([a-z-]+(?: [a-z-]+){0,4})$"
    r"|(?:无需|不必)(?:改动|改变|修改)([^,。!?]{2,16})(?=,|$)"
)
_PRESERVE = re.compile(
    r"\b(?:keep|leave) (?:the |my )?([a-z-]+(?: [a-z-]+){0,4}) (?:intact|unchanged|unmodified|as is)\b"
    r"|(?:保持|维持)([^,。!?]{2,16}?)(?:不变|完整|原状)"
)
_COUNTEREXAMPLE = re.compile(
    r"(?:有时|偶尔).{0,10}(?:不|没|未)|不总是|并非每|例外|反例"
    r"|\b(?:not|[a-z]+n['’]t) (?:always|every|all)\b"
    r"|\b(?:(?:sometimes|occasionally|still) not|counterexamples?|exceptions?)\b"
)
_CONSEQUENCE = re.compile(
    r"^what (?:happens|would happen) to (?:the |an? )?([a-z][a-z -]{4,48}?) (?:when|if)\b"
)
_DEFINITION = re.compile(
    r"^(?:什么是([\u3400-\u9fffa-z0-9]{3,24})|([\u3400-\u9fffa-z0-9]{3,24})是什么"
    r"|what (?:is|are) (?:an? |the )?([a-z][a-z -]{3,59}))$"
)
_LIMIT = re.compile(
    r"\d|[<>≤≥]|仅|只[有要限在]|除非|如果|假如|假设|前提|条件|适用|至少|至多|高于|低于|超过|不足"
    r"|\b(?:if|unless|provided|assuming|except|limited|restricted|above|below|at least|at most)\b"
)
_WITHIN_CLAUSE = re.compile(
    r"^[^,。!?]{2,48}在([^,。!?]{1,48})时[^,。!?]{2,}"
    r"|^[^,.!?]{3,100} (?:when|while) ([^,.!?]{1,96})(?=,|$)"
)
_REQUIREMENT = re.compile(
    r"^only (?:at|in|on|during|under|with|for) (?:the |an? )?([^,.!?]{2,80}?) "
    r"(?:can|may|do|does|is|are|will|would|could)\b"
    r"|\b(?:requires?|needs?|depends? on) (?:the |an? )?([^,.!?]{2,80}?) because\b"
    r"|(?:需要|要求|取决于)([^,。!?]{2,48}?)(?:是?因为|,因为)"
)


def _premise(condition: str, left: str, right: str) -> str | None:
    """Compare the time clause or a requirement already named in both questions."""
    value = folded(condition)
    if not _LIMIT.search(value):
        if match := _REQUIREMENT.search(value):
            subject = match[1] or match[2] or match[3]
            if subject.isascii():
                word = re.compile(rf"\b{re.escape(subject)}\b")
                return subject if word.search(left) and word.search(right) else None
            if subject in left and subject in right:
                return subject
        elif not re.search(r"\bonly\b", value) and (match := _WITHIN_CLAUSE.match(value)):
            return match[1] or match[2]
    return None


def _changed_setting(left: str, right: str) -> bool:
    """Compare the setting separately from the question it qualifies."""
    if left == right:
        return False
    for a, b in zip(_SETTING.finditer(left), _SETTING.finditer(right), strict=False):
        if a[0] == b[0]:
            continue
        if a.start() == 0 and a.end() == len(left):
            continue
        old, new = left[a.end() :], right[b.end() :]
        first, second = left[: a.start()], right[: b.start()]
        if first != second:
            # Permit a small wording change before the same final preposition.
            if old or new or not re.match(r"(?:at|in|on|during|before|after) ", a[0]):
                continue
            if a[0].split()[0] != b[0].split()[0] or first.split()[:1] != second.split()[:1]:
                continue
        elif old != new:
            if a.start() or not old.startswith(",") or not new.startswith(","):
                continue
            first, second = old, new
        if first != second:
            one = features(first).words - _FRAMING
            two = features(second).words - _FRAMING
            if len(one & two) < max(2, 0.6 * max(len(one), len(two))):
                continue
        # Keep the same time or place when only its framing changed.
        location = r"^(?:in|on|during|at) "
        return not _same_order(re.sub(location, "", a[0]), re.sub(location, "", b[0]))
    return False


def _framed(value: str) -> tuple[str, str] | None:
    """Separate a declarative setup or a leading qualifier from a single question."""
    cuts = list(re.finditer(r"。|\.(?=\s)", value))
    if 1 <= len(cuts) <= 3:
        last = cuts[-1]
        head = value[: last.start()]
        if not re.search(r"[!?]|为什么|如何|怎么|\b(?:how|why|what)\b", head):
            return head.strip(), value[last.end() :].strip()
    header, comma, body = value.partition(",")
    if comma and (
        _GIVEN.match(header) or ((setting := _SETTING.match(value)) and setting.end() == len(header))
    ):
        return header, body.strip()
    return None


_SWITCH = re.compile(
    r"^(?:.+\b(?:is|are|was|were|switched|turned) (?:on|off|open|closed|enabled|disabled)"
    r"|.+(?:开|关|开启|打开|关闭|启用|禁用))$"
)
_BINARY = (
    ("on", "off"),
    ("open", "closed"),
    ("enabled", "disabled"),
    ("开启", "关闭"),
    ("打开", "关闭"),
    ("启用", "禁用"),
    ("开", "关"),
)


def _amount(text: str) -> Decimal | None:
    if (count := small_count(text)) is not None:
        return Decimal(count)
    if re.fullmatch(r"(?:0|[1-9]\d{0,15})(?:\.\d{1,12})?", text):
        return Decimal(text)
    return None


def _given_change(left: str, right: str) -> tuple[str, bool]:
    """Align complete counts in order. Never infer an equivalent value across units."""
    if not (a := _framed(left)) or not (b := _framed(right)):
        return left, False
    x, y = _GIVEN.sub("", a[0]), _GIVEN.sub("", b[0])
    if x == y or max(len(x), len(y)) > 512:
        return left, False
    if compare_setting(x, y) in {"direction", "circumstance"}:
        return left, True
    if _SWITCH.fullmatch(x) and _SWITCH.fullmatch(y):
        for op, inv in _BINARY:
            for p, q in ((op, inv), (inv, op)):
                if x.endswith(p) and y.endswith(q) and x[: -len(p)] == y[: -len(q)]:
                    return left, True
    first = tuple(p.strip() for p in _COUNT.split(x))
    second = tuple(p.strip() for p in _COUNT.split(y))
    if not 2 <= len(first) <= 17 or len(first) != len(second):
        return left, False
    if first != second:
        # A single changed slot can be a different object, sign, bound
        # or unit. When several clauses move, keep the original evidence.
        changes = [(l, r) for l, r in zip(first, second, strict=True) if l != r]
        if len(changes) == 1:
            old, now = changes[0]
            return left, not _same_order(old, now)
        return left, False
    # Compare every value in its original position. Never reorder givens.
    for word, other in zip(_COUNT.finditer(x), _COUNT.finditer(y), strict=True):
        for current in (word, other):
            prefix, suffix = current.string[: current.start()], current.string[current.end() :]
            if re.search(
                r"版本|编号|型号|第$|\b(?:version|model|v|no)\s*$|[a-z0-9+./-]$", prefix
            ) or re.match(r"\s+(?:hundred|thousand|million|billion|point)\b", suffix):
                return left, True
            if not re.match(r"^(?:\s*[%\u3400-\u9fff]|\s+[a-z])", suffix):
                quantities = ordered_quantities(current.string[current.start() :])
                if not quantities or not quantities[0][1]:
                    return left, True
        amount = _amount(word[0])
        if amount is None or amount != _amount(other[0]):
            return left, True
    return a[0].removesuffix(x) + y + left[len(a[0]) :], False


def _focus(left: str, right: str, reason: str) -> str | None:
    """Shared background alone cannot establish that the user asked for the same thing."""
    if left == right:
        return None
    # A common noun phrase is inconclusive when the construction and
    # both predicates change (action vs. state or property).
    if (
        (old := _ATTRIBUTE.match(left))
        and (new := _ATTRIBUTE.match(right))
        and old[1].startswith("d") != new[1].startswith("d")
    ):
        one, two = old[2].split(), new[2].split()
        for index, (x, y) in enumerate(zip(one, two, strict=False)):
            if x != y:
                if index >= 2 and not set(one[index:]) & set(two[index:]):
                    return "uncertain"
                break
    if not (a := _framed(left)) or not (b := _framed(right)):
        return None
    before = features(a[0]).words - _FRAMING
    after = features(b[0]).words - _FRAMING
    if len(before & after) < max(3, 0.5 * min(len(before), len(after))):
        return None
    if a[1] == b[1]:
        if not _same_order(a[0], b[0]) and intent(a[0]) == intent(b[0]) == "unknown":
            return "conditions"
        return None
    # Split before tokenizing. Adjacent Han pairs spanning a question
    # word or an ordinal are not reliable evidence for a shared target.
    first = features(_ASK.sub(" ", a[1])).words - _FRAMING
    second = features(_ASK.sub(" ", b[1])).words - _FRAMING
    support = len(first & second) + inflected_matches(first, second)
    if support >= 2 or not first or not second:
        return None
    if support and reason != "unknown":
        return None
    if bool(_CAUSE.search(a[1])) == bool(_CAUSE.search(b[1])):
        if support:
            return "uncertain"
        # Short compounds sometimes share their stems but no whole bigram.
        # Keep these available for comparison without asserting a rewrite.
        common = (set("".join(first)) & set("".join(second))) - (set(a[0]) & set(b[0]))
        if sum("\u3400" <= c <= "\u9fff" for c in common) >= 2:
            return "uncertain"
    return "independent"


def _extends_subject(left: str, right: str) -> bool:
    """A term must become the subject of a new predicate, not just part of a longer name."""
    if scenario := _CONSEQUENCE.match(right):
        before, _, after = left.partition(scenario[1])
        if re.fullmatch(r"(?:why|how) (?:does|do|can|is|are) (?:an? |the )?", before):
            return after.startswith(" ")
    definition = _DEFINITION.fullmatch(left)
    if not definition or _DEFINITION.fullmatch(right):
        return False
    term = definition[1] or definition[2] or definition[3]
    if term in _FRAMING or term not in right:
        return False
    before, _, after = right.partition(term)
    if definition[3]:
        return bool(
            re.fullmatch(r"(?:why|how|when) (?:does|do|can|is|are|would) (?:an? |the )?", before)
            and re.match(
                r" [a-z]+(?:$|ed\b|ing\b|(?: [a-z]+)? (?:to|with|on|in|into|from|by)\b"
                r"| (?:the|an?|its|our|their|one|two|three|many|several|more|less|[0-9]+)\b)",
                after,
            )
        )
    return bool(
        before in {"为什么", "为何"}
        and after
        or not before
        and re.match(r"为什么|为何|如何|怎样|怎么|的.{1,16}(?:有什么|代表|如何|为何)", after)
    )


def delivery_selection(db: Connection, scopes: list[str], kind: str) -> retrieval.Selection:
    """Use the same current grants for history, device lookups and stored vectors."""
    starts = tuple(
        (r[0], r[1])
        for r in db.execute(
            "SELECT id, first_at FROM scopes WHERE enabled AND id IN (SELECT value FROM json_each(?))",
            (json.dumps(scopes),),
        )
    )
    if kind == "message":
        return retrieval.Selection("delivery_messages", "id", starts)
    if kind == "version":
        return retrieval.Selection("delivery_versions", "version_id", starts)
    raise ValueError("invalid delivery type")


@dataclass(frozen=True)
class _Question:
    key: str
    scope: str
    thread: str
    turn: str
    external: str
    sent: int
    title: Features
    parts: frozenset[str]
    knowledge: frozenset[str]
    conditions: frozenset[str]
    embedded: frozenset[str]
    setup: str
    scene: str
    allow_model: bool


@dataclass(frozen=True)
class _Pair:
    earlier: _Question
    later: _Question
    relation: str
    reason: str
    strength: float

    @property
    def order(self) -> tuple:
        # Prefer strong evidence first, then the closest earlier occurrence.
        return self.strength, self.earlier.sent - self.later.sent, self.earlier.key, self.later.key


def _read(db: Connection, mid: str, scope: str | None = None) -> _Question | None:
    row = one(
        db,
        """
        SELECT m.scope_id,m.thread_id,m.turn_id,m.external_id,m.sent_at,m.head,
               s.allow_model AND NOT s.paused AS allow_model,
               coalesce(json_extract(m.manual,'$.scene'),'') AS scene,
               CASE WHEN length(r.text)<=4096 THEN r.text END AS title
        FROM delivery_messages m JOIN scopes s ON s.id=m.scope_id
        JOIN revisions r ON r.id=m.head AND r.message_id=m.id
        JOIN search_documents d ON d.scope_id=m.scope_id AND d.doc_id=m.id AND d.doc_type='message'
        WHERE m.id=? AND (? IS NULL OR m.scope_id=?) AND NOT m.dirty
          AND m.role='user' AND m.kind='question' AND m.day IS NOT NULL
          AND m.precision IN ('turn','message') AND m.sent_at>=s.first_at
          AND r.complete AND NOT d.blocked AND d.text=r.text
    """,
        (mid, scope, scope),
    )
    if not row:
        return None
    parts = list(
        db.execute(
            """
        SELECT p.question,k.id,v.scope,v.conditions,v.exceptions,
               CASE WHEN NOT v.manual AND length(v.conditions)+length(v.exceptions) BETWEEN 1 AND 512
                    THEN instr(v.answer,v.conditions) AND instr(v.answer,v.exceptions) END AS embedded,
               CASE WHEN NOT v.manual AND length(v.conditions) BETWEEN 1 AND 512 AND v.exceptions=''
                    THEN (SELECT e.start FROM evidence e WHERE e.version_id=v.id AND e.revision_id=?
                        AND e.usage='condition' AND e.end-e.start=length(v.conditions) ORDER BY e.end DESC LIMIT 1) END AS setup
        FROM parts p
        LEFT JOIN knowledge k ON k.id=p.knowledge_id AND k.scope_id=?
        LEFT JOIN versions v ON v.id=p.version_id AND v.knowledge_id=k.id
        WHERE p.message_id=? AND length(p.question)<=512
          AND (p.version_id IS NULL OR EXISTS (
              SELECT 1 FROM delivery_versions cited WHERE cited.version_id=v.id
                AND cited.scope_id=k.scope_id AND cited.knowledge_id=k.id))
        ORDER BY p.rowid LIMIT 16
    """,
            (row["head"], row["scope_id"], mid),
        )
    )
    # Never turn the first 512 characters of a long message into a second question.
    title = row["title"]
    if not title:
        if not parts:
            return None
        title = "\n".join(p[0] for p in parts)
    if not safe_for_model(title):
        return None
    qualifiers = {p[2] for p in parts if p[2] and p[2] != "unspecified"}
    embedded = set()
    for p in parts:
        for kind in ("conditions", "exceptions"):
            if not p[kind]:
                continue
            quote = kind + ":" + p[kind]
            qualifiers.add(quote)
            if len(parts) != 1 or p["embedded"] is None:
                continue
            # A separate explanatory sentence may contain the time clause,
            # even if a second sentence was selected as the short answer.
            value = folded(p[kind])
            if p["embedded"] or (
                not p["exceptions"] and _WITHIN_CLAUSE.match(value) and not _LIMIT.search(value)
            ):
                embedded.add(quote)
    declared = scope_of(title)
    if declared != "unspecified":
        qualifiers.add(declared)
    setup = ""
    if (
        row["title"]
        and len(parts) == len(qualifiers) == 1
        and parts[0]["question"].strip()
        and isinstance(start := parts[0]["setup"], int)
        and 0 <= start < len(title)
    ):
        part = parts[0]
        condition = part["conditions"]
        tail = title[start + len(condition) :]
        gap = tail.removesuffix(part["question"])
        if (
            title.startswith(condition, start)
            and len(gap) <= 8
            and not gap.strip()
            and gap.count("\n") < 2
            and tail == gap + part["question"]
        ):
            setup = folded(condition)
    return _Question(
        mid,
        row["scope_id"],
        row["thread_id"],
        row["turn_id"],
        row["external_id"],
        row["sent_at"],
        features(title),
        frozenset(subject_of(p[0]) for p in parts if p[0].strip()),
        frozenset(p[1] for p in parts if p[1]),
        frozenset(qualifiers),
        frozenset(embedded),
        setup,
        row["scene"],
        bool(row["allow_model"]),
    )


def can_reconcile(db: Connection, message_id: str) -> bool:
    return _read(db, message_id) is not None


def _candidates(db: Connection, current: _Question) -> set[str]:
    ids = set()
    if len(current.title.original) <= 512:
        hits = retrieval.search(
            db,
            current.title.original,
            scope_ids=[current.scope],
            doc_types=["message"],
            exclude_ids=[current.key],
            selection=delivery_selection(db, [current.scope], "message"),
            limit=16,
        )
        ids.update(hit.doc_id for hit in hits)
    # Exact occurrences may span years. The top lexical window can contain
    # only recent rows, so also seek both sides of the insertion point.
    for test, order in (("<", "DESC"), (">", "ASC")):
        ids.update(
            r[0]
            for r in db.execute(
                f"""
            SELECT d.doc_id FROM search_documents d INDEXED BY search_by_title
            CROSS JOIN delivery_messages m ON m.id=d.doc_id AND m.scope_id=d.scope_id
            WHERE d.scope_id=? AND d.doc_type='message' AND d.folded_title=? AND NOT d.blocked
              AND m.role='user' AND m.kind='question' AND NOT m.dirty
              AND d.occurred_at {test} ? ORDER BY d.occurred_at {order},d.row_id {order} LIMIT 4
        """,
                (current.scope, current.title.value, current.sent),
            )
        )
    if current.knowledge:
        ids.update(
            r[0]
            for r in db.execute(
                """
            SELECT DISTINCT p.message_id FROM parts p JOIN delivery_messages m ON m.id=p.message_id
            WHERE p.knowledge_id IN (SELECT value FROM json_each(?)) AND m.scope_id=?
              AND m.id<>? AND m.role='user' AND m.kind='question' AND m.sent_at IS NOT NULL
            ORDER BY abs(m.sent_at-?) LIMIT 12
        """,
                (json.dumps(sorted(current.knowledge)), current.scope, current.key, current.sent),
            )
        )
    ids.discard(current.key)
    return ids


def _semantic(scores: list[tuple[str, float]]) -> str | None:
    """A separated neighbor may support a suggestion, never identity or answer reuse."""
    if not scores:
        return None
    key, top = scores[0]
    if len(scores) == 1:
        return key if top >= 0.995 else None
    runner = scores[1][1]
    # On unit vectors, 1 - cosine is proportional to squared distance.
    # Require a quarter less distance than the runner-up and a third
    # less than the local background. Absolute cosine alone is not a
    # confidence score and has a different baseline for each encoder.
    if top - runner < max(0.012, 0.25 * (1 - runner)):
        return None
    background = median(s for _, s in scores[1:])
    if top < 0.48 or top - background < (1 - background) / 3:
        return None
    return key


def _changed_conditions(old: _Question, new: _Question, deeper: bool) -> bool:
    left, right = old.title.value, new.title.value
    changed = old.conditions ^ new.conditions
    if not changed:
        return False
    # Retain the full evidence for feedback identity. Only a quoted part of
    # an automatic explanation can differ without changing the user's setting.
    if not changed <= old.embedded | new.embedded:
        return True
    # Asking for the mechanism or an exception can elicit the first mention
    # of a premise. A separately stated limit still needs comparison.
    if (
        deeper
        and not old.conditions
        and left != right
        and (_COUNTEREXAMPLE.search(right) or all(not _LIMIT.search(folded(c)) for c in changed))
    ):
        return False
    if left == right or not (_WHY.search(left) and _WHY.search(right)):
        return True
    if any(c.startswith("exceptions:") for c in changed):
        return True
    premises = {_premise(c.removeprefix("conditions:"), left, right) for c in changed}
    return None in premises or len(premises) != 1


def _recalled_setup(old: _Question, new: _Question, restated: bool) -> bool:
    """A derivation can restate givens from the original question. Keep the conditions warning."""

    def tokens(value: str) -> list[str]:
        return re.findall(r"[a-z0-9_.+-]+|[零一二三四五六七八九十百千万两]+|[^\s的,。]", value)

    prior, fact = old.title.value, new.setup
    if len(prior) > 512 or (old.conditions and not old.setup):
        return False
    if not fact and not (restated and old.setup and not new.conditions):
        return False
    request = new.title.value.removeprefix(fact)
    if not (_DERIVATION.search(request) or _STEPS.search(request)):
        return False
    if re.search(
        r"[<>≤≥≠±]|不|没|未|无|仅|除非|至少|至多|\b(?:not|never|no|only|unless)\b", prior + " " + fact
    ):
        return False
    if restated:
        return True
    if not new.title.value.startswith(fact) or not prior.startswith(old.setup):
        return False
    if old.setup:
        # A detail can move from the previous question into its last
        # qualifying clause. Require the same opening and final action.
        prefix, _, tail = old.setup.rpartition(",")
        opening, _, detail = fact.rpartition(",")
        if not prefix or prefix != opening or tokens(tail)[-2:] != tokens(detail)[-2:]:
            return False
        prior = prior.removeprefix(old.setup) + ", " + tail
        fact = detail

    source, target = tokens(prior), tokens(fact)
    blocks = SequenceMatcher(None, source, target, autojunk=False).get_matching_blocks()[:-1]
    return (
        len(target) >= 5
        and len(blocks) <= 3
        and all(block.size >= 2 for block in blocks)
        and sum(block.size for block in blocks) == len(target)
    )


def _same_order(left: str, right: str) -> bool:
    """Allow changes to articles and auxiliaries, keeping roles and identifiers intact."""

    def terms(text: str) -> list[str]:
        return re.sub(r"\b(?:a|an|the|can|do|does)\b", " ", text).split()

    first, second = terms(left), terms(right)
    return len(first) == len(second) and all(
        a == b or inflected_matches(frozenset([a]), frozenset([b]))
        for a, b in zip(first, second, strict=True)
    )


def _preserves_object(left: str, right: str) -> bool | None:
    """A negative method constraint may ask to preserve the same object during the same action."""
    avoid, keep = _NO_CHANGE.search(left), _PRESERVE.search(right)
    if not avoid or not keep:
        return None
    if avoid.groups() != keep.groups():
        return False
    other = right[: keep.start()] + " " + right[keep.end() :]
    task = left[: avoid.start()] + " " + left[avoid.end() :]
    if re.search(r"\b(?:not|never|no|without|cannot)\b|n['’]t\b|不|未|无", other + " " + task):
        return False
    if avoid[1]:
        method = _METHOD.match(task)
        if not method:
            return False
        verb = method[1]
        if not re.search(rf"\b(?:{verb}|{verb.removesuffix('e')}ing)\b", other):
            return False
        target = re.split(r" (?:in|on|at|with|from|under) ", method[2], maxsplit=1)[0]
        subjects = features(target).words - _FRAMING
        remaining = features(other).words - _FRAMING
        return bool(subjects & remaining or inflected_matches(subjects, remaining))
    framing = r"如何|怎么|怎样|[ ,:]"
    action = re.sub(framing, "", task)
    return len(action) >= 3 and action == re.sub(framing, "", other)


def _reversed(left: str, right: str, shared: frozenset[str]) -> bool:
    """Require two unique endpoints exchanged around the same predicate."""
    if left == right or not 2 <= len(shared) <= 32:
        return False
    terms = [w for w in shared - _FRAMING if left.count(w) == right.count(w) == 1]
    if len(terms) < 2:
        return False
    first = sorted(terms, key=left.index)
    second = sorted(terms, key=right.index)
    swapped = [w for w, other in zip(first, second, strict=True) if w != other]
    if len(swapped) < 2:
        return False
    start, end = swapped[0], swapped[-1]
    if right.index(end) >= right.index(start):
        return False
    predicate = left[left.index(start) + len(start) : left.index(end)].strip()
    if predicate in {"", "and", "or", "与", "和", "或", "、"}:
        return False
    return predicate == right[right.index(end) + len(end) : right.index(start)].strip()


def _wording(title: Features) -> tuple[str, frozenset[str]]:
    # Do not let a polite opening create a match or drown out a short topic.
    text = _REWORDING.sub(" ", title.value).strip(" ,:")
    body = _INTRO.sub("", text, count=1)
    return text, features(body).words if body != title.value else title.words


def _intent(left: str, right: str, extension: bool) -> str:
    # In "deeper + noun", depth often describes the subject of the question.
    wording = re.sub(
        r"\bdeeper (?!(?:into|on|about|look|explanation|analysis|understanding|dive|insight)\b)(?=[a-z])",
        "",
        right,
    )
    reason = intent(_ELABORATE.sub("深入", wording))
    if reason == "forgot" and not _SELF_REPORT.search(right):
        return "unknown"
    if reason == "unknown" and (
        extension
        or _DERIVATION.search(right)
        or _STEPS.search(right)
        and not _ASKED_FOR_STEPS.search(left)
        or _WHY.search(right)
        and _COUNTEREXAMPLE.search(right)
        and not _COUNTEREXAMPLE.search(left)
    ):
        return "deeper"
    return reason


def _compare(old: _Question, new: _Question, semantic: bool) -> _Pair | None:
    if old.sent >= new.sent or old.scope != new.scope:
        return None
    if old.thread == new.thread and (old.external == new.external or old.turn and old.turn == new.turn):
        return None
    a, b = old.title, new.title
    left, first = _wording(a)
    right, second = _wording(b)
    shared = first & second
    # A spelling variant can support another independent word. It never
    # establishes identity, grants reuse or creates a review event.
    specific = any(len(w) >= 4 and w not in _FRAMING for w in shared)
    support = inflected_matches(first, second) if specific else 0
    lexical = (2 * len(shared) + 1.5 * support) / max(1, len(first) + len(second))
    concepts = a.concepts & b.concepts
    anchored = bool(old.knowledge & new.knowledge or (old.parts & new.parts) - {""})
    extension = _extends_subject(left, right)
    reason = _intent(left, right, extension)
    aligned, changed = _given_change(left, right) if left != right else (left, False)
    if reason != "deeper":
        aligned = left
    reference = retrieval.Document(
        old.key, "message", old.scope, aligned if aligned != left else a.original
    )
    relation, differences, _, _ = classify(b, reference, reason, lexical)
    exact = relation == "same" or a.original == b.original
    # A request for detail can add many terms. In that case also measure
    # how much of the earlier question is still present in the new one.
    retained = len(shared - _FRAMING)
    related = (
        extension
        or reason == "deeper"
        and retained >= max(2, 0.4 * len(first))
        or len(shared) + support >= 2
        and lexical >= 0.28
        or lexical >= 0.5
        and any(len(word) >= 4 for word in shared)
        or len(concepts) >= 2
        or bool(concepts and shared)
        and lexical >= 0.25
    )
    if not (
        exact or anchored or related or semantic or ((changed or aligned != left) and retained >= 3)
    ):
        return None
    focus = _focus(aligned, right, reason)
    if focus in {"independent", "uncertain"} and not (exact or extension):
        # Retain independent support, including its visibility checks. Never
        # let the opening paragraph turn a vector-only link into a text match.
        if focus == "independent":
            if not (anchored or semantic):
                return None
            related = False
        relation = "needs_review"
        differences = tuple(dict.fromkeys((*differences, "needs_review")))
    if (
        not (exact or anchored or semantic or concepts or support or differences)
        and retained == 1
        and (task := _METHOD.match(left))
        and (other := _METHOD.match(right))
        and task[1] == other[1]
        and task[1] in shared - _FRAMING
    ):
        return None
    preserves = None
    if not exact and relation != "different_context" and differences in ((), ("negation",)):
        preserves = _preserves_object(left, right)
        if preserves is None:
            preserves = _preserves_object(right, left)
    if changed or focus == "conditions" or _changed_setting(aligned, right):
        relation = "different_context"
        differences = tuple(dict.fromkeys((*differences, "conditions")))
    elif preserves is not None:
        relation, differences = ("related", ()) if preserves else ("needs_review", ("negation",))
    elif relation != "different_context" and _reversed(left, right, shared):
        relation = "needs_review"
        if reason == "deeper":
            reason = "unknown"
        differences = tuple(dict.fromkeys((*differences, "needs_review")))
    elif reason == "deeper" and differences == ("negation",) and _WHY.search(b.value):
        # An explicit request to explain a counterexample still goes deeper.
        # Keep the polarity warning. Never relax the pre-answer reuse policy.
        relation = "deeper"
    elif relation == "needs_review" and not differences and _same_order(left, right):
        relation = "related"
    if _changed_conditions(old, new, relation == "deeper"):
        if relation != "different_context" and not (
            relation == "deeper" and _recalled_setup(old, new, aligned != left)
        ):
            relation = "different_context" if old.conditions and new.conditions else "needs_review"
        differences = tuple(dict.fromkeys((*differences, "conditions")))
    if old.scene != new.scene:
        if relation != "different_context":
            relation = "different_context" if old.scene and new.scene else "needs_review"
        differences = tuple(dict.fromkeys((*differences, "new_context")))
    if semantic and not (related or exact or anchored):
        basis = "semantic"
    elif exact:
        basis = "same"
    else:
        basis = "rephrased" if anchored or related else "related"
    reasons = [reason] if reason != "unknown" else []
    reasons.extend(differences)
    if basis == "semantic" or not reasons:
        reasons.append(basis)
    strength = 3.0 if exact else 2.0 if anchored else max(lexical, 0.65 if semantic else 0.0)
    return _Pair(old, new, relation, ",".join(reasons), strength)


_CORRECTIONS = """
    SELECT t.decision,rp.text,rn.text,coalesce(json_extract(p.manual,'$.scene'),''),
           coalesce(json_extract(n.manual,'$.scene'),''),p.id,n.id
    FROM matches t INDEXED BY matches_corrections
    CROSS JOIN delivery_messages p ON p.id=t.previous_id AND p.scope_id=?
    CROSS JOIN delivery_messages n ON n.id=t.current_id AND n.scope_id=p.scope_id
    JOIN scopes s ON s.id=p.scope_id AND p.sent_at>=s.first_at
    JOIN revisions rp ON rp.id=p.head AND rp.message_id=p.id AND rp.complete
    JOIN revisions rn ON rn.id=n.head AND rn.message_id=n.id AND rn.complete
    WHERE t.decision IN ('wrong','mute','scenario') AND n.sent_at>p.sent_at
          AND p.role='user' AND n.role='user' AND p.kind='question' AND n.kind='question'
          AND NOT p.dirty AND NOT n.dirty AND length(rp.text)<=4096 AND length(rn.text)<=4096
          AND (rp.revision=1 OR rp.received_at<=t.decided_at)
          AND (rn.revision=1 OR rn.received_at<=t.decided_at)
"""


@dataclass
class _Feedback:
    db: Connection
    muted: set[str]
    corrections: dict[frozenset[tuple[str, str]], list[tuple[str, str, str]]]
    sources: dict[str, _Question | None]

    @classmethod
    def read(cls, db: Connection, scope: str) -> _Feedback:
        choices = cls(db, set(), {}, {})
        for decision, previous, current, old_scene, new_scene, p, n in db.execute(
            _CORRECTIONS, (scope,)
        ):
            first = subject_of(previous)
            if decision == "mute":
                choices.muted.add(first)
            else:
                subjects = frozenset(((first, old_scene), (subject_of(current), new_scene)))
                choices.corrections.setdefault(subjects, []).append((decision, p, n))
        return choices

    def apply(self, pair: _Pair) -> _Pair | None:
        past, now = pair.earlier, pair.later
        first = subject_of(past.title.original)
        subjects = frozenset(((first, past.scene), (subject_of(now.title.original), now.scene)))
        if first in self.muted:
            return None
        for decision, p, n in self.corrections.get(subjects, ()):
            # Read evidence only for a candidate that actually shares a
            # corrected subject. Do not apply an old decision to a new scope.
            for key in (p, n):
                if key not in self.sources:
                    self.sources[key] = _read(self.db, key, past.scope)
            old, new = self.sources[p], self.sources[n]
            if not old or not new:
                continue

            def identity(q: _Question):
                return subject_of(q.title.original), q.scene, q.conditions

            if {identity(old), identity(new)} != {identity(past), identity(now)}:
                continue
            if decision == "wrong":
                return None
            pair = _Pair(past, now, "different_context", "new_context", pair.strength)
        return pair


def _save(db: Connection, mid: str, pair: _Pair | None) -> None:
    """Avoid deleting and reinserting unchanged automatic links on a retry."""
    if not pair:
        db.execute(
            """DELETE FROM matches WHERE current_id=? AND decision IS NULL
               AND NOT EXISTS(SELECT 1 FROM separations x WHERE x.match_id=matches.id)""",
            (mid,),
        )
        return
    prior = pair.earlier.key
    db.execute(
        """DELETE FROM matches WHERE current_id=? AND previous_id<>? AND decision IS NULL
           AND NOT EXISTS(SELECT 1 FROM separations x WHERE x.match_id=matches.id)""",
        (mid, prior),
    )
    db.execute(
        """
        INSERT INTO matches(id,current_id,previous_id,relation,reason)
        VALUES(?,?,?,?,?)
        ON CONFLICT(current_id,previous_id) DO UPDATE SET
            relation=excluded.relation,reason=excluded.reason
        WHERE matches.decision IS NULL
              AND NOT EXISTS(SELECT 1 FROM separations x WHERE x.match_id=matches.id) AND
              (matches.relation<>excluded.relation OR matches.reason<>excluded.reason)
        """,
        (digest("repeat", prior, mid)[:32], mid, prior, pair.relation, pair.reason),
    )


def _reconcile(
    db: Connection,
    mid: str,
    model: str | None,
    *,
    feedback: _Feedback | None = None,
    find_successor: bool = True,
) -> str | None:
    current = _read(db, mid)
    if not current:
        _save(db, mid, None)
        return None
    decided = val(
        db,
        """SELECT 1 FROM matches WHERE current_id=? AND
         (decision IS NOT NULL OR EXISTS(SELECT 1 FROM separations x WHERE x.match_id=matches.id))""",
        (mid,),
    )
    if not find_successor and decided:
        _save(db, mid, None)
        return None
    if feedback is None:
        feedback = _Feedback.read(db, current.scope)
    if not find_successor and len(current.title.original) <= 4096:
        # When replaying a series of identical questions after a correction,
        # one ordered index seek replaces an embedding scan per occurrence.
        previous = val(
            db,
            """SELECT doc_id FROM search_documents INDEXED BY search_by_title
            WHERE scope_id=? AND folded_title=? AND occurred_at<? AND doc_type='message'
                  AND NOT blocked ORDER BY occurred_at DESC,row_id DESC LIMIT 1""",
            (current.scope, current.title.value, current.sent),
        )
        if previous:
            item = _read(db, previous, current.scope)
            if item and item.title.original == current.title.original:
                exact = _compare(item, current, False)
                if exact and (approved := feedback.apply(exact)):
                    _save(db, mid, approved)
                    return None
    scores = []
    if current.allow_model:
        scores = retrieval.neighbors(
            db,
            scope_id=current.scope,
            doc_type="message",
            doc_id=mid,
            model=model,
            selection=delivery_selection(db, [current.scope], "message"),
        )
    candidates = _candidates(db, current)
    candidates.update(key for key, _ in scores)
    visible = {}
    for other in sorted(candidates):
        item = _read(db, other, current.scope)
        if item and item.sent != current.sent:
            visible[other] = item
    close = _semantic([(key, score) for key, score in scores if key in visible])
    before = []
    after = []
    for key, other in visible.items():
        if current.sent > other.sent:
            pair = _compare(other, current, key == close)
            if pair:
                before.append(pair)
        else:
            pair = _compare(current, other, key == close)
            if pair:
                after.append(pair)

    # An explicit decision stays addressable for undo. It wins even if a
    # different source appears after backfill or a model revision changes.
    selected = None
    if not decided:
        for candidate in sorted(before, key=lambda p: p.order, reverse=True):
            selected = feedback.apply(candidate)
            if selected:
                break
    _save(db, mid, selected)
    return max(after, key=lambda p: p.order).later.key if after else None


def reconcile(db: Connection, message_id: str, *, model: str | None = None) -> None:
    """Refresh the edited occurrence and its automatic dependents in one transaction."""
    affected = {
        r[0]
        for r in db.execute(
            "SELECT current_id FROM matches WHERE previous_id=? AND decision IS NULL", (message_id,)
        )
    }
    later = _reconcile(db, message_id, model)
    if later:
        affected.add(later)
    for successor in sorted(affected):
        _reconcile(db, successor, model, find_successor=False)


def after_feedback(db: Connection, previous: dict, decision: str | None) -> None:
    """Apply a correction across existing occurrences, including late arrivals."""
    corrections = {"mute", "wrong", "scenario"}
    mid = previous["current_id"]
    if decision not in corrections and previous["decision"] not in corrections:
        reconcile(db, mid)
        return
    scope = val(db, "SELECT scope_id FROM delivery_messages WHERE id=?", (mid,))
    if not scope:
        return
    feedback = _Feedback.read(db, scope)
    # A short opening can change across reminders. Seek the suffix in the
    # scope's title index, then compare case- and symbol-preserving subjects.
    subjects = {subject_of(previous[name]) for name in ("question", "previous_question")}
    a, b = (folded(subject_of(previous[name])) for name in ("question", "previous_question"))
    touched = {
        key
        for key, text in db.execute(
            """SELECT d.doc_id,d.text FROM search_documents d INDEXED BY search_by_title
                CROSS JOIN delivery_messages m ON m.scope_id=d.scope_id AND m.id=d.doc_id
                WHERE d.scope_id=? AND
                  (substr(d.folded_title,-length(?))=? OR substr(d.folded_title,-length(?))=?)
                  AND d.doc_type='message' AND NOT d.blocked AND m.kind='question'
                  AND NOT m.dirty AND m.role='user' AND length(d.text)<=4096""",
            (scope, a, a, b, b),
        )
        if subject_of(text) in subjects
    }
    touched.update((mid, previous["previous_id"]))
    # Direct and reversed rejected pairs are both silenced. Muting targets
    # a previous question even if the new wording is quite different.
    for current, prior in list(
        db.execute(
            """SELECT current_id,previous_id FROM matches
           WHERE previous_id IN (SELECT value FROM json_each(?)) AND decision IS NULL""",
            (json.dumps(sorted(touched)),),
        )
    ):
        if current not in touched and decision != "mute" and previous["decision"] != "mute":
            continue
        old = _read(db, prior, scope)
        new = _read(db, current, scope)
        if old and new:
            pair = feedback.apply(_Pair(old, new, "related", "unknown", 0))
            if not pair:
                _save(db, current, None)
            elif pair.relation == "different_context":
                _save(db, current, pair)
    if previous["decision"] in corrections:
        # Undo or replacement may restore suggestions removed on an earlier
        # day. Re-evaluate only this subject, never the whole collection.
        for key in sorted(touched):
            _reconcile(db, key, None, feedback=feedback, find_successor=False)
    else:
        reconcile(db, mid)


def enrich(db: Connection, records: list[dict]) -> list[dict]:
    """Attach only unambiguous visible source IDs, never an answer or a grade."""
    from .learning.attempts import is_eligible

    if not records:
        return []
    mids = {row[side + "_id"] for row in records for side in ("previous", "current")}
    separated = dict(
        db.execute(
            """SELECT match_id,decision FROM separations
           WHERE match_id IN (SELECT value FROM json_each(?))""",
            (json.dumps([r["id"] for r in records]),),
        )
    )
    confirmed = prefs(db).confirmed_only
    sources = {}
    for row in db.execute(
        """
        SELECT p.message_id,p.knowledge_id,
               CASE WHEN EXISTS(
                  SELECT 1 FROM evidence e JOIN delivery_versions cited ON cited.version_id=e.version_id
                  WHERE e.version_id=p.version_id AND e.revision_id=m.head AND e.usage='question'
                    AND cited.knowledge_id=p.knowledge_id AND cited.scope_id=m.scope_id
               ) THEN p.version_id END AS version_id,
               active.eligible,active.status,active.verified,active.version_id AS practice_version_id
        FROM parts p CROSS JOIN delivery_messages m ON m.id=p.message_id
        CROSS JOIN knowledge k ON k.id=p.knowledge_id AND k.scope_id=m.scope_id
        CROSS JOIN delivery_versions active ON active.version_id=k.active_id
              AND active.knowledge_id=k.id AND active.scope_id=m.scope_id
        WHERE p.message_id IN (SELECT value FROM json_each(?))
          AND m.role='user' AND m.kind='question' AND NOT m.dirty
          AND NOT EXISTS(SELECT 1 FROM parts other WHERE other.message_id=p.message_id AND other.id<>p.id)
    """,
        (json.dumps(sorted(mids)),),
    ):
        sources[row["message_id"]] = (
            row["knowledge_id"],
            row["version_id"],
            is_eligible(row, confirmed),
            row["practice_version_id"],
        )
    for record in records:
        split = separated.get(record["id"])
        record["separated"] = bool(split)
        if split and record["decision"] is None:
            if split == "scenario":
                record.update(relation="different_context", reason="new_context")
            else:
                record.update(relation="needs_review", reason="unknown")
        record["practice_id"] = None
        record["practice_version_id"] = None
        may_practice = not split and record["decision"] not in {"wrong", "mute", "scenario", "obsolete"}
        for side in ("previous", "current"):
            kid, vid, eligible, active_id = sources.get(record[side + "_id"], (None, None, False, None))
            record[side + "_knowledge_id"] = kid
            record[side + "_version_id"] = vid
            if may_practice and eligible and not record["practice_id"]:
                record["practice_id"] = kid
                record["practice_version_id"] = active_id
    return records
