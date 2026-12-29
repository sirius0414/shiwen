from __future__ import annotations

import json
from unittest.mock import Mock

import httpx
import pytest

from shiwen.client.collector import Collector
from shiwen.client.errors import ClientError
from shiwen.client.plan import ClientScope
from shiwen.client.snapshot import selected_file
from shiwen.client.sources import SourcePage
from shiwen.client.state import Connection, DeviceState
from shiwen.client.transport import DeviceAPI
from shiwen.contracts import Batch, Incoming


def source(kind="chat", **options):
    return {
        "id": kind,
        "kind": kind,
        "label": "Fictional class",
        "account": "account",
        "workspace": "personal",
        "project": "aurora",
        "revision": 1,
        "enabled": True,
        "paused": False,
        "lookup": False,
        "allow_model": False,
        "retention": "body",
        "first_at": 5,
        "due_at": 100,
        "excluded_threads": ["hidden"],
        "windows": [{"start": 100, "stop": 200}],
        **options,
    }


def event(key="root", **options):
    return Incoming.model_validate(
        {
            "thread_id": "orbit",
            "message_id": key,
            "text": "What is a sidereal day?",
            "sent_at": 100,
            "role": "user",
            "personal": True,
            **options,
        }
    )


class Upstream:
    def __init__(self):
        self.plan = {
            "device_id": "device",
            "now": 300,
            "paused": False,
            "mode": "incremental",
            "interval_minutes": 5,
            "daily_time": "12:30",
            "background": False,
            "scopes": [source()],
            "permissions": ["sync"],
        }
        self.batches: list[Batch] = []
        self.receipts = {}
        self.reject = False
        self.verify_count = 0
        self.interrupt = False
        self.wrong_reply = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.rsplit("/", 1)[-1]
        if path == "plan":
            return httpx.Response(200, json=self.plan)
        if path == "verify":
            self.verify_count += 1
            return httpx.Response(200, json={"enabled": not self.reject})
        assert path == "ingest"
        assert len(request.content) < 8 * 1024 * 1024
        batch = Batch.model_validate_json(request.content)
        self.batches.append(batch)
        self.receipts.setdefault(
            batch.batch_id,
            {
                "batch_id": batch.batch_id,
                "scope_id": batch.scope_id,
                "status": batch.status,
                "accepted": len(batch.messages),
                "duplicates": 0,
                "skipped": 0,
                "complete": batch.status == "success" and batch.scope_id != "snapshot",
            },
        )
        if self.interrupt:
            raise httpx.ReadTimeout("no receipt")
        receipt = self.receipts[batch.batch_id]
        if self.wrong_reply:
            receipt = {**receipt, "scope_id": "elsewhere"}
        return httpx.Response(200, json=receipt)


@pytest.fixture
def client(tmp_path):
    vault = Mock()
    values = {}
    vault.set_password.side_effect = lambda service, user, key: values.update({(service, user): key})
    vault.get_password.side_effect = lambda service, user: values.get((service, user))
    upstream = Upstream()
    link = Connection("https://library.invalid", "device", "placeholder-only")
    with (
        DeviceState.create(tmp_path / "device", link, vault=vault) as state,
        DeviceAPI(link.server, link.token, transport=httpx.MockTransport(upstream)) as api,
    ):
        yield Collector(state, api), upstream


def test_no_chat_or_work_provider_is_reported_as_a_gap(client):
    runner, service = client
    service.plan["scopes"].append(source("work"))
    results = list(runner.sync())
    assert [(r.scope_id, r.status) for r in results] == [
        ("chat", "unsupported"),
        ("work", "unsupported"),
    ]
    assert not any(r.complete or r.accepted for r in results)


