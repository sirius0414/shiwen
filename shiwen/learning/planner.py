"""One daily plan. Every channel sees the subset its current grant permits."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import islice
from sqlite3 import Connection, Row

from ..db import ZONE, Problem, day, digest
from ..knowledge.policy import DOMAIN_LABELS, SCENE_LABELS
from .attempts import CHANNELS, Scopes, _load, delivery_scope, issue, read
from .brief import safe_to_show
from .exercise import safe_question
from .premise import Setup, read_setup
from .schedule import DAY, as_of

ROTATION_DAYS = 7


def midnight(at: int, shift: int = 0) -> int:
    local = datetime.fromtimestamp(at, ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    return int((local + timedelta(days=shift)).timestamp())


@dataclass(frozen=True)
class Focus:
    domain: str = ""
    scene: str = ""
    domain_alias: str = ""
    scene_alias: str = ""

    @staticmethod
    def _labels(value: str, labels: tuple[tuple[str, str], ...]) -> tuple[str, str]:
        value = value.strip()
        for zh, en in labels:
            if value == zh or value.casefold() == en.casefold():
                return zh, en
        return value, value

    @classmethod
    def at(cls, at: int, domain: str, scene: str, start: int | None, stop: int | None) -> Focus:
        if (start is not None and at < start) or (stop is not None and at >= stop):
            return cls()
        domain, domain_alias = cls._labels(domain, DOMAIN_LABELS)
        scene, scene_alias = cls._labels(scene, SCENE_LABELS)
        return cls(domain, scene, domain_alias, scene_alias)

    def matches(self, item: Row) -> bool:
        return bool(
            (self.domain or self.scene)
            and (not self.domain or item["domain"] in (self.domain, self.domain_alias))
            and (not self.scene or item["scene"] in (self.scene, self.scene_alias))
        )


def _reason(item: Row, focus: Focus) -> str:
    if item["last_grade"] in {"miss", "assisted"}:
        return item["last_grade"]
    if item["important"]:
        return "important"
    if focus.matches(item):
        return "focus"
    if item["foundation"]:
        return "prerequisite"
    if item["due"] is not None:
        return "due"
    if item["ask_count"] > 1:
        return "repeated"
    return "new"


# Decisions predate explicit version links. In a second containing both a
# replacement and a decision their order is unknown. Accept a first version
# immediately, but require a later affirmation for a replacement.
_FORGOTTEN = """
    SELECT v.version_id
    FROM (
        SELECT p.knowledge_id, max(t.decided_at) AS marked_at
        FROM matches t
        CROSS JOIN parts p ON p.message_id = t.previous_id
        CROSS JOIN delivery_messages prior ON prior.id = t.previous_id
        CROSS JOIN delivery_messages later ON later.id = t.current_id AND later.scope_id = prior.scope_id
        CROSS JOIN revisions rp ON rp.id=prior.head AND rp.message_id=prior.id
        CROSS JOIN revisions rn ON rn.id=later.head AND rn.message_id=later.id
        WHERE t.decision = 'forgot' AND t.decided_at <= :at
          AND NOT prior.dirty AND NOT later.dirty AND rp.complete AND rn.complete
          AND (rp.revision=1 OR rp.received_at<t.decided_at)
          AND (rn.revision=1 OR rn.received_at<t.decided_at)
          AND prior.kind = 'question' AND later.kind = 'question'
          AND prior.role='user' AND later.role='user'
          AND NOT EXISTS (SELECT 1 FROM parts z WHERE z.message_id=p.message_id AND z.id<>p.id)
          AND NOT EXISTS (SELECT 1 FROM separations s WHERE s.match_id=t.id)
        GROUP BY p.knowledge_id
    ) forgotten
    JOIN active_versions v ON v.knowledge_id = forgotten.knowledge_id
    JOIN versions origin ON origin.id = v.version_id
      AND (origin.created_at < forgotten.marked_at
           OR (origin.created_at = forgotten.marked_at AND origin.supersedes IS NULL))
    LEFT JOIN review_cards c ON c.version_id = v.version_id
    WHERE v.eligible AND (c.last_review_at IS NULL OR c.last_review_at < forgotten.marked_at)
