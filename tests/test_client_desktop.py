"""Native collector process and device lifecycle against a temporary service database."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from shiwen import devices, ingest
from shiwen.client import codex
from shiwen.client.desktop import Desktop
from shiwen.client.sources import SourcePage
from shiwen.client.state import DeviceState
from shiwen.contracts import Batch, DeviceCreate, Incoming, ScopeCreate, Settings, Verify
from shiwen.db import Database, Problem, midnight, put, val

ORIGIN = "https://library.invalid"
ENTRY = Path(__file__).resolve().parents[1] / "shiwen" / "client" / "entry.py"


class Service:
    def __init__(self, folder):
        self.storage = Database(folder / "service.sqlite")
        self.storage.initialize()
        self.start = midnight("2026-05-04")
        self.now = self.start + 900
        self.fail = None
        self.calls = []
        self.ids = []
        self.settings()

    def source(self, kind="chat"):
        with self.storage.session(write=True) as db:
            return devices.create_scope(
                db,
                ScopeCreate(
                    kind=kind,
                    account="example",
                    workspace="personal",
                    project="stars",
                    label="天文课",
                    first_at=self.start,
                    retention="body",
                    personal=True,
                    lookup=True,
                ),
                self.now,
            )

    def settings(self, *, background=False, paused=False, reminders=False):
        with self.storage.session(write=True) as db:
            put(
                db,
                "prefs",
                Settings(
                    background=background, paused=paused, interval_minutes=3, reminders=reminders
                ).model_dump(),
            )

    def code(self, *scopes, permissions=None):
        with self.storage.session(write=True) as db:
            created = devices.enroll(
                db,
                DeviceCreate(
                    label="practice",
                    scope_ids=list(scopes),
                    permissions=permissions or ["sync", "lookup"],
                ),
                self.now,
            )
        self.ids.append(created["device_id"])
        return created["code"]

    def revoke(self):
        with self.storage.session(write=True) as db:
            devices.revoke(db, self.ids[-1])

    def __call__(self, request):
        route = request.url.path.rsplit("/", 1)[1]
        self.calls.append(route)
        if self.fail == route:
            raise httpx.ConnectError("fictional-detail")
        payload = json.loads(request.content)
        try:
            with self.storage.session(write=True) as db:
                if route == "pair":
                    assert "authorization" not in request.headers
                    return httpx.Response(200, json=devices.pair(db, payload["code"], self.now))
                device = devices.authorize(
                    db,
                    request.headers["authorization"],
                    self.now,
                    permission=None if route == "plan" else "sync",
                )
                if route == "plan":
                    current = request.headers.get("x-shiwen-metadata") == "1"
                    data = devices.plan(db, device, self.now, include_requests=current)
                    if current:
                        data["metadata_clock"] = True
                    return httpx.Response(200, json=data)
                if route == "verify":
                    proof = Verify.model_validate(payload)
                    return httpx.Response(200, json=devices.verify(db, device, proof, self.now))
                assert route == "ingest"
                receipt = ingest.ingest(db, device, Batch.model_validate(payload), self.now)
        except Problem as exc:
            return httpx.Response(exc.status, json={"code": exc.code})
        if self.fail == "after_commit":
            raise httpx.ReadTimeout("fictional-detail")
        return httpx.Response(200, json=receipt)


def _device(folder, service, reader=None):
    vault = Mock()
    values = {}
    vault.set_password.side_effect = lambda s, u, k: values.update({(s, u): k})
    vault.get_password.side_effect = lambda s, u: values.get((s, u))
    vault.delete_password.side_effect = lambda s, u: values.pop((s, u))
    return Desktop(folder, vault=vault, transport=httpx.MockTransport(service), reader=reader)


def _action(client, action, **payload):
    raw = client.exchange(json.dumps({"action": action, **payload}, ensure_ascii=False).encode())
    assert raw.endswith(b"\n") and raw.count(b"\n") == 1
    assert b"fictional-detail" not in raw
    if action != "open":
        assert b"library.invalid" not in raw
    return json.loads(raw)


def _bind_fixture(client, sid, monkeypatch):
    """Exercise real binding checks with a temporary project and no external Codex process."""
    project = client.folder.parent / "fictional-project"
    project.mkdir(exist_ok=True)
    identity = codex.CodexIdentity("1" * 64, "a" * 64)
    monkeypatch.setattr(codex, "authorize_codex", Mock(return_value=identity))
    monkeypatch.setattr(codex, "read_codex", Mock(side_effect=AssertionError))
    assert _action(client, "bind", scope_id=sid, directory=str(project), personal=True)["ok"]


@pytest.fixture
def service(tmp_path):
    return Service(tmp_path)


def _question(at: int):
    return Incoming(
        thread_id="meteor",
        message_id="period",
        role="user",
        personal=True,
        sent_at=at,
        text="How long does an orbit take?",
    )


def test_status_in_isolated_entry_process_never_creates_state(tmp_path):
    state = tmp_path / "device"
    result = subprocess.run(
        [sys.executable, "-I", str(ENTRY), "--state", str(state), "desktop"],
        input=b'{"action":"status"}\n',
        capture_output=True,
        check=True,
        timeout=15,
        cwd=tmp_path,
        env={
            **{
                k: v
                for k, v in os.environ.items()
                if k.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}
            },
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
        },
    )
    assert not result.stderr
    assert json.loads(result.stdout) == {
        "ok": True,
        "paired": False,
        "paused": False,
        "background": False,
        "connected": None,
        "last_sync": None,
        "pending": 0,
        "code": "ok",
        "next_check": 300,
    }
    assert not state.exists()


@pytest.mark.parametrize(
    "request_data",
    [
        b'{"action":"tick","action":"status"}',
        b'{"action":"unpair","confirm":1}',
        b'{"action":"configure","paused":1}',
        b'{"action":"configure"}',
        b'{"action":"open","server":"https://other.invalid"}',
        b'{"action":"upload"}',
        b"[]",
        b"null",
        b"{",
        b"x" * (1024 * 1024 + 1),
    ],
    ids=[
        "duplicate",
        "confirmation",
        "flag",
        "empty",
        "extra",
        "unknown",
        "list",
        "null",
        "broken",
        "large",
    ],
)
def test_desktop_protocol_rejects_ambiguous_input(tmp_path, request_data):
    folder = tmp_path / "device"
    assert json.loads(Desktop(folder).exchange(request_data))["code"] == "invalid_request"
    assert not folder.exists()


def test_cold_status_and_local_controls_do_not_contact_service(tmp_path, service):
    client = _device(tmp_path / "device", service)
    for action in ("status", "sync", "tick"):
        assert not _action(client, action)["paired"]
    assert not service.calls
    assert (
        _action(client, "pair", server="http://library.invalid", code="empty")["code"]
        == "invalid_server"
    )
    assert not service.calls
    assert _action(client, "pair", server=ORIGIN, code="empty")["code"] == "invalid_pairing"
    sid = service.source()
    code = service.code(sid)
    paired = _action(client, "pair", server=ORIGIN, code=code)
    assert paired["ok"] and paired["paired"] and not paired["background"]
    assert _action(client, "pair", server=ORIGIN, code=code)["code"] == "already_paired"
    client.vault.reset_mock()
    service.calls.clear()
    assert _action(client, "status")["paired"]
    assert _action(client, "tick")["code"] == "background_denied"
    assert not client.vault.mock_calls and not service.calls
    assert _action(client, "open")["server"] == ORIGIN
    configured = _action(client, "configure", paused=True, background=True)
    assert configured["paused"] and configured["paired"] and configured["background"]
    client.vault.reset_mock()
    assert _action(client, "sync")["code"] == "paused"
    assert _action(client, "tick")["code"] == "paused"
    assert not client.vault.mock_calls and not service.calls
    service.fail = "plan"
    offline = _action(client, "refresh")
    assert offline["code"] == "offline" and offline["connected"] is False
    assert 300 < offline["next_check"] <= 1800
    service.fail = None
    assert _action(client, "refresh")["scopes"] == [
        {
            "id": sid,
            "label": "天文课",
            "kind": "chat",
            "bound": False,
            "enabled": True,
            "allow_review": False,
            "allow_lookup": False,
            "can_review": False,
            "can_lookup": False,
        }
    ]
    assert _action(client, "unpair", confirm=False)["code"] == "invalid_request"
    assert _action(client, "status")["paired"]
    assert not _action(client, "unpair", confirm=True)["paired"]
    assert client.vault.delete_password.call_count == 1
    assert _action(client, "pair", server=ORIGIN, code=code)["code"] == "invalid_pairing"


def test_scope_binding_requires_consent_and_does_not_enable_background(tmp_path, service, monkeypatch):
    client = _device(tmp_path / "device", service)
    source, side = service.source("codex"), service.source("side")
    code = service.code(source, side)
    assert _action(client, "pair", server=ORIGIN, code=code)["ok"]
    project = tmp_path / "stars"
    project.mkdir()
    directory = str(project)
    authorize = Mock(return_value=codex.CodexIdentity("1" * 64, "a" * 64))
    monkeypatch.setattr(codex, "authorize_codex", authorize)
    monkeypatch.setattr(codex, "read_codex", Mock(side_effect=AssertionError))
    assert (
        _action(client, "bind", scope_id=source, directory=directory, personal=False)["code"]
        == "invalid_project"
    )
    assert (
        _action(client, "bind", scope_id=side, directory=directory, personal=True)["code"]
        == "invalid_project"
    )
    assert not authorize.called
    for sid in (source, side):
        result = _action(client, "bind", scope_id=sid, directory=directory, personal=True)
        assert result["ok"] and result["paired"] and not result["background"]
        assert sid in [s["id"] for s in result["scopes"] if s["bound"]]
        assert directory not in str(result)
    authorize.return_value = codex.CodexIdentity("1" * 64, "b" * 64)
    assert (
        _action(client, "bind", scope_id=source, directory=directory, personal=True)["code"]
        == "grant_changed"
    )


def test_dual_background_controls_real_ack_and_restart_recovery(tmp_path, service, monkeypatch):
    source = service.source("codex")
    calls = []

    def reader(scope, window, check):
        calls.append(window)
        check()
        yield SourcePage((_question(service.start + 60),))

    client = _device(tmp_path / "device", service, reader)
    assert _action(client, "pair", server=ORIGIN, code=service.code(source))["ok"]
    _bind_fixture(client, source, monkeypatch)
    assert _action(client, "configure", background=True)["ok"]
    assert _action(client, "tick")["code"] == "background_denied"
    assert not calls
    service.settings(background=True)
    service.fail = "after_commit"
    dropped = _action(client, "tick")
    assert dropped["pending"] == 1 and not dropped["ok"] and dropped["last_sync"] is None
    assert dropped["code"] == "offline"
    service.fail = None
    restarted = Desktop(client.folder, transport=client.transport, reader=reader, vault=client.vault)
    assert _action(restarted, "status")["pending"] == 1
    assert _action(restarted, "configure", paused=True)["paused"]
    assert _action(restarted, "tick")["code"] == "paused"
    assert _action(restarted, "configure", paused=False)["ok"]
    covered_through = service.now
    service.now += 5
    receipt = _action(restarted, "tick")
    assert receipt["ok"] and receipt["pending"] == 0 and receipt["last_sync"] == service.now
    assert len(calls) == 3 and (calls[1].start, calls[1].stop) == (covered_through, service.now)
    assert calls[2] == calls[0]
    assert 30 <= receipt["next_check"] <= 180
    idle = _action(restarted, "tick")
    assert idle["ok"] and idle["idle"] and len(calls) == 3
    assert idle["last_sync"] == receipt["last_sync"]
    with service.storage.session() as db:
        assert val(db, "SELECT COUNT(*) FROM messages") == 1
        assert val(db, "SELECT COUNT(*) FROM receipts") == 3
    service.now += 181
    assert _action(restarted, "tick")["ok"] and len(calls) == 4
    with service.storage.session() as db:
        assert val(db, "SELECT COUNT(*) FROM messages") == 1
        assert val(db, "SELECT COUNT(*) FROM revisions") == 1
        assert val(db, "SELECT COUNT(*) FROM receipts") == 4


def test_midstream_local_pause_stops_read_and_revoke_prevents_retry(tmp_path, service):
    source = service.source()

    def reader(scope, window, check):
        yield SourcePage((_question(service.start + 60),))
        assert _action(client, "configure", paused=True)["ok"]
        check()
        pytest.fail("A second page must never be read after suspension")

    client = _device(tmp_path / "device", service, reader)
    _action(client, "pair", server=ORIGIN, code=service.code(source))
    stopped = _action(client, "sync")
    assert stopped["paused"] and stopped["code"] == "paused" and not stopped["pending"]
    assert "ingest" not in service.calls
    assert _action(client, "configure", paused=False)["ok"]
    service.fail = "ingest"
    client.reader = lambda *_: [SourcePage((_question(service.start + 60),))]
    assert _action(client, "sync")["pending"] == 1
    service.fail = None
    service.revoke()
    service.calls.clear()
    revoked = _action(client, "sync")
    assert revoked["code"] == "unauthorized" and revoked["pending"] == 0
    assert service.calls == ["plan"]
    with service.storage.session() as db:
        assert val(db, "SELECT COUNT(*) FROM messages") == 0


def test_unavailable_history_and_snapshot_cannot_advance_complete_time(tmp_path, service):
    client = _device(tmp_path / "device", service)
    code = service.code(service.source(), service.source("work"), service.source("snapshot"))
    assert _action(client, "pair", server=ORIGIN, code=code)["ok"]
    outcome = _action(client, "sync")
    assert outcome["code"] == "unsupported" and outcome["last_sync"] is None
    with service.storage.session() as db:
        assert val(db, "SELECT COUNT(*) FROM windows") == 0
        assert val(db, "SELECT COUNT(*) FROM receipts WHERE status='unsupported'") == 2


def test_tampered_plain_status_cannot_grant_background_access(tmp_path, service):
    client = _device(tmp_path / "device", service)
    assert _action(client, "pair", server=ORIGIN, code=service.code(service.source()))["ok"]
    with DeviceState.open(client.folder, vault=client.vault) as state:
        state.db.execute("UPDATE runtime SET background=1")
    service.calls.clear()
    assert _action(client, "tick")["code"] == "background_denied"
    assert not service.calls


def test_project_permissions_are_independent_optional_and_revocable_offline(
    tmp_path, service, monkeypatch
):
    client = _device(tmp_path / "device", service)
    source, side = service.source("codex"), service.source("side")
    code = service.code(source, side, permissions=["sync", "lookup", "review"])
    assert _action(client, "pair", server=ORIGIN, code=code)["ok"]
    directory = str(tmp_path)
    identify = Mock(return_value=codex.CodexIdentity("1" * 64, "a" * 64))
    monkeypatch.setattr(codex, "authorize_codex", identify)
    project = {"scope_id": source, "directory": directory, "personal": True}

    def main(reply):
        assert reply["ok"] and directory not in str(reply)
        return next(item for item in reply["scopes"] if item["id"] == source)

    assert _action(client, "bind", **project, allow_review=True)["code"] == "scope_denied"
    assert not identify.called
    service.settings(reminders=True)
    item = main(_action(client, "bind", **project, allow_review=True))
    assert item["bound"] and item["can_lookup"] and item["can_review"]
    assert item["allow_review"] and not item["allow_lookup"]
    assert _action(client, "bind", **project, allow_review=1)["code"] == "invalid_request"
    assert (
        _action(client, "bind", **{**project, "scope_id": side}, allow_review=True)["code"]
        == "scope_denied"
    )
    assert (
        _action(client, "authorize", scope_id=source, permission="lookup", personal=False)["code"]
        == "invalid_request"
    )
    item = main(_action(client, "authorize", scope_id=source, permission="lookup", personal=True))
    assert item["allow_lookup"] and item["allow_review"]
    item = main(_action(client, "bind", **project))
    assert item["allow_lookup"] and item["allow_review"]
    item = main(_action(client, "bind", **project, allow_review=False))
    assert item["allow_lookup"] and not item["allow_review"]
    identify.return_value = codex.CodexIdentity("1" * 64, "b" * 64)
    assert (
        _action(client, "authorize", scope_id=source, permission="review", personal=True)["code"]
        == "grant_changed"
    )
    identify.return_value = codex.CodexIdentity("1" * 64, "a" * 64)
    main(_action(client, "authorize", scope_id=source, permission="review", personal=True))
    identify.reset_mock()
    service.calls.clear()
    service.fail = "plan"
    assert _action(client, "stop", permission="lookup", scope_id=source)["ok"]
    assert _action(client, "stop", permission="review", scope_id=None)["code"] == "invalid_request"
    assert _action(client, "stop", permission="review")["ok"]
    assert not identify.called and not service.calls
    service.fail = None
    item = main(_action(client, "refresh"))
    assert item["bound"] and not item["allow_lookup"] and not item["allow_review"]


def test_review_only_device_never_gains_sync_or_lookup(tmp_path, service, monkeypatch):
    client = _device(tmp_path / "device", service)
    source = service.source("codex")
    service.settings(reminders=True)
    code = service.code(source, permissions=["review"])
    assert _action(client, "pair", server=ORIGIN, code=code)["ok"]
    identify = Mock(return_value=codex.CodexIdentity("1" * 64, "a" * 64))
    monkeypatch.setattr(codex, "authorize_codex", identify)
    project = {"scope_id": source, "directory": str(tmp_path), "personal": True}
    for flags in ({}, {"allow_lookup": True}):
        assert _action(client, "bind", **project, **flags)["code"] == "scope_denied"
        assert not identify.called
    result = _action(client, "bind", **project, allow_review=True)
    assert (
        result["ok"] and result["scopes"][0]["allow_review"] and not result["scopes"][0]["can_lookup"]
    )
    assert _action(client, "sync")["code"] == "scope_denied"


def _snapshot_row(n, start):
    def node(key, parent, role, text, minute):
        return {
            "id": key,
            "parent": parent,
            "message": {
                "id": key,
                "author": {"role": role},
                "content": {"content_type": "text", "parts": [text]},
                "create_time": start + minute * 60,
            },
        }

    return {
        "id": f"thread-{n}",
        "title": f"Lecture {n}\nsecret=PRIVATE_HEADING",
        "current_node": "visible",
        "mapping": {
            "root": {"id": "root", "parent": None, "message": None},
            "question": node(
                "question", "root", "user", f"Why do meteor showers recur? {n}\nsecret=PRIVATE_NOTE", 1
            ),
            "discard": node("discard", "question", "assistant", "OUTDATED DRAFT", 2),
            "visible": node(
                "visible", "question", "assistant", "Earth crosses the same debris trail.", 3
            ),
        },
    }


@pytest.fixture
def snapshot_device(tmp_path, service):
    client = _device(tmp_path / "device", service)
    sid = service.source("snapshot")
    assert _action(client, "pair", server=ORIGIN, code=service.code(sid))["ok"]
    selected = tmp_path / "conversations-002.json"
    selected.write_text(json.dumps([_snapshot_row(0, service.start)]))
    service.calls.clear()
    return client, {"scope_id": sid, "file": str(selected), "personal": True}


def _upload(fields, listing, *ids):
    return {
        **fields,
        "current_branch": True,
        "revision": listing["revision"],
        "confirmation": listing["confirmation"],
        "thread_ids": list(ids) or [listing["items"][0]["id"]],
    }


def test_snapshot_paginated_redacted_preview_confirms_only_displayed_threads(snapshot_device, service):
    client, fields = snapshot_device
    rows = [_snapshot_row(i, service.start) for i in range(23)]
    rows[0]["is_archived"] = True
    rows[22]["mapping"]["visible"]["message"]["create_time"] = None
    rows.append({**_snapshot_row(23, service.start), "isShared": True})
    rows.append({**_snapshot_row(24, service.start), "workspaceId": "organization"})
    rows.append({"id": "folder"})
    ambiguous = _snapshot_row(25, service.start)
    ambiguous.pop("current_node")
    rows.append(ambiguous)
    Path(fields["file"]).write_text(json.dumps(rows))
    first = _action(client, "preview", offset=0, **fields)
    assert first["ok"] and first["total"] == 23 and first["skipped"] == 4
    assert len(first["items"]) == 20 and first["offset"] == 0
    assert len(first["confirmation"]) == 64 and first["revision"] >= 1
    assert "ingest" not in service.calls and set(service.calls) == {"verify", "plan"}
    output = json.dumps(first)
    for private in ("thread-", "PRIVATE", "OUTDATED", "debris", fields["file"]):
        assert private not in output
    item = first["items"][0]
    assert item["archived"] and item["count"] == 2 and item["redacted"] == 1
    assert item["first_at"] == service.start + 60 and item["last_at"] == service.start + 180
    assert "\n" not in item["title"] + item["excerpt"] and "[redacted]" in item["excerpt"]
    assert len(item["id"]) == 32
    from shiwen.client.selection import _thread

    invisible = _thread(first["confirmation"], "thread-21")
    assert (
        _action(client, "snapshot", **_upload(fields, first, invisible))["code"] == "snapshot_selection"
    )
    assert "ingest" not in service.calls
    next_page = _action(client, "preview", offset=20, confirmation=first["confirmation"], **fields)
    assert next_page["ok"] and next_page["total"] == 23 and next_page["skipped"] == 4
    assert next_page["confirmation"] == first["confirmation"] and len(next_page["items"]) == 3
    assert next_page["items"][2]["undated"] == 1 and next_page["items"][2]["partial"]
    assert next_page["items"][1]["id"] == invisible
    request = _upload(fields, first, item["id"], invisible)
    confirmed = _action(client, "snapshot", **request)
    assert confirmed["ok"] and confirmed["accepted"] == 4 and not confirmed["skipped"]
    assert not confirmed["pending"] and confirmed["last_sync"] is None
    assert _action(client, "snapshot", **request)["code"] == "snapshot_changed"
    with service.storage.session() as db:
        data = list(
            db.execute(
                "SELECT thread_id,external_id,text FROM messages m JOIN revisions r ON m.head=r.id"
            )
        )
        assert {row[0] for row in data} == {"thread-0", "thread-21"}
        assert {row[1] for row in data} == {"question", "visible"}
        assert all("PRIVATE" not in row[2] and "OUTDATED" not in row[2] for row in data)
        assert not val(db, "SELECT max(complete) FROM receipts")
    assert _action(client, "sync")["code"] == "snapshot_required"
    assert service.calls.count("ingest") == 1


@pytest.mark.parametrize(
    "condition",
    [
        "file",
        "same_bytes_other_file",
        "expired",
        "replaced",
        "revision",
        "disabled",
        "revoked",
        "paused",
        "local_pause",
    ],
)
def test_selected_snapshot_rechecks_authority_and_file_before_submission(
    snapshot_device, service, condition, tmp_path
):
    client, fields = snapshot_device
    first = _action(client, "preview", offset=0, **fields)
    request = _upload(fields, first)
    selected = Path(fields["file"])
    if condition == "file":
        selected.write_text(json.dumps([_snapshot_row(1, service.start)]))
    elif condition == "same_bytes_other_file":
        target = tmp_path / "another.json"
        target.write_bytes(selected.read_bytes())
        request["file"] = str(target)
    elif condition == "expired":
        service.now += 1801
    elif condition == "replaced":
        second = _action(client, "preview", offset=0, **fields)
        assert second["confirmation"] != first["confirmation"]
    elif condition in {"revision", "disabled"}:
        with service.storage.session(write=True) as db:
            db.execute("UPDATE scopes SET revision=revision+1,enabled=?", (condition == "revision",))
    elif condition == "revoked":
        service.revoke()
    elif condition == "paused":
        service.settings(paused=True)
    else:
        _action(client, "configure", paused=True)
    outcome = _action(client, "snapshot", **request)
    assert not outcome["ok"]
    assert outcome["code"] in {"snapshot_changed", "paused", "scope_denied", "unauthorized"}
    assert "ingest" not in service.calls and not outcome["pending"]


def test_snapshot_failures_are_not_replayed_on_ordinary_sync(snapshot_device, service, monkeypatch):
    client, fields = snapshot_device
    first = _action(client, "preview", offset=0, **fields)
    request = _upload(fields, first)
    service.fail = "after_commit"
    result = _action(client, "snapshot", **request)
    assert not result["ok"] and result["code"] == "offline" and not result["pending"]
    service.fail = None
    assert _action(client, "snapshot", **request)["code"] == "snapshot_changed"
    with monkeypatch.context() as patch:
        patch.setattr("shiwen.client.selection.read_document", Mock(side_effect=AssertionError))
        assert _action(client, "sync")["code"] == "snapshot_required"
    assert service.calls.count("ingest") == 1
    second = _action(client, "preview", offset=0, **fields)
    result = _action(client, "snapshot", **_upload(fields, second))
    assert result["ok"] and result["accepted"] == 0 and result["duplicates"] == 2


@pytest.mark.parametrize(
    "mutation",
    [
        {"personal": False},
        {"current_branch": False},
        {"current_branch": 1},
        {"revision": True},
        {"revision": 0},
        {"thread_ids": []},
        {"thread_ids": ["aa"]},
        {"thread_ids": ["a" * 32, "a" * 32]},
        {"thread_ids": [f"{i:032x}" for i in range(101)]},
        {"thread_ids": "not-a-list"},
        {"confirmation": None},
        {"confirmation": "b" * 64},
        {"file": "relative.json"},
        {"unexpected": 2},
    ],
)
def test_snapshot_invalid_or_missing_consent_never_reads_document(
    snapshot_device, service, monkeypatch, mutation
):
    client, fields = snapshot_device
    listing = _action(client, "preview", offset=0, **fields)
    read = Mock(side_effect=AssertionError)
    monkeypatch.setattr("shiwen.client.selection.read_document", read)
    result = _action(client, "snapshot", **{**_upload(fields, listing), **mutation})
    assert result["code"] in {"invalid_request", "snapshot_selection", "snapshot_changed"}
    assert not read.called and "ingest" not in service.calls


@pytest.mark.parametrize("offset", [0, 0.8, 3])
def test_snapshot_timestamps_stay_frozen_and_metadata_proof_is_sealed(
    snapshot_device, service, offset, monkeypatch
):
    from shiwen.client import snapshot

    client, fields = snapshot_device
    item = _snapshot_row(32, service.start)
    item["mapping"]["visible"]["message"]["create_time"] = service.now + offset
    item["update_time"] = service.now + offset
    Path(fields["file"]).write_text(json.dumps([item]))
    extract = snapshot._text

    def inspect(raw):
        assert raw["id"] == "question"
        return extract(raw)

    monkeypatch.setattr(snapshot, "_text", inspect)
    first = _action(client, "preview", offset=0, **fields)
    assert first["items"][0]["count"] == 1
    assert first["items"][0]["partial"] and not first["items"][0]["title"]
    stored = (client.folder / "client.sqlite3").read_bytes()
    for private in (
        fields["file"],
        first["confirmation"],
        first["items"][0]["id"],
        "meteor showers",
        "PRIVATE_NOTE",
    ):
        assert private.encode() not in stored
    service.now += 5
    result = _action(client, "snapshot", **_upload(fields, first))
    assert not result["ok"] and result["code"] == "partial" and result["accepted"] == 1
    assert not result["pending"] and result["last_sync"] is None
    with service.storage.session() as db:
        assert val(db, "SELECT count(*) FROM messages WHERE role='assistant'") == 0
        assert not val(db, "SELECT title FROM messages")
        assert val(db, "SELECT thread_updated_at FROM messages") is None
    monkeypatch.setattr(snapshot, "_text", extract)
    fresh = _action(client, "preview", offset=0, **fields)
    assert fresh["items"][0]["count"] == 2 and not fresh["items"][0]["partial"]
    retry = _action(client, "snapshot", **_upload(fields, fresh))
    assert retry["ok"] and retry["accepted"] == 1 and retry["duplicates"] == 1
    with service.storage.session() as db:
        assert val(db, "SELECT count(*) FROM messages") == 2
        assert val(db, "SELECT parent_id FROM messages WHERE role='assistant'") == "question"
        assert val(db, "SELECT count(*) FROM windows") == 0


def test_snapshot_only_displays_visible_messages_and_skips_later_threads(
    snapshot_device, service, monkeypatch
):
    from shiwen.client import snapshot

    client, fields = snapshot_device
    early = _snapshot_row(1, service.start - 1000)
    future = _snapshot_row(2, service.now)
    path = Path(fields["file"])
    path.write_text(json.dumps([early, future]))
    with monkeypatch.context() as guard:
        guard.setattr(snapshot, "_text", lambda _: pytest.fail("unavailable message"))
        empty = _action(client, "preview", offset=0, **fields)
        assert empty["ok"] and not empty["items"] and empty["skipped"] == 2
    assert "ingest" not in service.calls
    path.write_text(json.dumps([early, future, _snapshot_row(3, service.start)]))
    mixed = _action(client, "preview", offset=0, **fields)
    assert mixed["total"] == 1 and mixed["skipped"] == 2
    assert mixed["items"][0]["count"] == 2 and not mixed["items"][0]["partial"]
    valid = _action(client, "snapshot", **_upload(fields, mixed))
    assert valid["ok"] and valid["accepted"] == 2
    with service.storage.session() as db:
        assert val(db, "SELECT count(*) FROM messages WHERE thread_id!='thread-3'") == 0


def test_snapshot_service_failure_before_consent_skips_the_local_file(
    snapshot_device, service, monkeypatch
):
    client, fields = snapshot_device
    read = Mock(side_effect=AssertionError)
    monkeypatch.setattr("shiwen.client.selection.read_document", read)
    for route in ("plan", "verify"):
        service.fail = route
        result = _action(client, "preview", **fields, offset=0)
        assert result["code"] == "offline" and not read.called
    service.fail = None
    service.revoke()
    assert _action(client, "preview", offset=0, **fields)["code"] == "unauthorized" and not read.called


@pytest.mark.parametrize("locale", ["zh-CN", "en"])
def test_terminal_preview_and_confirm_snapshot_share_the_desktop_contract(
    snapshot_device, service, monkeypatch, capsys, locale
):
    import re

    from shiwen.client import cli
    from shiwen.client.transport import DeviceAPI

    client, fields = snapshot_device
    monkeypatch.setattr("shiwen.client.state.native_vault", lambda: client.vault)
    monkeypatch.setattr(
        cli, "DeviceAPI", lambda *args, **kwargs: DeviceAPI(*args, **kwargs, transport=client.transport)
    )
    prefix = ["--state", str(client.folder), "--lang", locale]
    options = ["--scope", fields["scope_id"], "--personal", "--file", fields["file"]]
    assert cli.main([*prefix, "preview", *options]) == 0
    output = capsys.readouterr().out
    assert (
        "PRIVATE_NOTE" not in output
        and "PRIVATE_HEADING" not in output
        and fields["file"] not in output
    )
    assert "ingest" not in service.calls
    assert ("本地快照" if locale == "zh-CN" else "Local snapshot") in output
    values = []
    for key, pattern in (
        ("--thread", r"[a-f0-9]{32}"),
        ("--confirmation", r"[a-f0-9]{64}"),
        ("--revision", r"\d+"),
    ):
        match = re.search(key + r" (" + pattern + r")", output)
        assert match
        values.extend([key, match.group(1)])
    assert cli.main([*prefix, "snapshot", *options, *values]) == 1
    assert "ingest" not in service.calls
    capsys.readouterr()
    assert cli.main([*prefix, "snapshot", *options, *values, "--current-branch"]) == 0
    response = capsys.readouterr().out
    assert ("新增 2" if locale == "zh-CN" else "Added 2") in response
    assert cli.main([*prefix, "snapshot", *options, *values, "--current-branch"]) == 1
    assert service.calls.count("ingest") == 1
    capsys.readouterr()
    assert cli.main([*prefix, "snapshot", *options]) == 0
    assert ("重复 2" if locale == "zh-CN" else "Duplicates 2") in capsys.readouterr().out


@pytest.mark.parametrize(
    "scenario",
    [
        "missing",
        "unresolved",
        "conflicting_cursor",
        "cycle",
        "duplicate",
        "foreign_account",
        "foreign_workspace",
        "foreign_project",
        "repeated_thread",
        "cropped",
    ],
)
def test_snapshot_blocks_ambiguous_lineage_cross_scope_or_invisible_ancestors(
    snapshot_device, service, scenario
):
    client, fields = snapshot_device
    item = _snapshot_row(5, service.start)
    rows = [item]
    if scenario == "missing":
        item.pop("current_node")
    elif scenario == "unresolved":
        item["current_node"] = "absent"
    elif scenario == "conflicting_cursor":
        item["currentNode"] = "discard"
    elif scenario == "cycle":
        item["mapping"]["question"]["parent"] = "visible"
    elif scenario == "duplicate":
        item["mapping"]["visible"]["message"]["id"] = "question"
    elif scenario == "foreign_account":
        item["metadata"] = {"account": {"id": "someone-else"}}
    elif scenario == "foreign_workspace":
        item["workspace"] = {"id": "personal", "type": "team"}
    elif scenario == "foreign_project":
        item["project"] = "not-stars"
    elif scenario == "repeated_thread":
        rows.append(dict(item))
    elif scenario == "cropped":
        item["mapping"]["question"]["message"]["create_time"] = service.start - 1
    Path(fields["file"]).write_text(json.dumps(rows))
    result = _action(client, "preview", offset=0, **fields)
    assert result["ok"] and result["total"] == 0 and result["skipped"] == len(rows)
    assert not result["items"] and "ingest" not in service.calls


def test_snapshot_rejects_file_size_before_reading(snapshot_device, service):
    client, fields = snapshot_device
    with Path(fields["file"]).open("r+b") as stream:
        stream.truncate(128 * 1024 * 1024 + 1)
    result = _action(client, "preview", offset=0, **fields)
    assert result["code"] == "snapshot_size" and "ingest" not in service.calls


def test_snapshot_revalidates_content_even_when_size_and_times_match(snapshot_device, service):
    client, fields = snapshot_device
    preflight = _action(client, "preview", offset=0, **fields)
    path = Path(fields["file"])
    before = path.stat()
    content = path.read_bytes()
    assert b"meteor" in content
    path.write_bytes(content.replace(b"meteor", b"comets"))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    result = _action(client, "snapshot", **_upload(fields, preflight))
    assert result["code"] == "snapshot_changed" and "ingest" not in service.calls


def test_empty_personal_snapshot_and_invalid_page_offsets_do_not_upload(snapshot_device, service):
    client, fields = snapshot_device
    Path(fields["file"]).write_text("[]")
    empty = _action(client, "preview", offset=0, **fields)
    assert empty["ok"] and empty["total"] == 0 and empty["items"] == []
    for offset in (-1, True, "0", 1, 20):
        assert _action(client, "preview", offset=offset, **fields)["code"] == "snapshot_selection"
    for personal in (False, 1, None):
        assert (
            _action(client, "preview", offset=0, **{**fields, "personal": personal})["code"]
            == "invalid_request"
        )
    assert "ingest" not in service.calls


def test_definitive_rejection_stops_ticks_without_reading_queued_bodies(tmp_path, service, monkeypatch):
    source = service.source()
    service.settings(background=True)
    client = _device(tmp_path / "device", service)
    assert _action(client, "pair", server=ORIGIN, code=service.code(source))["ok"]
    assert _action(client, "configure", background=True)["background"]
    cleared = {"pending", "preview", "notice", "lookup", "review", "startup"}
    kept = {"integration", "binding"}
    with DeviceState.open(client.folder, vault=client.vault) as state:
        for kind in cleared | kept:
            state.put(kind, source, {"example": True})
    service.revoke()
    service.calls.clear()
    original = DeviceState._decode

    def decode(state, kind, ref, data):
        assert kind in {"control", "link"}
        return original(state, kind, ref, data)

    with monkeypatch.context() as guarded:
        guarded.setattr(DeviceState, "_decode", decode)
        stopped = _action(client, "refresh")
    assert stopped["code"] == "unauthorized" and stopped["paired"]
    assert not stopped["background"] and not stopped["paused"] and not stopped["pending"]
    with DeviceState.open(client.folder, vault=client.vault) as state:
        assert all(state.get(kind, source) is None for kind in cleared)
        assert all(state.get(kind, source) == {"example": True} for kind in kept)
        assert state.get("control", "") == {"paused": False, "background": False}
    restarted = Desktop(client.folder, vault=client.vault, transport=client.transport)
    assert _action(restarted, "tick")["code"] == "background_denied"
    assert service.calls == ["plan"]
    assert not _action(restarted, "unpair", confirm=True)["paired"]


@pytest.mark.parametrize(
    "failure",
    [
        "proxy",
        "challenge",
        "unrelated",
        "wrong_code",
        "wrong_status",
        "scope",
        "gone",
        "offline",
        "locked",
        "duplicate",
    ],
)
def test_other_errors_do_not_revoke_the_device(tmp_path, service, failure):
    source = service.source()
    client = _device(tmp_path / "device", service)
    assert _action(client, "pair", server=ORIGIN, code=service.code(source))["ok"]
    assert _action(client, "configure", background=True)["background"]
    with DeviceState.open(client.folder, vault=client.vault) as state:
        for kind in ("pending", "lookup", "review"):
            state.put(kind, source, {"enabled": True})

    def transport(_request):
        if failure == "proxy":
            return httpx.Response(401, text="Authentication required")
        if failure == "challenge":
            return httpx.Response(
                401, headers={"www-authenticate": "Basic"}, json={"code": "unauthorized"}
            )
        if failure == "unrelated":
            return httpx.Response(401, text='{"code":"unauthorized"}')
        if failure == "duplicate":
            return httpx.Response(
                401,
                headers={"content-type": "application/json"},
                content=b'{"code":"proxy","code":"unauthorized"}',
            )
        if failure == "wrong_code":
            return httpx.Response(401, json={"code": "rejected"})
        if failure == "wrong_status":
            return httpx.Response(403, json={"code": "unauthorized"})
        if failure == "scope":
            return httpx.Response(403, json={"code": "scope_denied"})
        if failure == "gone":
            return httpx.Response(410, json={"code": "expired"})
        if failure == "locked":
            raise AssertionError
        raise httpx.ReadTimeout("temporary")

    if failure == "locked":
        client.vault.get_password.side_effect = OSError("locked")
    client.transport = httpx.MockTransport(transport)
    reply = _action(client, "refresh")
    assert not reply["ok"] and reply["code"] != "unauthorized"
    assert reply["paired"] and reply["background"] and reply["pending"] == 1


def test_old_rejection_cannot_disable_a_new_pairing(tmp_path, service):
    source = service.source()
    client = _device(tmp_path / "device", service)
    assert _action(client, "pair", server=ORIGIN, code=service.code(source))["ok"]
    assert _action(client, "configure", background=True)["ok"]

    def transport(request):
        assert request.url.path.endswith("/plan")
        assert _action(client, "unpair", confirm=True)["ok"]
        assert _action(client, "pair", server=ORIGIN, code=service.code(source))["ok"]
        assert _action(client, "configure", background=True)["ok"]
        with DeviceState.open(client.folder, vault=client.vault) as state:
            state.put("pending", source, {"new": True})
        return httpx.Response(401, json={"code": "unauthorized"})

    previous = Desktop(client.folder, vault=client.vault, transport=httpx.MockTransport(transport))
    result = _action(previous, "refresh")
    assert result["code"] != "unauthorized"
    assert result["paired"] and result["background"] and result["pending"] == 1
    with DeviceState.open(client.folder, vault=client.vault) as state:
        assert state.connection().device_id == service.ids[-1]
        assert state.get("pending", source) == {"new": True}
        state.check_local(background=True)


@pytest.mark.parametrize("revoked", [True, False])
def test_ingest_unauthorized_clears_pending_only_for_definitive_rejection(tmp_path, service, revoked):
    service.settings(background=True)
    client = _device(
        tmp_path / "device", service, lambda *_: [SourcePage((_question(service.start + 60),))]
    )
    assert _action(client, "pair", server=ORIGIN, code=service.code(service.source()))["ok"]
    assert _action(client, "configure", background=True)["ok"]

    def transport(request):
        if request.url.path.endswith("/ingest"):
            return httpx.Response(401, json={"code": "unauthorized" if revoked else "auth_proxy"})
        return service(request)

    client.transport = httpx.MockTransport(transport)
    outcome = _action(client, "tick")
    assert outcome["paired"] and outcome["background"] is not revoked
    assert outcome["pending"] == int(not revoked)
    assert (outcome["code"] == "unauthorized") is revoked
