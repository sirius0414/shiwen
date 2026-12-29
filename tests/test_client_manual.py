"""Manual collection, unsupported sources and idle checks on a local test service."""

from __future__ import annotations

import json
import re
import zipfile
from unittest.mock import Mock

import httpx
import pytest
from test_client_desktop import (
    ORIGIN,
    Service,
    _action,
    _bind_fixture,
    _device,
    _question,
    _snapshot_row,
)

from shiwen import devices
from shiwen.client import cli, desktop
from shiwen.client.collector import Result
from shiwen.client.errors import ClientError
from shiwen.client.i18n import Language
from shiwen.client.snapshot import selected_file
from shiwen.client.sources import ScanPoint, SourcePage
from shiwen.client.state import DeviceState, local_status
from shiwen.client.transport import DeviceAPI
from shiwen.contracts import ScopePatch
from shiwen.db import val


@pytest.mark.parametrize("reason", ["codex_incomplete", "codex_partial"])
def test_partial_reread_is_not_reported_as_a_broken_codex_connection(reason):
    # Replaying a window with only duplicates must preserve its coverage warning.
    for count in (0, 2):
        duplicate = Result("demo", "partial", duplicates=count, reason=reason)
        assert desktop._outcome([duplicate]) == "partial"
        assert not duplicate.complete and duplicate.through is None
    for lang in ("en", "zh-CN"):
        ui = Language.select(lang)
        text = ui.message(reason)
        assert text != ui.message("codex_unavailable") and reason not in text
        assert ui.message("codex_unrecognized") == ui.message("codex_unavailable")
    assert (
        desktop._outcome([Result("demo", "offline", reason="codex_connection")]) == "codex_unavailable"
    )


@pytest.fixture
def library(tmp_path, monkeypatch, capsys):
    service = Service(tmp_path)
    client = _device(tmp_path / "device", service)
    monkeypatch.setattr("shiwen.client.state.native_vault", lambda: client.vault)

    def connect(*args, **kwargs):
        return DeviceAPI(*args, **{**kwargs, "transport": client.transport})

    monkeypatch.setattr(cli, "DeviceAPI", connect)
    monkeypatch.setattr(desktop, "DeviceAPI", connect)

    def invoke(*args, lang="en", expected=1):
        code = cli.main(["--state", str(client.folder), "--lang", lang, *args])
        result = capsys.readouterr()
        text = result.out + result.err
        assert code == expected, text
        assert str(tmp_path) not in text and "library.invalid" not in text
        return text

    return service, client, invoke


def _pair(service, client, *kinds):
    ids = [service.source(kind) for kind in kinds]
    assert _action(client, "pair", server=ORIGIN, code=service.code(*ids))["ok"]
    service.calls.clear()
    return ids


def _patch(service, sid, **fields):
    with service.storage.session(write=True) as db:
        devices.patch_scope(db, sid, ScopePatch(**fields), service.now)


@pytest.mark.parametrize(
    ("kind", "change", "code"),
    [
        ("snapshot", None, "snapshot_required"),
        ("side", None, "parent_required"),
        ("codex", "paused", "paused"),
        ("codex", "disabled", "no_sync_scope"),
        ("codex", "empty", "invalid_window"),
        ("chat", "empty", "unsupported"),
        ("work", "empty", "unsupported"),
    ],
)
def test_empty_plans_explain_manual_failure_and_silently_idle(library, kind, change, code):
    service, client, invoke = library
    (sid,) = _pair(service, client, kind)
    if change:
        fields = {
            "paused": {"paused": True},
            "disabled": {"enabled": False},
            "empty": {"first_at": service.now},
        }[change]
        _patch(service, sid, **fields)
    attempted = _action(client, "sync")
    assert not attempted["ok"] and attempted["code"] == code and "idle" not in attempted
    assert attempted["last_sync"] is None and attempted["pending"] == 0
    if code != "paused":
        assert _action(client, "status")["last_sync_issue"] == code
    for lang in ("en", "zh-CN"):
        ui = Language.select(lang)
        assert ui.message(code) in invoke("sync", lang=lang)
        if change != "disabled":
            assert ui.message(code) in invoke("sync", "--scope", sid, lang=lang)

    service.settings(background=True)
    assert _action(client, "configure", background=True)["ok"]
    before = local_status(client.folder)
    idle = _action(client, "tick")
    assert idle["ok"] and idle["code"] == "ok" and idle["idle"]
    assert idle["last_sync"] is None and "scopes" not in idle
    assert idle["next_check"] >= 30
    assert "no sync task" in invoke("run", "--once", expected=0)
    assert "没有可执行" in invoke("run", "--once", expected=0, lang="zh-CN")
    assert local_status(client.folder) == before
    assert set(service.calls) == {"plan"}