"""
_DUE = """
    SELECT v.version_id
    FROM review_cards c CROSS JOIN active_versions v ON v.version_id = c.version_id
    WHERE c.due < :tomorrow AND v.eligible
"""
# A still-ungraded daily offer resets only the time spent waiting for a slot.
# It must never reset the FSRS due date or become an implicit grade.
_ROTATE = """
    SELECT v.version_id,
           max(c.due, coalesce((
               SELECT max(a.offered_at) FROM review_attempts a
               WHERE a.knowledge_id=v.knowledge_id AND a.version_id=v.version_id
                 AND a.automatic AND a.offered_at<:today
           ),c.due)) AS waiting_since
    FROM review_cards c CROSS JOIN active_versions v ON v.version_id=c.version_id
    WHERE c.due<:waiting AND v.eligible
"""
_NEW = """
    SELECT v.version_id
    FROM active_versions v
    JOIN knowledge k ON k.id = v.knowledge_id
    JOIN versions source ON source.id = v.version_id
    WHERE NOT EXISTS (SELECT 1 FROM review_cards c WHERE c.version_id = v.version_id)
      AND NOT EXISTS (SELECT 1 FROM practice_holds h WHERE h.version_id = v.version_id)
      AND k.preference IN ('auto', 'important') AND (v.verified OR source.reviewable)
      -- Reject incomplete imports before ranking. Otherwise an approved
      -- but masked batch causes a separate candidate lookup for every item.
      AND shiwen_practice_text(source.question,source.answer,source.scope,source.conditions,source.exceptions)
      AND v.knowledge_id NOT IN (
          SELECT p.knowledge_id FROM messages changing
          CROSS JOIN parts p ON p.message_id = changing.id
          WHERE changing.dirty AND p.knowledge_id IS NOT NULL
      )
"""
_AVAILABLE = """
    AND v.status IN ('pending', 'confirmed') AND (:any_status OR v.verified)
    AND NOT EXISTS (
        SELECT 1 FROM review_attempts a
        WHERE a.day = :day AND a.knowledge_id = v.knowledge_id
          AND NOT (:renew AND a.reason='forgot' AND NOT a.automatic
                   AND a.invalidated_at IS NOT NULL AND a.grade IS NULL)
    )
"""
_FOUNDATION = """EXISTS (
    SELECT 1 FROM relations r JOIN active_versions child ON child.knowledge_id = r.from_id
    WHERE r.to_id = v.knowledge_id AND r.kind = 'prerequisite' AND r.confirmed AND NOT r.hidden
      AND child.scope_id = v.scope_id AND child.status IN ('pending', 'confirmed')
)"""
_BONUS = f"""
    4 * v.important + 3 * ((:focus != '' OR :scene != '')
        AND (:focus = '' OR v.domain IN (:focus, :domain_alias))
        AND (:scene = '' OR v.scene IN (:scene, :scene_alias)))
    + 2 * {_FOUNDATION}
    + min(3, max(v.ask_count - 1, 0))
