"""Rotate over already-covered days, independently for each reader and source."""

from __future__ import annotations

from dataclasses import dataclass
from sqlite3 import Connection

from .db import day, midnight, one

HISTORY_KINDS = ("codex", "side")
DAY = 86400
HOT = 3 * DAY
RECENT = 14 * DAY
ARCHIVE = 90 * DAY


@dataclass(frozen=True)
class Sweep:
    start: int
    stop: int
    recent: bool
    boundary: int


def next_sweep(db: Connection, did: str, scope: dict, at: int) -> Sweep | None:
    """A plan read is never an acknowledgement, even after a crash or missed day."""
    if scope["kind"] not in HISTORY_KINDS:
        return None
    today = midnight(day(at))
    lower = scope["first_at"]
    stop = today - HOT
    if lower >= stop:
        return None
    last = one(
        db,
        """SELECT checked_at,recent,boundary FROM history_sweeps
        WHERE device_id=? AND scope_id=?""",
        (did, scope["id"]),
    )
    if last and last["checked_at"] >= today:
        return None

    # Walk towards the authorization boundary, not a moving offset from today.
    # When a cycle finishes, the next recent check also sets the next upper bound.
    cut = max(lower, stop - RECENT)
    boundary = min(last["boundary"], cut) if last else lower
    if last and last["recent"] and boundary > lower:
        start = max(lower, boundary - ARCHIVE)
        return Sweep(start, boundary, False, start)
    return Sweep(cut, stop, True, boundary if boundary > lower else cut)


def acknowledge(db: Connection, did: str, scope: dict, at: int, interval: tuple[int, int]) -> None:
    """Advance only inside the transaction recording full coverage of this slot."""
    if interval[0] >= midnight(day(at)) - HOT:
        return
    sweep = next_sweep(db, did, scope, at)
    if sweep is None or interval[0] > sweep.start or interval[1] < sweep.stop:
        return
    db.execute(
        """INSERT INTO history_sweeps(device_id,scope_id,checked_at,recent,boundary)
           VALUES (?,?,?,?,?) ON CONFLICT(device_id,scope_id) DO UPDATE SET
           checked_at=excluded.checked_at,recent=excluded.recent,boundary=excluded.boundary""",
        (did, scope["id"], at, sweep.recent, sweep.boundary),
    )
