"""Exercise the stdio exchange with disposable Python subprocesses."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager

import pytest

from shiwen.client.codex import CodexUnavailable, protocol


@pytest.fixture(autouse=True)
def clear_desktop_selection(monkeypatch):
    monkeypatch.delenv("SHIWEN_CODEX_BIN", raising=False)
    monkeypatch.delenv("SHIWEN_CODEX_SHA256", raising=False)


_INPUT = """\
import json
import sys
import time
def receive():
    return json.loads(sys.stdin.readline())
def send(value):
    print(json.dumps(value), flush=True)
req = receive()
"""


@contextmanager
def connection(folder, script):
    env = {"HOME": str(folder), "USERPROFILE": str(folder), "CODEX_HOME": str(folder)}
    if os.name == "nt":
        env["SystemRoot"] = os.environ["SystemRoot"]
    process = subprocess.Popen(
        [sys.executable, "-IS", "-c", _INPUT + script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=folder,
        env=env,
    )
    client = protocol.ReadOnly(process)
    try:
        yield client
    finally:
        client.close(None)
    assert process.poll() is not None


def test_startup_order_and_non_response_events(tmp_path):
    script = """\
assert req["method"] == "initialize"
send({"method": "notice"})
send({"id": req["id"], "result": {}})
assert receive() == {"method": "initialized"}
req = receive()
assert req["method"] == "account/read" and req["params"]["refreshToken"] is False
send({"id": req["id"], "result": {"account": None}})
"""
    with connection(tmp_path, script) as rpc:
        assert rpc.call("initialize", {}) == {}
        assert rpc.call("account/read", {"refreshToken": False}) == {"account": None}


_START = """\
send({"id": req["id"], "result": {}})
assert receive() == {"method": "initialized"}
req = receive()
notice = {"method": "account/updated", "emittedAtMs": 123,
          "params": {"reason": "workspaceRoutingReady", "authMode": "chatgpt", "planType": "free"}}
profile = {"account": {"type": "chatgpt", "planType": "free"}}
"""


def test_startup_routing_notice_requires_an_immediate_matching_account_read(tmp_path):
    script = (
        _START
        + """\
assert req["method"] == "account/read"
send(notice)
send({"id": req["id"], "result": profile})
req = receive()
send(notice)
send({"id": req["id"], "result": profile})
"""
    )
    with connection(tmp_path, script) as rpc:
        rpc.call("initialize", {})
        result = rpc.call("account/read", {"refreshToken": False})
        assert result["account"]["planType"] == "free"
        with pytest.raises(CodexUnavailable, match="codex_connection"):
            rpc.call("account/read", {"refreshToken": False})


@pytest.mark.parametrize(
    "change",
    [
        'notice["params"]["reason"] = "unknown"',
        'notice["params"]["authMode"] = "apikey"',
        'notice["method"] = "account/login/completed"',
        'notice["id"] = req["id"]',
        'notice["emittedAtMs"] = False',
        'notice["params"]["extra"] = True',
        'profile["account"]["type"] = "apikey"',
        'profile["account"]["planType"] = "plus"',
        'profile["account"] = None',
        "send(notice)",
    ],
)
def test_other_startup_account_events_never_authorize_history(tmp_path, change):
    script = _START + change + '\nsend(notice)\nsend({"id": req["id"], "result": profile})'
    with connection(tmp_path, script) as rpc:
        rpc.call("initialize", {})
        with pytest.raises(CodexUnavailable, match="codex_connection"):
            rpc.call("account/read", {"refreshToken": False})


def test_routing_notice_during_history_request_closes_the_exchange(tmp_path):
    with connection(tmp_path, _START + "send(notice)") as rpc:
        rpc.call("initialize", {})
        with pytest.raises(CodexUnavailable, match="codex_connection"):
            rpc.call("thread/list", {})


@pytest.mark.parametrize(
    "method,params",
    [
        ("turn/start", {}),
        ("thread/resume", {}),
        ("thread/inject_items", {}),
        ("account/login/start", {}),
        ("account/read", {"refreshToken": True}),
        ("thread/read", {"includeTurns": True}),
        ("thread/turns/list", {"itemsView": "full"}),
    ],
)
def test_write_and_unbounded_read_requests_are_rejected(tmp_path, method, params):
    with (
        connection(tmp_path, 'send({"id": req["id"], "result": {}})') as rpc,
        pytest.raises(ValueError, match="codex_method"),
    ):
        rpc.call(method, params)


@pytest.mark.parametrize(
    "reply",
    [
        'send({"id":req["id"],"method":"requestApproval","params":{}})',
        'send({"id":req["id"] + 1, "result":{}})',
        'send({"method":"account/updated"})',
        'print("not json")',
        'send({"id":req["id"],"error":{"message":"never log fixture input"}})',
        'send({"id":req["id"],"result":[]})',
    ],
)
def test_malformed_and_unsolicited_responses_do_not_leak_diagnostics(tmp_path, reply):
    with connection(tmp_path, reply) as rpc, pytest.raises(CodexUnavailable) as err:
        rpc.call("initialize", {})
    assert "never log" not in str(err.value)
    assert err.value.status in {"offline", "unreadable"}


def test_timeout_reaps_an_unresponsive_child(tmp_path):
    before = time.monotonic()
    with (
        connection(tmp_path, "time.sleep(30)") as rpc,
        pytest.raises(CodexUnavailable, match="codex_timeout"),
    ):
        rpc.call("initialize", {}, timeout=0.08)
    assert time.monotonic() - before < 4


def test_multiplexed_replies_are_delivered_in_request_order(tmp_path):
    script = """\
