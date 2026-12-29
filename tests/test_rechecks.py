"""Replay signals from a changing synthetic history through real device plans."""

from __future__ import annotations

import sqlite3
from collections import Counter

import pytest

from shiwen import devices
from shiwen.contracts import Batch, DeviceCreate, Incoming, ScopeCreate, ScopePatch
from shiwen.db import Database, Problem, day, midnight, put, val
from shiwen.ingest import ingest

DAY = 86400
START = midnight("2026-04-02")
NOON = START + 12 * 3600


def grant(db, first=START, kind="codex", at=NOON):
    return devices.create_scope(
        db,
        ScopeCreate(
            kind=kind,
            personal=True,
            label="Optics",
            account="Student",
            workspace="Studio",
            project="Bench",
            first_at=first,
            retention="body",
        ),
        at,
    )


def reader(db, *scopes):
    invitation = devices.enroll(
        db,
        DeviceCreate(label="Reader", permissions=["sync"], scope_ids=list(scopes)),
        NOON,
    )
    pair = devices.pair(db, invitation["code"], NOON)
    return devices.authorize(db, "Bearer " + pair["token"], NOON)


def submit(db, device, sid, at, window, *, status="success", messages=(), revision=1, name=None):
    proof = None
    if val(db, "SELECT kind FROM scopes WHERE id=?", (sid,)) == "side":
        proof = {"scope_id": val(db, "SELECT id FROM scopes WHERE kind='codex'"), "revision": 1}
    batch = Batch(
        **window,
        scope_id=sid,
        parent=proof,
        revision=revision,
        batch_id=name or "page-" + str(val(db, "SELECT count(*) FROM receipts")),
        status=status,
        messages=list(messages),
    )
    return ingest(db, device, batch, at)


def plan(db, device, at, index=0):
    return devices.plan(db, device, at)["scopes"][index]


@pytest.fixture
def library(tmp_path):
    library = Database(tmp_path / "study.db")
    library.initialize()
    return library


@pytest.mark.parametrize("source", ["codex", "side"])
def test_latest_receipt_requires_current_grant_on_each_device(library, source):
    with library.session(write=True) as db:
        sid = grant(db, kind=source)
        scopes = [sid, grant(db)] if source == "side" else [sid]
        first, second = reader(db, *scopes), reader(db, *scopes)
        slot = {"start": START, "stop": NOON}

        def latest(device):
            return next(
                item
                for item in devices.coverage(db, at=NOON)
                if item["scope_id"] == sid and item["device_id"] == device["id"]
            )

        for device in first, second:
            submit(db, device, sid, NOON, slot)
        devices.patch_scope(db, sid, ScopePatch(label="Renamed"), NOON)
        assert latest(first)["complete"] and latest(second)["complete"]
        devices.patch_scope(db, sid, ScopePatch(paused=True), NOON)
        assert latest(first)["status"] == "paused"
        devices.patch_scope(db, sid, ScopePatch(paused=False), NOON)
        submit(db, first, sid, NOON, slot, revision=3)
        assert latest(first)["complete"]
        previous = latest(second)
        assert previous["status"] == "grant_unverified" and not previous["complete"]
        assert previous["last_success"] == NOON and "revision" not in previous
        submit(db, second, sid, NOON, slot, status="unreadable", revision=3)
        assert latest(second)["status"] == "unreadable" and not latest(second)["complete"]


@pytest.mark.parametrize("source", ["codex", "side"])
@pytest.mark.parametrize("mode", ["daily", "incremental"])
def test_late_addition_and_correction_after_a_successful_empty_scan(library, source, mode):
    common = {"personal": True, "thread_id": "optics", "sent_at": START + 1}
    user = Incoming(**common, role="user", message_id="q", text="How does refraction work?")
    answer = Incoming(
        **common, role="assistant", message_id="a", parent_id="q", text="It depends on the medium."
    )
    with library.session(write=True) as db:
        put(db, "prefs", {"mode": mode, "background": True})
        sid = grant(db, kind=source)
        scopes = [sid, grant(db)] if source == "side" else [sid]
        primary = reader(db, *scopes)
        second = reader(db, *scopes)
        for device in primary, second:
            for n in range(4):
                now = NOON + n * DAY
                slot = next(s for s in devices.plan(db, device, now)["scopes"] if s["id"] == sid)
                assert slot["due_at"] <= now
                [window] = slot["windows"]
                initial = (user, answer) if device == primary and not n else ()
                assert submit(db, device, sid, now, window, messages=initial)["complete"]
        late = user.model_copy(update={"message_id": "late", "text": "Why do prisms split light?"})
        corrected = answer.model_copy(
            update={"revision": 2, "text": "The change in speed bends light."}
        )
        now += DAY
        for device in primary, second:

            def windows(device=device):
                return next(
                    s["windows"] for s in devices.plan(db, device, now)["scopes"] if s["id"] == sid
                )

            hot, old = windows()
            assert hot == {"start": START + DAY, "stop": now}
            assert old == {"start": START, "stop": START + DAY}
            assert submit(db, device, sid, now, hot)["complete"]
            receipt = submit(db, device, sid, now, old, messages=(user, corrected, late))
            assert receipt["accepted"] == (2 if device == primary else 0)
            assert windows() == [hot]
        assert submit(db, primary, sid, now, old, messages=(answer,))["duplicates"] == 1
        assert val(db, "SELECT count(*) FROM messages") == 3
        assert val(db, "SELECT count(*) FROM revisions") == 4
        assert val(db, "SELECT count(*) FROM messages WHERE day=?", (day(START),)) == 3
        assert (
            val(
                db,
                "SELECT r.revision FROM messages m JOIN revisions r ON m.head=r.id WHERE m.role='assistant'",
            )
            == 2
        )


