"""Owner-only source rows for counters in the daily and period views."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from sqlite3 import Connection, Row

from ..db import Problem, day, encode, prefs, rows, val
from ..db import midnight as midnight_for_date
from . import brief, reports
from .insights import _curated, _Entry, _feedback, _Period, _populate
from .planner import midnight

_MESSAGES = {
    "messages": "1",
    "requests": brief.REQUEST,
    "context": brief.CONTEXT,
    "questions": brief.QUESTION,
    "received": "1",
    "backfilled": brief.QUESTION,
}
_NOTES = {"introduced", "revisited", "verified", "practiced", "difficulties"}
_COHORTS = {"practiced", "repeated", "improved", "unverified", "needs_help"}
_ATTEMPTS = {"attempts", "retired_attempts"}
_DATES = {"days", "practice_days"}
_Page = tuple[int, list[dict]]


@dataclass(frozen=True)
class _Selection:
    db: Connection
    at: int
    start: int
    stop: int
    offset: int
    limit: int

    def _query(self, sql: str, params: tuple, order: str) -> _Page:
        total = val(self.db, f"SELECT count(*) FROM ({sql})", params)
        if self.offset >= total:
            return total, []
        return total, rows(
            self.db, sql + f" ORDER BY {order} LIMIT ? OFFSET ?", (*params, self.limit, self.offset)
        )

    def _slice(self, items: list[dict]) -> _Page:
        return len(items), items[self.offset : self.offset + self.limit]

    def messages(self, metric: str, notes: list[_Entry] | None) -> _Page:
        if metric in {"received", "backfilled"}:
            where = brief.ARRIVAL
            params = (self.start, self.stop, self.start)
            order = "m.received_at DESC, m.id"
        else:
            where = f"{brief.DATED} AND m.day BETWEEN ? AND ? AND m.sent_at>=? AND m.sent_at<?"
            params = (day(self.start), day(self.stop - 1), self.start, self.stop)
            order = "m.sent_at DESC, m.id"
        if notes is not None:
            ids = {mid for entry in notes for mid in entry.questions}
            where += " AND m.id IN (SELECT value FROM json_each(?))"
            params = (*params, encode(sorted(ids)))
        return self._query(
            f"""SELECT m.id AS message_id,m.sent_at AS at,m.precision,m.received_at,r.text AS question
                FROM visible_messages m JOIN revisions r ON m.head=r.id AND m.id=r.message_id
                WHERE m.role='user' AND {_MESSAGES[metric]} AND {where}""",
            params,
            order,
        )

    def topics(self, topic_id: str | None, *, difficulties: bool = False) -> list[_Entry]:
        period = _Period(self.start, self.stop)
        _populate(self.db, [period], None)
        if difficulties:
            _feedback(self.db, period, None)
        if topic_id is None:
            return list(period.notes.values())
        locale = prefs(self.db).locale
        labels, _ = _curated(self.db, self.at, locale, [period])
        return [item for item in period.notes.values() if topic_id in item.labels(locale, labels)]

    def knowledge(self, metric: str, notes: list[_Entry]) -> _Page:
        result = []
        for item in notes:
            if metric == "difficulties":
                findings = item.difficulties()
                if not findings:
                    continue
                latest = max(findings, key=lambda f: f["last_at"])
                result.append(
                    {
                        "at": latest["last_at"],
                        "knowledge_id": item.info["knowledge_id"],
                        "version_id": item.info["version_id"],
                        "question": item.info["question"],
                        "attempts": len(item.practices),
                        "declared": latest["reason"] == "declared",
                        **({"feedback_id": latest["feedback_id"]} if latest.get("feedback_id") else {}),
                        "message_id": latest["question_ids"][-1]
                        if latest["reason"] == "declared"
                        else None,
                        "formats": sorted({item["kind"] for item in findings if item["kind"]}),
                    }
                )
                continue
            if not item.counts_for(metric, self.start, self.stop):
                continue
            # The question is the cited event for a new entry or revisit. A later
            # practice in the period must not change that date.
            mid = next(reversed(item.questions), None)
            result.append(
                {
                    "at": item.questions[mid] if metric in {"introduced", "revisited"} else item.latest,
                    "knowledge_id": item.info["knowledge_id"],
                    "version_id": item.info["version_id"],
                    "first_at": item.info["first_at"],
                    "created_at": item.info["created_at"],
                    "question": item.info["question"],
                    "message_id": mid,
                    "attempts": len(item.practices),
                }
            )
        result.sort(key=lambda row: (-row["at"], row["knowledge_id"]))
        total, items = self._slice(result)
        brief.mark_dates(self.db, items)
        return total, items

    def reviews(
        self, metric: str, notes: list[_Entry] | None, knowledge_id: str | None, sample: dict | None
    ) -> _Page:
        if metric == "unanswered":
            return self._query(
                """SELECT a.id AS review_id,a.knowledge_id,a.version_id,a.prompt AS question,
                          a.offered_at AS at,a.kind,a.hint_at IS NOT NULL AS hinted """
                + reports._UNANSWERED,
                (self.start, self.stop),
                "a.offered_at DESC,a.seq DESC",
            )
        ids = {x.info["knowledge_id"] for x in notes} if notes is not None else None
        grades = [
            row
            for row in reports._records(self.db, self.start, self.stop, None, knowledge_id=knowledge_id)
            if bool(row["current"]) == (metric != "retired_attempts")
            and (ids is None or row["knowledge_id"] in ids)
        ]
        if metric in _DATES:
            return self.dates(metric, grades)
        if metric in _COHORTS:
            return self.cohort(metric, grades)
        return self.assessments(grades, sample)

    def dates(self, metric: str, grades: list[Row]) -> _Page:
        dates = Counter(day(r["answered_at"]) for r in grades)
        asked = Counter()
        if metric == "days":
            asked.update(
                {
                    row["date"]: row["questions"]
                    for row in self.db.execute(
                        f"""SELECT m.day AS date,count(*) AS questions FROM visible_messages m
                           WHERE m.role='user' AND {brief.QUESTION} AND {brief.DATED} AND m.day BETWEEN ? AND ?
                             AND m.sent_at>=? AND m.sent_at<? GROUP BY m.day""",
                        (day(self.start), day(self.stop - 1), self.start, self.stop),
                    )
                }
            )
        return self._slice(
            [
                {
                    "date": key,
                    "attempts": dates[key],
                    "questions": asked[key],
                    "start": max(self.start, midnight_for_date(key)),
                    "stop": min(self.stop, midnight(midnight_for_date(key), 1)),
                }
                for key in sorted(set(dates) | set(asked), reverse=True)
            ]
        )

    def cohort(self, metric: str, grades: list[Row]) -> _Page:
        groups = reports._groups(grades)
        selected = reports._cohorts(groups)[metric]
        formats = defaultdict(list)
        for group in groups:
            if metric in {"practiced", "unverified"} or group[metric]:
                formats[group["knowledge_id"]].append(group["kind"])
        by_id = {}
        for record in grades:
            kid = record["knowledge_id"]
            if kid in selected:
                by_id[kid] = {
                    "at": record["answered_at"],
                    "knowledge_id": kid,
                    "version_id": record["version_id"],
                    "question": record["subject"],
                    "formats": formats[kid],
                    "attempts": by_id.get(kid, {}).get("attempts", 0) + 1,
                }
        return self._slice(sorted(by_id.values(), key=lambda r: (-r["at"], r["knowledge_id"])))

    def assessments(self, grades: list[Row], sample: dict | None) -> _Page:
        previous = {}
        evidence = []
        for record in grades:
            key = record["version_id"], record["kind"]
            today = date.fromisoformat(day(record["answered_at"]))
            gap = (today - previous[key]).days if key in previous else None
            previous[key] = today
            if sample is not None:
                if reports._context(record) != (sample["kind"], sample["hinted"], sample["same_day"]):
                    continue
                if sample.get("model") is not None and (
                    sample["model"] != record["model"] or reports._bucket(record) != sample["bucket"]
                ):
                    continue
            evidence.append(
                {
                    "at": record["answered_at"],
                    "review_id": record["id"],
                    "knowledge_id": record["knowledge_id"],
                    "version_id": record["version_id"],
                    "question": record["question"],
                    "kind": record["kind"],
                    "grade": record["grade"],
                    "hinted": record["hint_at"] is not None,
                    "model": record["model"],
                    "predicted": record["predicted"],
                    "same_day": reports._context(record)[2],
                    "gap_days": gap,
                }
            )
        evidence.reverse()
        return self._slice(evidence)

    def select(
        self,
        metric: str,
        topic_id: str | None,
        knowledge_id: str | None,
        domain: str | None,
        sample: dict | None,
    ) -> _Page:
        if (domain is not None) != (metric in reports.DOMAIN_METRICS):
            raise Problem("review_range")
        if knowledge_id is not None and metric not in _ATTEMPTS:
            raise Problem("review_range")
        if topic_id is not None and metric not in _NOTES | {"questions", "attempts"}:
            raise Problem("review_range")
        if sample is not None and (
            metric != "attempts" or (sample.get("model") is None) != (sample.get("bucket") is None)
        ):
            raise Problem("review_range")
        if metric in reports.DOMAIN_METRICS:
            query, params = reports._domain_source(self.db, self.start, self.stop, self.at, None)
            return self._query(
                query
                + f"""SELECT knowledge_id,version_id,question,at,attempts,
                         CASE WHEN due THEN scheduled END AS due
                         FROM subjects WHERE domain=? AND {metric}""",
                (*params, domain),
                "at DESC,knowledge_id",
            )
        if metric == "conflicts":
            return self._query(
                """SELECT knowledge_id,version_id,question,last_at AS at FROM active_versions
                         WHERE status='conflict'""",
                (),
                "at DESC,knowledge_id",
            )
        if metric == "difficulties":
            return self.knowledge(metric, self.topics(topic_id, difficulties=True))
        notes = self.topics(topic_id) if topic_id is not None else None
        if metric in _MESSAGES:
            return self.messages(metric, notes)
        if metric in _COHORTS | _ATTEMPTS | _DATES | {"unanswered"}:
            return self.reviews(metric, notes, knowledge_id, sample)
        if metric in _NOTES:
            return self.knowledge(metric, notes if notes is not None else self.topics(None))
        raise Problem("review_range")


def details(
    db: Connection,
    at: int,
    *,
    metric: str,
    start: int,
    stop: int,
    topic_id: str | None = None,
    knowledge_id: str | None = None,
    sample: dict | None = None,
    domain: str | None = None,
    offset: int = 0,
    limit: int = 20,
) -> dict:
    """Recheck current access in one snapshot. Never send hints, answers, or conditions."""
    if not 0 <= start < min(at + 1, stop) or stop > 32503680000:
        raise Problem("review_range")
    if not 0 <= offset < 2**63 or not 1 <= limit <= 100:
        raise Problem("review_range")
    stop = min(at + 1, stop)
    total, items = _Selection(db, at, start, stop, offset, limit).select(
        metric, topic_id, knowledge_id, domain, sample
    )
    if metric in reports.DOMAIN_METRICS or metric == "conflicts":
        brief.mark_dates(db, items, last="at")
    safe = brief.safe_to_show(db, at)
    for item in items:
        if "question" in item:
            text = item["question"]
            item["question"] = (text if len(text) <= 360 else text[:360] + "…") if safe(text) else ""
    return {
        "metric": metric,
        "start": start,
        "stop": stop,
        "total": total,
        "items": items,
        "next_offset": offset + limit if offset + limit < total else None,
    }
