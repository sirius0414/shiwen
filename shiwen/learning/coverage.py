"""Reconcile completed capture dates against current grants, independently of activity."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from itertools import chain
from sqlite3 import Connection

from ..db import day, midnight, prefs
from ..devices import Interval, check_coverage, collection_scope, uncovered, union
from .attempts import Scopes, scoped
from .planner import midnight as calendar_start


def _ordinal(at: int) -> int:
    return date.fromisoformat(day(at)).toordinal()


@dataclass
class Coverage:
    """One device/source pair cannot fill the gaps of a different pair."""

    until: int
    pairs: int = 0
    last_seen: int | None = None
    unavailable: bool = False
    warnings: set[str] = field(default_factory=set)
    first_at: int = 0
    missing: list[Interval] = field(default_factory=list)
    changed: list[Interval] = field(default_factory=list)

    def describe(self, start: int, stop: int, warnings: set[str]) -> dict:
        warnings.update(self.warnings)
        stop = min(self.until, stop)
        first = _ordinal(start) + int(start != midnight(day(start)))
        end = _ordinal(stop)
        days = max(0, end - first)
        result = {
            "whole_days": days,
            "covered_days": None,
            "pairs": self.pairs,
            "last_seen": self.last_seen,
            "ranges": [],
        }
        if start < self.first_at:
            warnings.add("sources")
        if any(hi > start and lo < stop for lo, hi in self.changed):
            warnings.add("revision")
        if self.unavailable or any(hi > start and lo < stop for lo, hi in self.missing):
            warnings.add("missing")
        if self.unavailable or not self.pairs or not days:
            return result
        missing = []
        if start < self.first_at:
            # A partial first date cannot establish full-day coverage. An
            # earlier date outside the grant is not a collection failure.
            missing.append((first, min(end, _ordinal(self.first_at - 1) + 1)))
        for lo, hi in chain(self.missing, self.changed):
            if hi <= start or lo >= stop:
                continue
            lower = max(first, _ordinal(lo))
            upper = min(end, _ordinal(hi - 1) + 1)
            if lower < upper:
                missing.append((lower, upper))
        absent = union(missing)
        result["covered_days"] = days - sum(hi - lo for lo, hi in absent)
        runs = [(lo, hi, False) for lo, hi in absent]
        runs.extend((lo, hi, True) for lo, hi in uncovered(first, end, absent))
        result["ranges"] = [
            {
                "first": date.fromordinal(lo).isoformat(),
                "last": date.fromordinal(hi - 1).isoformat(),
                "covered": ok,
            }
            for lo, hi, ok in sorted(runs, reverse=True)
        ]
        return result


def capture_coverage(
    db: Connection, at: int, *, start: int, stop: int, scope_ids: Scopes = None
) -> Coverage:
    """Verify both the retained intervals and the current grant's successful receipts.

    Grant dates for older pairings are unknown. Counts describe only the currently
    enabled devices. Invitations, revoked devices and snapshots prove no full days.
    """
    stop = min(stop, at)
    result = Coverage(stop)
    allowed, ids = scoped("s.id", scope_ids)
    enabled = False
    if prefs(db).paused:
        result.warnings.add("paused")
    for row in db.execute(f"SELECT s.* FROM scopes s WHERE {allowed}", ids):
        scope = dict(row)
        sid = scope["id"]
        if not scope["enabled"]:
            result.warnings.add("sources")
            continue
        enabled = True
        if scope["paused"]:
            result.warnings.add("paused")
        if scope["kind"] == "snapshot":
            result.warnings.add("snapshot")
            continue
        found = False
        for did, live, paired, seen in db.execute(
            """SELECT d.id,d.enabled,d.token_digest IS NOT NULL,d.last_seen
               FROM access_grants g JOIN devices d ON d.id=g.device_id
               WHERE g.scope_id=? AND instr(d.permissions,'"sync"')
                 AND (d.last_seen IS NOT NULL OR d.token_digest IS NOT NULL)""",
            (sid,),
        ):
            if not live:
                result.warnings.add("sources")
                continue
            if not paired:
                result.warnings.add("unpaired")
                continue
            effective = collection_scope(db, scope, did)
            if not effective:
                result.warnings.add("sources")
                continue
            if effective["paused"]:
                result.warnings.add("paused")
            result.first_at = max(result.first_at, effective["first_at"])
            lower = max(start, effective["first_at"])
            found = True
            result.pairs += 1
            if seen is not None and seen <= at:
                result.last_seen = max(seen, result.last_seen or 0)
            if lower >= stop:
                continue
            missing, unverified = check_coverage(db, did, effective, lower, stop, as_of=at)
            result.missing.extend(missing)
            if scope["revision"] > 1 or scope["kind"] == "side":
                result.changed.extend(unverified)
            else:
                result.missing.extend(unverified)
        if not found:
            result.unavailable = True
            result.warnings.add("unpaired")
    if not enabled:
        result.unavailable = True
    if result.pairs and (result.last_seen is None or result.last_seen < calendar_start(at, -1)):
        result.warnings.add("quiet")
    result.missing = union(result.missing)
    result.changed = union(result.changed)
    return result