@pytest.mark.parametrize("mode", ["incremental", "daily"])
def test_full_decade_is_rotated_with_one_bounded_extra_window_per_day(library, mode):
    first = START - 3653 * DAY + 61
    with library.session(write=True) as db:
        put(db, "prefs", {"mode": mode, "background": True, "interval_minutes": 60})
        sid = grant(db, first=first)
        device = reader(db, sid)
        submit(db, device, sid, NOON, {"start": first, "stop": NOON})

    historic = []
    forms = Counter()
    for i in range(1, 85):
        # Reopen between days to detect reliance on transient client or process state.
        fresh = Database(library.path)
        fresh.initialize(create=False)
        with fresh.session(write=True) as db:
            now = NOON + i * DAY
            expected = plan(db, device, now)
            assert expected["due_at"] <= now
            assert plan(db, device, now) == expected
            hot, extra = expected["windows"]
            assert hot == {"start": START + (i - 3) * DAY, "stop": now}
            lo, hi = extra["start"], extra["stop"]
            assert first <= lo < hi <= hot["start"]
            if hi == hot["start"]:
                assert hi - lo == 14 * DAY
                forms["recent"] += 1
            else:
                assert hi - lo <= 90 * DAY
                forms["archive"] += 1
            historic.append((lo, hi))
            submit(db, device, sid, now, hot)
            submit(db, device, sid, now, extra)
            later = plan(db, device, now + 3600)
            assert later["windows"] == [{**hot, "stop": now + 3600}]
            assert later["due_at"] == (now + 3600 if mode == "incremental" else now + 19 * 3600)
    assert forms == {"recent": 42, "archive": 42}
    assert devices.subtract([(first, START)], historic) == []


@pytest.mark.parametrize("message", ["continuation", "interrupted"])
@pytest.mark.parametrize("mode", ["daily", "incremental"])
def test_acknowledged_prefix_keeps_progress_and_does_not_finish_a_run(library, message, mode):
    with library.session(write=True) as db:
        put(db, "prefs", {"mode": mode, "background": True})
        start = START - 20 * DAY
        sid = grant(db, first=start)
        device = reader(db, sid)
        now = NOON + DAY
        submit(db, device, sid, NOON, {"start": start, "stop": NOON})
        before = devices.coverage_intervals(db, device["id"], sid)
        [hot, sweep] = plan(db, device, now)["windows"]
        current = Batch(
            **hot,
            batch_id="page",
            revision=1,
            scope_id=sid,
            status="partial",
            reason=message,
            messages=[
                Incoming(
                    thread_id="arc",
                    message_id="q",
                    text="How do lenses work?",
                    personal=True,
                    role="user",
                    sent_at=now - 20,
                )
            ],
        )
        first = ingest(db, device, current, now)
        assert first["accepted"] == 1 and not first["complete"]
        assert devices.coverage_intervals(db, device["id"], sid) == before
        assert devices.coverage(db, at=now)[0]["complete"] is False
        assert plan(db, device, now)["due_at"] == now
        assert plan(db, device, now)["windows"] == [hot, sweep]
        assert submit(db, device, sid, now, hot, name="finished")["complete"]
        assert ingest(db, device, current, now + 1) == first
        assert val(db, "SELECT count(*) FROM messages") == 1
        assert val(db, "SELECT count(*) FROM receipts") == 3
        assert plan(db, device, now + 1)["due_at"] > now + 1
        assert devices.coverage_intervals(db, device["id"], sid) == [(start, now)]