frames = [req, *[receive() for _ in range(15)]]
assert len({frame["id"] for frame in frames}) == len(frames)
for frame in reversed(frames):
    send({"method": "progress"})
    send({"id": frame["id"], "result": frame["params"]})
next_request = receive()
assert next_request["id"] > frames[-1]["id"]
send({"id": next_request["id"], "result": {"ok": True}})
"""
    params = [{"threadId": f"row-{n}", "includeTurns": False} for n in range(16)]
    with connection(tmp_path, script) as rpc:
        assert rpc.batch("thread/read", params) == params
        assert rpc.call("account/read", {"refreshToken": False}) == {"ok": True}


def test_writer_and_reader_can_drain_full_duplex_pipes(tmp_path):
    script = """\
for n in range(16):
    row = req if n == 0 else receive()
    send({"id": row["id"], "result": {"key": n, "padding": "y" * 90000}})
"""
    with connection(tmp_path, script) as rpc:
        result = rpc.batch("thread/list", [{"cursor": "x" * 45000} for _ in range(16)], timeout=4)
        assert [reply["key"] for reply in result] == list(range(16))


@pytest.mark.parametrize(
    "params",
    [
        [],
        [{"includeTurns": False}] * 17,
        [{"includeTurns": False}, {"includeTurns": True}],
        [{"includeTurns": False}, {}],
    ],
)
def test_invalid_groups_are_rejected_before_sending_the_first_request(tmp_path, params):
    with connection(tmp_path, 'send({"id": req["id"], "result": {"first": req["id"]}})') as rpc:
        with pytest.raises(ValueError, match="codex_method"):
            rpc.batch("thread/read", params)
        for method in ("initialize", "account/read", "thread/items/list", "turn/start"):
            with pytest.raises(ValueError, match="codex_method"):
                rpc.batch(method, [{}])
        assert rpc.call("initialize", {}) == {"first": 1}


@pytest.mark.parametrize(
    "late",
    [
        'send({"id": req["id"], "result": {}})',
        'send({"id": next_request["id"] + 1, "result": {}})',
        'send({"id": next_request["id"], "error": {"message": "test-only"}})',
        'send({"method": "account/updated"})',
        'send({"method": "account/login/completed"})',
        'send({"method": "approval", "id": next_request["id"]})',
        'print(\'{"id":2,"id":2,"result":{}}\', flush=True)',
        'print(\'{"id":2,"result":{"thread":{"id":"A","id":"B"}}}\', flush=True)',
        'print(\'{"method":"account/updated","method":"note"}\', flush=True)',
        'send({"id": next_request["id"], "result": {"body": "x"*300}})',
        'for _ in range(257): send({"method": "notice"})',
    ],
)
def test_group_never_returns_partial_results(tmp_path, monkeypatch, late):
    if '"body"' in late:
        monkeypatch.setattr(protocol, "_MAX_FRAME", 350)
    script = f"""\
next_request = receive()
send({{"id": req["id"], "result": {{"one": 1}}}})
{late}
send({{"id": next_request["id"], "result": {{}}}})
"""
    with connection(tmp_path, script) as rpc, pytest.raises(CodexUnavailable):
        rpc.batch("thread/list", [{}, {}])


def test_one_deadline_bounds_every_member_of_a_group(tmp_path):
    script = """\
