"""Proofs for delayed delivery, independent of UI plan reads and explicit rescans."""

import pytest
from test_end_to_end import ok, run
from test_rechecks import DAY, NOON, START, grant, reader

from shiwen import devices, ingest
from shiwen.contracts import Batch, ScopePatch, Verify
from shiwen.db import Database, day, put, val
from shiwen.learning.coverage import capture_coverage

STOP = NOON + DAY


@pytest.fixture
def db(tmp_path):
    store = Database(tmp_path / "synthetic.db")
    store.initialize()
    with store.session(write=True) as db:
        put(db, "prefs", {"mode": "daily", "daily_time": "00:01", "background": True})
        yield db


class Source:
    def __init__(self, db, *, side=False, kind="codex"):
        self.db = db
        self.sid = grant(db, kind="side" if side else kind)
        self.parent = grant(db) if side else None
        selected = [self.sid, self.parent] if self.parent else [self.sid]
        self.device = reader(db, *selected)
        self.did = self.device["id"]
        self.count = 0

    def plan(self, at, *, remember=True):
        data = devices.plan(self.db, self.device, at, include_requests=remember)
        return next(item for item in data["scopes"] if item["id"] == self.sid)

    def packet(self, *, start=START, stop=STOP, observed=None, request_id=None, status="success"):
        self.count += 1
        return Batch(
            batch_id=f"packet-{self.count}",
            scope_id=self.sid,
            revision=1,
            start=start,
            stop=stop,
            status=status,
            observed_at=observed,
            request_id=request_id,
            parent={"scope_id": self.parent, "revision": 1} if self.parent else None,
        )

    def post(self, packet, at, *, replay=False):
        permit = ingest.preflight(self.db, self.device, packet, at)
        return ingest.store(self.db, self.device, ingest.prepare(packet, permit), at, replay=replay)

    def status(self, at, *, yesterday=False):
        return next(
            row
            for row in devices.coverage(self.db, at=at, yesterday=day(START) if yesterday else None)
            if row["device_id"] == self.did and row["scope_id"] == self.sid
        )

    def pending(self):
        return devices.pending_checks(self.db, self.did, self.sid)


@pytest.mark.parametrize("side", [False, True])
@pytest.mark.parametrize("lost", [False, True])
def test_rescan_uses_real_window_without_changing_original_receipt(db, side, lost):
    src = Source(db, side=side)
    src.plan(STOP)
    initial = src.packet()
    first = src.post(initial, STOP) if lost else None
    later = STOP + 40
    src.plan(later)
    replay = src.post(initial, later, replay=True)
    assert replay["complete"] and (not first or first == replay)
    assert src.pending() == [(START, STOP)]
    assert src.status(later)["status"] == "unknown"
    assert not src.status(later, yesterday=True)["complete"]
    assert src.status(later)["last_success"] == (STOP if lost else later)
    assert src.plan(later)["due_at"] == later
    assert devices.coverage_intervals(db, src.did, src.sid) == [(START, STOP)]
    assert val(db, "SELECT count(*) FROM receipts") == 1
    assert not val(db, "SELECT count(*) FROM backfills")
    scoped = capture_coverage(db, later, start=START, stop=STOP, scope_ids=[src.sid])
    assert scoped.describe(START, STOP, set())["covered_days"] == 0
    src.post(src.packet(start=STOP, stop=later), later)
    assert src.pending() == [(START, STOP)]
    src.post(src.packet(observed=later), later + 70)
    assert not src.pending()
    assert src.status(later + 70, yesterday=True)["complete"]
    assert src.status(later + 70)["complete"]
    assert src.plan(later + 70)["due_at"] > later + 70
    assert src.post(initial, later + 90, replay=True) == replay
    assert not src.pending()
    assert val(db, "SELECT count(*) FROM receipts") == 3
    assert val(db, "SELECT created_at FROM receipts WHERE batch_id='packet-1'") == (
        STOP if lost else later
    )
    scoped = capture_coverage(db, later + 90, start=START, stop=STOP, scope_ids=[src.sid])
    assert scoped.describe(START, STOP, set())["covered_days"] == 1