"""


def _candidates(
    db: Connection, at: int, focus: Focus, confirmed_only: bool
) -> Iterator[tuple[Row, str, Setup]]:
    # Rank visible IDs first. Full evidence and eligibility checks are necessary
    # only for candidates actually considered for the remaining slots.
    params = {
        "at": at,
        "day": day(at),
        "today": midnight(at),
        "tomorrow": midnight(at, 1),
        "waiting": midnight(at, 1 - ROTATION_DAYS),
        "seconds": DAY,
        "focus": focus.domain,
        "scene": focus.scene,
        "domain_alias": focus.domain_alias,
        "scene_alias": focus.scene_alias,
        "any_status": not confirmed_only,
    }
    overdue = """
        (:tomorrow - c.due) / :seconds
        + CASE c.last_grade WHEN 'miss' THEN 5 WHEN 'assisted' THEN 3 ELSE 0 END
    """
    queries = (
        (_ROTATE, "waiting_since, c.due, c.last_grade='miss' DESC, v.knowledge_id"),
        (_FORGOTTEN, "forgotten.marked_at DESC, v.knowledge_id"),
        (_DUE, f"({overdue} + {_BONUS}) DESC, c.due, v.knowledge_id"),
        (_NEW, f"({_BONUS}) DESC, v.first_at, v.knowledge_id"),
    )
    selected = set()
    snapshot = as_of(db, at, named=True)
    prefix = f"WITH {snapshot} " if snapshot else ""
    for query, order in queries:
        params["renew"] = query == _FORGOTTEN
        candidates = db.execute(prefix + query + _AVAILABLE + " ORDER BY " + order, params)
        for candidate in candidates:
            if query == _ROTATE and candidate["waiting_since"] >= params["waiting"]:
                break
            if candidate["version_id"] in selected:
                continue
            item = db.execute(
                f"""{prefix}SELECT v.*, c.last_grade, c.due, {_FOUNDATION} AS foundation FROM active_versions v
                   LEFT JOIN review_cards c ON c.version_id = v.version_id
                   WHERE v.version_id = :version_id AND v.eligible""",
                {"at": at, "version_id": candidate["version_id"]},
            ).fetchone()
            if item and safe_question(item):
                selected.add(candidate["version_id"])
                setup = read_setup(db, item)
                if setup.withheld:
                    continue
                yield item, "forgot" if query == _FORGOTTEN else _reason(item, focus), setup
                if query == _ROTATE:
                    break


def _still_forgotten(db: Connection, version_id: str, at: int) -> bool:
    snapshot = as_of(db, at, named=True)
    prefix = f"WITH {snapshot} " if snapshot else ""
    return (
        db.execute(
            prefix + _FORGOTTEN + " AND v.version_id=:version_id LIMIT 1",
            {"at": at, "version_id": version_id},
        ).fetchone()
        is not None
    )


def request_forgot(db: Connection, previous_id: str, at: int) -> None:
    """Release a cancelled slot only after a new deliberate request.

    Preserve its immutable ID, skip, receipt and invalidation. Neither an
    old receipt nor a delayed grade can transfer to the fresh exercise.
    """
    db.execute(
        """UPDATE review_attempts SET automatic=0
           WHERE day=? AND automatic AND reason='forgot'
             AND grade IS NULL AND invalidated_at<=?
             AND knowledge_id IN (SELECT knowledge_id FROM parts WHERE message_id=?)""",
        (day(at), at, previous_id),
    )


def withdraw_forgot(db: Connection, at: int, *, previous_id: str) -> None:
    """Recheck outstanding reminders inside the transaction updating the repeat decision."""
    pending = db.execute(
        """SELECT a.id,a.version_id FROM review_attempts a
           WHERE a.day=? AND a.automatic AND a.reason='forgot'
             AND a.grade IS NULL AND a.invalidated_at IS NULL
             AND a.knowledge_id IN (SELECT knowledge_id FROM parts WHERE message_id=?)""",
        (day(at), previous_id),
    ).fetchall()
    if not pending:
        return
    snapshot = as_of(db, at, named=True)
    prefix = f"WITH {snapshot} " if snapshot else ""
    for review_id, version_id in pending:
        params = {"at": at, "version_id": version_id}
        if _still_forgotten(db, version_id, at):
            continue
        due = db.execute(
            prefix
            + """SELECT last_grade FROM review_cards
                        WHERE version_id=:version_id AND due<:tomorrow""",
            {**params, "tomorrow": midnight(at, 1)},
        ).fetchone()
        if due:
            # The same daily exercise has an independent reason to remain.
            reason = due[0] if due[0] in {"miss", "assisted"} else "due"
            db.execute("UPDATE review_attempts SET reason=? WHERE id=?", (reason, review_id))
        elif db.execute(
            "SELECT 1 FROM review_manual_requests WHERE review_id=?", (review_id,)
        ).fetchone():
            # Keep the active owner's exercise without retaining a device grant.
            db.execute("UPDATE review_attempts SET automatic=0 WHERE id=?", (review_id,))
        else:
            # Never transfer an already claimed notice to a replacement exercise.
            db.execute("UPDATE review_attempts SET invalidated_at=? WHERE id=?", (at, review_id))


def _select(
    db: Connection,
    at: int,
    *,
    count: int,
    focus: Focus,
    confirmed_only: bool,
    locale: str,
) -> None:
    slots = list(islice(_candidates(db, at, focus, confirmed_only), count))
    for item, reason, setup in slots:
        issue(db, item, at, reason=reason, kind="recall", locale=locale, setup=setup)


def _slots(db: Connection, at: int, confirmed_only: bool) -> list[Row]:
    return db.execute(
        """SELECT a.id, a.scope_id, a.grade, a.deferred_at FROM review_attempts a
           JOIN active_versions v ON v.version_id = a.version_id
                AND v.knowledge_id = a.knowledge_id AND v.scope_id = a.scope_id
           WHERE a.day = ? AND a.automatic AND a.invalidated_at IS NULL
             AND v.eligible AND (? OR v.verified)
           ORDER BY a.seq""",
        (day(at), not confirmed_only),
    ).fetchall()


def _spent(db: Connection, at: int) -> int:
    # Graded versions still cost a slot if hidden from the live queue after an edit.
    return db.execute(
        """SELECT count(*) FROM review_attempts a
           JOIN visible_versions v ON v.version_id = a.version_id
                AND v.knowledge_id = a.knowledge_id AND v.scope_id = a.scope_id
           WHERE a.day = ? AND a.automatic AND a.grade IS NOT NULL""",
        (day(at),),
    ).fetchone()[0]


def daily(
    db: Connection,
    at: int,
    *,
    limit: int = 3,
    minutes: int = 5,
    focus: str = "",
    focus_scene: str = "",
    focus_start: int | None = None,
    focus_stop: int | None = None,
    confirmed_only: bool = False,
    locale: str = "en",
    scope_ids: Scopes = None,
) -> list[dict]:
    """One minute per short recall question. Lower budgets hide pending slots without erasing grades."""
    if scope_ids is not None and not scope_ids:
        return []
    budget = max(0, min(limit, minutes))
    rows = _slots(db, at, confirmed_only)
    remaining = budget - _spent(db, at)
    open_slots = remaining - sum(row["grade"] is None for row in rows)
    if open_slots > 0:
        _select(
            db,
            at,
            count=open_slots,
            focus=Focus.at(at, focus, focus_scene, focus_start, focus_stop),
            confirmed_only=confirmed_only,
            locale=locale,
        )
        rows = _slots(db, at, confirmed_only)
    # Keep the original order and apply the budget before filtering by device.
    result = []
    for row in rows:
        if row["grade"] is None:
            if remaining <= 0:
                continue
            remaining -= 1
        if scope_ids is not None and row["scope_id"] not in scope_ids:
            continue
        try:
            item = read(db, row["id"], at, scope_ids=scope_ids, confirmed_only=confirmed_only)
        except Problem as exc:
            if exc.code in {"review_unavailable", "review_stale"}:
                continue
            raise
        result.append(item)
    return result


def _focus(at: int, settings: dict) -> Focus:
    return Focus.at(
        at,
        settings.get("focus", ""),
        settings.get("focus_scene", ""),
        settings.get("focus_start"),
        settings.get("focus_stop"),
    )


def _postponed(row: Row, reason: str, delay: str) -> dict:
    fields = (
        "knowledge_id",
        "version_id",
        "question",
        "domain",
        "scene",
        "due",
        "ask_count",
        "last_grade",
    )
    return {**{field: row[field] for field in fields}, "reason": reason, "delay": delay}


def plan(db: Connection, at: int, settings: dict, *, size: int = 12, offset: int = 0) -> dict:
    """Owner's view of remaining capacity. Previewing a candidate never issues an attempt."""
    if not 0 <= offset < 2**63 or not 1 <= size <= 100:
        raise Problem("review_range")
    budget = max(0, min(settings.get("limit", 3), settings.get("minutes", 5)))
    spent = _spent(db, at)
    confirmed_only = settings.get("confirmed_only", False)
    focus = _focus(at, settings)
    open_slots = max(0, budget - spent)
    pending = 0
    deferred = []
    skip = offset
    snapshot = as_of(db, at)
    for item in db.execute(
        (f"WITH {snapshot} " if snapshot else "")
        + """SELECT v.knowledge_id, v.version_id, v.question, v.domain, v.scene, v.ask_count,
                  a.reason, a.deferred_at, a.invalidated_at, c.due, c.last_grade
           FROM review_attempts a JOIN active_versions v ON v.version_id = a.version_id
               AND v.knowledge_id = a.knowledge_id AND v.scope_id = a.scope_id
           LEFT JOIN review_cards c ON c.version_id = a.version_id
           WHERE a.day = ? AND a.automatic AND a.grade IS NULL
             AND (a.invalidated_at IS NULL OR a.deferred_at IS NOT NULL)
             AND v.eligible AND (? OR v.verified) ORDER BY a.seq""",
        (*((at,) if snapshot else ()), day(at), not confirmed_only),
    ):
        if (
            item["invalidated_at"] is not None
            and item["reason"] == "forgot"
            and not _still_forgotten(db, item["version_id"], at)
        ):
            continue
        if item["invalidated_at"] is None and open_slots:
            open_slots -= 1
            if item["deferred_at"] is None:
                pending += 1
                continue
        if skip:
            skip -= 1
        elif len(deferred) <= size:
            delay = "skipped" if item["deferred_at"] is not None else "budget"
            deferred.append(_postponed(item, item["reason"], delay))
    if len(deferred) <= size:
        for item, reason, _setup in _candidates(db, at, focus, confirmed_only):
            if open_slots:
                open_slots -= 1
                pending += 1
                continue
            if skip:
                skip -= 1
                continue
            deferred.append(_postponed(item, reason, "budget"))
            if len(deferred) > size:
                break
    safe = safe_to_show(db, at)
    for entry in deferred:
        for field in ("question", "domain", "scene"):
            if not safe(entry[field]):
                entry[field] = ""
    return {
        "day": day(at),
        "budget": budget,
        "rotation_days": ROTATION_DAYS,
        "spent": spent,
        "pending": pending,
        "focus_active": bool(focus.domain or focus.scene),
        "deferred": deferred[:size],
        "next_offset": offset + size if len(deferred) > size else None,
        "more": len(deferred) > size,
    }


