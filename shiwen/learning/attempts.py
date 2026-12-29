"""A practice attempt belongs to one immutable version. Transactions belong to the caller."""

from __future__ import annotations

from collections.abc import Collection
from sqlite3 import Connection, Row

from ..db import Problem, day, uid
from ..privacy import public_location
from . import brief, guidance
from .exercise import fingerprint, recommend_format, render
from .premise import Setup, read_setup
from .schedule import GRADES, MODEL, apply_grade, card_at, probability

Scopes = Collection[str] | None
ACTIONS = frozenset({"hint", "hint2", "reveal", "skip", "resume", *GRADES})
CHANNELS = frozenset({"web", "codex"})


def scoped(field: str, scope_ids: Scopes) -> tuple[str, tuple[str, ...]]:
    if scope_ids is None:
        return "1", ()
    if not scope_ids:
        return "0", ()
    ids = tuple(sorted(set(scope_ids)))
    return f"{field} IN ({','.join('?' for _ in ids)})", ids


def delivery_scope(alias: str, scope_ids: Scopes) -> tuple[str, tuple[str, ...]]:
    """Owner reads retain history. A device also needs a live grant for every citation."""
    allowed, ids = scoped(f"{alias}.scope_id", scope_ids)
    if scope_ids is not None:
        allowed += f""" AND EXISTS (
            SELECT 1 FROM delivery_versions d WHERE d.version_id={alias}.version_id
              AND d.knowledge_id={alias}.knowledge_id AND d.scope_id={alias}.scope_id
        )"""
    return allowed, ids


def is_eligible(row: Row, confirmed_only: bool) -> bool:
    return (
        bool(row["eligible"])
        and row["status"] in {"pending", "confirmed"}
        and (not confirmed_only or bool(row["verified"]))
    )