def test_failed_old_scan_does_not_advance_position_or_invalidate_current_success(library):
    with library.session(write=True) as db:
        start = START - 12 * DAY
        sid = grant(db, first=start)
        device = reader(db, sid)
        submit(db, device, sid, NOON, {"start": start, "stop": NOON})
        now = NOON + DAY
        hot, sweep = plan(db, device, now)["windows"]
        assert sweep["stop"] == hot["start"]
        submit(db, device, sid, now, hot)
        assert not submit(db, device, sid, now, sweep, status="preview")["complete"]
        assert val(db, "SELECT checked_at FROM history_sweeps") == NOON
        assert devices.coverage_intervals(db, device["id"], sid) == [(hot["start"], now)]
        assert devices.coverage(db, yesterday=day(now - DAY), at=now)[0]["complete"]
        retry = plan(db, device, now + 3600)
        assert retry["windows"] == [{**hot, "stop": now + 3600}, sweep]
        submit(db, device, sid, now + 3600, sweep)
        assert val(db, "SELECT checked_at FROM history_sweeps") == now + 3600
        assert devices.coverage_intervals(db, device["id"], sid) == [(start, now)]


def test_failed_transaction_cannot_advance_a_sweep(library):
    with library.session(write=True) as db:
        start = START - 120 * DAY
        sid = grant(db, first=start)
        device = reader(db, sid)
        submit(db, device, sid, NOON, {"start": start, "stop": NOON})
        now = NOON + DAY
        planned = plan(db, device, now)
        before = tuple(db.execute("SELECT * FROM history_sweeps").fetchone())
    with pytest.raises(sqlite3.IntegrityError), library.session(write=True) as db:
        db.execute("""CREATE TEMP TRIGGER lose_receipt BEFORE INSERT ON receipts BEGIN
                SELECT RAISE(ABORT,'write failed'); END;""")
        submit(db, device, sid, now, planned["windows"][1])
    with library.session() as db:
        assert tuple(db.execute("SELECT * FROM history_sweeps").fetchone()) == before
        assert plan(db, device, now) == planned


def test_shrinking_and_revoking_access_drop_old_schedule_state(library):
    with library.session(write=True) as db:
        start = START - 410 * DAY
        sid = grant(db, first=start)
        device = reader(db, sid)
        submit(db, device, sid, NOON, {"start": start, "stop": NOON})
        devices.backfill(db, sid, day(start), NOON)
        assert val(db, "SELECT count(*) FROM history_sweeps") == 1
        later = START - 15 * DAY
        devices.patch_scope(db, sid, ScopePatch(first_at=later), NOON)
        assert val(db, "SELECT count(*) FROM history_sweeps") == 0
        assert val(db, "SELECT count(*) FROM backfills") == 0
        now = NOON + DAY
        assert all(w["start"] >= later for w in plan(db, device, now)["windows"])
        with pytest.raises(Problem, match="grant_changed"):
            submit(db, device, sid, now, {"start": start, "stop": NOON})
        submit(db, device, sid, now, {"start": later, "stop": now}, revision=2)
        assert val(db, "SELECT count(*) FROM history_sweeps") == 1
        devices.revoke(db, device["id"])
        assert val(db, "SELECT count(*) FROM history_sweeps") == 0


@pytest.mark.parametrize("source", ["snapshot", "chat", "work"])
def test_unavailable_or_manual_sources_never_get_a_sweep(library, source):
    with library.session(write=True) as db:
        sid = grant(db, first=START - 20 * DAY, kind=source)
        device = reader(db, sid)
        status = "success" if source == "snapshot" else "unsupported"
        submit(db, device, sid, NOON, {"start": START - 20 * DAY, "stop": NOON}, status=status)
        assert val(db, "SELECT count(*) FROM history_sweeps") == 0
        assert not devices.coverage_intervals(db, device["id"], sid)
        scheduled = plan(db, device, NOON + DAY)["windows"]
        assert len(scheduled) == int(source != "snapshot")


@pytest.mark.parametrize("mode", ["daily", "incremental"])
def test_successful_old_resume_does_not_consume_a_later_due_time(library, mode):
    with library.session(write=True) as db:
        put(db, "prefs", {"mode": mode, "interval_minutes": 60, "background": True})
        sid, now = grant(db), NOON + DAY
        device = reader(db, sid)
        submit(db, device, sid, now, {"start": START, "stop": NOON})
        frozen = plan(db, device, now)
        assert frozen["due_at"] <= now
        assert any(w["stop"] == now for w in frozen["windows"])
        submit(db, device, sid, now, {"start": NOON, "stop": now})
        assert plan(db, device, now)["due_at"] > now
        # A later manual proof of an earlier period cannot skew the cadence.
        submit(db, device, sid, now + 1, {"start": START, "stop": NOON})
        assert plan(db, device, now + 1)["due_at"] == plan(db, device, now)["due_at"]


