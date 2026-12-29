"""A local URL is printed only after a listener exists, even for automatic ports."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from shiwen.__main__ import main


def launch(tmp_path, port):
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH"}}
    for key in ("TMPDIR", "TMP", "TEMP", "HOME", "CFFIXED_USER_HOME", "USERPROFILE"):
        env[key] = str(tmp_path)
    env.update(PYTHONNOUSERSITE="1", PYTHONUTF8="1", WEB_CONCURRENCY="3")
    return subprocess.Popen(
        [sys.executable, "-B", "-m", "shiwen", "demo", "--port", str(port)],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


@pytest.fixture
def listener():
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
        except PermissionError:
            pytest.skip("loopback sockets not permitted")
        yield sock


@contextmanager
def sample(tmp_path):
    with ThreadPoolExecutor(max_workers=1) as pool, launch(tmp_path, 0) as process:
        try:
            line = pool.submit(process.stdout.readline).result(timeout=25).decode("utf-8")
            matched = re.fullmatch(
                r"拾问 · Shiwen   http://localhost:([1-9][0-9]*)/demo/", line.strip()
            )
            assert matched
            port = int(matched.group(1))
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}",
                trust_env=False,
                headers={"X-Shiwen": "1"},
                timeout=10,
            ) as client:
                assert client.get("/health").status_code == 200
                assert client.get("/api/session").json()["temporary"] is True
                assert client.get("/demo/api/session").json()["demo"] is True
                assert client.get("/demo/api/wiki").json()["topics"]
                yield port
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def test_two_isolated_demos_can_run_concurrently(tmp_path, listener):
    with sample(tmp_path) as first, sample(tmp_path) as second:
        assert len({listener.getsockname()[1], first, second}) == 3


def test_busy_port_never_announces_a_different_service(tmp_path, listener):
    with launch(tmp_path, listener.getsockname()[1]) as process:
        try:
            output, _ = process.communicate(timeout=30)
            assert process.returncode != 0 and b"http://" not in output
        finally:
            if process.poll() is None:
                process.kill()


@pytest.mark.parametrize(
    "args",
    [
        ["demo", "--port", "-1"],
        ["demo", "--port", "65536"],
        ["serve", "--db", "unused", "--port", "0"],
    ],
)
def test_invalid_ports_fail_before_accessing_any_library(args, capsys):
    assert main(args) == 2
    assert "invalid_port" in capsys.readouterr().err


@pytest.mark.parametrize("program", ["./shiwen", r".\shiwen.exe"])
@pytest.mark.parametrize("command", ["backup", "gateway", "serve", "init", "demo"])
def test_portable_help_uses_only_the_selected_launcher(program, command, capsys):
    args = [command, "--help"]
    if command in {"backup", "gateway"}:
        assert main(args, prog=program) == 0
    else:
        with pytest.raises(SystemExit) as result:
            main(args, prog=program)
        assert result.value.code == 0
    text = capsys.readouterr().out
    assert program + " " + command in text
    assert "{prog}" not in text and "python -m shiwen" not in text
