"""Definitions shared by the daily brief and its source rows."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from decimal import localcontext
from sqlite3 import Connection

from ..db import day, encode, one
from ..knowledge.compare import duration_form, ordered_quantities
from .exercise import name_pair
from .premise import read_setup

QUESTION = "m.kind='question' AND NOT m.dirty"
CONTEXT = "m.kind='context' AND NOT m.dirty"
REQUEST = "m.kind='request' AND NOT m.dirty"
USABLE = "v.status NOT IN ('missing','invalid','updated') AND length(trim(v.answer))>0"
# A boundary timestamp can be a useful clue without proving an earlier day.
# Only a dated source can establish a late arrival in any report.
DATED = "m.day IS NOT NULL AND m.precision IN ('message','turn')"
ARRIVAL = f"{DATED} AND m.received_at>=? AND m.received_at<? AND m.sent_at<?"
_SENTENCE = re.compile(r"[。！？；?!;]|[.](?=\s|$)")
_DURATION = re.compile(r"(?<![\w.])[+\-]?\d+(?:\.\d+)?ms(?!\w)")
_AMOUNT = r"(?:[0-9]{1,12}(?:\.[0-9]{1,10})?|[零一二三四五六七八九十百千两]{1,12})"
_ELAPSED = re.compile(
    rf"(?<![a-z0-9_.−-])(?:({_AMOUNT})\s*(?:小时|hours?|hrs?|h)\s*)?"
    rf"({_AMOUNT})\s*(?:分钟?|minutes?|mins?)\s*"
    rf"(?:({_AMOUNT})\s*(?:秒钟?|seconds?|secs?|s))?(?![a-z])"
)


def _fold(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _elapsed(text: str) -> str:
    """Conservatively hide contiguous elapsed times. Never rewrite evidence or a grade."""

    def combined(match: re.Match[str]) -> str:
        hours, minutes, seconds = match.groups()
        if not hours and not seconds:
            return match[0]
        parts = [
            value + unit
            for value, unit in zip((hours, minutes, seconds), ("小时", "分钟", "秒"), strict=True)
            if value
        ]
        values = ordered_quantities(" ".join(parts))
        if len(values) != len(parts) or any(unit != "ms" for _, unit in values):
            return match[0]
        with localcontext(prec=48):
            return f" {sum(number for number, _ in values):f}ms "

    return duration_form(_ELAPSED.sub(combined, text))


def _durations(text: str) -> set[str]:
    return set(_DURATION.findall(_elapsed(text)))


def counts(db: Connection, start: int, stop: int) -> dict:
    """A compound prompt counts once, even when its parts revisit multiple notes."""
    yesterday = day(start)
    return one(
        db,
        f"""WITH touched AS (
               SELECT DISTINCT p.knowledge_id,m.scope_id
               FROM visible_messages m JOIN parts p ON p.message_id=m.id
               WHERE m.role='user' AND m.day=? AND {DATED} AND {QUESTION}
           ), seen AS (
               SELECT v.knowledge_id,v.first_at FROM touched t
               CROSS JOIN active_versions v ON v.knowledge_id=t.knowledge_id AND v.scope_id=t.scope_id
               WHERE {USABLE}
           )
           SELECT count(*) AS messages,
                  count(CASE WHEN {QUESTION} THEN 1 END) AS questions,
                  count(CASE WHEN {CONTEXT} THEN 1 END) AS context,
                  count(CASE WHEN {REQUEST} THEN 1 END) AS requests,
                  (SELECT count(*) FROM seen WHERE first_at>=? AND first_at<?) AS knowledge,
                  (SELECT count(*) FROM seen WHERE first_at<?) AS repeated,
                  (SELECT count(*) FROM active_versions v WHERE v.status='conflict') AS conflicts,
                  (SELECT count(*) FROM visible_messages m WHERE m.role='user'
                     AND {ARRIVAL}) AS backfilled
           FROM visible_messages m WHERE m.day=? AND {DATED} AND m.role='user'""",
        (yesterday, start, stop, start, start, stop, start, yesterday),
    )


def mark_dates(db: Connection, items: list[dict], *, last: str | None = None) -> None:
    """Resolve original time precision only for the returned page of learning records."""
    if not items:
        return
    ids = encode([row["knowledge_id"] for row in items])
    dates = {}
    messages = {}
    # Read only linked questions. A trusted version anchor can stand in when
    # the original is no longer classified as a question.
    for kid, mid, sent, precision in db.execute(
        f"""SELECT p.knowledge_id,m.id,m.sent_at,m.precision FROM json_each(?) x
            CROSS JOIN parts p ON p.knowledge_id=x.value
            JOIN knowledge k ON k.id=p.knowledge_id
            JOIN visible_messages m ON m.id=p.message_id AND m.scope_id=k.scope_id
            WHERE m.kind='question' AND {DATED}
            UNION ALL
            SELECT v.knowledge_id,NULL,v.source_at,v.source_precision FROM json_each(?) x
            CROSS JOIN active_versions v ON v.knowledge_id=x.value WHERE v.source_at IS NOT NULL""",
        (ids, ids),
    ):
        if mid is not None:
            messages[mid, sent] = precision
        # If an exact and an approximate source tie, prefer the exact witness.
        if precision == "message" or (kid, sent) not in dates:
            dates[kid, sent] = precision
    for item in items:
        kid = item["knowledge_id"]
        if "first_at" in item:
            item["first_precision"] = dates.get((kid, item["first_at"]))
        if last is not None:
            field = "last_asked_precision" if last == "last_asked_at" else "precision"
            item[field] = dates.get((kid, item[last]))
        elif item.get("message_id"):
            item["precision"] = messages.get((item["message_id"], item["at"]))


def safe_to_show(db: Connection, at: int) -> Callable[..., bool]:
    """Even the title of a question can quote a pending answer or an exception."""
    masked = set()
    quoted: dict[str, set[tuple[str, str]]] = {}
    initials = set()
    durations = set()
    conversions = set()
    for row in db.execute(
        """SELECT a.prompt,v.question,v.answer,v.conditions,v.exceptions,
                  v.scope_id,v.knowledge_id,v.version_id FROM review_attempts a
           JOIN active_versions v ON v.version_id=a.version_id
           WHERE a.day=? AND a.grade IS NULL AND a.revealed_at IS NULL
             AND a.invalidated_at IS NULL AND v.eligible""",
        (day(at),),
    ):
        prompt = _fold(row["prompt"])
        setup = read_setup(db, row)
        source = setup.source
        if source is not None:
            literal = "\n".join(setup.quoted) + "\n\n" + row["question"]
            if literal not in row["prompt"]:
                source = None
        visible = _durations(prompt)
        pair = name_pair(row["answer"])
        if pair:
            expansion, short, _ = pair
            if _fold(expansion) not in prompt:
                masked.add(_fold(expansion))
            if _fold(short) not in re.findall("[a-z]+", prompt):
                initials.add(_fold(short))
        for field in ("answer", "conditions", "exceptions"):
            for line in row[field].splitlines():
                text = _fold(line).strip(".?!。")
                if not text:
                    continue
                elapsed = _elapsed(text)
                durations.update(set(_DURATION.findall(elapsed)) - visible)
                if field == "conditions" and source is not None and line in setup.quoted:
                    # Only the exact user question can repeat its own already
                    # visible premise. A second, hidden usage stays in masked.
                    quoted.setdefault(text, set()).add(source)
                    continue
                if _DURATION.fullmatch(elapsed):
                    # In a conversion exercise, the given time and the requested
                    # result have the same magnitude. Only exempt the source prompt.
                    if field == "answer" and elapsed in visible:
                        conversions.add((_fold(row["question"]).strip(".?!。"), elapsed))
                    if field != "answer":
                        durations.add(elapsed)
                    continue
                masked.add(text)
                for sentence in _SENTENCE.split(text):
                    part = sentence.strip()
                    if (
                        len(part) >= 4
                        and part not in prompt
                        and not _DURATION.fullmatch(_elapsed(part))
                    ):
                        masked.add(part)

    def safe(*fields: str, source_ids: tuple[str | None, ...] = ()) -> bool:
        if not masked and not quoted and not durations and not conversions and not initials:
            return True
        candidate = _fold(" ".join(fields))
        for text, sources in quoted.items():
            if text not in candidate:
                continue
            if len(fields) != len(source_ids):
                return False
            # Do not grant the same exception to a title, a second field,
            # or a phrase formed across field boundaries.
            allowed = sum(
                _fold(field).count(text)
                for mid, field in zip(source_ids, fields, strict=True)
                if mid is not None and (mid, field) in sources
            )
            if allowed != candidate.count(text):
                return False
        if initials and not initials.isdisjoint(re.findall("[a-z]+", candidate)):
            return False
        if durations or conversions:
            values = _durations(candidate)
            if not durations.isdisjoint(values):
                return False
            for question, target in conversions:
                if target in values and target in _durations(candidate.replace(question, " ")):
                    return False
        return not any(answer in candidate for answer in masked)

    return safe