@pytest.mark.parametrize("kind", ["chat", "work"])
def test_unsupported_history_cannot_clear_a_previous_outcome(library, kind):
    service, client, invoke = library
    (sid,) = _pair(service, client, kind)
    service.settings(background=True)
    assert _action(client, "configure", background=True)["ok"]
    assert "No reader" in invoke("status", expected=0)
    for lang in ("en", "zh-CN"):
        assert Language.select(lang).message("unsupported") in invoke("sync", "--scope", sid, lang=lang)
    result = _action(client, "sync")
    assert result["code"] == "unsupported" and not result["ok"]
    state = local_status(client.folder)
    assert state["status"] == "unsupported" and state["last_success"] is None
    service.now += 86399
    service.calls.clear()
    assert _action(client, "tick")["idle"]
    assert service.calls == ["plan"] and local_status(client.folder) == state
    restarted = desktop.Desktop(client.folder, vault=client.vault, transport=client.transport)
    client.vault.reset_mock()
    status = _action(restarted, "status")
    assert status["ok"] and status["last_sync_issue"] == "unsupported"
    assert not client.vault.mock_calls and service.calls == ["plan"]
    assert "Previous desktop sync issue" in invoke("status", expected=0)
    assert _action(restarted, "configure", paused=True)["ok"]
    assert _action(restarted, "status")["last_sync_issue"] == "unsupported"


@pytest.mark.parametrize("kind", ["chat", "work"])
def test_mixed_sources_keep_success_and_show_the_gap(library, monkeypatch, kind):
    service, client, invoke = library
    primary, blocked, _ = _pair(service, client, "codex", kind, "snapshot")
    _bind_fixture(client, primary, monkeypatch)
    source = Mock(return_value=[SourcePage((_question(service.start + 60),))])
    monkeypatch.setattr("shiwen.client.collector.codex_pages", source)
    reply = _action(client, "sync")
    assert reply["code"] == "partial" and not reply["ok"] and reply["last_sync"] == service.now
    restarted = desktop.Desktop(client.folder, vault=client.vault, transport=client.transport)
    state = _action(restarted, "status")
    assert state["last_sync"] == service.now and state["last_sync_issue"] == "partial"
    with service.storage.session() as db:
        assert val(db, "SELECT COUNT(*) FROM messages") == 1
        assert val(db, "SELECT scope_id FROM windows") == primary
        assert val(db, "SELECT scope_id FROM receipts WHERE status='unsupported'") == blocked
    both = invoke("sync")
    assert "Received" in both and "No reader" in both
    assert "Received" in invoke("sync", "--scope", primary, expected=0)
    _patch(service, blocked, paused=True)
    confirmed = _action(client, "sync")
    assert confirmed["ok"] and confirmed["last_sync"] == service.now
    _patch(service, primary, enabled=False)
    later = _action(client, "sync")
    assert not later["ok"] and later["last_sync"] == confirmed["last_sync"]


@pytest.mark.parametrize("kind", ["chat", "work"])
def test_injected_reader_can_deliver_but_does_not_prove_chat_history(library, kind):
    service, client, _ = library
    (sid,) = _pair(service, client, kind)
    reader = Mock(return_value=[SourcePage((_question(service.start + 60),))])
    client.reader = reader
    service.settings(background=True)
    assert _action(client, "configure", background=True)["ok"]
    for action in ("sync", "tick"):
        service.now += 300
        result = _action(client, action)
        assert not result["ok"] and result["code"] == "partial" and result["last_sync"] is None
    assert reader.call_count == 2
    with service.storage.session() as db:
        assert val(db, "SELECT COUNT(*) FROM messages WHERE scope_id=?", (sid,)) == 1
        assert val(db, "SELECT COUNT(*) FROM windows") == 0
        assert val(db, "SELECT SUM(duplicates) FROM receipts") == 1


