"""Current schedule, historical self-assessments and dated FSRS estimates."""

from __future__ import annotations

from collections import defaultdict
from sqlite3 import Connection, Row

from ..db import Problem, day, encode, prefs
from . import brief
from .attempts import HISTORY_QUERY, Scopes, present, scoped
from .exercise import fingerprint
from .planner import midnight
from .schedule import MIN_GRADED_DAYS, as_of, card_at, curve, probability


def _group(key: tuple[str, str, str], entries: list[Row]) -> dict:
    knowledge_id, version_id, kind = key
    independent = set()
    independent_after_help = set()
    help_days = set()
    assisted = False
    for entry in entries:
        on_day = day(entry["answered_at"])
        if entry["grade"] == "independent":
            independent.add(on_day)
            if assisted:
                independent_after_help.add(on_day)
            help_days.clear()
        else:
            assisted = assisted or entry["grade"] == "assisted"
            # Do not describe a past run of successes as a current improvement
            # when more recent attempts on this format still needed help.
            independent_after_help.clear()
            help_days.add(on_day)
    return {
        "knowledge_id": knowledge_id,
        "version_id": version_id,
        "question": entries[0]["question"],
        "kind": kind,
        "review_ids": [r["id"] for r in entries],
        "repeated": len(independent) >= 2,
        "improved": len(independent_after_help) >= 2,
        "needs_help": len(help_days) >= 2,
    }


def _groups(entries: list[Row]) -> list[dict]:
    comparable = defaultdict(list)
    for entry in entries:
        comparable[(entry["knowledge_id"], entry["version_id"], entry["kind"])].append(entry)
    return [_group(key, events) for key, events in comparable.items()]


def _context(entry: Row) -> tuple[str, bool, bool]:
    offered = entry["offered_at"]
    interval = entry["interval_seconds"]
    same_day = interval is not None and day(offered - interval) == day(offered)
    return entry["kind"], entry["hint_at"] is not None, same_day


def _outcomes(entries: list[Row]) -> list[dict]:
    """Include self-assessments even when no model estimate was available."""
    totals = defaultdict(lambda: {"independent": 0, "assisted": 0, "miss": 0})
    for entry in entries:
        totals[_context(entry)][entry["grade"]] += 1
    return [
        {
            "kind": kind,
            "hinted": hinted,
            "same_day": same_day,
            "samples": sum(counts.values()),
            "observed": round(counts["independent"] / sum(counts.values()), 6),
            **counts,
        }
        for (kind, hinted, same_day), counts in sorted(totals.items())
    ]


def _bucket(entry: Row) -> int | None:
    return None if entry["predicted"] is None else min(9, int(entry["predicted"] * 10))


def _calibration(entries: list[Row]) -> list[dict]:
    bins = defaultdict(list)
    for entry in entries:
        bin_id = _bucket(entry)
        if bin_id is None:
            continue
        key = (*_context(entry), entry["model"], bin_id)
        bins[key].append(entry)
    return [
        {
            "kind": kind,
            "hinted": hinted,
            "same_day": same_day,
            "model": model,
            "lower": index / 10,
            "upper": (index + 1) / 10,
            "samples": len(items),
            "independent": sum(i["grade"] == "independent" for i in items),
            "expected": round(sum(i["predicted"] for i in items) / len(items), 6),
            "observed": round(sum(i["grade"] == "independent" for i in items) / len(items), 6),
        }
        for (kind, hinted, same_day, model, index), items in sorted(bins.items())
    ]


_SOURCE = """FROM review_attempts a
             JOIN visible_versions v ON v.version_id = a.version_id
                AND v.knowledge_id = a.knowledge_id AND v.scope_id = a.scope_id
             JOIN knowledge k ON k.id = a.knowledge_id"""
