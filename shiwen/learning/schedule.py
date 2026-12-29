"""FSRS state is derived solely from a version's ordered self-assessments."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from sqlite3 import Connection, Row

from fsrs import Card, Rating, Scheduler

from ..db import day

MODEL = "py-fsrs/6.3.4"
MIN_GRADED_DAYS = 3
GRADES = {"independent": Rating.Good, "assisted": Rating.Hard, "miss": Rating.Again}
_SCHEDULER = Scheduler(learning_steps=(), relearning_steps=(), enable_fuzzing=False)
DAY = 86_400


def utc(at: int) -> datetime:
    return datetime.fromtimestamp(at, UTC)


def as_of(db: Connection, at: int, *, named: bool = False) -> str:
    """Use normal indexes unless a clock change puts a later result ahead of us.

    The temporary CTE shadows the card cache only inside the read statement.
    Each earlier card comes from the last eligible event in the same ordering
    as refresh(). No schedules or predictions in storage are changed.
    """
    if not db.execute("SELECT 1 FROM review_cards WHERE last_review_at>? LIMIT 1", (at,)).fetchone():
        return ""
    marker = ":at" if named else "?"
    return f"""review_clock AS (SELECT {marker} AS at),
        review_cards AS (
            SELECT c.version_id,c.state,c.due,c.last_review_at,c.last_grade,c.graded_days
            FROM main.review_cards c WHERE c.last_review_at <= (SELECT at FROM review_clock)
            UNION ALL
            SELECT a.version_id,a.state,a.due,a.answered_at,a.grade,
                   (SELECT count(DISTINCT day) FROM review_attempts
                    WHERE version_id=a.version_id AND answered_at<=(SELECT at FROM review_clock))
            FROM main.review_cards c JOIN review_attempts a ON a.seq=(
                SELECT seq FROM review_attempts
                WHERE version_id=c.version_id AND answered_at<=(SELECT at FROM review_clock)
                ORDER BY answered_at DESC,seq DESC LIMIT 1
            )
            WHERE c.last_review_at > (SELECT at FROM review_clock)
        )"""


def card_at(db: Connection, version_id: str, at: int) -> Row | None:
    """Avoid using a later assessment to predict an earlier attempt after a clock rollback."""
    card = db.execute("SELECT * FROM review_cards WHERE version_id = ?", (version_id,)).fetchone()
    if card is None or card["last_review_at"] <= at:
        return card
    return db.execute(
        """SELECT a.version_id, a.state, a.due, a.answered_at AS last_review_at,
                  a.grade AS last_grade,
                  (SELECT count(DISTINCT day) FROM review_attempts
                   WHERE version_id = a.version_id AND answered_at <= ?) AS graded_days
           FROM review_attempts a
           WHERE a.version_id = ? AND a.answered_at <= ?
           ORDER BY a.answered_at DESC, a.seq DESC LIMIT 1""",
        (at, version_id, at),
    ).fetchone()


def probability(state: str | None, graded_days: int, at: int) -> float | None:
    if not state or graded_days < MIN_GRADED_DAYS:
        return None
    value = _SCHEDULER.get_card_retrievability(Card.from_json(state), utc(at))
    return round(value, 6)


def _advance(db: Connection, card: Card, review: Row) -> Card:
    updated, _ = _SCHEDULER.review_card(card, GRADES[review["grade"]], utc(review["answered_at"]))
    db.execute(
        "UPDATE review_attempts SET due = ?, state = ? WHERE id = ?",
        (int(updated.due.timestamp()), updated.to_json(), review["id"]),
    )
    return updated


def refresh(db: Connection, version_id: str) -> None:
    """Replay in a stable order, including ties. The original forecasts never change."""
    reviews = db.execute(
        """SELECT id, seq, grade, answered_at FROM review_attempts
           WHERE version_id = ? AND grade IS NOT NULL ORDER BY answered_at, seq""",
        (version_id,),
    ).fetchall()
    if not reviews:
        db.execute("DELETE FROM review_cards WHERE version_id = ?", (version_id,))
        return
    card = Card(card_id=reviews[0]["seq"], due=utc(reviews[0]["answered_at"]))
    dates: set[str] = set()
    for review in reviews:
        dates.add(day(review["answered_at"]))
        card = _advance(db, card, review)
    _save_card(db, version_id, card, reviews[-1], len(dates))


def _save_card(db: Connection, version_id: str, card: Card, last: Row, days: int) -> None:
    db.execute(
        """INSERT INTO review_cards (version_id, state, due, last_review_at, last_grade, graded_days)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(version_id) DO UPDATE SET state = excluded.state, due = excluded.due,
              last_review_at = excluded.last_review_at, last_grade = excluded.last_grade,
              graded_days = excluded.graded_days""",
        (
            version_id,
            card.to_json(),
            int(card.due.timestamp()),
            last["answered_at"],
            last["grade"],
            days,
        ),
    )


def apply_grade(db: Connection, review_id: str) -> None:
    """Append in O(1) for regular answers. Only corrections and clock rollback require replay."""
    row = db.execute(
        """SELECT a.id, a.version_id, a.seq, a.grade, a.answered_at, a.version,
                  c.last_review_at, c.state, c.graded_days
           FROM review_attempts a LEFT JOIN review_cards c ON c.version_id = a.version_id
           WHERE a.id = ?""",
        (review_id,),
    ).fetchone()
    previous = row["last_review_at"]
    # At second precision, two attempts may be answered in either order.
    # A replay is only necessary when a later sequence has already changed the card.
    out_of_order = previous is not None and previous > row["answered_at"]
    if previous == row["answered_at"]:
        out_of_order = (
            db.execute(
                """SELECT 1 FROM review_attempts
               WHERE version_id = ? AND answered_at = ? AND seq > ? LIMIT 1""",
                (row["version_id"], previous, row["seq"]),
            ).fetchone()
            is not None
        )
    if row["version"] > 1 or out_of_order:
        refresh(db, row["version_id"])
        return
    card = (
        Card.from_json(row["state"])
        if row["state"]
        else Card(card_id=row["seq"], due=utc(row["answered_at"]))
    )
    updated = _advance(db, card, row)
    days = (row["graded_days"] or 0) + int(previous is None or day(previous) != day(row["answered_at"]))
    _save_card(db, row["version_id"], updated, row, days)


def curve(rows: list[Row], at: int) -> list[dict]:
    """Observed FSRS state changes and the next 30 days if there is no further practice."""
    points: list[dict] = []
    dates: set[str] = set()
    grades = [r for r in rows if r["grade"] and r["answered_at"] <= at and r["state"]]
    for index, current in enumerate(grades):
        start = current["answered_at"]
        dates.add(day(start))
        if len(dates) < MIN_GRADED_DAYS:
            continue
        card = Card.from_json(current["state"])
        if index < len(grades) - 1:
            stop = grades[index + 1]["answered_at"] - 1
        else:
            stop = int((utc(at) + timedelta(days=30)).timestamp())
        if stop < start:
            continue
        # Keep both sides of a review event, even across long breaks.
        step = DAY * max(1, (stop - start) // (90 * DAY))
        samples = set(range(start, stop, step)) | {stop}
        if start <= at <= stop:
            samples.add(at)
        for instant in sorted(samples):
            p = _SCHEDULER.get_card_retrievability(card, utc(instant))
            points.append({"at": instant, "probability": round(p, 6)})
    return points
