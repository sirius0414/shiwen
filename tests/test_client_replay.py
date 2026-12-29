"""A delayed receipt does not freeze the reader's view of the previous day."""

from __future__ import annotations

import json

import httpx
import pytest
from test_client_desktop import ORIGIN, Service, _action, _bind_fixture, _device, _question

from shiwen import devices
from shiwen.client.collector import Collector
from shiwen.client.desktop import Desktop
from shiwen.client.sources import ScanPoint, SourcePage
from shiwen.client.state import DeviceState
from shiwen.client.transport import DeviceAPI
from shiwen.contracts import ScopePatch
from shiwen.db import day, put, val


@pytest.fixture
def interrupted(tmp_path, monkeypatch):
    def start(*, mode="daily", failure="ingest", empty=True, kind="codex", delay=300):
        service = Service(tmp_path)
        service.now += 86400
        cut = service.now
        main = service.source("codex")
        side = service.source("side") if kind == "side" else None
        target = side or main
        scopes = [main, side] if side else [main]
        seen = []
        copies = []
        barriers = {}

        def reader(scope, window, check):
            check()
            if scope.kind != kind:
                service.fail = None
                yield SourcePage()
                return
            seen.append((window.start, window.stop))
            service.fail = failure if len(seen) == 1 else barriers.get(len(seen))
            reports = tuple(
                _question(at).model_copy(update={"message_id": key})
                for at, key in copies
                if window.start <= at < window.stop
            )
            mark = ScanPoint(count=1, digest="f" * 64)
            if service.fail == "cut":
                service.fail = None
                yield SourcePage(checkpoint=mark, yielded=True)
                return
            if barriers.get(len(seen) - 1) == "cut":
                yield SourcePage(checkpoint=mark, resumed=True)
            yield SourcePage(reports)

        with service.storage.session(write=True) as db:
            put(
                db,
                "prefs",
                {"background": True, "mode": mode, "daily_time": "00:01", "interval_minutes": 3},
            )
        client = _device(tmp_path / "device", service, reader)
        assert _action(client, "pair", server=ORIGIN, code=service.code(*scopes))["ok"]
        for sid in scopes:
            _bind_fixture(client, sid, monkeypatch)
        assert _action(client, "configure", background=True)["ok"]
        if not empty:
            copies.append((service.start + 1, "already-seen"))
        failed = _action(client, "tick")
        assert failed["code"] == "offline" and failed["pending"] == 1
        assert failed["last_sync"] is None
        service.now += delay
        service.fail = None
        copies.extend([(service.start + 2, "late"), (cut + 1, "new")])
        return service, client, target, cut, seen, barriers

    return start


def reboot(client):
    return Desktop(client.folder, transport=client.transport, reader=client.reader, vault=client.vault)


@pytest.mark.parametrize("failure", ["ingest", "after_commit"])
@pytest.mark.parametrize("mode", ["daily", "incremental"])
@pytest.mark.parametrize("empty", [True, False])
@pytest.mark.parametrize("kind", ["codex", "side"])
def test_replay_reads_tail_then_checks_original_interval(interrupted, failure, mode, empty, kind):
    service, client, sid, cut, seen, _ = interrupted(mode=mode, failure=failure, empty=empty, kind=kind)
    result = _action(reboot(client), "tick")
    assert result["ok"] and result["pending"] == 0 and result["last_sync"] == service.now
    assert seen == [(service.start, cut), (cut, service.now), (service.start, cut)]
    with service.storage.session() as db:
        assert val(db, "SELECT COUNT(*) FROM messages WHERE scope_id=?", (sid,)) == 3 - empty
        assert val(db, "SELECT COUNT(*) FROM receipts WHERE scope_id=?", (sid,)) == 3
        assert val(db, "SELECT SUM(duplicates) FROM receipts WHERE scope_id=?", (sid,)) == int(
            not empty
        )
        assert val(db, "SELECT COUNT(*) FROM messages WHERE day=?", (day(service.start),)) == 2 - empty
        assert val(db, "SELECT COUNT(*) FROM messages WHERE day=?", (day(cut),)) == 1
        assert (
            val(
                db,
                "SELECT COUNT(*) FROM messages WHERE external_id='late' AND received_at=?",
                (service.now,),
            )
            == 1
        )
    assert _action(reboot(client), "tick")["idle"] and len(seen) == 3


@pytest.mark.parametrize("second", ["ingest", "after_commit", "cut"])
@pytest.mark.parametrize("index", [2, 3])
def test_second_interruption_restarts_without_another_replay_chain(interrupted, second, index):
    service, client, sid, _, seen, barriers = interrupted()
    barriers[index] = second
    retry = _action(reboot(client), "tick")
    assert retry["last_sync"] is None
    if second == "cut":
        assert retry["in_progress"] and not retry["pending"]
    else:
        assert retry["code"] == "offline" and retry["pending"] == 1
    service.now += 30
    service.fail = None
    done = _action(reboot(client), "tick")
    assert done["ok"] and not done["pending"] and "in_progress" not in done
    assert len(seen) == 3 + (second == "cut")
    with DeviceState.open(client.folder, vault=client.vault) as state:
        assert not state.get("refresh", sid) and not state.get("scan", sid)
    with service.storage.session() as db:
        assert val(db, "SELECT COUNT(*) FROM messages") == 2
        assert val(db, "SELECT COUNT(*) FROM receipts") == 3 + (second == "cut")
    for _ in range(3):
        service.now += 300
        assert _action(reboot(client), "tick")["idle"]


