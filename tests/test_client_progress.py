"""Crash, authorization and time boundaries with isolated, synthetic source records."""

from __future__ import annotations

from hashlib import sha256
from unittest.mock import Mock

import httpx
import pytest
from pydantic import ValidationError
from test_client_desktop import ORIGIN, Service, _action, _bind_fixture, _device, _question
from test_client_state import VolatileVault
from test_client_sync import Upstream, event, source

from shiwen.client import codex, progress
from shiwen.client.cli import _progress
from shiwen.client.collector import Collector
from shiwen.client.desktop import Desktop, enroll
from shiwen.client.errors import ClientError
from shiwen.client.i18n import Language
from shiwen.client.sources import ScanPoint, SourcePage
from shiwen.client.state import Connection, DeviceState, local_status
from shiwen.client.transport import DeviceAPI


def point(count):
    return ScanPoint(count=count, digest=sha256(f"test-{count}".encode()).hexdigest())


@pytest.fixture
def run(tmp_path):
    folder = tmp_path / "device"
    wire = Upstream()
    wire.plan["background"] = True
    link = Connection(ORIGIN, "device", "fictional-only")
    with (
        DeviceState.create(folder, link, vault=VolatileVault()) as state,
        DeviceAPI(link.server, link.token, transport=httpx.MockTransport(wire)) as api,
    ):
        state.control(background=True)
        yield Collector(state, api), wire, folder


def test_desktop_continues_frozen_window_after_restart_and_clears_counters(tmp_path, monkeypatch):
    service = Service(tmp_path)
    service.settings(background=True)
    sid = service.source("codex")
    windows = []

    def pages(scope, window, check):
        check()
        windows.append(window)
        if window.start == frozen:
            yield SourcePage((_question(frozen).model_copy(update={"message_id": "new-tail"}),))
            return
        if len(windows) > 1:
            yield SourcePage(checkpoint=point(len(windows) - 1), resumed=True)
        yield SourcePage(
            (_question(service.start + 60).model_copy(update={"message_id": f"item-{len(windows)}"}),),
            checkpoint=point(len(windows)),
            yielded=len(windows) < 3,
        )

    client = _device(tmp_path / "device", service, pages)
    assert _action(client, "pair", server=ORIGIN, code=service.code(sid))["ok"]
    _bind_fixture(client, sid, monkeypatch)
    assert _action(client, "configure", background=True)["ok"]
    frozen = service.now
    for count in (1, 2):
        result = _action(client, "tick")
        assert result["ok"] and result["in_progress"] and result["next_check"] == 30
        assert result["confirmed_units"] == result["confirmed_batches"] == count
        assert result["last_sync"] is None and not result["pending"]
        with service.storage.session() as db:
            assert db.execute("SELECT count(*) FROM windows").fetchone()[0] == 0
        service.now += 30
        client = Desktop(client.folder, vault=client.vault, transport=client.transport, reader=pages)
        before = client.vault.get_password.call_count
        assert _action(client, "status")["confirmed_units"] == count
        assert client.vault.get_password.call_count == before
    done = _action(client, "tick")
    assert done["ok"] and "in_progress" not in done
    assert done["last_sync"] == service.now > frozen
    assert len(windows) == 4 and all(w.stop == frozen for w in windows[:3])
    assert (windows[-1].start, windows[-1].stop) == (frozen, service.now)
    with service.storage.session() as db:
        assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 4
        assert db.execute("SELECT stop FROM windows").fetchone()[0] == service.now