def issue(
    db: Connection, item: Row, at: int, *, reason: str, kind: str, locale: str, setup: Setup
) -> str:
    if setup.withheld and (reason != "manual" or not item["verified"]):
        raise Problem("review_unavailable", 409)
    format_reason = None
    if reason != "manual":
        kind, format_reason = recommend_format(db, item, at, reason, setup)
    kind, prompt, hint = render(item, kind, locale, setup)
    card = card_at(db, item["version_id"], at)
    predicted = probability(card["state"], card["graded_days"], at) if card else None
    elapsed = max(0, at - card["last_review_at"]) if card else None
    last_at = item["last_at"]
    if card and (last_at is None or card["last_review_at"] > last_at):
        last_at = card["last_review_at"]
    attempt_id = uid()
    db.execute(
        """INSERT INTO review_attempts
           (id, scope_id, knowledge_id, version_id, fingerprint, day, automatic, offered_at,
            kind, reason, prompt, hint, last_at, verified, model, predicted, interval_seconds,
            format_reason, guidance)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            attempt_id,
            item["scope_id"],
            item["knowledge_id"],
            item["version_id"],
            fingerprint(item),
            day(at),
            reason != "manual",
            at,
            kind,
            reason,
            prompt,
            hint,
            last_at,
            item["verified"],
            MODEL,
            predicted,
            elapsed,
            format_reason,
            guidance.choose(db, item, kind, hint, locale, setup),
        ),
    )
    return attempt_id


# Earlier attempts can carry a last-contact timestamp from an undated import.
# Show it only while a visible observation or an earlier grade still supports
# that exact instant. Leave both the original attempt and its schedule intact.
_ATTEMPTS = f"""
    SELECT a.*, v.question, v.answer, v.scope, v.conditions, v.exceptions, v.domain,
           v.scene, v.ask_count, v.source, v.source_at, v.source_precision,
           v.thread_id, v.message_id, v.status, v.eligible, v.verified AS now_verified,
           CASE WHEN a.last_at IS NULL THEN NULL
                WHEN a.last_at=v.source_at THEN v.source_precision
                WHEN EXISTS (SELECT 1 FROM review_attempts prior
                             WHERE prior.version_id=a.version_id AND prior.answered_at=a.last_at
                               AND prior.seq<a.seq) THEN 'review'
                ELSE (SELECT min(m.precision) FROM parts p
                      JOIN visible_messages m ON m.id=p.message_id AND m.scope_id=v.scope_id
                      WHERE p.knowledge_id=a.knowledge_id AND m.sent_at=a.last_at
                        AND m.kind='question' AND {brief.DATED}) END AS last_origin
    FROM review_attempts a
    JOIN {{versions}} v ON v.version_id = a.version_id
        AND v.scope_id = a.scope_id AND v.knowledge_id = a.knowledge_id
"""
ATTEMPT_QUERY = _ATTEMPTS.format(versions="visible_versions")
# A timeline can contain thousands of attempts on the same version. Resolve
# visibility, source counts and practice eligibility once per distinct version.
HISTORY_QUERY = _ATTEMPTS.format(
    versions="(SELECT DISTINCT * FROM visible_versions WHERE knowledge_id = ?)"
)


def _load(db: Connection, review_id: str, scope_ids: Scopes) -> Row:
    allowed, ids = delivery_scope("a", scope_ids)
    row = db.execute(ATTEMPT_QUERY + f" WHERE a.id = ? AND {allowed}", (review_id, *ids)).fetchone()
    if row is None:
        raise Problem("review_unavailable", 404)
    if scope_ids is not None and _owner_only(row):
        # An older unscoped client may know the original offer ID too.
        raise Problem("review_unavailable", 403)
    if fingerprint(row) != row["fingerprint"]:
        raise Problem("review_stale", 409)
    return row


def _owner_only(row: Row) -> bool:
    # The original reason is immutable. The daily slot was released while
    # the user retained an explicit practice of that same exercise.
    return not row["automatic"] and row["reason"] == "forgot" and row["invalidated_at"] is None


def _stale(row: Row, at: int, confirmed_only: bool) -> bool:
    return bool(
        row["invalidated_at"] is not None
        or not is_eligible(row, False)
        or (confirmed_only and not row["now_verified"])
        or (row["grade"] is None and day(at) != row["day"])
    )


def present(
    row: Row,
    at: int,
    confirmed_only: bool = False,
    *,
    masked: bool = False,
    device_action: str | None = None,
) -> dict:
    """Return only a deliberate reveal or the graded record, never a stale pending answer."""
    stale = _stale(row, at, confirmed_only)
    graded = row["grade"] is not None
    # A browser reveal must not copy the solution into a later device listing,
    # hint, acknowledgement or conflict response.
    reveal = (
        not masked
        and device_action in (None, "reveal")
        and (graded or (not stale and row["revealed_at"] is not None))
    )
    hint = (
        not masked
        and device_action in (None, "hint")
        and row["hint_at"] is not None
        and (graded or not stale)
    )
    second = guidance.hint(row["guidance"], row["kind"])
    show_second = (
        not masked
        and device_action in (None, "hint2")
        and row["hint2_at"] is not None
        and (graded or not stale)
    )
    origin = row["last_origin"]
    last_at = row["last_at"] if origin else None
    # A rescan can replace an approximate turn time with the message time.
    # Only a still-open first offer has an unambiguous correction available.
    if (
        last_at is None
        and not graded
        and not stale
        and row["interval_seconds"] is None
        and row["ask_count"] == 1
        and row["source_at"] is not None
        and row["source_at"] <= row["offered_at"]
    ):
        last_at = row["source_at"]
        origin = row["source_precision"]
    return {
        "id": row["id"],
        "scope_id": row["scope_id"],
        "knowledge_id": row["knowledge_id"],
        "version_id": row["version_id"],
        "version": row["version"],
        "day": row["day"],
        "kind": row["kind"],
        "format_reason": row["format_reason"],
        "reason": "manual" if _owner_only(row) else row["reason"],
        "domain": row["domain"],
        "scene": row["scene"],
        "ask_count": row["ask_count"],
        "source": row["source"],
        "source_at": row["source_at"],
        "source_precision": row["source_precision"],
        "thread_id": public_location(row["thread_id"]),
        "message_id": public_location(row["message_id"]),
        "last_at": last_at,
        "last_precision": None if origin == "review" else origin,
        "offered_at": row["offered_at"],
        "verified": bool(row["verified"]),
        "prompt": row["prompt"],
        "hint": row["hint"] if hint else None,
        "hint_at": row["hint_at"],
        "has_hint2": second is not None,
        "hint2": second if show_second else None,
        "hint2_at": row["hint2_at"],
        "answer": row["answer"] if reveal else None,
        "equivalents": (
            guidance.equivalents(row["guidance"], row["kind"], row["answer"]) if reveal else []
        ),
        "conditions": row["conditions"] if reveal else None,
        "exceptions": row["exceptions"] if reveal else None,
        "revealed_at": row["revealed_at"],
        "deferred": row["deferred_at"] is not None,
        "grade": row["grade"],
        "answered_at": row["answered_at"],
        "via": row["via"],
        "due": row["due"],
        "predicted": row["predicted"],
        "interval_seconds": row["interval_seconds"],
        "model": row["model"],
        "stale": stale,
    }


def _current(db: Connection, review_id: str, at: int, scope_ids: Scopes, confirmed_only: bool) -> Row:
    row = _load(db, review_id, scope_ids)
    if _stale(row, at, confirmed_only):
        raise Problem("review_stale", 409)
    return row


def read(
    db: Connection,
    review_id: str,
    at: int,
    *,
    scope_ids: Scopes = None,
    confirmed_only: bool = False,
    masked: bool = False,
) -> dict:
    row = _current(db, review_id, at, scope_ids, confirmed_only)
    return present(row, at, confirmed_only, masked=masked or scope_ids is not None)


def practice(
    db: Connection,
    knowledge_id: str,
    at: int,
    *,
    version_id: str | None = None,
    kind: str = "recall",
    locale: str = "en",
    confirmed_only: bool = False,
    scope_ids: Scopes = None,
) -> dict:
    allowed, ids = delivery_scope("v", scope_ids)
    item = db.execute(
        f"SELECT v.* FROM active_versions v WHERE v.knowledge_id = ? AND {allowed}",
        (knowledge_id, *ids),
    ).fetchone()
    if item is not None and version_id is not None and item["version_id"] != version_id:
        raise Problem("stale_version", 409)
    if item is None or not is_eligible(item, confirmed_only):
        raise Problem("review_unavailable", 409)
    setup = read_setup(db, item)
    if setup.withheld and not item["verified"]:
        raise Problem("review_unavailable", 409)
    effective, _, _ = render(item, kind, locale, setup)
    existing = db.execute(
        """SELECT id, automatic, reason FROM review_attempts
           WHERE day = ? AND version_id = ? AND kind = ?
             AND grade IS NULL AND invalidated_at IS NULL""",
        (day(at), item["version_id"], effective),
    ).fetchone()
    review_id = (
        existing["id"]
        if existing
        else issue(db, item, at, reason="manual", kind=kind, locale=locale, setup=setup)
    )
    result = read(db, review_id, at, scope_ids=scope_ids, confirmed_only=confirmed_only)
    if existing and existing["automatic"] and existing["reason"] == "forgot" and scope_ids is None:
        # A listing, hint or reminder acknowledgement is not a request to
        # continue this exercise after the owner withdraws its priority.
        db.execute("DELETE FROM review_manual_requests WHERE day < ?", (day(at),))
        db.execute(
            "INSERT OR IGNORE INTO review_manual_requests (review_id,day) VALUES (?,?)",
            (review_id, day(at)),
        )
    return result


def _grade(db: Connection, row: Row, grade: str, at: int, via: str) -> None:
    revision = row["version"] + 1
    updated = db.execute(
        """UPDATE review_attempts
           SET grade = ?, answered_at = coalesce(answered_at, ?), via = ?, version = ?
           WHERE id = ? AND version = ? AND invalidated_at IS NULL""",
        (grade, at, via, revision, row["id"], row["version"]),
    )
    if updated.rowcount != 1:
        raise Problem("review_stale", 409)
    db.execute(
        """INSERT INTO review_changes (review_id, version, at, via, grade)
           VALUES (?, ?, ?, ?, ?)""",
        (row["id"], revision, at, via, grade),
    )
    apply_grade(db, row["id"])


def act(
    db: Connection,
    review_id: str,
    action: str,
    at: int,
    *,
    version: int = 0,
    confirm: bool = False,
    via: str = "web",
    confirmed_only: bool = False,
    scope_ids: Scopes = None,
) -> dict:
    if action not in ACTIONS or via not in CHANNELS:
        raise Problem("review_action")
    row = _current(db, review_id, at, scope_ids, confirmed_only)
    device_action = action if scope_ids is not None else None
    if row["grade"] is not None:
        current = present(row, at, confirmed_only, device_action=device_action)
        if action not in GRADES or action == row["grade"]:
            return current
        if not confirm or version != row["version"]:
            raise Problem("grade_conflict", 409, current)
    prior = max(
        row[field] or 0
        for field in ("offered_at", "hint_at", "hint2_at", "revealed_at", "deferred_at", "answered_at")
    )
    if row["version"] > 1:
        prior = max(
            prior,
            db.execute(
                "SELECT at FROM review_changes WHERE review_id = ? AND version = ?",
                (review_id, row["version"]),
            ).fetchone()[0],
        )
    if at < prior:
        raise Problem("review_stale", 409)
    if action == "resume":
        db.execute("UPDATE review_attempts SET deferred_at = NULL WHERE id = ?", (review_id,))
    elif action == "skip":
        db.execute(
            "UPDATE review_attempts SET deferred_at = coalesce(deferred_at, ?) WHERE id = ?",
            (at, review_id),
        )
    elif row["deferred_at"] is not None:
        raise Problem("review_deferred", 409)
    elif action == "hint2":
        if guidance.hint(row["guidance"], row["kind"]) is None:
            raise Problem("review_unavailable", 409)
        db.execute(
            """UPDATE review_attempts SET hint_at=coalesce(hint_at,?),
                      hint2_at=coalesce(hint2_at,?) WHERE id=?""",
            (at, at, review_id),
        )
    elif action in {"hint", "reveal"}:
        column = "hint_at" if action == "hint" else "revealed_at"
        db.execute(
            f"UPDATE review_attempts SET {column} = coalesce({column}, ?) WHERE id = ?",
            (at, review_id),
        )
    else:
        if (
            action == "independent"
            and row["hint_at"] is not None
            and (not confirm or version != row["version"])
        ):
            raise Problem(
                "hint_used", 409, present(row, at, confirmed_only, device_action=device_action)
            )
        _grade(db, row, action, at, via)
    updated = _current(db, review_id, at, scope_ids, confirmed_only)
    return present(updated, at, confirmed_only, device_action=device_action)


def invalidate(
    db: Connection,
    at: int,
    *,
    scope_id: str | None = None,
    knowledge_id: str | None = None,
    version_id: str | None = None,
) -> int:
    filters = {"scope_id": scope_id, "knowledge_id": knowledge_id, "version_id": version_id}
    selected = {k: v for k, v in filters.items() if v is not None}
    if not selected:
        raise ValueError("A target is required")
    where = " AND ".join(f"{k} = ?" for k in selected)
    return db.execute(
        f"""UPDATE review_attempts SET invalidated_at = ?
            WHERE grade IS NULL AND invalidated_at IS NULL AND {where}""",
        (at, *selected.values()),
    ).rowcount


def delete_version(db: Connection, version_id: str) -> None:
    db.execute("DELETE FROM review_attempts WHERE version_id = ?", (version_id,))
    db.execute("DELETE FROM review_cards WHERE version_id = ?", (version_id,))