@pytest.mark.parametrize("loss", ["unpair", "disabled", "revision"])
def test_revoked_grants_remove_delayed_checks(interrupted, loss):
    service, client, sid, _, seen, barriers = interrupted()
    barriers[2] = "ingest"
    assert _action(reboot(client), "tick")["pending"] == 1
    with DeviceState.open(client.folder, vault=client.vault) as state:
        marker = state.get("refresh", sid)
        assert set(marker) == {"window", "grant", "marker"}
    service.fail = None
    if loss == "unpair":
        service.revoke()
    else:
        patch = ScopePatch(enabled=False) if loss == "disabled" else ScopePatch(lookup=False)
        with service.storage.session(write=True) as db:
            devices.patch_scope(db, sid, patch, service.now)
    reply = _action(reboot(client), "refresh")
    assert reply["pending"] == 0
    with DeviceState.open(client.folder, vault=client.vault) as state:
        assert not state.get("refresh", sid)
    assert len(seen) == 2


def test_explicit_date_still_requires_matching_receipt(interrupted):
    service, client, sid, cut, seen, _ = interrupted()
    with service.storage.session(write=True) as db:
        devices.backfill(db, sid, day(service.start), service.now)
    result = _action(reboot(client), "tick")
    assert result["ok"], (result["code"], seen)
    assert seen == [
        (service.start, cut),
        (service.start, service.start + 86400),
        (cut, service.now),
        (service.start + 86400, cut),
    ]
    with service.storage.session() as db:
        assert not val(db, "SELECT COUNT(*) FROM backfills")
        assert val(db, "SELECT COUNT(*) FROM messages") == 2


@pytest.mark.parametrize("failure", ["ingest", "after_commit"])
def test_same_second_replay_is_not_fresh_evidence(interrupted, failure):
    service, client, _sid, cut, seen, _ = interrupted(failure=failure, delay=0)
    assert _action(client, "tick")["last_sync"] == cut
    assert seen == [(service.start, cut)] * 2
    with service.storage.session() as db:
        assert val(db, "SELECT COUNT(*) FROM messages WHERE external_id='late'") == 1
    assert _action(reboot(client), "tick")["idle"]


def test_killed_immediately_after_replay_receipt(interrupted):
    service, client, sid, cut, seen, _ = interrupted(failure="after_commit")
    with DeviceState.open(client.folder, vault=client.vault) as state:
        link = state.connection()
        with DeviceAPI(link.server, link.token, transport=client.transport) as api:
            steps = Collector(state, api, reader=client.reader).sync(background=True)
            assert next(steps).through == cut
            steps.close()
        assert not state.get("pending", sid) and state.get("refresh", sid)
    assert _action(reboot(client), "tick")["last_sync"] == service.now
    assert seen == [(service.start, cut), (cut, service.now), (service.start, cut)]
    assert _action(reboot(client), "tick")["idle"]


def test_delayed_plan_cannot_prune_another_process_after_renewal(interrupted):
    service, client, sid, _, seen, barriers = interrupted()
    requests = 0

    def delayed(request):
        nonlocal requests
        reply = service(request)
        if request.url.path.endswith("/plan"):
            requests += 1
            if requests == 1:
                with service.storage.session(write=True) as db:
                    devices.patch_scope(db, sid, ScopePatch(lookup=False), service.now)
                barriers[2] = "ingest"
                assert _action(reboot(client), "sync")["pending"] == 1
                service.fail = None
        return reply

    stopped = reboot(client)
    stopped.transport = httpx.MockTransport(delayed)
    assert _action(stopped, "refresh")["pending"] == 1
    assert requests == 2
    with DeviceState.open(client.folder, vault=client.vault) as state:
        assert state.get("pending", sid)["packet"]["revision"] == 2
    assert _action(reboot(client), "tick")["pending"] == 0
    assert len(seen) == 3


def test_concurrent_refresh_cannot_restart_a_slow_recheck(interrupted):
    service, client, _sid, _, _seen, _ = interrupted()
    observed = []

    def record(request):
        if request.url.path.endswith("/ingest"):
            observed.append(json.loads(request.content))
        return service(request)

    slow = reboot(client)
    slow.transport = httpx.MockTransport(record)
    start = service.now

    def reader(scope, window, check):
        for _ in range(3):
            service.now += 90
            assert _action(reboot(client), "refresh")["ok"]
            check()
        yield SourcePage()

    slow.reader = reader
    assert _action(slow, "tick")["last_sync"] == start
    assert len(observed) == 3
    assert observed[2]["observed_at"] == start
    assert observed[2]["stop"] < start and not observed[2]["messages"]
    assert _action(reboot(client), "tick")["idle"]