def test_kill_after_ack_rechecks_only_headers_and_revisits_content_next_round(run, monkeypatch):
    runner, wire, folder = run
    wire.plan["scopes"] = [source("codex")]
    scope = runner.read_plan().scope("codex")
    runner.state.put(
        "binding",
        scope.id,
        {
            "directory": "synthetic",
            "target": scope.target,
            "identity": {"project": "f" * 64, "account": "b" * 64},
        },
    )
    monkeypatch.setattr("shiwen.client.outbox.verify_identity", lambda _: None)
    seen = []
    resumed = []

    def read(_path, *, start, stop, resume, should_yield, verify_callback, **_):
        if (start, stop) == (200, 300):
            assert not resume
            verify_callback()
            yield SourcePage()
            return
        assert (start, stop) == (100, 200)
        assert not should_yield()
        resumed.append(resume.count if resume else 0)
        if resume:
            yield SourcePage(checkpoint=resume, resumed=True)
        for i in range(resumed[-1], 1250):
            seen.append(i)
            yield SourcePage((event(str(i)),), checkpoint=point(i + 1))
        verify_callback()
        yield SourcePage()

    monkeypatch.setattr(codex, "read_codex", read)
    for number in range(1, 4):
        sync = runner.sync(background=True)
        assert next(sync).reason == "continuation"
        sync.close()
        assert local_status(folder)["confirmed_units"] == number * 256
        assert not runner.state.get("pending", scope.id)
        wire.plan["scopes"][0].update(due_at=400, windows=[{"start": 100, "stop": 300}])
    finished = list(runner.sync(background=True))
    assert [r.through for r in finished if r.complete] == [200, 300]
    assert resumed == [0, 256, 512, 768]
    assert seen == list(range(1250))
    assert sum(len(b.messages) for b in wire.batches) == 1250
    assert not runner.state.get("scan", "codex")
    wire.plan["scopes"][0].update(due_at=300, windows=[{"start": 100, "stop": 200}])
    sync = runner.sync()
    next(sync)
    sync.close()
    assert resumed[-1] == 0 and seen[1250] == 0


@pytest.mark.parametrize("failure", ["lost", "mismatch", "transaction"])
def test_ack_and_checkpoint_are_atomic_even_after_interruption(run, monkeypatch, failure):
    runner, wire, folder = run
    runner.reader = lambda *_: [SourcePage((event("first"),), checkpoint=point(1), yielded=True)]
    wire.interrupt = failure == "lost"
    wire.wrong_reply = failure == "mismatch"
    if failure == "transaction":
        original = runner.state.write_scan

        def fail_commit(*args):
            original(*args)
            raise RuntimeError("stop")

        with monkeypatch.context() as hold:
            hold.setattr(runner.state, "write_scan", fail_commit)
            with pytest.raises(RuntimeError, match="stop"):
                list(runner.sync())
    else:
        assert next(runner.sync()).status == "error"
    assert not runner.state.get("scan", "chat")
    assert local_status(folder)["pending"] == 1
    wire.interrupt = wire.wrong_reply = False
    runner.reader = lambda *_: [
        SourcePage(checkpoint=point(1), resumed=True),
        SourcePage((event("second"),)),
    ]
    results = list(runner.sync())
    assert results[-1].complete and len(results) == 2
    assert wire.batches[0] == wire.batches[1]
    assert len(wire.receipts) == 2
    assert not runner.state.get("scan", "chat")
    assert local_status(folder)["pending"] == 0


@pytest.mark.parametrize(
    "gap", ["unknown_time", "source_truncated", "codex_incomplete", "source_error"]
)
def test_gap_on_an_acknowledged_prefix_prevents_later_complete_coverage(run, gap):
    runner, wire, _ = run
    item = event("first")
    status = "success"
    if gap == "unknown_time":
        item = event("first", sent_at=None)
    elif gap == "source_truncated":
        item = event("first", complete=False)
    else:
        status = "partial"
    runner.reader = lambda *_: [SourcePage((item,), status, gap, checkpoint=point(1), yielded=True)]
    assert next(runner.sync()).reason == "continuation"
    runner.reader = lambda *_: [
        SourcePage(checkpoint=point(1), resumed=True),
        SourcePage((event("second"),)),
    ]
    (last,) = runner.sync()
    assert not last.complete and last.reason == gap
    assert wire.batches[-1].status in {"partial", "preview"}


@pytest.mark.parametrize(
    "change",
    [
        "retention",
        "revision",
        "expired",
        "backwards",
        "exclude",
        "first",
        "disabled",
        "unpaired",
        "permission",
    ],
)
def test_changed_or_expired_authorization_forgets_the_prefix(run, change):
    runner, wire, folder = run
    runner.reader = lambda *_: [SourcePage((event(),), checkpoint=point(1), yielded=True)]
    list(runner.sync())
    assert local_status(folder)["in_progress"]
    scope = wire.plan["scopes"][0]
    if change == "retention":
        scope["retention"] = "summary"
    elif change == "revision":
        scope["revision"] += 1
    elif change == "expired":
        wire.plan["now"] += progress.MAX_IDLE
    elif change == "backwards":
        wire.plan["now"] -= 2
    elif change == "exclude":
        scope["excluded_threads"] = ["another"]
    elif change == "first":
        scope["first_at"] = 200
    elif change == "disabled":
        scope["enabled"] = False
    elif change == "unpaired":
        runner.state.unauthorized()
    elif change == "permission":
        wire.plan["permissions"] = []
    runner.read_plan()
    assert not runner.state.get("scan", "chat") and "in_progress" not in local_status(folder)