def test_reader_batches_and_masks_whole_messages_before_splitting(client):
    runner, service = client
    records = tuple(event(f"item-{index}") for index in range(503))
    answer = event(
        "answer",
        role="assistant",
        parent_id="root",
        sent_at=199,
        text="The orbit is periodic. " * 900 + "token=\nfictional-value\nThe final exception.",
        title="secret=fictional-title",
    )
    runner.reader = lambda *_: (
        SourcePage(
            (
                event(),
                event("excluded", thread_id="hidden"),
                event("auto", automatic=True),
                event("earlier", sent_at=99),
                event("later", sent_at=200),
                event("internal", text="<environment_context>"),
                event("undated", sent_at=None),
            )
        ),
        SourcePage(records),
        SourcePage((answer,)),
    )
    results = list(runner.sync())
    assert [item.status for item in results] == ["partial", "partial"]
    assert not any(result.complete for result in results)
    assert service.batches[-1].reason == "unknown_time"
    data = [message for batch in service.batches for message in batch.messages]
    assert len(data) == 506
    assert data[1].precision == "unknown"
    assert "fictional-value" not in data[-1].text and data[-1].text.endswith("The final exception.")
    assert "fictional-title" not in data[-1].title
    assert data[-1].parent_id == "root" and data[-1].sent_at == 199
    assert not runner.state.get("pending", "chat")


def test_byte_limit_is_checked_independently_of_message_count(client):
    runner, service = client
    records = tuple(event(str(i), text="月" * 400_000) for i in range(6))
    runner.reader = lambda *_: (SourcePage(records),)
    assert sum(r.accepted for r in runner.sync()) == 6
    assert len(service.batches) == 2


@pytest.mark.parametrize("wrong_reply", [False, True])
def test_lost_or_mismatched_ack_is_replayed_with_original_id(client, wrong_reply):
    runner, service = client
    runner.reader = lambda *_: (SourcePage((event(),)),)
    service.interrupt = not wrong_reply
    service.wrong_reply = wrong_reply
    (first,) = runner.sync()
    assert first.status == "error"
    assert runner.state.get("pending", "chat")
    service.interrupt = service.wrong_reply = False
    service.plan["scopes"][0]["windows"] = []
    (received,) = runner.sync()
    assert received.complete and received.accepted == 1
    assert len(service.batches) == 2 and service.batches[0] == service.batches[1]
    assert len(service.receipts) == 1
    assert not runner.state.get("pending", "chat")


@pytest.mark.parametrize("cause", ["revision", "excluded", "removed", "permissions"])
def test_pending_data_cannot_cross_a_grant_change(client, cause):
    runner, service = client
    service.interrupt = True
    runner.reader = lambda *_: (SourcePage((event(),)),)
    assert next(runner.sync()).status == "error"
    scope = service.plan["scopes"][0]
    scope["windows"] = []
    if cause == "revision":
        scope["revision"] = 2
    elif cause == "excluded":
        scope["excluded_threads"].append("orbit")
    elif cause == "removed":
        service.plan["scopes"] = []
    else:
        service.plan["permissions"] = ["review"]
    runner.read_plan()
    assert not runner.state.get("pending", "chat")
    assert len(service.batches) == 1


def test_permissions_are_checked_before_read_and_again_before_upload(client):
    runner, service = client
    runner.reader = Mock()
    service.reject = True
    assert next(runner.sync()).status == "error"
    assert runner.reader.call_count == 0
    service.reject = False

    def pages(*_):
        yield SourcePage((event(),))
        service.reject = True

    runner.reader = pages
    assert next(runner.sync()).reason == "grant_changed"
    assert not service.batches
    assert not runner.state.get("pending", "chat")


def test_identity_change_drops_buffered_data(client):
    runner, service = client
    runner.reader = lambda *_: (
        SourcePage((event(),)),
        SourcePage(status="denied", code="identity_changed"),
    )
    assert next(runner.sync()).status == "denied"
    assert not service.batches[0].messages


def test_summary_and_incomplete_source_have_separate_meanings(client):
    runner, service = client
    service.plan["scopes"][0]["retention"] = "summary"
    runner.reader = lambda *_: (SourcePage((event(text="X" * 500, title="for local use"),)),)
    list(runner.sync())
    item = service.batches[0].messages[0]
    assert len(item.text) <= 320 and not item.complete and not item.title
    runner.reader = lambda *_: (SourcePage((event(complete=False),)),)
    assert next(runner.sync()).status == "preview"
    runner.reader = lambda *_: iter(())
    assert next(runner.sync()).status == "missing"


def test_server_time_and_separate_background_grant(client):
    runner, service = client
    service.plan["scopes"][0]["due_at"] = 340
    runner.reader = Mock(return_value=[SourcePage()])
    with pytest.raises(ClientError, match="background_denied"):
        list(runner.sync(background=True))
    service.plan["background"] = True
    with pytest.raises(ClientError, match="background_denied"):
        list(runner.sync(background=True))
    runner.state.control(background=True)
    assert list(runner.sync(background=True)) == []
    assert not runner.reader.called
    service.plan["now"] = 340
    service.plan["mode"] = "daily"
    assert next(runner.sync(background=True)).complete
    assert service.batches[0].background
    service.plan["paused"] = True
    with pytest.raises(ClientError, match="paused"):
        list(runner.sync())
    assert len(service.batches) == 1