_CURRENT = "k.active_id = v.version_id AND v.status IN ('pending','confirmed')"
_UNANSWERED = (
    _SOURCE
    + f""" WHERE a.offered_at >= ? AND a.offered_at < ?
             AND a.grade IS NULL AND a.invalidated_at IS NULL AND {_CURRENT}"""
)


def _records(
    db: Connection, start: int, stop: int, scope_ids: Scopes, *, knowledge_id: str | None = None
) -> list[Row]:
    allowed, ids = scoped("a.scope_id", scope_ids)
    if knowledge_id is not None:
        allowed += " AND a.knowledge_id=?"
        ids = (*ids, knowledge_id)
    return db.execute(
        """SELECT a.id, a.knowledge_id, a.version_id, a.kind, a.answered_at,
                  a.grade, a.predicted, a.hint_at, a.offered_at, a.interval_seconds, a.model,
                  a.prompt AS question, v.question AS subject, """
        + f"""({_CURRENT}) AS current {_SOURCE}
              WHERE {allowed} AND a.answered_at >= ? AND a.answered_at < ?
              ORDER BY a.answered_at, a.seq""",
        (*ids, start, stop),
    ).fetchall()


def _cohorts(groups: list[dict]) -> dict[str, set[str]]:
    practiced = {g["knowledge_id"] for g in groups}
    repeated = {g["knowledge_id"] for g in groups if g["repeated"]}
    return {
        "practiced": practiced,
        "repeated": repeated,
        "improved": {g["knowledge_id"] for g in groups if g["improved"]},
        "needs_help": {g["knowledge_id"] for g in groups if g["needs_help"]},
        "unverified": practiced - repeated,
    }


def _period(db: Connection, start: int, stop: int, scope_ids: Scopes) -> dict:
    allowed, ids = scoped("a.scope_id", scope_ids)
    records = _records(db, start, stop, scope_ids)
    unanswered = db.execute(
        f"SELECT count(*) {_UNANSWERED} AND {allowed}",
        (start, stop, *ids),
    ).fetchone()[0]
    grades = [r for r in records if r["current"]]
    retired = [r for r in records if not r["current"]]
    groups = _groups(grades)
    return {
        "start": start,
        "stop": stop,
        "days": len({day(r["answered_at"]) for r in grades}),
        "attempts": len(grades),
        "unanswered": unanswered,
        **{metric: len(items) for metric, items in _cohorts(groups).items()},
        "groups": groups,
        "retired": _groups(retired),
        "retired_attempts": len(retired),
        "outcomes": _outcomes(grades),
        "calibration": _calibration(grades),
    }


DOMAIN_METRICS = ("total", "untested", "due", "misses", "completed", "estimated", "unknown")


def _domain_source(
    db: Connection, start: int, stop: int, at: int, scope_ids: Scopes
) -> tuple[str, tuple]:
    """Use the same predicates for domain counters and their individual subjects."""
    allowed, ids = scoped("v.scope_id", scope_ids)
    snapshot = as_of(db, at)
    statement = f"""WITH {snapshot + "," if snapshot else ""} recent AS (
                SELECT version_id, max(grade = 'miss') AS missed, count(*) AS attempts
                FROM review_attempts WHERE answered_at >= ? AND answered_at < ?
                GROUP BY version_id
            ), subjects AS (
                SELECT v.domain, v.knowledge_id, v.version_id, v.question, v.last_at AS at,
                       c.due AS scheduled, coalesce(r.attempts, 0) AS attempts, 1 AS total,
                       c.version_id IS NULL AS untested,
                       CASE WHEN c.due < ? AND (? OR v.verified) AND v.eligible
                            THEN 1 ELSE 0 END AS due,
                       coalesce(r.missed, 0) AS misses, r.version_id IS NOT NULL AS completed,
                       (v.status IN ('pending','confirmed') AND coalesce(c.graded_days,0)>=?) AS estimated,
                       (v.status NOT IN ('pending','confirmed') OR coalesce(c.graded_days,0)<?) AS unknown
                FROM active_versions v
                LEFT JOIN review_cards c ON c.version_id = v.version_id
                LEFT JOIN recent r ON r.version_id = v.version_id AND v.status IN ('pending','confirmed')
                WHERE {allowed}
            ) """
    return statement, (
        *((at,) if snapshot else ()),
        start,
        min(stop, at + 1),
        midnight(at, 1),
        not prefs(db).confirmed_only,
        MIN_GRADED_DAYS,
        MIN_GRADED_DAYS,
        *ids,
    )