def test_no_progress_contains_plaintext_and_pause_preserves_it(run):
    runner, _, folder = run
    runner.reader = lambda *_: [
        SourcePage(
            (event("opaque-id", text="Example-only sentence."),), checkpoint=point(1), yielded=True
        )
    ]
    list(runner.sync())
    assert not runner.state.get("pending", "chat")
    stored = runner.state.get("scan", "chat")
    assert not any(key in str(stored) for key in ("opaque-id", "Example-only", "orbit", "aurora"))
    raw = (folder / "client.sqlite3").read_bytes()
    assert all(
        key not in raw
        for key in (b"opaque-id", b"Example-only", b"orbit", b"aurora", point(1).digest.encode())
    )
    runner.state.control(paused=True)
    runner.reader = Mock()
    with pytest.raises(ClientError, match="paused"):
        list(runner.sync())
    assert not runner.reader.called and stored == runner.state.get("scan", "chat")


def test_changed_prefix_restarts_without_reusing_earlier_evidence_or_gap(run):
    runner, wire, folder = run
    runner.reader = lambda *_: [
        SourcePage((event("old", sent_at=None),), checkpoint=point(1), yielded=True)
    ]
    list(runner.sync())
    # The new index did not attest to the previous prefix.
    runner.reader = lambda *_: [SourcePage((event("replacement"),), checkpoint=point(2), yielded=True)]
    list(runner.sync())
    assert local_status(folder)["confirmed_batches"] == 1
    runner.reader = lambda *_: [SourcePage(checkpoint=point(2), resumed=True), SourcePage()]
    assert list(runner.sync())[-1].complete
    assert [b.messages[0].message_id for b in wire.batches if b.messages] == ["old", "replacement"]


@pytest.mark.parametrize("changed", ["no", "turn", "account", "scope", "project"])
def test_restore_rechecks_current_metadata_before_skipping_a_body(tmp_path, run, monkeypatch, changed):
    from test_codex_reader import T0, T1, History

    from shiwen.client.codex import identity, reader

    runner, wire, folder = run
    history = History(tmp_path)
    monkeypatch.setattr(identity, "connection", history.connection)
    monkeypatch.setattr(reader, "connection", history.connection)
    history.add("first")
    history.add("second")
    wire.plan.update(now=T1 + 31, scopes=[source("codex", windows=[{"start": T0, "stop": T1 + 2}])])
    scope = runner.read_plan().scope("codex")
    stored = {
        "directory": str(history.folder),
        "target": scope.target,
        "identity": codex.authorize_codex(history.folder).to_dict(),
    }
    runner.state.put("binding", scope.id, stored)
    first = list(runner.sync(budget=0))
    assert first[-1].reason == "continuation"
    assert local_status(folder)["confirmed_units"] == 1
    assert {req["threadId"] for req in history.requested("thread/items/list")} == {"first"}
    history.calls.clear()
    if changed == "turn":
        history.turns["first"][0]["completedAt"] += 1
    elif changed == "scope":
        wire.plan["scopes"][0]["revision"] += 1
    elif changed == "account":
        history.subject["userId"] = "new-user"
    elif changed == "project":
        history.rows["first"]["cwd"] = str(tmp_path / "other")
    last = list(runner.sync())
    reread = {req["threadId"] for req in history.requested("thread/items/list")}
    if changed in {"account", "project"}:
        assert not reread and not any(result.complete for result in last)
    else:
        assert reread == ({"second"} if changed == "no" else {"first", "second"})
        assert last[-1].complete
    assert not runner.state.get("scan", scope.id)