def test_selected_day_is_in_beijing_and_cannot_extend_authorization():
    scope = ClientScope.model_validate(source(first_at=60_000))
    window = scope.day_window("1970-01-02", 200_000)
    assert window.start == 60_000 and window.stop == 144_000
    with pytest.raises(ClientError, match="invalid_day"):
        scope.day_window("1970-01-01", 200_000)


def _node(key, role, text, parent=None, **fields):
    return {
        "parent": parent,
        "message": {
            "id": key,
            "author": {"role": role},
            "create_time": 128.8,
            "content": {"content_type": "text", "parts": [text]},
            **fields,
        },
    }


def test_selected_file_is_a_snapshot_with_only_personal_visible_pairs(client, tmp_path):
    runner, service = client
    service.plan["scopes"] = [source("snapshot", windows=[])]
    nodes = {
        "q": _node("q", "user", "Why does the sphere roll?"),
        "t": _node("t", "tool", "not an answer", "q"),
        "a": _node("a", "assistant", "Gravity changes its motion.", "t"),
        "h": _node("h", "assistant", "hidden", "q", channel="analysis"),
        "r": _node("r", "user", "auto", metadata={"is_automation": True}),
        "s": _node("s", "assistant", "reply to generated content", "r"),
        "malformed": {"message": None},
    }
    selected = tmp_path / "sample.json"
    selected.write_text(
        json.dumps(
            [
                {"conversation_id": "sphere", "mapping": nodes, "is_archived": True},
                {"id": "hidden", "mapping": nodes},
                {"id": "other", "mapping": nodes, "workspace_type": "business"},
            ]
        )
    )
    with pytest.raises(ClientError, match="personal_required"):
        selected_file(selected, personal=False)
    with pytest.raises(ClientError, match="snapshot_required"):
        service.plan["scopes"].append(source())
        list(runner.snapshot("chat", selected_file(selected, personal=True)))
    (report,) = runner.snapshot("snapshot", selected_file(selected, personal=True))
    assert not report.complete and report.status == "partial"
    uploaded = service.batches[0].messages
    assert [(item.message_id, item.parent_id) for item in uploaded] == [("q", None), ("a", "q")]
    assert all(item.archived and item.sent_at == 128 for item in uploaded)
    assert [(item.scope_id, item.status) for item in runner.sync()] == [("chat", "unsupported")]
    assert sum(packet.scope_id == "snapshot" for packet in service.batches) == 1


@pytest.mark.parametrize(
    "body", ["not JSON", '{"id":"one","id":"two","mapping":{}}', '{"type":"other"}']
)
def test_invalid_snapshot_is_rejected(client, tmp_path, body):
    runner, service = client
    service.plan["scopes"] = [source("snapshot", windows=[])]
    selected = tmp_path / "sample.json"
    selected.write_text(body)
    with pytest.raises(ClientError, match="invalid_snapshot"):
        list(runner.snapshot("snapshot", selected_file(selected, personal=True)))
    assert not service.batches


@pytest.mark.parametrize("precision", ["unknown", "boundary", "message"])
def test_first_batch_time_uncertainty_survives_later_tool_pages(client, precision):
    runner, service = client
    first = event(precision=precision, sent_at=None if precision == "unknown" else 125)
    tools = tuple(
        event(f"log-{i}", role="tool", parent_id="root", sent_at=None, complete=False)
        for i in range(501)
    )
    runner.reader = lambda *_: (SourcePage((first,)), SourcePage(tools))
    results = list(runner.sync())
    assert len(results) == 2 and not results[0].complete
    assert results[1].complete == (precision == "message")
    assert service.batches[-1].reason == ("" if precision == "message" else "unknown_time")


