"""A bounded, read-only stdio connection to a local Codex App Server."""

from __future__ import annotations

import hashlib
import json
import math
import os
import queue
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

Frame = dict[str, Any]
_MAX_FRAME = 16 * 1024 * 1024
_MAX_REQUEST = 1024 * 1024
_MAX_NOTICES = 256
GROUP_LIMIT = 16
_GROUP_METHODS = frozenset({"thread/list", "thread/read", "thread/turns/list"})
_METHODS = frozenset(
    {
        "initialize",
        "account/read",
        "project/read",
        "thread/list",
        "thread/read",
        "thread/turns/list",
        "thread/items/list",
    }
)
_ENV = (
    "HOME",
    "USERPROFILE",
    "CODEX_HOME",
    "PATH",
    "SystemRoot",
    "APPDATA",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "TMP",
    "TEMP",
    "TMPDIR",
    "LANG",
    "LC_ALL",
)
_SCHEMA = {
    "ThreadListParams": {
        "cwd",
        "archived",
        "currentAccountOnly",
        "cursor",
        "modelProviders",
        "sortKey",
        "sortDirection",
        "sourceKinds",
        "useStateDbOnly",
        "excludedThreadIds",
        "includedThreadIds",
    },
    "ThreadTurnsListParams": {"threadId", "itemsView", "cursor", "sortDirection"},
    "ThreadReadParams": {"threadId", "includeTurns"},
    "ThreadItemsListParams": {"threadId", "turnId", "deferOutput", "cursor", "sortDirection"},
    "GetAccountResponse": {"account", "userId", "workspaceRouting"},
}


class CodexUnavailable(Exception):
    """Keep command output, identifiers, local paths and account details out of diagnostics."""

    def __init__(self, code: str, status: str = "unsupported"):
        self.code = code
        self.status = status
        super().__init__(code)


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if not math.isfinite(remaining) or remaining <= 0:
        raise CodexUnavailable("codex_timeout", "offline")
    return remaining


def _unique(pairs: list[tuple[str, Any]]) -> Frame:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("codex_format")
    return result


_Stamp = tuple[int, int, int, int, int]


def _stamp(info: os.stat_result) -> _Stamp:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _unchanged(binary: str, expected: _Stamp | None) -> None:
    if expected is None:
        return
    try:
        if _stamp(os.stat(binary, follow_symlinks=False)) == expected:
            return
    except OSError:
        pass
    raise CodexUnavailable("codex_changed", "denied")


def _executable(deadline: float) -> tuple[str, _Stamp | None]:
    """A desktop selection is an explicit pin. Never fall back when either field is invalid."""
    selected = os.environ.get("SHIWEN_CODEX_BIN")
    expected = os.environ.get("SHIWEN_CODEX_SHA256")
    if selected is None and expected is None:
        binary = shutil.which("codex.exe" if os.name == "nt" else "codex")
        if not binary or not os.path.isabs(binary):
            raise CodexUnavailable("codex_missing")
        return binary, None
    path = Path(selected or "")
    basename = "codex.exe" if os.name == "nt" else "codex"
    if (
        not path.is_absolute()
        or path.drive.startswith("\\")
        or os.path.normcase(path.name) != basename
        or not re.fullmatch("[0-9a-f]{64}", expected or "")
    ):
        raise CodexUnavailable("codex_changed", "denied")
    try:
        real = path.resolve(strict=True)
        info = real.stat()
        if (
            not stat.S_ISREG(info.st_mode)
            or not os.access(real, os.X_OK)
            or (os.name != "nt" and info.st_mode & stat.S_IWOTH)
        ):
            raise CodexUnavailable("codex_changed", "denied")
        stamp = _stamp(info)
        digest = hashlib.sha256()
        with real.open("rb") as stream:
            if _stamp(os.fstat(stream.fileno())) != stamp:
                raise CodexUnavailable("codex_changed", "denied")
            while block := stream.read(1024 * 1024):
                _remaining(deadline)
                digest.update(block)
    except (OSError, RuntimeError, ValueError):
        raise CodexUnavailable("codex_changed", "denied") from None
    if digest.hexdigest() != expected:
        raise CodexUnavailable("codex_changed", "denied")
    _unchanged(str(real), stamp)
    return str(real), stamp