@pytest.mark.parametrize("missing", ["codex", "side"])
def test_mixed_sync_time_requires_all_attempted_history_sources(library, monkeypatch, missing):
    service, client, _ = library
    _, main, side, _, _ = _pair(service, client, "work", "codex", "side", "snapshot", "chat")
    _bind_fixture(client, main, monkeypatch)
    _bind_fixture(client, side, monkeypatch)

    def pages(state, plan, scope, *args, **kwargs):
        if scope.kind == missing:
            yield SourcePage(status="unreadable", code="codex_read")
        else:
            yield SourcePage()

    monkeypatch.setattr("shiwen.client.collector.codex_pages", pages)
    first = _action(client, "sync")
    assert first["code"] == "partial" and first["last_sync"] is None
    missing = None
    service.now += 300
    checked = _action(client, "sync")
    assert checked["code"] == "partial" and checked["last_sync"] == service.now
    service.now += 300
    missing = "side"
    next_run = _action(client, "sync")
    assert next_run["code"] == "partial" and next_run["last_sync"] == checked["last_sync"]


def test_idle_skips_unavailable_sources_but_delivers_queued_bodies_once(library):
    service, client, _ = library
    _pair(service, client, "chat", "work")
    service.settings(background=True)
    assert _action(client, "configure", background=True)["ok"]
    assert _action(client, "tick")["idle"] and service.calls == ["plan"]
    client.reader = Mock(return_value=[SourcePage((_question(service.start + 60),))])
    service.fail = "ingest"
    assert _action(client, "sync")["pending"] == 2
    service.fail = None
    service.calls.clear()
    restarted = desktop.Desktop(client.folder, vault=client.vault, transport=client.transport)
    assert _action(restarted, "status")["last_sync_issue"] == "offline"
    result = _action(restarted, "tick")
    assert result["code"] == "partial" and result["pending"] == 0
    assert "idle" not in result and result["last_sync"] is None
    assert service.calls == ["plan", "verify", "ingest", "verify", "ingest"]
    service.calls.clear()
    for _ in range(3):
        service.now += 86400
        assert _action(restarted, "tick")["idle"]
    assert service.calls == ["plan"] * 3
    assert _action(restarted, "status")["last_sync_issue"] == "partial"
    with service.storage.session() as db:
        assert val(db, "SELECT COUNT(*) FROM receipts") == 2
        assert val(db, "SELECT COUNT(*) FROM windows") == 0
        assert val(db, "SELECT SUM(accepted) FROM receipts") == 2


def test_actual_codex_sync_resolves_previous_error_and_does_not_run_chat(library, monkeypatch):
    service, client, _ = library
    codex, _work = _pair(service, client, "codex", "work")
    service.settings(background=True)
    _bind_fixture(client, codex, monkeypatch)
    assert _action(client, "configure", background=True)["ok"]
    service.fail = "plan"
    assert _action(client, "sync")["code"] == "offline"
    assert _action(client, "status")["last_sync_issue"] == "offline"
    service.fail = None
    reader = Mock(return_value=[SourcePage((_question(service.start + 60),))])
    monkeypatch.setattr("shiwen.client.collector.codex_pages", reader)
    actual = _action(client, "tick")
    assert actual["ok"] and "idle" not in actual and actual["last_sync"] == service.now
    assert "last_sync_issue" not in _action(client, "status")
    reader.assert_called_once()
    with service.storage.session() as db:
        assert val(db, "SELECT COUNT(*) FROM receipts") == 1
        assert val(db, "SELECT scope_id FROM windows") == codex