@pytest.mark.parametrize(
    "flags",
    [
        {"workspaceId": "other"},
        {"projectId": "other"},
        {"accountId": "other"},
        {"sharedConversationId": "external"},
        {"isUserAuthored": False},
        {"isVisuallyHiddenFromConversation": True},
        {"isSummary": True},
        {"isUserSystemMessage": True},
        {"is-user-authored": 0},
    ],
)
def test_selected_snapshot_metadata_uses_consistent_scope_checks(client, tmp_path, flags):
    runner, service = client
    service.plan["scopes"] = [source("snapshot", windows=[])]
    selected = tmp_path / "fiction.json"
    rows = []
    for placement in ("conversation", "node", "message", "author", "metadata"):
        node = _node("q", "user", "What is electric charge?")
        row = {"id": placement, "mapping": {"q": node}}
        target = {
            "conversation": row,
            "node": node,
            "message": node["message"],
            "author": node["message"]["author"],
            "metadata": node["message"].setdefault("metadata", {}),
        }[placement]
        target.update(flags)
        rows.append(row)
    selected.write_text(json.dumps(rows))
    result = next(runner.snapshot("snapshot", selected_file(selected, personal=True)))
    assert not result.complete and not service.batches[0].messages


@pytest.mark.parametrize("field", ["author", "metadata"])
def test_foreign_intermediate_snapshot_steps_cannot_attach_to_personal_question(
    client, tmp_path, field
):
    runner, service = client
    service.plan["scopes"] = [source("snapshot", windows=[])]
    hidden = _node("tool", "tool", "tool output", "q")
    hidden["message"].setdefault(field, {})["workspaceType"] = "team"
    row = {
        "id": "private",
        "mapping": {
            "q": _node("q", "user", "What is electric charge?"),
            "tool": hidden,
            "a": _node("a", "assistant", "Should never be uploaded.", "tool"),
        },
    }
    selected = tmp_path / "fiction.json"
    selected.write_text(json.dumps(row))
    next(runner.snapshot("snapshot", selected_file(selected, personal=True)))
    assert [m.message_id for m in service.batches[0].messages] == ["q"]


def test_missing_source_removes_pending_and_local_consents_but_keeps_uninstaller(client):
    runner, service = client
    state = runner.state
    service.plan.update(permissions=["sync", "review", "lookup"], scopes=[source("codex", lookup=True)])
    for key in ("review", "lookup", "notice", "integration", "binding"):
        state.put(key, "codex", {"enabled": True})
    state.put("startup", "codex\0thread", {"at": 10})
    runner.read_plan()
    assert state.get("lookup", "codex")
    service.plan["scopes"] = []
    runner.read_plan()
    for key in ("review", "lookup", "notice", "startup"):
        assert not list(state.all(key))
    assert state.get("integration", "codex") and state.get("binding", "codex")


@pytest.mark.parametrize("retention", ["body", "summary"])
def test_snapshot_drops_protected_locations_without_coalescing_records(client, tmp_path, retention):
    from shiwen.client.selection import preview

    runner, service = client
    service.plan["scopes"] = [source("snapshot", windows=[], retention=retention)]
    path = tmp_path / "personal.json"
    values = [
        "sk-" + "ExampleOnly",
        "owner@example.invalid",
        "authorization:ExampleOnly",
        "password:ExampleOnly",
        "138" + "0000" + "0000",
        "192.0.2.10",
        "",
    ]
    records = []
    for index, value in enumerate(values):
        item = _node("root", "user", "What is the rotation period?")
        records.append({"id": value, "mapping": {"q": item}})
        records.append({"id": f"turn-{index}", "mapping": {value: item}})
        records.append(
            {"id": f"row-{index}", "mapping": {"q": _node(value, "user", "What causes tides?")}}
        )
    opaque = "a" * 7 + "0" * 18 + "b" * 7
    records.append({"id": opaque, "mapping": {"q": _node(opaque, "user", "What is an orbit?")}})
    path.write_text(json.dumps(records))
    result = preview(runner, "snapshot", path, personal=True)
    assert result["skipped"] == len(values) * 3 and result["total"] == 1
    (report,) = runner.snapshot("snapshot", selected_file(path, personal=True))
    assert report.status == "partial" and not report.complete
    (entry,) = service.batches[0].messages
    assert entry.thread_id == entry.message_id == opaque


@pytest.mark.parametrize(
    "field", ["thread_id", "message_id", "turn_id", "parent_id", "branch", "mirror_id"]
)
def test_invalid_location_from_reader_preserves_gap_and_other_messages(client, field):
    runner, service = client
    bad = event().model_copy(update={field: "example@sample.invalid"})
    runner.reader = lambda *_: (SourcePage((bad, event("normal"))),)
    (report,) = runner.sync()
    assert report.status == "partial" and not report.complete
    assert [item.message_id for item in service.batches[0].messages] == ["normal"]