@pytest.mark.parametrize("requested", [(1,), (3,), (4,), (2, 3), (3, 4), (5, 6)])
def test_explicit_dates_are_independent_of_adjacent_scans(library, requested):
    now = NOON + DAY * 10
    with library.session(write=True) as db:
        sid = grant(db)
        device = reader(db, sid)
        submit(db, device, sid, now, {"start": START, "stop": now})
        dates = sorted(START + DAY * (10 - n) for n in requested)
        expected = [{"start": start, "stop": start + DAY} for start in dates]
        for start in dates:
            devices.backfill(db, sid, day(start), now)
        windows = plan(db, device, now)["windows"]
        requests = windows[: len(dates)]
        assert len({r["request_id"] for r in requests}) == len(dates)
        assert [{"start": r["start"], "stop": r["stop"]} for r in requests] == expected
        assert devices.coverage(db, at=now)[0]["backfills"] == [
            {**x, "day": day(x["start"]), "requested_at": now} for x in expected
        ]
        for i, win in enumerate(windows):
            problem = win["stop"] == now or len(dates) > 1 and i == 0
            submit(db, device, sid, now, win, status="partial" if problem else "success")
        queue = devices.coverage(db, at=now)[0]["backfills"]
        assert [x["start"] for x in queue] == (dates[:-1] if len(dates) > 1 else [])
        if queue:
            assert plan(db, device, now)["windows"][0] == requests[0]


def test_window_subtraction_matches_small_discrete_intervals():
    import random

    rng = random.Random(816)

    def expand(spans):
        return {second for a, b in spans for second in range(a, b)}

    for _ in range(250):
        values = [(rng.randrange(20), rng.randrange(20)) for _ in range(12)]
        result = devices.subtract(values[:6], values[6:])
        assert result == devices.union(result)
        assert expand(result) == expand(values[:6]) - expand(values[6:])


@pytest.mark.parametrize("delay", [0, 599, 600, 15 * DAY])
def test_invitations_do_not_mask_a_complete_collection_or_receive_backfills(library, delay):
    from shiwen.learning.coverage import capture_coverage

    at = NOON + 12 * DAY
    now = at + delay
    with library.session(write=True) as db:
        sid = grant(db)
        reader_device = reader(db, sid)
        submit(db, reader_device, sid, now, {"start": START, "stop": now})
        invitation = devices.enroll(
            db, DeviceCreate(label="Waiting", permissions=["sync"], scope_ids=[sid]), at
        )
        pending, paired = devices.device_list(db, now)
        assert paired["state"] == "paired" and paired["expires_at"] is None
        assert pending["state"] == ("pending" if delay < 600 else "expired")
        assert pending["expires_at"] == invitation["expires_at"]
        assert pending["last_seen"] is None and "pairing_digest" not in pending

        requested = START + DAY
        devices.backfill(db, sid, day(requested), now)
        assert val(db, "SELECT count(*) FROM backfills") == 1
        [active] = devices.coverage(db, at=now)
        assert active["device_id"] == reader_device["id"]
        assert active["backfills"][0]["start"] == requested
        task = plan(db, reader_device, now)["windows"][0]
        assert task["start"] == requested and task["stop"] == requested + DAY and task["request_id"]
        submit(db, reader_device, sid, now, task)
        assert not val(db, "SELECT count(*) FROM backfills")
        [today] = devices.coverage(db, yesterday=day(requested), at=now)
        assert today["complete"] and today["gaps"] == []
        coverage = capture_coverage(db, now, start=requested, stop=requested + DAY)
        assert coverage.pairs == 1 and not coverage.missing and "unpaired" not in coverage.warnings

        if delay >= 600:
            with pytest.raises(Problem, match="invalid_pairing"):
                devices.pair(db, invitation["code"], now)
            devices.backfill(db, sid, day(requested), now)
            devices.revoke(db, reader_device["id"])
            assert not val(db, "SELECT 1 FROM backfills")
            assert devices.device_list(db, now)[1]["state"] == "revoked"
            with pytest.raises(Problem, match="no_device"):
                devices.backfill(db, sid, day(requested), now)
        else:
            devices.pair(db, invitation["code"], now)
            devices.backfill(db, sid, day(requested), now)
            assert val(db, "SELECT count(*) FROM backfills") == 2
            assert devices.device_list(db, now)[0]["state"] == "paired"
            assert capture_coverage(db, now, start=requested, stop=requested + DAY).pairs == 2