def test_interrupted_reader_cannot_claim_completion_on_a_stock_client(library):
    service, client, _ = library
    _pair(service, client, "work")
    service.settings(background=True)
    assert _action(client, "configure", background=True)["ok"]
    client.reader = lambda *_: [
        SourcePage(
            (_question(service.start + 60),),
            checkpoint=ScanPoint(count=1, digest="f" * 64),
            yielded=True,
        )
    ]
    service.fail = "ingest"
    assert _action(client, "sync")["pending"] == 1
    client.reader = None
    service.fail = None
    service.calls.clear()
    delivered = _action(client, "tick")
    assert delivered["code"] == "partial" and delivered["pending"] == 0
    assert delivered["in_progress"] and delivered["last_sync"] is None
    assert service.calls == ["plan", "verify", "ingest"]
    service.calls.clear()
    assert _action(client, "tick")["idle"] and service.calls == ["plan"]
    with service.storage.session() as db:
        assert val(db, "SELECT COUNT(*) FROM windows") == 0
        assert val(db, "SELECT COUNT(*) FROM messages") == 1


def test_untrusted_runtime_text_is_not_echoed_to_desktop(library):
    service, client, _ = library
    _pair(service, client, "chat")
    with DeviceState.open(client.folder, vault=client.vault) as state:
        state.db.execute("UPDATE runtime SET status='fictional-private-label'")
    reply = _action(client, "status")
    assert "last_sync_issue" not in reply and "fictional-private-label" not in str(reply)


def test_manual_zip_always_requires_preview_and_selection(library, tmp_path):
    service, client, invoke = library
    (sid,) = _pair(service, client, "snapshot")
    path = tmp_path / "sample.ZIP"
    path.write_text(json.dumps([_snapshot_row(0, service.start)]))
    with pytest.raises(ClientError, match="snapshot_zip_preview"):
        selected_file(path, personal=True)
    args = ("snapshot", "--scope", sid, "--file", str(path), "--personal")
    for lang in ("en", "zh-CN"):
        help_text = invoke("--help", lang=lang, expected=0)
        assert "128 MiB" in help_text and "2 GiB" in help_text and "ZIP" in help_text
        assert Language.select(lang).message("snapshot_zip_preview") in invoke(*args, lang=lang)
    assert not service.calls
    selected = path.rename(tmp_path / "sample.json")
    report = invoke("snapshot", "--scope", sid, "--file", str(selected), "--personal", expected=0)
    assert "Added 2" in report and "do not establish sync coverage" in report
    assert service.calls.count("ingest") == 1


@pytest.mark.parametrize("language", ["zh-CN", "en"])
def test_cli_snapshot_clock_warning_for_deferred_messages(library, tmp_path, language):
    service, client, invoke = library
    (sid,) = _pair(service, client, "snapshot")
    path = tmp_path / "selected.json"
    ui = Language.select(language)
    args = ("--scope", sid, "--file", str(path), "--personal")
    path.write_text(json.dumps([_snapshot_row(1, service.now)]))
    empty = invoke("preview", *args, lang=language, expected=0)
    assert "--thread" not in empty and ui.message("snapshot_branch") in empty
    mixed = _snapshot_row(2, service.start)
    mixed["mapping"]["visible"]["message"]["create_time"] = service.now
    path.write_text(json.dumps([mixed]))
    partial = invoke("preview", *args, lang=language, expected=0)
    assert "--thread" in partial and ui.message("snapshot_time") in partial
    assert "ingest" not in service.calls
    assert ui.message("snapshot_partial") in invoke("snapshot", *args, lang=language)
    service.now += 1
    clear = invoke("preview", *args, lang=language, expected=0)
    assert ui.message("snapshot_time") not in clear
    assert ui.message("snapshot_partial") not in invoke("snapshot", *args, lang=language, expected=0)