@pytest.mark.parametrize("change", ["revision", "remove", "exclusion", "binding", "lower"])
def test_parent_proof_must_survive_restarting_a_side_scan(run, monkeypatch, change):
    runner, wire, folder = run
    wire.plan["scopes"] = [source("codex"), source("side")]
    plan = runner.read_plan()
    for scope in plan.scopes:
        runner.state.put(
            "binding", scope.id, {"target": scope.target, "identity": {"account": "sample"}}
        )
    monkeypatch.setattr("shiwen.client.outbox.verify_identity", lambda _: None)
    runner.reader = lambda *_: [SourcePage((event("child"),), checkpoint=point(1), yielded=True)]
    list(runner.sync(scope_id="side"))
    assert local_status(folder)["in_progress"]
    parent = wire.plan["scopes"][0]
    if change == "revision":
        parent["revision"] += 1
    elif change == "remove":
        wire.plan["scopes"].pop(0)
    elif change == "exclusion":
        parent["excluded_threads"].append("orbit")
    elif change == "lower":
        parent["first_at"] = 50
    elif change == "binding":
        runner.state.remove("binding", "codex")
    runner.read_plan()
    assert not runner.state.get("scan", "side")
    assert "in_progress" not in local_status(folder)


@pytest.mark.parametrize("status", [404, 422])
def test_older_server_cannot_discard_a_pending_upload_or_weaken_verification(run, status):
    runner, wire, folder = run
    wire.interrupt = True
    runner.reader = lambda *_: [SourcePage((event(),), checkpoint=point(1), yielded=True)]
    assert next(runner.sync()).status == "error"
    before = runner.state.get("pending", "chat")
    wire.interrupt = False
    requests = []

    def old(request):
        key = request.url.path.rsplit("/", 1)[1]
        requests.append(key)
        if key == "verify":
            assert b'"window"' in request.content
            return httpx.Response(status, json={"code": "invalid_input"})
        return wire(request)

    with DeviceAPI(ORIGIN, runner.state.connection().token, transport=httpx.MockTransport(old)) as api:
        retry = Collector(runner.state, api)
        assert next(retry.sync()).reason == "server_update"
    assert requests == ["plan", "verify"]
    assert local_status(folder)["pending"] == 1
    assert not runner.state.get("scan", "chat")
    assert runner.state.get("pending", "chat") == before


def test_checkpoint_never_advances_mid_root_when_messages_split(run):
    runner, wire, folder = run

    def pages(*_):
        yield SourcePage((event("first"),), checkpoint=point(1))
        yield SourcePage(tuple(event(str(i)) for i in range(510)), checkpoint=point(2))

    runner.reader = pages
    collection = runner.sync()
    assert next(collection).accepted == 500
    collection.close()
    assert local_status(folder)["confirmed_units"] == 1
    runner.reader = lambda *_: [
        SourcePage(checkpoint=point(1), resumed=True),
        SourcePage(tuple(event(str(i)) for i in range(510)), checkpoint=point(2)),
    ]
    assert list(runner.sync())[-1].complete
    assert len({m.message_id for batch in wire.batches for m in batch.messages}) == 511
    assert "in_progress" not in local_status(folder)


def test_large_empty_index_does_not_upload_a_receipt_per_root(run):
    runner, wire, _ = run
    runner.reader = lambda *_: (SourcePage(checkpoint=point(i)) for i in range(1, 2501))
    (last,) = runner.sync()
    assert last.complete and not last.accepted and len(wire.batches) == 1


def test_first_root_can_pause_at_a_complete_turn_before_any_root_is_finished(run, capsys):
    runner, wire, folder = run
    with pytest.raises(ValidationError, match="empty_checkpoint"):
        point(0)
    positions = [ScanPoint(count=0, turns=i, digest=point(i).digest) for i in (1, 2)] + [
        ScanPoint(count=1, digest=point(3).digest, branches="1")
    ]
    for index, checkpoint in enumerate(positions):
        pages = [SourcePage(checkpoint=positions[index - 1], resumed=True)] if index else []
        pages.append(SourcePage((event(str(index)),), checkpoint=checkpoint, yielded=True))
        runner.reader = lambda *_, pages=pages: pages
        (receipt,) = runner.sync()
        assert receipt.reason == "continuation" and runner.yielded
        assert progress.load(runner.state, "chat").point == checkpoint
        flags = local_status(folder)
        assert flags["confirmed_batches"] == index + 1
        assert flags["confirmed_units"] == checkpoint.count
        _progress(flags, Language("zh-CN"))
        _progress(flags, Language("en"))
        output = capsys.readouterr().out
        if index < 2:
            assert "首个主会话尚未核对完" in output and "first root conversation" in output
        else:
            assert "已完整核对 1 个主会话" in output and "fully checked" in output
    runner.reader = lambda *_: [
        SourcePage(checkpoint=positions[-1], resumed=True),
        SourcePage((event("last"),), checkpoint=point(2)),
    ]
    assert list(runner.sync())[-1].complete
    assert [m.message_id for b in wire.batches for m in b.messages] == ["0", "1", "2", "last"]
    assert "in_progress" not in local_status(folder)