receive()
send({"id": req["id"], "result": {}})
time.sleep(30)
"""
    with connection(tmp_path, script) as rpc:
        with pytest.raises(CodexUnavailable, match="codex_timeout"):
            rpc.batch("thread/list", [{}, {}], timeout=0.08)
        with pytest.raises(CodexUnavailable, match="codex_connection"):
            rpc.call("thread/list", {})


def test_missing_binary_never_uses_a_private_history_file(tmp_path, monkeypatch):
    monkeypatch.setattr(protocol.shutil, "which", lambda _: None)
    with (
        pytest.raises(CodexUnavailable, match="codex_missing"),
        protocol.connection(deadline=time.monotonic() + 2, check_schema=False),
    ):
        pytest.fail("unexpected connection")


@pytest.mark.parametrize(
    "missing", ["currentAccountOnly", "cwd", "excludedThreadIds", "attachedToThreadId"]
)
def test_missing_schema_is_detected_before_starting_a_reader(tmp_path, monkeypatch, missing):
    def generate(argv, *, env, **kwargs):
        assert "generate-json-schema" in argv and "--experimental" in argv
        assert env["CODEX_HOME"] == env["HOME"] == str(tmp_path)
        base = tmp_path / "schema" / "v2"
        base.mkdir(parents=True)
        for name, expected in protocol._SCHEMA.items():
            keys = expected - {missing}
            spec = {"properties": {key: {} for key in keys}}
            (base / (name + ".json")).write_text(json.dumps(spec), encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(protocol.subprocess, "run", generate)
    code = "codex_side" if missing == "attachedToThreadId" else "codex_schema"
    with pytest.raises(CodexUnavailable, match=code):
        protocol._capabilities(
            "codex", tmp_path, {}, time.monotonic() + 2, missing == "attachedToThreadId"
        )


@pytest.mark.parametrize("choice", ["missing", "relative", "wrong_name", "digest", "empty"])
def test_invalid_executable_pin_never_falls_back_to_search_path(monkeypatch, tmp_path, choice):
    target = tmp_path / ("codex.exe" if os.name == "nt" else "codex")
    target.write_bytes(b"fixture")
    target.chmod(0o700)
    values = {
        "missing": (str(target), None),
        "relative": (target.name, "a" * 64),
        "wrong_name": (str(tmp_path / "other"), "b" * 64),
        "digest": (str(target), "0" * 64),
        "empty": ("", ""),
    }
    binary, digest = values[choice]
    monkeypatch.setenv("SHIWEN_CODEX_BIN", binary)
    if digest is not None:
        monkeypatch.setenv("SHIWEN_CODEX_SHA256", digest)
    monkeypatch.setattr(protocol.shutil, "which", lambda *_: pytest.fail("unexpected fallback"))
    with pytest.raises(CodexUnavailable, match="codex_changed"):
        protocol._executable(time.monotonic() + 1)


def test_selection_digest_and_replacement_after_schema_check(tmp_path, monkeypatch):
    target = tmp_path / ("codex.exe" if os.name == "nt" else "codex")
    original = b"fixture"
    target.write_bytes(original)
    target.chmod(0o700)
    monkeypatch.setenv("SHIWEN_CODEX_BIN", str(target))
    monkeypatch.setenv("SHIWEN_CODEX_SHA256", hashlib.sha256(original).hexdigest())
    binary, stamp = protocol._executable(time.monotonic() + 1)
    assert binary == str(target.resolve())
    protocol._unchanged(binary, stamp)

    def replace(binary, directory, env, *args):
        assert "SHIWEN_CODEX_BIN" not in env and "SHIWEN_CODEX_SHA256" not in env
        target.write_bytes(b"replacement")

    monkeypatch.setattr(protocol, "_capabilities", replace)
    monkeypatch.setattr(protocol.subprocess, "Popen", lambda *a, **kw: pytest.fail("unverified binary"))
    with (
        pytest.raises(CodexUnavailable, match="codex_changed"),
        protocol.connection(deadline=time.monotonic() + 2, check_schema=True),
    ):
        pytest.fail("unexpected connection")
    with pytest.raises(CodexUnavailable, match="codex_changed"):
        protocol._executable(time.monotonic() + 1)