def replace(db: Connection, review_id: str, at: int, settings: dict) -> dict:
    """Swap a pending daily prompt in the owner's transaction, leaving the notice untouched."""
    old = _load(db, review_id, None)
    if not old["automatic"] or old["day"] != day(at) or old["grade"] is not None:
        raise Problem("review_stale", 409)
    current = daily(db, at, **settings)
    visible = {item["id"] for item in current}
    unchanged = {"replaced": False, "reviews": current}
    if review_id not in visible or at < old["offered_at"]:
        return unchanged
    confirmed_only = settings.get("confirmed_only", False)
    # If the budget was reduced, an existing slot can become visible again.
    standby = next(
        (slot for slot in _slots(db, at, confirmed_only) if slot["id"] not in visible),
        None,
    )
    if standby is None:
        candidate = next(_candidates(db, at, _focus(at, settings), confirmed_only), None)
        if candidate is None:
            return unchanged
        item, reason, setup = candidate
        issue(
            db, item, at, reason=reason, kind="recall", locale=settings.get("locale", "en"), setup=setup
        )
    elif standby["deferred_at"] is not None:
        return unchanged
    changed = db.execute(
        """UPDATE review_attempts SET invalidated_at = ?, deferred_at = coalesce(deferred_at, ?)
           WHERE id = ? AND grade IS NULL AND invalidated_at IS NULL""",
        (at, at, review_id),
    )
    if changed.rowcount != 1:
        raise Problem("review_stale", 409)
    return {"replaced": True, "reviews": daily(db, at, **settings)}