@pytest.mark.parametrize("turns", [1, 2])
def test_stale_turn_checkpoint_cannot_advance_or_overwrite_local_progress(run, turns):
    runner, wire, _ = run
    initial = ScanPoint(count=0, turns=2, digest="a" * 64)
    repeated = ScanPoint(count=0, turns=turns, digest="b" * 64)
    runner.reader = lambda *_: [SourcePage(checkpoint=initial, yielded=True)]
    (first,) = runner.sync()
    assert first.reason == "continuation" and not first.accepted
    runner.reader = lambda *_: [
        SourcePage(checkpoint=initial, resumed=True),
        SourcePage((event("rejected"),), checkpoint=repeated, yielded=True),
    ]
    (refusal,) = runner.sync()
    assert refusal.reason == "invalid_state"
    assert len(wire.batches) == 1 and progress.load(runner.state, "chat").point == initial


def test_explicit_date_is_checked_after_delivery_of_an_overlapping_pending_batch(run):
    runner, wire, _ = run
    windows = []

    def reader(scope, window, check):
        check()
        windows.append((window.start, window.stop))
        yield SourcePage((event("match"),))

    runner.reader = reader
    wire.interrupt = True
    assert next(runner.sync()).status == "error"
    wire.interrupt = False
    receipts = list(runner.sync(day="1970-01-01"))
    assert [r.through for r in receipts] == [200, 300]
    assert windows == [(100, 200), (5, 300)]


@pytest.mark.parametrize("change", ["none", "turn", "identity"])
def test_ordinary_long_thread_restores_only_after_revalidating_turns(
    tmp_path, run, monkeypatch, change
):
    from test_codex_reader import T0, T1, History, item, question, response, turn

    from shiwen.client.codex import identity, reader

    runner, wire, folder = run
    history = History(tmp_path)
    monkeypatch.setattr(identity, "connection", history.connection)
    monkeypatch.setattr(reader, "connection", history.connection)
    history.add("long")
    history.turns["long"] = [turn(f"t{i}") for i in range(20)]
    for i in range(20):
        tid = f"t{i}"
        history.entries["long", tid] = [
            item(tid, question(f"q{i}"), T0),
            item(tid, response(f"a{i}"), T1),
        ]
    wire.plan.update(now=T1 + 31, scopes=[source("codex", windows=[{"start": T0, "stop": T1 + 2}])])
    scope = runner.read_plan().scope("codex")
    runner.state.put(
        "binding",
        scope.id,
        {
            "directory": str(history.folder),
            "target": scope.target,
            "identity": codex.authorize_codex(history.folder).to_dict(),
        },
    )
    index = 0
    for _ in range(2):
        (receipt,) = runner.sync(background=True, budget=0)
        assert runner.yielded and receipt.reason == "continuation"
        assert local_status(folder)["confirmed_units"] == 0
        current = progress.load(runner.state, scope.id)
        assert current.point.count == 0 and index < current.point.turns < 20
        assert receipt.accepted == 2 * (current.point.turns - index)
        index = current.point.turns
    history.calls.clear()
    if change == "turn":
        history.turns["long"][0]["completedAt"] += 1
    elif change == "identity":
        history.subject["userId"] = "other-subject"
    last = list(runner.sync())
    bodies = [params["turnId"] for params in history.requested("thread/items/list")]
    if change == "identity":
        assert not bodies and not any(receipt.complete for receipt in last)
    else:
        start = 0 if change == "turn" else index
        assert bodies == [f"t{i}" for i in range(start, 20) for _ in range(2)]
        assert last[-1].complete
        assert len({m.message_id for b in wire.batches for m in b.messages}) == 40
    assert "in_progress" not in local_status(folder)