@pytest.mark.parametrize("extra", [1, 8, 31])
def test_slow_plan_with_concurrent_refresh_and_access_is_bounded(db, extra):
    src = Source(db)
    src.plan(STOP)
    packet = src.packet()
    at = STOP
    for _ in range(extra):
        at += 30
        src.plan(at)
        devices.verify(
            db,
            src.device,
            Verify(scope_id=src.sid, revision=1, window={"start": START, "stop": STOP}),
            at,
        )
    assert src.post(packet, at)["complete"]
    assert not src.pending()
    assert src.plan(at)["due_at"] > at
    frozen = at + 10
    src.plan(frozen)
    followup = src.packet(stop=frozen)
    for _ in range(extra):
        at += 30
        src.plan(at)
    assert src.post(followup, at)["complete"]
    assert not src.pending()
    assert src.plan(at)["due_at"] > at
    assert src.status(at, yesterday=True)["complete"]
    assert val(db, "SELECT count(*) FROM receipts") == 2


@pytest.mark.parametrize("kind", ["chat", "work", "snapshot"])
def test_delivery_only_cannot_create_a_refresh(db, kind):
    src = Source(db, kind=kind)
    src.plan(STOP + 30)
    assert not src.post(src.packet(), STOP + 30, replay=True)["complete"]
    assert not src.pending()
    assert not val(db, "SELECT count(*) FROM history_refresh")


@pytest.mark.parametrize("change", ["scope", "parent", "revoke"])
def test_revoke_removes_checks_for_both_effective_grants(db, change):
    src = Source(db, side=True)
    src.plan(STOP + 70)
    src.post(src.packet(), STOP + 70, replay=True)
    assert src.pending()
    if change == "revoke":
        devices.revoke(db, src.did)
    else:
        devices.patch_scope(
            db, src.parent if change == "parent" else src.sid, ScopePatch(paused=True), STOP + 100
        )
    assert not src.pending()
    assert not src.status(STOP + 100)["complete"]


def test_prior_service_without_clock_handshake_retains_its_original_shape(db):
    src = Source(db)
    initial = src.plan(STOP, remember=False)
    assert "metadata_clock" not in initial
    original = src.packet()
    receipt = src.post(original, STOP)
    src.plan(STOP + 60, remember=False)
    assert src.post(original, STOP + 60) == receipt
    assert src.status(STOP + 60, yesterday=True)["complete"]
    assert not src.pending()


def test_replaying_older_id_after_modern_complete_scan_does_not_reopen(db):
    src = Source(db)
    src.plan(STOP)
    old = src.packet()
    src.post(old, STOP)
    src.plan(STOP + 30)
    src.post(src.packet(stop=STOP + 30), STOP + 30)
    src.plan(STOP + 90)
    src.post(old, STOP + 90, replay=True)
    assert not src.pending()


def test_an_independent_requested_day_is_not_discharged_by_an_old_packet(db):
    src = Source(db)
    later = STOP + 2 * DAY + 180
    devices.backfill(db, src.sid, day(START + DAY), later)
    [requested, *normal] = src.plan(later)["windows"]
    old = src.packet(stop=later - 180)
    src.post(old, later, replay=True)
    assert val(db, "SELECT count(*) FROM backfills") == 1
    src.post(src.packet(**requested, observed=later), later)
    assert val(db, "SELECT count(*) FROM backfills") == 0
    for slot in normal:
        src.post(src.packet(**slot, observed=later), later)
    assert not src.pending()


def test_routine_rotation_does_not_lose_newer_work_after_extended_sleep(db):
    src = Source(db)
    src.plan(STOP + 70)
    src.post(src.packet(), STOP + 70, replay=True)
    assert src.pending()
    later = STOP + 5 * DAY
    src.plan(later)
    src.post(src.packet(start=later - DAY, stop=later - 30), later, replay=True)
    assert src.pending()[-1] == (later - DAY, later - 30)
    assert src.plan(later)["due_at"] == later
    src.post(src.packet(start=later - DAY, stop=later), later)
    assert src.pending() == [(START, STOP)]
    assert src.plan(later)["due_at"] > later
    src.post(src.packet(stop=STOP, observed=later), later)
    assert not src.pending()