def test_legacy_plan_omits_clock_but_not_recheck(interrupted):
    service, client, _, cut, seen, _ = interrupted()
    observed = []

    def legacy(request):
        if request.url.path.endswith("/ingest"):
            observed.append(json.loads(request.content))
        reply = service(request)
        if request.url.path.endswith("/plan"):
            body = reply.json()
            body.pop("metadata_clock", None)
            return httpx.Response(200, json=body)
        return reply

    client.transport = httpx.MockTransport(legacy)
    assert _action(client, "tick")["last_sync"] == service.now
    assert len(seen) == 3 and seen[-1] == (service.start, cut)
    assert all("observed_at" not in batch for batch in observed)


def test_parent_change_blocks_inflight_side_recheck(interrupted):
    service, client, sid, cut, seen, _ = interrupted(kind="side")
    original = client.reader

    def reader(scope, window, check):
        if scope.kind == "side" and window.stop == cut:
            with service.storage.session(write=True) as db:
                parent = val(db, "SELECT id FROM scopes WHERE kind='codex'")
                devices.patch_scope(db, parent, ScopePatch(lookup=False), service.now)
        yield from original(scope, window, check)

    client.reader = reader
    reply = _action(client, "tick")
    assert not reply["ok"] and not reply["pending"] and not reply["last_sync"]
    assert len(seen) == 2
    assert _action(reboot(client), "refresh")["ok"]
    with DeviceState.open(client.folder, vault=client.vault) as state:
        assert not state.get("refresh", sid)
    with service.storage.session() as db:
        assert not val(db, "SELECT COUNT(*) FROM messages WHERE external_id='late'")


def test_sliced_retry_rotates_before_rechecking(tmp_path, monkeypatch):
    service = Service(tmp_path)
    service.now += 86400
    cut = service.now
    service.settings(background=True)
    main, side = service.source("codex"), service.source("side")
    seen = []

    def reader(scope, window, check):
        check()
        seen.append((scope.kind, window.start))
        service.fail = "ingest" if len(seen) == 1 else None
        if scope.kind == "codex" and window.start == cut:
            point = ScanPoint(count=1, digest="f" * 64)
            if len(seen) == 3:
                yield SourcePage(checkpoint=point, yielded=True)
                return
            yield SourcePage(checkpoint=point, resumed=True)
        if scope.kind == "codex" and window.stop == cut and len(seen) > 1:
            yield SourcePage((_question(service.start + 2),))
        else:
            yield SourcePage()

    client = _device(tmp_path / "device", service, reader)
    assert _action(client, "pair", server=ORIGIN, code=service.code(main, side))["ok"]
    for sid in (main, side):
        _bind_fixture(client, sid, monkeypatch)
    assert _action(client, "configure", background=True)["ok"]
    assert _action(client, "tick")["pending"] == 1
    service.now += 300
    assert _action(reboot(client), "tick")["in_progress"]
    service.now += 30
    assert _action(reboot(client), "tick")["ok"]
    assert [kind for kind, _ in seen] == ["codex", "side", "codex", "side", "codex", "codex"]
    assert seen[-1] == ("codex", service.start)
    with service.storage.session() as db:
        assert val(db, "SELECT COUNT(*) FROM messages") == 1
    with DeviceState.open(client.folder, vault=client.vault) as state:
        assert not state.get("scan", main) and not state.get("refresh", main)


@pytest.mark.parametrize("delay", [0, 300])
@pytest.mark.parametrize("clock_skew", [-40 * 86400, 40 * 86400])
def test_header_only_on_a_real_replay_and_no_dependency_on_local_clock(
    interrupted, monkeypatch, delay, clock_skew
):
    service, client, _, _cut, _, _barriers = interrupted(delay=delay)
    sent = []

    def record(request):
        if request.url.path.endswith("/ingest"):
            body = json.loads(request.content)
            sent.append((request.headers.get("x-shiwen-replay"), body.get("observed_at")))
        else:
            assert "x-shiwen-replay" not in request.headers
        return service(request)

    monkeypatch.setattr("time.time", lambda: service.now + clock_skew)
    client.transport = httpx.MockTransport(record)
    assert _action(client, "tick")["last_sync"] == service.now
    assert sent[0] == ("1", None)
    assert sent[-1] == (None, service.now)
    assert len(sent) == 2 + bool(delay)
    assert _action(reboot(client), "tick")["idle"]


def test_empty_resumed_recheck_retains_its_plan_clock(interrupted):
    service, client, _, cut, _, barriers = interrupted()
    sent = []
    barriers[3] = "cut"

    def record(request):
        if request.url.path.endswith("/ingest"):
            body = json.loads(request.content)
            sent.append((request.headers.get("x-shiwen-replay"), body.get("observed_at")))
        return service(request)

    client.transport = httpx.MockTransport(record)
    assert _action(client, "tick")["in_progress"]
    service.now += 15

    def empty(scope, window, check):
        check()
        assert window.stop == cut
        yield SourcePage(checkpoint=ScanPoint(count=1, digest="f" * 64), resumed=True)
        yield SourcePage()

    client.reader = empty
    assert _action(reboot(client), "tick")["ok"]
    assert sent[-1] == (None, service.now)