@pytest.fixture
def attached(tmp_path, monkeypatch):
    from test_codex_reader import T0, T1, History, enable_groups

    from shiwen.client.codex import identity, reader

    folder = tmp_path / "fixture-device"
    service = Service(tmp_path)
    service.start, service.now = T0 - 30, T1 + 60
    service.settings(background=True)
    primary, side = service.source("codex"), service.source("side")
    history = History(tmp_path)
    enable_groups(history)
    monkeypatch.setattr(identity, "connection", history.connection)
    monkeypatch.setattr(reader, "connection", history.connection)
    vault = VolatileVault()
    transport = httpx.MockTransport(service)
    enroll(folder, ORIGIN, service.code(primary, side), vault=vault, transport=transport)
    with DeviceState.open(folder, vault=vault) as state:
        state.control(background=True)
        link = state.connection()
        with DeviceAPI(ORIGIN, link.token, transport=transport) as api:
            runner = Collector(state, api)
            for scope in runner.read_plan().scopes:
                state.put(
                    "binding",
                    scope.id,
                    {
                        "directory": str(history.folder),
                        "target": scope.target,
                        "identity": codex.authorize_codex(history.folder).to_dict(),
                    },
                )
            yield runner, history, service, side, folder


@pytest.mark.parametrize("defect", ["headers", "items"])
def test_broken_side_root_does_not_hold_back_later_roots_or_certify_coverage(attached, defect):
    from copy import deepcopy

    runner, history, service, side, folder = attached
    for root, key in (("a", "bad"), ("b", "middle"), ("c", "final")):
        history.add(root)
        history.add(key, attachedToThreadId=root)
    ordinary = history.call

    def missing_tail(method, params, **kwargs):
        response = ordinary(method, params, **kwargs)
        if method == "thread/items/list" and params["threadId"] == "bad":
            response["hasMore"] = True
        return response

    if defect == "headers":
        history.turns["bad"].append(deepcopy(history.turns["bad"][0]))
    else:
        history.call = missing_tail
    result = list(runner.sync(scope_id=side, background=True, budget=0))
    assert runner.yielded and result[-1].reason == "continuation"
    previous = progress.load(runner.state, side)
    assert previous.point.incomplete_roots == 1
    assert previous.point.offset == 2 and previous.point.count == 1
    assert previous.status == "partial" and previous.reason == "codex_page"
    assert local_status(folder)["confirmed_units"] == 1
    with service.storage.session() as db:
        assert not db.execute("SELECT 1 FROM windows").fetchone()
    history.calls.clear()
    last = list(runner.sync(scope_id=side, background=True, budget=0))[-1]
    assert last.reason == "codex_page" and not last.complete and not runner.yielded
    assert {req["threadId"] for req in history.requested("thread/items/list")} == {"final"}
    assert "in_progress" not in local_status(folder)
    with service.storage.session() as db:
        assert not db.execute("SELECT 1 FROM windows").fetchone()
        assert db.execute("SELECT count(*) FROM messages").fetchone()[0] >= 4
    history.call = ordinary
    history.turns["bad"] = history.turns["bad"][:1]
    checked = list(runner.sync(scope_id=side))[-1]
    assert checked.complete and checked.duplicates >= 4
    with service.storage.session() as db:
        assert db.execute("SELECT count(*) FROM windows").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 6


def test_lost_side_receipt_advances_only_when_the_sealed_child_batch_is_acknowledged(attached):
    from test_codex_reader import add_turns

    runner, history, service, side, folder = attached
    history.add("primary")
    history.add("alpha", attachedToThreadId="primary")
    history.add("beta", attachedToThreadId="primary", archived=True)
    history.add("child", attachedToThreadId="alpha")
    add_turns(history, "beta", 18)
    (first,) = runner.sync(scope_id=side, budget=0)
    assert first.reason == "continuation" and first.accepted == 2
    assert progress.load(runner.state, side).point.position == (0, 1, 0)
    service.fail = "after_commit"
    (lost,) = runner.sync(scope_id=side, budget=0)
    assert lost.status == "error"
    paused = local_status(folder)
    assert paused["confirmed_units"] == 0 and paused["confirmed_batches"] == paused["pending"] == 1
    assert progress.load(runner.state, side).point.position == (0, 1, 0)
    pending = runner.state.get("pending", side)
    assert pending["advance"]["after"]["point"]["turns"] == 8
    assert not any(s in str(pending["advance"]) for s in ("alpha", "beta", "round-", "cursor"))
    history.calls.clear()
    service.fail = None
    replay, resumed = runner.sync(scope_id=side, background=True, budget=0)
    assert replay.accepted == 16 and resumed.accepted == 2 and not resumed.complete
    assert {req["turnId"] for req in history.requested("thread/items/list")} == {"round-beta-8"}
    assert local_status(folder)["confirmed_batches"] == 3
    assert progress.load(runner.state, side).point.position == (0, 1, 9)
    assert list(runner.sync(scope_id=side))[-1].complete
    assert "in_progress" not in local_status(folder)
    with service.storage.session() as db:
        assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 40
        assert db.execute("SELECT count(*) FROM receipts").fetchone()[0] == 4
        assert db.execute("SELECT count(*) FROM windows").fetchone()[0] == 1