def test_cli_zip_commits_only_the_selected_thread_from_the_preview(library, tmp_path):
    service, client, invoke = library
    (sid,) = _pair(service, client, "snapshot")
    path = tmp_path / "selected.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("other.json", json.dumps([_snapshot_row(9, service.start)]))
        for n in (1, 2):
            archive.writestr(f"conversations-{n}.json", json.dumps([_snapshot_row(n, service.start)]))
    args = ("--scope", sid, "--file", str(path), "--personal")
    preview = invoke("preview", *args, expected=0)
    ids = re.findall(r"^--thread ([a-f0-9]{32})$", preview, re.MULTILINE)
    assert len(ids) == 2 and "PRIVATE_NOTE" not in preview and "ingest" not in service.calls
    token = re.search(r"^--confirmation ([0-9a-f]{64})$", preview, re.MULTILINE).group(1)
    revision = re.search(r"^--current-branch --revision (\d+)$", preview, re.MULTILINE).group(1)
    submit = (
        "snapshot",
        *args,
        "--current-branch",
        "--confirmation",
        token,
        "--revision",
        revision,
        "--thread",
        ids[-1],
    )
    assert "Added 2" in invoke(*submit, expected=0)
    assert Language.select("en").message("snapshot_changed") in invoke(*submit)
    assert service.calls.count("ingest") == 1
    with service.storage.session() as db:
        assert [r[0] for r in db.execute("SELECT DISTINCT thread_id FROM messages")] == ["thread-2"]
        assert val(db, "SELECT COUNT(*) FROM windows") == 0


@pytest.mark.parametrize("language", ["en", "zh-CN"])
@pytest.mark.parametrize("lost", [1, 2])
def test_snapshot_cli_reports_only_confirmed_batches_and_requires_a_new_preview(
    library, tmp_path, monkeypatch, language, lost
):
    service, client, invoke = library
    (sid,) = _pair(service, client, "snapshot")
    path = tmp_path / "copy.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("conversations.json", json.dumps([_snapshot_row(9, service.start)]))

    def drop_reply(request):
        if request.url.path.endswith("/ingest") and service.calls.count("ingest") + 1 == lost:
            service.fail = "after_commit"
        return service(request)

    monkeypatch.setattr("shiwen.client.collector._MESSAGE_LIMIT", 1)
    client.transport = httpx.MockTransport(drop_reply)
    fields = ("--scope", sid, "--file", str(path), "--personal")

    def select():
        page = _action(client, "preview", scope_id=sid, file=str(path), personal=True, offset=0)
        assert page["ok"]
        return (
            "snapshot",
            *fields,
            "--confirmation",
            page["confirmation"],
            "--current-branch",
            "--revision",
            str(page["revision"]),
            "--thread",
            page["items"][0]["id"],
        )

    lang = Language.select(language)
    submit = select()
    report = invoke(*submit, lang=language)
    assert lang.message("offline") in report and lang.message("snapshot_interrupted") in report
    assert lang("快照不会自动补传", "never retried automatically") in report
    assert "preview" in report and "fictional-detail" not in report
    assert submit[-1] not in report and submit[submit.index("--confirmation") + 1] not in report
    assert (lang("新增 1", "Added 1") in report) == (lost == 2)
    assert lang("新增 2", "Added 2") not in report
    service.fail = None
    assert _action(client, "status")["pending"] == 0
    assert _action(client, "sync")["code"] == "snapshot_required"
    assert lang.message("snapshot_changed") in invoke(*submit, lang=language)
    assert service.calls.count("ingest") == lost
    report = invoke(*select(), lang=language, expected=0)
    assert lang("服务端已确认第 2 批", "Batch 2 confirmed") in report
    assert lang(f"新增 {2 - lost}", f"Added {2 - lost}") in report
    assert lang(f"重复 {lost}", f"Duplicates {lost}") in report
    assert lang.message("snapshot_interrupted") not in report
    with service.storage.session() as db:
        assert val(db, "SELECT count(*) FROM messages") == 2
        assert val(db, "SELECT count(*) FROM windows") == 0


@pytest.mark.parametrize("language", ["en", "zh-CN"])
def test_snapshot_cli_never_reports_an_incomplete_transfer_as_success(language, capsys):
    ui = Language.select(language)
    first = Result("scope", "partial", accepted=2, reason="continuation")

    def stopped():
        yield first
        raise KeyboardInterrupt

    assert cli._print_snapshot(stopped(), ui) == 130
    assert ui.message("snapshot_interrupted") in capsys.readouterr().err
    for outcome in ([first], [Result("scope", "success", accepted=2, skipped=1)]):
        assert cli._print_snapshot(outcome, ui) == 1
        assert ui.message("snapshot_partial") in capsys.readouterr().err