def _subjects(db: Connection, start: int, stop: int, at: int, scope_ids: Scopes) -> list[dict]:
    statement, params = _domain_source(db, start, stop, at, scope_ids)
    columns = ", ".join(f"sum({metric}) AS {metric}" for metric in DOMAIN_METRICS)
    stats = db.execute(
        statement
        + f"SELECT domain, {columns} FROM subjects GROUP BY domain ORDER BY total DESC, domain",
        params,
    )
    return [dict(row) for row in stats]


def summary(
    db: Connection,
    at: int,
    *,
    start: int | None = None,
    stop: int | None = None,
    offset: int = 0,
    limit: int = 100,
    domain: str | None = None,
    repeated_only: bool = False,
    scope_ids: Scopes = None,
) -> dict:
    stop = at + 1 if stop is None else stop
    if not 0 < stop <= 32503680000:
        raise Problem("review_range")
    # The browser sends the end of a calendar day. A clock correction can put
    # an already stored assessment after the current instant in that interval.
    stop = min(stop, at + 1)
    start = max(0, midnight(stop - 1, -6)) if start is None else start
    if not 0 <= start < stop or not 0 <= offset < 2**63 or not 1 <= limit <= 100:
        raise Problem("review_range")
    tomorrow = midnight(at, 1)
    any_status = not prefs(db).confirmed_only
    allowed, ids = scoped("v.scope_id", scope_ids)
    snapshot = as_of(db, at)
    rows = db.execute(
        f"""WITH {snapshot + "," if snapshot else ""} selected AS (
                SELECT v.version_id, v.last_at, c.due,
                        CASE WHEN c.due < ? AND (? OR v.verified) AND v.eligible THEN 0
                             WHEN c.due IS NULL THEN 1 ELSE 2 END AS priority
                FROM active_versions v
                LEFT JOIN review_cards c ON c.version_id = v.version_id
                WHERE {allowed} AND (? IS NULL OR v.domain = ?)
                  AND (? = 0 OR (c.version_id IS NULL AND v.ask_count > 1))
                ORDER BY priority, c.due, v.last_at DESC, v.version_id
                LIMIT ? OFFSET ?
            )
            SELECT v.knowledge_id, v.version_id, v.question, v.domain, v.ask_count, v.first_at,
                  selected.last_at, (v.eligible AND (? OR v.verified)) AS eligible,
                  v.important, v.status, c.last_grade, c.last_review_at,
                  c.due, c.state, coalesce(c.graded_days, 0) AS graded_days
            FROM selected JOIN active_versions v ON v.version_id = selected.version_id
            LEFT JOIN review_cards c ON c.version_id = selected.version_id
            ORDER BY selected.priority, selected.due, selected.last_at DESC, selected.version_id""",
        (
            *((at,) if snapshot else ()),
            tomorrow,
            any_status,
            *ids,
            domain,
            domain,
            int(repeated_only),
            limit + 1,
            offset,
            any_status,
        ),
    ).fetchall()
    items = []
    for row in rows[:limit]:
        item = dict(row)
        item["eligible"] = bool(row["eligible"])
        item["important"] = bool(row["important"])
        if item["status"] not in {"pending", "confirmed"}:
            item.update(graded_days=0, due=None)
        item["probability"] = probability(item.pop("state"), item["graded_days"], at)
        item["last_asked_at"] = item["last_at"]
        if item["last_review_at"] is not None and (
            item["last_at"] is None or item["last_review_at"] > item["last_at"]
        ):
            item["last_at"] = item["last_review_at"]
        items.append(item)
    brief.mark_dates(db, items, last="last_asked_at")
    for item in items:
        item["last_precision"] = (
            item["last_asked_precision"] if item["last_at"] == item["last_asked_at"] else None
        )
    return {
        "day": day(at),
        "items": items,
        "next_offset": offset + limit if len(rows) > limit else None,
        "domains": _subjects(db, start, stop, at, scope_ids),
        "report": _period(db, start, stop, scope_ids),
    }


