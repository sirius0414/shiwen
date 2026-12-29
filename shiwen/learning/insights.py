"""Evidence for a selected period and the three calendar months ending inside it."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from sqlite3 import Connection, Row

from .. import wiki
from ..db import Problem, day, midnight, one, prefs
from ..knowledge.policy import TOPICS, subject_of
from ..knowledge.types import Locale
from . import brief
from .attempts import Scopes, scoped
from .coverage import Coverage, capture_coverage
from .planner import midnight as calendar_start

_DECLARED = re.compile(
    r"我(?:仍然|还是|总是|仍|至今|还)?(?:不(?:太)?懂|理解不了|弄不懂|没(?:能)?(?:想通|弄懂|理解|明白))"
    r"|\bi\s+(?:still\s+)?(?:do not|don['’]t|can['’]t|cannot)\s+(?:understand|grasp)\b",
    re.IGNORECASE,
)
_FIELDS = f"""v.knowledge_id,v.version_id,v.scope_id,v.question,v.domain,
    (v.eligible AND (? OR v.verified)) AS eligible,v.verified,
    (SELECT preference FROM knowledge WHERE id=v.knowledge_id) AS preference,
    v.first_at,v.status,({brief.USABLE}) AS usable,source.created_at,
    coalesce(json_extract(source.candidate,'$.topic'),'') AS topic"""
_Topics = dict[str, dict[str, str]]


def _month(at: int, offset: int) -> int:
    chosen = date.fromisoformat(day(at))
    year, month = divmod(chosen.year * 12 + chosen.month - 1 + offset, 12)
    return midnight(date(year, month + 1, 1).isoformat())


def _assessment(row: Row) -> dict:
    return {
        "review_id": row["review_id"],
        "at": row["at"],
        "kind": row["kind"],
        "grade": row["grade"],
        "hinted": row["hint_at"] is not None,
    }


@dataclass(frozen=True)
class _Declaration:
    at: int
    precision: str | None = None
    feedback_id: str | None = None


@dataclass
class _Entry:
    info: Row
    questions: dict[str, int] = field(default_factory=dict)
    practices: list[Row] = field(default_factory=list)
    declared: dict[str, _Declaration] = field(default_factory=dict)
    last_precision: str | None = None
    latest_question: str = ""
    suggest_repeat: bool = True

    @property
    def latest(self) -> int:
        return max(
            max(self.questions.values(), default=0), self.practices[-1]["at"] if self.practices else 0
        )

    def example(self) -> dict:
        return {
            "knowledge_id": self.info["knowledge_id"],
            "version_id": self.info["version_id"],
            "question": self.info["question"],
            "domain": self.info["domain"],
            "verified": bool(self.info["verified"]),
            "eligible": bool(self.info["eligible"]),
            "question_ids": list(self.questions)[-3:],
            "review_ids": [r["review_id"] for r in self.practices[-3:]],
            "last_at": self.latest,
            "last_precision": self.last_precision,
        }

    def labels(self, locale: Locale, curated: _Topics) -> dict[str, str]:
        kid = self.info["knowledge_id"]
        if kid in curated:
            # An entry removed from its last topic still has its own grades.
            return curated[kid] or {"": ""}
        key = self.info["topic"] or self.info["domain"]
        topic = TOPICS.get(key)
        return {key: topic.title(locale) if topic else key}

    def counts_for(self, metric: str, start: int, stop: int) -> bool:
        if metric == "verified":
            return bool(self.info["verified"] and (self.questions or self.practices))
        if metric == "practiced":
            return bool(self.practices)
        if not self.questions or not self.info["usable"] or self.info["first_at"] is None:
            return False
        if metric == "introduced":
            return start <= self.info["first_at"] < stop
        return metric == "revisited" and self.info["first_at"] < start

    def difficulties(self) -> list[dict]:
        # Require two different dates in one format since the latest independent attempt.
        strands = defaultdict(list)
        for review in self.practices:
            if review["grade"] == "independent":
                strands[review["kind"]].clear()
            else:
                strands[review["kind"]].append(review)
        findings = []
        for kind, attempts in strands.items():
            dates = {day(r["at"]) for r in attempts}
            if len(dates) < 2:
                continue
            latest_per_day = {day(r["at"]): r for r in attempts}
            evidence = list(latest_per_day.values())[-3:]
            findings.append(
                {
                    **self.example(),
                    "reason": "help",
                    "kind": kind,
                    "days": len(dates),
                    "review_ids": [r["review_id"] for r in evidence],
                    "assessments": [_assessment(r) for r in evidence],
                    "last_at": evidence[-1]["at"],
                    "last_precision": None,
                }
            )
        if not findings and self.declared:
            evidence_ids = sorted(self.declared, key=lambda mid: self.declared[mid].at)
            statement = self.declared[evidence_ids[-1]]
            when = statement.at
            if not any(r["grade"] == "independent" and r["at"] >= when for r in self.practices):
                findings.append(
                    {
                        **self.example(),
                        "reason": "declared",
                        "kind": None,
                        "days": 0,
                        "question_ids": evidence_ids[-3:],
                        # This finding is about a declaration, not earlier assessments.
                        "review_ids": [],
                        **({"feedback_id": statement.feedback_id} if statement.feedback_id else {}),
                        "last_at": when,
                        "last_precision": statement.precision,
                    }
                )
        return findings


@dataclass
class _Period:
    start: int
    stop: int
    questions: set[str] = field(default_factory=set)
    dates: set[str] = field(default_factory=set)
    notes: dict[str, _Entry] = field(default_factory=dict)
    warnings: set[str] = field(default_factory=set)
    backfilled: int = 0
    capture: dict = field(default_factory=dict)

    def add(self, row: Row, kind: str) -> None:
        if kind == "message":
            self.questions.add(row["message_id"])
            self.dates.add(day(row["at"]))
            if row["received_at"] >= self.stop:
                self.warnings.add("backfill")
            return
        item = self.notes.setdefault(row["knowledge_id"], _Entry(row))
        item.last_precision = row["precision"]
        if kind == "review":
            self.dates.add(day(row["at"]))
            item.practices.append(row)
        else:
            item.questions[row["message_id"]] = row["at"]
            item.latest_question = row["occurrence"]
            if _DECLARED.search(row["occurrence"]):
                item.declared[row["message_id"]] = _Declaration(row["at"], row["precision"])

    def coverage(self, db: Connection, capture: Coverage, scope_ids: Scopes) -> None:
        self.capture = capture.describe(self.start, self.stop, self.warnings)
        allowed, ids = scoped("m.scope_id", scope_ids)
        self.backfilled = db.execute(
            f"""SELECT count(*) FROM visible_messages m WHERE m.role='user' AND {brief.QUESTION}
                AND {brief.ARRIVAL} AND {allowed}""",
            (self.start, self.stop, self.start, *ids),
        ).fetchone()[0]
        if self.backfilled:
            self.warnings.add("backfill")

    def totals(self, notes: list[_Entry]) -> dict:
        return {
            **{
                metric: sum(x.counts_for(metric, self.start, self.stop) for x in notes)
                for metric in ("introduced", "revisited", "verified", "practiced")
            },
            "attempts": sum(len(x.practices) for x in notes),
        }

    def describe(self, locale: Locale, curated: _Topics, *, detail: bool) -> dict:
        groups = defaultdict(list)
        practice_dates = set()
        longest = 0
        retest = None
        for kid, item in self.notes.items():
            if not item.questions and not item.practices:
                continue
            for key, title in item.labels(locale, curated).items():
                groups[(key, title)].append(item)
            previous = {}
            for review in item.practices:
                date_key = date.fromisoformat(day(review["at"]))
                practice_dates.add(date_key)
                kind = review["kind"]
                if kind in previous:
                    prior_date, prior = previous[kind]
                    gap = (date_key - prior_date).days
                    if gap > longest:
                        longest = gap
                        retest = {
                            "knowledge_id": kid,
                            "question": item.info["question"],
                            "assessments": [_assessment(prior), _assessment(review)],
                        }
                previous[kind] = date_key, review
        topics = []
        for (key, title), items in groups.items():
            summary = {
                "id": key,
                "title": title,
                "domains": sorted({item.info["domain"] for item in items}),
                "questions": len({mid for x in items for mid in x.questions}),
                **self.totals(items),
            }
            if detail:
                recent = sorted(items, key=lambda x: -x.latest)[:3]
                summary["examples"] = [x.example() for x in recent]
            topics.append(summary)
        topics.sort(key=lambda t: (-t["questions"], -t["attempts"], t["title"]))
        return {
            "start": self.start,
            "stop": self.stop,
            "days": len(self.dates),
            "practice_days": len(practice_dates),
            "longest_interval": longest,
            "retest": retest,
            "questions": len(self.questions),
            **self.totals(list(self.notes.values())),
            "topics": topics,
            "backfilled": self.backfilled,
            "coverage": self.capture,
            "warnings": sorted(self.warnings),
        }


def _populate(db: Connection, periods: list[_Period], scope_ids: Scopes) -> None:
    start = min(p.start for p in periods)
    stop = max(p.stop for p in periods)
    allowed, ids = scoped("m.scope_id", scope_ids)
    any_status = not prefs(db).confirmed_only
    conditions = f"""m.role='user' AND {brief.QUESTION} AND {brief.DATED} AND m.day BETWEEN ? AND ?
        AND m.sent_at>=? AND m.sent_at<? AND {allowed}"""
    params = (day(start), day(stop - 1), start, stop, *ids)
    messages = db.execute(
        f"""SELECT m.id AS message_id,m.sent_at AS at,m.received_at
            FROM visible_messages m WHERE {conditions}""",
        params,
    )
    grants, review_scopes = scoped("a.scope_id", scope_ids)
    # Compute the full evidence checks once per subject. Repeated questions and
    # reviews still retain their own dates, source IDs and assessment history.
    events = db.execute(
        f"""WITH events AS (
                SELECT p.knowledge_id,m.scope_id,NULL AS version_id,NULL AS review_id,
                       m.id AS message_id,m.sent_at AS at,p.question AS occurrence,
                       NULL AS kind,NULL AS grade,0 AS seq,NULL AS hint_at,m.precision
                FROM visible_messages m JOIN parts p ON p.message_id=m.id WHERE {conditions}
                UNION ALL
                SELECT a.knowledge_id,a.scope_id,a.version_id,a.id,NULL,a.answered_at,
                       NULL,a.kind,a.grade,a.seq,a.hint_at,NULL
                FROM review_attempts a WHERE a.answered_at>=? AND a.answered_at<? AND {grants}
            ), mentioned AS (
                SELECT DISTINCT {_FIELDS}
                FROM (SELECT DISTINCT knowledge_id,scope_id FROM events) d
                CROSS JOIN active_versions v ON v.knowledge_id=d.knowledge_id AND v.scope_id=d.scope_id
                JOIN versions source ON source.id=v.version_id
            )
            SELECT item.*,e.review_id,e.at,e.kind,e.grade,e.message_id,e.occurrence,e.hint_at,e.precision
            FROM events e JOIN mentioned item
              ON item.knowledge_id=e.knowledge_id AND item.scope_id=e.scope_id
            WHERE e.review_id IS NULL
               OR (item.version_id=e.version_id AND item.status IN ('pending','confirmed'))
            ORDER BY e.at,e.seq,e.message_id""",
        (*params, start, stop, *review_scopes, any_status),
    )
    for row in messages:
        for period in periods:
            if period.start <= row["at"] < period.stop:
                period.add(row, "message")
    for row in events:
        for period in periods:
            if period.start <= row["at"] < period.stop:
                period.add(row, "review" if row["review_id"] else "question")


def _feedback(db: Connection, period: _Period, scope_ids: Scopes) -> None:
    """An explicit learning request can support a finding, never a practice or a question."""
    allowed, ids = scoped("v.scope_id", scope_ids)
    # Start with the owner's decisions. Without a fixed join order SQLite
    # can enumerate pairs of dated messages before looking up the match.
    # Treat same-second replacement ties as ambiguous, as in the daily plan.
    decisions = db.execute(
        f"""SELECT {_FIELDS},t.id AS feedback_id,t.current_id,t.decision,t.decided_at,rb.text AS previous_question
            FROM matches t
            CROSS JOIN delivery_messages a ON a.id=t.current_id
            CROSS JOIN delivery_messages b ON b.id=t.previous_id AND a.scope_id=b.scope_id
            CROSS JOIN revisions ra ON ra.id=a.head AND ra.message_id=a.id
            CROSS JOIN revisions rb ON rb.id=b.head AND rb.message_id=b.id
            CROSS JOIN parts x ON x.message_id=a.id
            CROSS JOIN parts y ON y.message_id=b.id AND y.knowledge_id=x.knowledge_id
            CROSS JOIN active_versions v ON v.knowledge_id=y.knowledge_id AND v.scope_id=a.scope_id
            CROSS JOIN versions source ON source.id=v.version_id
            WHERE t.decision IS NOT NULL AND (t.decided_at>=? OR t.decision='mute') AND t.decided_at<? AND {allowed}
              AND a.role='user' AND b.role='user' AND a.kind='question' AND b.kind='question'
              AND NOT a.dirty AND NOT b.dirty AND a.sent_at>b.sent_at
              AND ra.complete AND rb.complete
              AND (source.created_at<t.decided_at
                   OR (source.created_at=t.decided_at AND source.supersedes IS NULL))
              AND (ra.revision=1 OR ra.received_at<t.decided_at)
              AND (rb.revision=1 OR rb.received_at<t.decided_at)
              AND v.status NOT IN ('invalid','updated','stale','conflict')
              AND NOT EXISTS (SELECT 1 FROM parts z WHERE z.message_id=x.message_id AND z.id<>x.id)
              AND NOT EXISTS (SELECT 1 FROM parts z WHERE z.message_id=y.message_id AND z.id<>y.id)
              AND NOT EXISTS (SELECT 1 FROM separations s WHERE s.match_id=t.id)
            ORDER BY t.decided_at,t.id""",
        (not prefs(db).confirmed_only, period.start, period.stop, *ids),
    )
    for row in decisions:
        kid = row["knowledge_id"]
        note = period.notes.get(kid)
        # A decision can be made while reading old history. Only an explicit
        # difficulty can add an entry separate from dated questions/grades.
        if note is None:
            if row["decision"] != "not_understood":
                continue
            note = period.notes[kid] = _Entry(row)
        current = row["current_id"]
        decision = row["decision"]
        if decision == "not_understood":
            note.declared[current] = _Declaration(row["decided_at"], feedback_id=row["feedback_id"])
            continue
        note.declared.pop(current, None)
        # The mute applies to this same prior question, including a repetition
        # arriving later. It cannot silence grades or another subject.
        if (
            decision == "mute"
            and note.latest_question
            and subject_of(row["previous_question"]) == subject_of(note.latest_question)
        ) or (
            decision in {"confirm", "wrong", "scenario", "obsolete", "procedure"}
            and note.questions
            and current == next(reversed(note.questions))
        ):
            note.suggest_repeat = False


def _neighbors(db: Connection, at: int, locale: Locale, entry: _Entry, period: _Period) -> list[dict]:
    """Follow one current edge at a time. Do not infer that a neighbor was difficult."""
    if entry.info["status"] not in {"pending", "confirmed"}:
        return []
    kid, sid = entry.info["knowledge_id"], entry.info["scope_id"]
    links = [
        link
        for link in wiki.relations(db, at, locale, scope_id=sid, knowledge_id=kid)
        if link["kind"] == "prerequisite"
        and not link.get("cycle")
        and not link.get("review", {}).get("needs_review")
    ]
    links.sort(key=lambda link: (not link["confirmed"], link["from_id"] != kid, link["id"]))
    any_status = not prefs(db).confirmed_only
    adjacent = []
    for link in links:
        required = link["from_id"] == kid
        other = link["to_id"] if required else link["from_id"]
        row = one(
            db,
            """SELECT knowledge_id,version_id,question,verified,eligible FROM active_versions
                     WHERE knowledge_id=? AND scope_id=? AND status IN ('pending','confirmed')""",
            (other, sid),
        )
        if row:
            observed = period.notes.get(other)
            attempts = observed.practices if observed else []
            adjacent.append(
                {
                    **row,
                    "verified": bool(row["verified"]),
                    "eligible": bool(row["eligible"] and (any_status or row["verified"])),
                    "required": required,
                    "reason": link["reason"] if link["confirmed"] else "",
                    "boundary": link.get("boundary", "") if link["confirmed"] else "",
                    "confirmed": bool(link["confirmed"]),
                    "attempts": len(attempts),
                    "assessments": [_assessment(r) for r in attempts[-3:]],
                }
            )
        if len(adjacent) == 4:
            break
    return adjacent


def _curated(
    db: Connection, at: int, locale: Locale, windows: list[_Period]
) -> tuple[_Topics, dict[str, list[dict]]]:
    """Reuse the Wiki's visible catalog and its decisions across every comparison window."""
    touched = defaultdict(set)
    for period in windows:
        for kid, entry in period.notes.items():
            touched[entry.info["scope_id"]].add(kid)
    labels: _Topics = {}
    gaps = {}
    for sid, ids in touched.items():
        edited = db.execute(
            "SELECT 1 FROM topic_changes WHERE scope_id=? AND undone_at IS NULL LIMIT 1", (sid,)
        ).fetchone()
        if not edited:
            continue
        view = wiki.project(db, at, locale, scope_id=sid)
        gaps[sid] = view["gaps"]
        labels.update({kid: {} for kid in ids})
        for page in view["topics"]:
            for kid in ids.intersection(page["knowledge_ids"]):
                labels[kid][page["id"]] = page["title"]
    return labels, gaps