@pytest.mark.parametrize("interrupted", [False, True])
def test_rolling_tail_does_not_open_a_second_tail_on_every_restart(run, interrupted):
    runner, wire, _ = run
    calls = []

    def reader(scope, window, check):
        calls.append((window.start, window.stop))
        check()
        if len(calls) in {1, 3}:
            yield SourcePage(checkpoint=point(1), yielded=True)
        else:
            yield SourcePage(checkpoint=point(1), resumed=True)
            yield SourcePage()

    runner.reader = reader
    assert not any(r.complete for r in runner.sync(background=True))
    window = wire.plan["scopes"][0]["windows"][0]
    window["stop"] = 250
    assert [r.through for r in runner.sync(background=True) if r.complete] == [200]
    assert runner.state.get("scan", "chat")["catchup"]
    window["stop"] = 275
    if interrupted:
        wire.interrupt = True
        assert next(runner.sync(background=True)).reason == "offline"
        assert runner.state.get("pending", "chat")["catchup"]
        window["stop"] = 300
        wire.interrupt = False
    last = Collector(runner.state, runner.api, reader=reader)
    assert [r.through for r in last.sync(background=True)] == [250]
    assert not last.yielded and not runner.state.get("scan", "chat")
    assert calls == [(100, 200), (100, 200), (200, 250), (200, 250)]


@pytest.mark.parametrize("early", ["normal", "requested"])
def test_matching_range_on_an_older_sealed_batch_is_not_a_new_rescan(run, early):
    runner, wire, _ = run
    wire.plan["metadata_clock"] = True
    window = wire.plan["scopes"][0]["windows"][0]
    if early == "requested":
        window["request_id"] = "1" * 32
    runner.reader = lambda *_: (SourcePage(),)
    wire.interrupt = True
    assert next(runner.sync()).reason == "offline"
    wire.interrupt = False
    window["request_id"] = "2" * 32
    assert [r.through for r in runner.sync()] == [200, 200]
    assert wire.batches[0] == wire.batches[1]
    assert wire.batches[0].request_id != wire.batches[-1].request_id == "2" * 32
    assert wire.batches[0].batch_id != wire.batches[-1].batch_id


def test_rotation_gives_changing_and_quiet_sources_a_turn_across_restarts(run):
    runner, wire, _ = run
    wire.plan["scopes"] = [source(), source("work"), source("snapshot", windows=[])]
    visited = []

    def reader(scope, window, check):
        check()
        visited.append(scope.kind)
        if scope.kind == "chat":
            # This index changes so often the reader always restarts.
            yield SourcePage(checkpoint=point(1), yielded=True)
        else:
            yield SourcePage((event("second"),))

    for tick in range(4):
        current = Collector(runner.state, runner.api, reader=reader)
        results = list(current.sync(background=True, budget=0))
        assert current.yielded
        assert sum(r.complete for r in results) == int(tick > 0)
    assert visited == ["chat", "work", "chat", "work", "chat", "work", "chat"]
    order = runner.state.get("rotation", "")
    assert order == {"next": 1}
    list(current.sync(scope_id="chat"))
    assert runner.state.get("rotation", "") == order
    wire.plan["scopes"][1]["paused"] = True
    list(current.sync(background=True))
    assert visited[-2:] == ["chat", "chat"]
    runner.state.unauthorized()
    assert runner.state.get("rotation", "") is None
