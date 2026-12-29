"""Delivery and history claims are independent, even across upgrades."""

import pytest
from test_rechecks import DAY, START, grant, plan, reader, submit

from shiwen import devices
from shiwen.contracts import Incoming, ScopePatch
from shiwen.db import Database, Problem, day, one, put, val
from shiwen.learning.coverage import capture_coverage

STOP = START + DAY
WINDOW = {"start": START, "stop": STOP}


@pytest.fixture(params=["chat", "work"])
def provider(tmp_path, request):
    store = Database(tmp_path / "delivery.db")
    store.initialize()
    with store.session(write=True) as db:
        sid = grant(db, kind=request.param)
        yield db, sid, reader(db, sid)


@pytest.mark.parametrize("nonempty", [False, True])
def test_delivery_cannot_certify_an_interval(provider, nonempty):
    db, sid, device = provider
    rows = []
    if nonempty:
        rows.append(
            Incoming(
                personal=True,
                thread_id="blue",
                message_id="q",
                role="user",
                sent_at=START + 1,
                text="What causes dispersion?",
            )
        )
    for index in range(2):
        result = submit(db, device, sid, STOP, WINDOW, messages=rows)
        assert result["accepted"] == int(index == 0 and nonempty)
        assert result["duplicates"] == int(index == 1 and nonempty)
        assert result["status"] == "partial" and not result["complete"]
    assert val(db, "SELECT count(*) FROM messages") == int(nonempty)
    assert val(db, "SELECT count(*) FROM receipts WHERE reason='no_history_provider'") == 2
    assert val(db, "SELECT count(*) FROM windows") == 0
    assert val(db, "SELECT count(*) FROM history_sweeps") == 0
    with pytest.raises(Problem, match="source_unavailable") as error:
        devices.backfill(db, sid, day(START), STOP)
    assert error.value.status == 409
    assert val(db, "SELECT count(*) FROM backfills") == 0


def test_legacy_proofs_and_rescans_are_inert_but_retained(provider):
    db, sid, device = provider
    did = device["id"]
    result = submit(db, device, sid, STOP, WINDOW, name="legacy")
    db.execute("UPDATE receipts SET status='success',complete=1,reason=''")
    db.execute("INSERT INTO windows VALUES(?,?,?,?)", (did, sid, START, STOP))
    db.execute(
        """INSERT INTO backfills(device_id,scope_id,start,stop,requested_at,request_id)
                  VALUES(?,?,?,?,?,?)""",
        (did, sid, START, STOP, STOP, "old"),
    )
    assert submit(db, device, sid, STOP, WINDOW, name="legacy") == result
    scope = one(db, "SELECT * FROM scopes WHERE id=?", (sid,))
    assert devices.check_coverage(db, did, scope, START, STOP) == ([(START, STOP)], [])
    assert not devices.coverage_intervals(db, did, sid)
    assert plan(db, device, STOP)["windows"] == [WINDOW]
    for background in (False, True):
        put(db, "prefs", {"background": background})
        for yesterday in (None, day(START)):
            [item] = devices.coverage(db, at=STOP, yesterday=yesterday)
            assert item["status"] == "unsupported" and item["reason"] == "no_history_provider"
            assert item["schedule"] == "unavailable" and item["due_at"] is None
            assert not item["complete"] and item["last_success"] is None and not item["backfills"]
            if yesterday:
                assert item["gaps"] == [WINDOW]
    warnings = set()
    coverage = capture_coverage(db, STOP, **WINDOW).describe(START, STOP, warnings)
    assert coverage["covered_days"] == 0 and "missing" in warnings
    assert val(db, "SELECT count(*) FROM receipts WHERE complete") == 1
    assert val(db, "SELECT count(*) FROM windows") == 1
    assert val(db, "SELECT count(*) FROM backfills") == 1


def test_local_controls_take_precedence_over_capability(provider):
    db, sid, device = provider
    devices.patch_scope(db, sid, ScopePatch(paused=True), STOP)
    [item] = devices.coverage(db, at=STOP)
    assert item["schedule"] == item["status"] == "paused"
    assert not plan(db, device, STOP)["windows"]
    devices.patch_scope(db, sid, ScopePatch(enabled=False), STOP)
    [item] = devices.coverage(db, at=STOP)
    assert item["schedule"] == "disabled" and item["status"] == "denied"