def _open_question(
    db: Connection, at: int, locale: Locale, period: _Period, curated: dict[str, list[dict]]
) -> dict | None:
    """An unanswered topic is separate from the learner's own difficulties."""
    recent = sorted(period.notes.values(), key=lambda entry: -entry.latest)
    candidates = defaultdict(set)
    for note in recent:
        if note.info["preference"] in {"auto", "important"}:
            candidates[note.info["scope_id"]].add(note.info["knowledge_id"])
    for sid, ids in candidates.items():
        if sid in curated:
            gap = next((g for g in curated[sid] if g["knowledge_id"] in ids), None)
            if gap:
                return gap
            continue
        matches = wiki.gaps(db, at, locale, scope_id=sid, limit=1, knowledge_ids=ids)
        if matches:
            return matches[0]
    return None


def insights(
    db: Connection,
    at: int,
    *,
    start: int | None = None,
    stop: int | None = None,
    locale: Locale = "en",
    scope_ids: Scopes = None,
) -> dict:
    """Ground comparisons in dated questions and self-ratings. No inference from silence."""
    stop = at + 1 if stop is None else min(at + 1, stop)
    if stop <= 0 or (start is not None and (start < 0 or start >= stop)):
        raise Problem("review_range")
    start = max(0, calendar_start(stop - 1, -6)) if start is None else start
    chosen = _Period(start, stop)
    date_count = (date.fromisoformat(day(stop - 1)) - date.fromisoformat(day(start))).days + 1
    past_start = calendar_start(start, -date_count) + start - calendar_start(start)
    previous = _Period(past_start, past_start + stop - start) if past_start >= 0 else None
    months = [_Period(_month(stop - 1, i), min(stop, _month(stop - 1, i + 1))) for i in (-2, -1, 0)]
    if stop < _month(stop - 1, 1):
        months[-1].warnings.add("partial_month")
    windows = [chosen, *months]
    if previous:
        windows.append(previous)
    _populate(db, windows, scope_ids)
    _feedback(db, chosen, scope_ids)
    topics, gaps = _curated(db, at, locale, windows)
    capture = capture_coverage(
        db, at, start=min(p.start for p in windows), stop=stop, scope_ids=scope_ids
    )
    for period in windows:
        period.coverage(db, capture, scope_ids)
    findings = [record for note in chosen.notes.values() for record in note.difficulties()]
    difficulty_count = len({record["knowledge_id"] for record in findings})
    findings.sort(key=lambda item: (-item["days"], -item["last_at"], item["knowledge_id"]))
    findings = findings[:3]
    for finding in findings:
        note = chosen.notes[finding["knowledge_id"]]
        finding["links"] = _neighbors(db, at, locale, note, chosen)
    allowed = [
        f
        for f in findings
        if chosen.notes[f["knowledge_id"]].info["preference"] in {"auto", "important"}
    ]
    suggestion = next((f for f in allowed if f["eligible"]), None)
    if suggestion is None and not findings:
        candidates = [
            note
            for note in chosen.notes.values()
            if len(note.questions) > 1
            and not note.practices
            and note.info["eligible"]
            and note.suggest_repeat
        ]
        if candidates:
            note = max(candidates, key=lambda n: (len(n.questions), n.latest))
            suggestion = {
                **note.example(),
                "reason": "check",
                "kind": None,
                "days": 0,
                "links": _neighbors(db, at, locale, note, chosen),
            }
    return {
        "period": chosen.describe(locale, topics, detail=True),
        "previous": previous.describe(locale, topics, detail=False) if previous else None,
        "months": [month.describe(locale, topics, detail=False) for month in months],
        "difficulties": findings,
        "difficulty_count": difficulty_count,
        "open_question": _open_question(db, at, locale, chosen, gaps),
        "next": suggestion or (allowed[0] if allowed else None),
    }