def _capabilities(
    binary: str, directory: Path, env: dict[str, str], deadline: float, side: bool
) -> None:
    """Detect filters before sending a query. Older processes may ignore unknown options."""
    target = directory / "schema"
    test_env = {
        **env,
        "HOME": str(directory),
        "USERPROFILE": str(directory),
        "CODEX_HOME": str(directory),
    }
    try:
        result = subprocess.run(
            [binary, "app-server", "generate-json-schema", "--experimental", "--out", str(target)],
            cwd=directory,
            env=test_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_remaining(deadline),
            check=False,
        )
        if result.returncode != 0:
            raise CodexUnavailable("codex_schema")
        for name, required in _SCHEMA.items():
            spec = json.loads((target / "v2" / f"{name}.json").read_text(encoding="utf-8"))
            keys = spec["properties"].keys()
            if not required <= keys:
                raise CodexUnavailable("codex_schema")
            if side and name == "ThreadListParams" and "attachedToThreadId" not in keys:
                raise CodexUnavailable("codex_side")
    except subprocess.TimeoutExpired:
        raise CodexUnavailable("codex_timeout", "offline") from None
    except (KeyError, OSError, ValueError, TypeError, AttributeError):
        raise CodexUnavailable("codex_schema") from None


def _routing_ready(packet: Frame) -> str | None:
    """Accept only the initial ChatGPT workspace routing notification."""
    params = packet.get("params")
    if (
        packet.keys() <= {"method", "params", "emittedAtMs"}
        and ("emittedAtMs" not in packet or type(packet["emittedAtMs"]) is int)
        and isinstance(params, dict)
        and params.keys() == {"authMode", "planType", "reason"}
        and params["authMode"] == "chatgpt"
        and params["reason"] == "workspaceRoutingReady"
        and isinstance(params["planType"], str)
        and params["planType"]
    ):
        return params["planType"]
    return None