@pytest.mark.parametrize("current", [False, True])
@pytest.mark.parametrize("delivery", [0, 3, 75])
def test_timestamps_are_from_plans_not_upload_time(db, current, delivery):
    src = Source(db)
    src.plan(STOP)
    src.post(src.packet(), STOP + delivery, replay=True)
    assert src.pending() == [(START, STOP)]
    # A distinct legacy upload need not have observed the newly visible reply.
    if not current:
        src.post(src.packet(), STOP + delivery + 20)
        assert src.pending() == [(START, STOP)]
    src.post(src.packet(observed=STOP if current else STOP + 30), STOP + delivery + 80)
    assert not src.pending()


def test_receipt_cannot_trigger_a_retry_loop_after_a_terminal_source_gap(db):
    src = Source(db)
    src.post(src.packet(), STOP + 1, replay=True)
    assert src.pending()
    src.post(src.packet(observed=STOP + 5, status="unreadable"), STOP + 20)
    assert not src.pending()
    assert not src.status(STOP + 20)["complete"]
    assert not devices.coverage_intervals(db, src.did, src.sid)
    assert src.plan(STOP + 20)["due_at"] > STOP + 20


def test_a_stale_partial_window_never_clears_a_later_recheck(db):
    src = Source(db)
    src.post(src.packet(), STOP + 1, replay=True)
    src.post(src.packet(start=START, stop=STOP - 30, observed=STOP - 10), STOP + 60)
    assert src.pending() == [(START, STOP)]
    src.post(src.packet(start=START, stop=STOP - 30, observed=STOP + 10), STOP + 70)
    assert src.pending() == [(STOP - 30, STOP)]
    src.post(src.packet(start=STOP - 30, stop=STOP, observed=STOP + 10), STOP + 75)
    assert not src.pending()


def test_serving_a_new_plan_is_read_only_for_rechecks(db):
    src = Source(db)
    first = src.packet()
    src.post(first, STOP + 20, replay=True)
    saved = db.total_changes
    for step in range(100):
        src.plan(STOP + 20 + step)
        devices.verify(db, src.device, Verify(scope_id=src.sid, revision=1), STOP + 20 + step)
    assert db.total_changes == saved
    assert src.pending() == [(START, STOP)]


@pytest.mark.parametrize("hint", ["1", "0, 1"])
def test_replay_is_not_permission_to_collect_and_does_not_affect_another_device(tmp_path, hint):
    with run(tmp_path / "temporary.db") as session:
        device = session.device("First", "sync")
        other = session.device("Second", "sync")
        review = session.device("Third", "review")
        failed = session.batch("unavailable", [])
        headers = {"X-Shiwen-Replay": hint}
        assert session.post(review | headers, "ingest", **failed).status_code == 403
        assert (
            session.post(
                device | headers | {"X-Shiwen-Background": "1"}, "ingest", **failed
            ).status_code
            == 403
        )
        assert (
            session.post(device | headers, "ingest", **{**failed, "background": True}).status_code
            == 403
        )
        initial = session.batch("first-delivery", [])
        receipt = ok(session.post(device, "ingest", **initial))
        ok(session.post(other, "ingest", **initial))
        session.clock[0] += 30
        assert (
            session.post(
                device | headers, "ingest", **{**initial, "stop": session.clock[0]}
            ).status_code
            == 409
        )
        assert session.plan(device)["due_at"] > session.clock[0]
        assert ok(session.post(device | headers, "ingest", **initial)) == receipt
        assert session.plan(device)["due_at"] == session.clock[0]
        assert session.plan(other)["due_at"] > session.clock[0]
        coverage = ok(session.client.get("/api/today"))["coverage"]
        assert sum(row["complete"] for row in coverage) == 1
        ok(session.post(other, "ingest", **session.batch("fresh", [])))
        assert session.plan(device)["due_at"] == session.clock[0]
        ok(session.post(device, "ingest", **session.batch("fresh", [])))
        assert ok(session.post(device | headers, "ingest", **initial)) == receipt
        assert session.plan(device)["due_at"] > session.clock[0]
        assert all(row["complete"] for row in ok(session.client.get("/api/today"))["coverage"])


@pytest.mark.parametrize("side", [False, True])
def test_newer_proof_retains_the_one_second_service_tolerance(db, side):
    src = Source(db, side=side)
    packet = src.packet()
    original = src.post(packet, STOP)
    assert src.post(src.packet(stop=STOP + 1), STOP)["complete"]
    for _ in range(3):
        assert src.post(packet, STOP + 30, replay=True) == original
    assert not src.pending()
    assert val(db, "SELECT count(*) FROM history_refresh") == 1