def _recipient(channel: str, recipient: str | None) -> str:
    if channel not in CHANNELS:
        raise Problem("review_action")
    return f"{channel}:{digest('notice', recipient)}" if recipient else channel


def claim(
    db: Connection,
    at: int,
    *,
    limit: int = 3,
    minutes: int = 5,
    focus: str = "",
    focus_scene: str = "",
    focus_start: int | None = None,
    focus_stop: int | None = None,
    confirmed_only: bool = False,
    locale: str = "en",
    scope_ids: Scopes = None,
    channel: str = "codex",
    recipient: str | None = None,
) -> list[dict]:
    route = _recipient(channel, recipient)
    today = day(at)
    if db.execute("SELECT 1 FROM review_notices WHERE day = ?", (today,)).fetchone():
        return []
    plan = daily(
        db,
        at,
        limit=limit,
        minutes=minutes,
        focus=focus,
        focus_scene=focus_scene,
        focus_start=focus_start,
        focus_stop=focus_stop,
        confirmed_only=confirmed_only,
        locale=locale,
        scope_ids=scope_ids,
    )
    items = [
        {**q, "hint": None, "answer": None, "conditions": None, "exceptions": None}
        for q in plan
        if not q["grade"] and not q["deferred"]
    ]
    if not items:
        return []
    inserted = db.execute(
        """INSERT INTO review_notices (day, claimed_at, channel) VALUES (?, ?, ?)
           ON CONFLICT(day) DO NOTHING""",
        (today, at, route),
    )
    if inserted.rowcount != 1:
        return []
    db.executemany(
        "INSERT INTO review_notice_items (day, review_id) VALUES (?, ?)",
        [(today, item["id"]) for item in items],
    )
    return items