@pytest.mark.parametrize("field", ["thread_id", "message_id", "turn_id", "batch_id", "reason"])
def test_legacy_packet_with_protected_location_reports_only_a_gap(client, field):
    runner, service = client
    plan = runner.read_plan()
    scope = plan.scope("chat")
    batch = Batch(
        batch_id="original",
        scope_id=scope.id,
        revision=1,
        start=100,
        stop=200,
        status="success",
        messages=[event()],
    )
    runner.outbox.stage(plan, scope, batch)
    pending = runner.state.get("pending", scope.id)
    packet = pending["packet"]
    target = packet if field in {"batch_id", "reason"} else packet["messages"][0]
    marker = "138" + "0000" + "0000" if field == "reason" else "owner@sample.invalid"
    target[field] = marker
    runner.state.put("pending", scope.id, pending)
    service.plan["scopes"][0]["windows"] = []
    service.interrupt = True
    (first,) = runner.sync()
    assert first.status == "error"
    assert marker not in json.dumps(runner.state.get("pending", scope.id))
    service.interrupt = False
    (result,) = runner.sync()
    assert result.status == "unreadable" and not result.complete
    first_gap, retried = service.batches
    assert first_gap == retried and not first_gap.messages and first_gap.batch_id != batch.batch_id
    assert first_gap.start == 100 and first_gap.stop == 200
    assert not runner.state.get("pending", scope.id)


def test_source_diagnostics_only_use_wire_codes(client):
    runner, service = client
    runner.reader = lambda *_: (SourcePage(status="partial", code="sk-" + "exampleonly"),)
    (result,) = runner.sync()
    assert result.status == "partial"
    assert service.batches[0].reason == result.reason == "source_error"


@pytest.mark.parametrize("supported", [False, True])
def test_historical_clock_and_sealed_retry_after_server_upgrade(client, supported):
    runner, service = client
    service.plan.update(metadata_clock=supported)
    service.interrupt = True
    runner.reader = lambda *_: (SourcePage((event(thread_updated_at=175),)),)
    assert next(runner.sync()).reason == "offline"
    frozen = service.batches[0]
    assert frozen.observed_at == (300 if supported else None)
    assert frozen.messages[0].thread_updated_at == (175 if supported else None)
    if not supported:
        assert "observed_at" not in frozen.model_dump()
        assert "thread_updated_at" not in frozen.messages[0].model_dump()

    service.plan["now"] = 400
    service.plan["scopes"][0]["windows"] = [{"start": 100, "stop": 400}]
    service.interrupt = False
    if supported:
        service.plan.pop("metadata_clock")
        assert next(runner.sync()).reason == "server_update"
        assert service.batches == [frozen] and runner.state.get("pending", "chat")
    service.plan.update(metadata_clock=True)
    calls = []

    def read(scope, window, check):
        check()
        calls.append((window.start, window.stop))
        yield SourcePage((event("new", sent_at=200, thread_updated_at=350),))

    runner.reader = read
    assert [r.through for r in runner.sync()] == [200, 400]
    assert service.batches[:2] == [frozen, frozen] and calls == [(200, 400)]
    assert service.batches[-1].messages[0].thread_updated_at == 350
    assert service.batches[-1].observed_at is None
    assert not runner.state.get("pending", "chat")


@pytest.mark.parametrize("updated,expected", [(180.7, 180), (None, None), ("unknown", None)])
def test_snapshot_source_clock_is_independent_of_message_time(client, tmp_path, updated, expected):
    runner, service = client
    service.plan.update(metadata_clock=True, scopes=[source("snapshot", windows=[])])
    selected = tmp_path / "sample.json"
    selected.write_text(
        json.dumps(
            {
                "conversation_id": "circle",
                "mapping": {"q": _node("q", "user", "How do circles differ from spheres?")},
                "update_time": updated,
            }
        )
    )
    (receipt,) = runner.snapshot("snapshot", selected_file(selected, personal=True))
    assert receipt.accepted == 1 and not receipt.complete
    (msg,) = service.batches[0].messages
    assert msg.sent_at == 128 and msg.thread_updated_at == expected