class ReadOnly:
    """One bounded group at a time. Drain replies while the peer reads our requests."""

    def __init__(self, process: subprocess.Popen[bytes], *, deadline: float | None = None):
        self._proc = process
        self._deadline = deadline
        self._requests: queue.Queue[tuple[str, bytes, tuple[int, ...]] | None] = queue.Queue()
        self._writes: queue.Queue[bytes | None] = queue.Queue()
        self._replies: queue.Queue[list[Frame] | None] = queue.Queue()
        self._seq = 0
        self._failed = False
        self._lock = threading.Lock()
        self._writer = threading.Thread(target=self._write, daemon=True)
        self._worker = threading.Thread(target=self._exchange, daemon=True)
        self._writer.start()
        self._worker.start()

    def _write(self) -> None:
        stdin = self._proc.stdin
        assert stdin
        try:
            while (payload := self._writes.get()) is not None:
                if stdin.write(payload) != len(payload):
                    raise OSError
                stdin.flush()
        except (OSError, ValueError):
            self._replies.put(None)
        finally:
            try:
                stdin.close()
            except OSError:
                pass

    def _exchange(self) -> None:
        stdout = self._proc.stdout
        assert stdout
        initialized = False
        try:
            while (task := self._requests.get()) is not None:
                method, request, ids = task
                self._writes.put(request)
                if not ids:
                    continue
                # No history has been requested yet. The first account/read must
                # confirm the startup notice. Later account changes abort the batch.
                starting = initialized and ids == (2,) and method == "account/read"
                ready_plan = None
                replies: dict[int, Frame] = {}
                remaining = _MAX_FRAME
                notices = 0
                while len(replies) != len(ids):
                    frame = stdout.readline(remaining + 1)
                    remaining -= len(frame)
                    if not frame.endswith(b"\n") or remaining < 0:
                        return
                    packet = json.loads(frame, object_pairs_hook=_unique)
                    if not isinstance(packet, dict):
                        return
                    if "method" in packet:
                        notices += 1
                        if (
                            notices > _MAX_NOTICES
                            or "id" in packet
                            or not isinstance(packet["method"], str)
                            or packet["method"] == "account/login/completed"
                        ):
                            return
                        if packet["method"] == "account/updated":
                            if not starting or ready_plan is not None:
                                return
                            ready_plan = _routing_ready(packet)
                            if ready_plan is None:
                                return
                        continue
                    key = packet.get("id")
                    if type(key) is not int or key not in ids or key in replies:
                        return
                    replies[key] = packet
                if ready_plan is not None:
                    result = replies[2].get("result")
                    account = result.get("account") if isinstance(result, dict) else None
                    if (
                        not isinstance(account, dict)
                        or account.get("type") != "chatgpt"
                        or account.get("planType") != ready_plan
                    ):
                        return
                initialized = ids == (1,) and method == "initialize"
                self._replies.put([replies[key] for key in ids])
        except (OSError, ValueError, RecursionError):
            pass
        finally:
            self._writes.put(None)
            self._replies.put(None)

    def call(self, method: str, params: Frame, *, timeout: float = 12) -> Frame:
        with self._lock:
            return self._dispatch(method, [params], timeout)[0]

    def batch(self, method: str, requests: list[Frame], *, timeout: float = 12) -> list[Frame]:
        """Pipeline independent metadata requests as separate newline-delimited RPC frames."""
        if method not in _GROUP_METHODS or not 1 <= len(requests) <= GROUP_LIMIT:
            raise ValueError("codex_method")
        with self._lock:
            return self._dispatch(method, requests, timeout)

    @staticmethod
    def _check(method: str, params: Frame) -> None:
        if (
            method not in _METHODS
            or not isinstance(params, dict)
            or (method == "account/read" and params != {"refreshToken": False})
            or (method == "thread/read" and params.get("includeTurns") is not False)
            or (method == "thread/turns/list" and params.get("itemsView") != "notLoaded")
        ):
            raise ValueError("codex_method")

    def _dispatch(self, method: str, requests: list[Frame], timeout: float) -> list[Frame]:
        if self._failed:
            raise CodexUnavailable("codex_connection", "offline")
        deadline = time.monotonic() + timeout
        if self._deadline is not None:
            deadline = min(deadline, self._deadline)
        ids = tuple(range(self._seq + 1, self._seq + 1 + len(requests)))
        payload = bytearray()
        for seq, params in zip(ids, requests, strict=True):
            self._check(method, params)
            body = {"id": seq, "method": method, "params": params}
            payload.extend(json.dumps(body, ensure_ascii=False, allow_nan=False).encode() + b"\n")
            if len(payload) > _MAX_REQUEST:
                raise CodexUnavailable("codex_format", "unreadable")
        budget = _remaining(deadline)
        self._seq = ids[-1]
        self._requests.put((method, bytes(payload), ids))
        try:
            responses = self._replies.get(timeout=budget)
        except queue.Empty:
            self._failed = True
            raise CodexUnavailable("codex_timeout", "offline") from None
        if responses is None:
            self._failed = True
            raise CodexUnavailable("codex_connection", "offline")
        _remaining(deadline)
        for response in responses:
            if "error" in response:
                raise CodexUnavailable("codex_read", "unreadable")
            if not isinstance(response.get("result"), dict):
                raise CodexUnavailable("codex_format", "unreadable")
        if method == "initialize":
            self._requests.put(("initialized", b'{"method":"initialized"}\n', ()))
        return [response["result"] for response in responses]

    def close(self, deadline: float | None) -> None:
        self._requests.put(None)
        grace = 0.35 if deadline is None else min(0.35, max(0, deadline - time.monotonic()))
        try:
            self._proc.wait(timeout=0 if self._failed else grace)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=1)
        self._worker.join(timeout=0.1)
        self._writer.join(timeout=0.1)
        if not self._worker.is_alive() and self._proc.stdout:
            self._proc.stdout.close()


@contextmanager
def connection(
    *, deadline: float, check_schema: bool, side: bool = False, bounded: bool = False
) -> Iterator[ReadOnly]:
    binary, stamp = _executable(deadline)
    env = {key: os.environ[key] for key in _ENV if key in os.environ}
    try:
        temp = tempfile.TemporaryDirectory(prefix="shiwen-reader-")
    except OSError:
        raise CodexUnavailable("codex_start", "offline") from None
    with temp:
        directory = Path(temp.name).resolve()
        if check_schema:
            _unchanged(binary, stamp)
            _capabilities(binary, directory, env, deadline, side)
        _remaining(deadline)
        _unchanged(binary, stamp)
        try:
            process = subprocess.Popen(
                [
                    binary,
                    "app-server",
                    "--stdio",
                    "-c",
                    "analytics.enabled=false",
                    "-c",
                    "check_for_update_on_startup=false",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=directory,
                env=env,
            )
        except OSError:
            raise CodexUnavailable("codex_start", "offline") from None
        cutoff = deadline if bounded or not check_schema else None
        rpc = ReadOnly(process, deadline=cutoff)
        try:
            rpc.call(
                "initialize",
                {
                    "clientInfo": {"name": "shiwen", "title": "Shiwen", "version": "0.1.0"},
                    "capabilities": {"experimentalApi": True},
                },
                timeout=_remaining(deadline),
            )
            yield rpc
        finally:
            rpc.close(cutoff)