def delivered(
    db: Connection,
    on_day: str,
    at: int,
    *,
    scope_ids: Scopes = None,
    channel: str = "codex",
    recipient: str | None = None,
) -> bool:
    route = _recipient(channel, recipient)
    allowed, ids = delivery_scope("a", scope_ids)
    result = db.execute(
        f"""UPDATE review_notices SET delivered_at = coalesce(delivered_at, ?)
            WHERE day = ? AND channel = ? AND claimed_at <= ?
              AND EXISTS (SELECT 1 FROM review_notice_items n
                          JOIN review_attempts a ON n.review_id = a.id
                          JOIN visible_versions v ON v.version_id = a.version_id
                          WHERE n.day = review_notices.day AND {allowed})""",
        (at, on_day, route, at, *ids),
    )
    return result.rowcount == 1


def delivery(db: Connection, on_day: str, *, scope_ids: Scopes = None) -> dict | None:
    allowed, ids = delivery_scope("a", scope_ids)
    notice = db.execute(
        f"""SELECT day, channel, claimed_at, delivered_at FROM review_notices
            WHERE day = ? AND EXISTS (
               SELECT 1 FROM review_notice_items n
               JOIN review_attempts a ON a.id = n.review_id
               JOIN visible_versions v ON v.version_id = a.version_id
               WHERE n.day = review_notices.day AND {allowed}
            )""",
        (on_day, *ids),
    ).fetchone()
    if not notice:
        return None
    return {**notice, "channel": notice["channel"].partition(":")[0]}


def was_claimed(
    db: Connection,
    review_id: str,
    at: int,
    *,
    recipient: str,
    channel: str = "codex",
) -> bool:
    """Replies from a hook must identify an item actually offered to that session today."""
    return (
        db.execute(
            """SELECT 1 FROM review_notices n
              JOIN review_notice_items i ON n.day=i.day
              WHERE n.day=? AND n.channel=? AND i.review_id=? AND n.claimed_at<=?""",
            (day(at), _recipient(channel, recipient), review_id, at),
        ).fetchone()
        is not None
    )