def _events(db: Connection, knowledge_id: str, rows: list[Row]) -> list[dict]:
    events = []
    sources = db.execute(
        """SELECT message_id, sent_at, precision, forgot_at FROM review_sources
           WHERE knowledge_id = ? ORDER BY sent_at, message_id""",
        (knowledge_id,),
    )
    known_questions = set()
    for source in sources:
        message_id = source["message_id"]
        event = {"message_id": message_id, "version_id": None, "review_id": None}
        if source["sent_at"] is not None and message_id not in known_questions:
            kind = "asked_again" if known_questions else "asked"
            events.append(
                {**event, "at": source["sent_at"], "kind": kind, "precision": source["precision"]}
            )
            known_questions.add(message_id)
        if source["forgot_at"] is not None:
            events.append({**event, "at": source["forgot_at"], "kind": "forgot"})
    for row in rows:
        for field, kind in (
            ("offered_at", "practice"),
            ("hint_at", "hint"),
            ("hint2_at", "hint2"),
            ("revealed_at", "reveal"),
            ("deferred_at", "skipped"),
            ("answered_at", row["grade"]),
        ):
            if row[field] is not None:
                events.append(
                    {
                        "at": row[field],
                        "kind": kind,
                        "review_id": row["id"],
                        "version_id": row["version_id"],
                        "message_id": None,
                    }
                )
    return sorted(events, key=lambda event: event["at"])


def timeline(db: Connection, knowledge_id: str, at: int, *, scope_ids: Scopes = None) -> dict:
    allowed, ids = scoped("v.scope_id", scope_ids)
    item = db.execute(
        f"""SELECT v.version_id, v.status FROM active_versions v
            WHERE v.knowledge_id = ? AND {allowed}""",
        (knowledge_id, *ids),
    ).fetchone()
    if item is None:
        raise Problem("review_unavailable", 404)
    confirmed_only = prefs(db).confirmed_only
    current_answer = item["status"] in {"pending", "confirmed"}
    card = card_at(db, item["version_id"], at) if current_answer else None
    days = card["graded_days"] if card else 0
    rows = [
        row
        for row in db.execute(
            HISTORY_QUERY + f" WHERE a.knowledge_id = ? AND {allowed} ORDER BY a.offered_at, a.seq",
            (knowledge_id, knowledge_id, *ids),
        )
        if fingerprint(row) == row["fingerprint"]
    ]
    current = sorted(
        (r for r in rows if r["version_id"] == item["version_id"] and r["grade"]),
        key=lambda r: (r["answered_at"], r["seq"]),
    )
    changes = defaultdict(list)
    for change in db.execute(
        """SELECT review_id, at, grade, version, via FROM review_changes
           WHERE review_id IN (SELECT value FROM json_each(?))
           ORDER BY review_id, version""",
        (encode([row["id"] for row in rows if row["grade"]]),),
    ):
        entry = dict(change)
        changes[entry.pop("review_id")].append(entry)
    return {
        "knowledge_id": knowledge_id,
        "version_id": item["version_id"],
        "probability": probability(card["state"], days, at) if card else None,
        "graded_days": days,
        "curve": curve(current, at) if current_answer else [],
        "reviews": [
            {**present(row, at, confirmed_only), "changes": changes[row["id"]]} for row in rows
        ],
        "events": _events(db, knowledge_id, rows),
    }
