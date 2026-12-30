"""Run the unmodified portable server. Only 'init' can create a library."""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

PRIVATE = Path("/state/private")
LIBRARY = PRIVATE / "library"
DB = LIBRARY / "library.sqlite3"
SETUP = LIBRARY / "setup"
ROUTE = LIBRARY / "route"
PREVIOUS = LIBRARY / "previous"
RELEASE = PRIVATE / "current-release"
SERVER = "/opt/shiwen/shiwen"
ADDRESS = "127.0.0.1"
PORT = 8765


def require(condition: bool) -> None:
    if not condition:
        raise ValueError


def route(value: str) -> str:
    if value == "local":
        return value
    labels = value.split(".")
    require(1 < len(labels) and len(value) <= 253 and not labels[-1].isdigit())
    for label in labels:
        require(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) is not None)
    return value


def write(path: Path, value: str) -> None:
    tmp = None
    try:
        with NamedTemporaryFile("w", encoding="ascii", dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        if hasattr(os, "O_DIRECTORY"):
            parent = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def initialize() -> None:
    # A partially initialized volume must never be interpreted as an empty one.
    require(not any(PRIVATE.iterdir()))
    with TemporaryDirectory(dir=PRIVATE) as tmp:
        base = Path(tmp)
        subprocess.run([SERVER, "init", "--db", str(base / DB.name)], check=True)
        write(base / SETUP.name, secrets.token_urlsafe(32))
        write(base / ROUTE.name, "local")
        base.rename(LIBRARY)


def validate() -> None:
    # Only for a detached, read-only volume. The server checks the live schema on startup.
    require(not DB.is_symlink() and not LIBRARY.is_symlink())
    mode = route(ROUTE.read_text(encoding="ascii"))
    wal = DB.with_name(DB.name + "-wal")
    options = "mode=ro" if wal.exists() and wal.stat().st_size else "mode=ro&immutable=1"
    with closing(sqlite3.connect(f"{DB.as_uri()}?{options}", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        require(db.execute("PRAGMA application_id").fetchone() == (0x5357454E,))
        require(db.execute("PRAGMA quick_check(1)").fetchone() == ("ok",))
        configured = db.execute("SELECT 1 FROM local_config WHERE key='password'").fetchone()
        require(bool(configured) or (mode == "local" and SETUP.is_file()))


def get(path: str, mode: str) -> dict:
    headers = {"X-Shiwen": "1"}
    if mode != "local":
        headers.update({"Host": mode, "X-Forwarded-Proto": "https"})
    client = HTTPConnection(ADDRESS, PORT, timeout=3)
    try:
        client.request("GET", path, headers=headers)
        response = client.getresponse()
        require(response.status == 200)
        result = json.loads(response.read(4096))
        require(isinstance(result, dict))
        return result
    finally:
        client.close()


def healthy(mode: str) -> bool:
    require(get("/health", mode) == {"status": "ok"})
    status = get("/api/session", mode)
    require(status.get("authenticated") is False)
    require(status.get("demo") is False and not status.get("temporary") and not status.get("has_demo"))
    initial = status.get("setup")
    require(isinstance(initial, bool) and status.get("code_required") is initial)
    require(not initial or (mode == "local" and SETUP.is_file()))
    return initial


def run(args: list[str]) -> None:
    if args == ["verify"]:
        os.execv(SERVER, [SERVER, "--check-installation"])
    if args == ["port"]:
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((ADDRESS, PORT))
            listener.listen()
        return
    require(PRIVATE.is_dir() and PRIVATE.stat().st_uid == os.getuid())
    require(PRIVATE.stat().st_mode & 0o077 == 0)
    if args == ["init"]:
        initialize()
        return
    require(DB.is_file() and DB.stat().st_size > 0)
    if args[:1] == ["validate"]:
        if len(args) != 1:
            require(len(args) == 3 and all(re.fullmatch("[a-f0-9]{64}", item) for item in args[1:]))
            require(not RELEASE.is_symlink())
            current = RELEASE.read_text(encoding="ascii") if RELEASE.exists() else args[2]
            require(args[1] == current)
        validate()
        return
    if len(args) == 2 and args[0] == "set-release":
        require(re.fullmatch("[a-f0-9]{64}", args[1]) is not None and not RELEASE.is_symlink())
        write(RELEASE, args[1])
        return
    if args == ["rollback"]:
        write(ROUTE, route(PREVIOUS.read_text(encoding="ascii")))
        return
    mode = route(ROUTE.read_text(encoding="ascii"))
    if args == ["serve"]:
        command = [
            SERVER,
            "serve",
            "--db",
            str(DB),
            "--host",
            ADDRESS,
            "--port",
            str(PORT),
            "--setup-file",
            str(SETUP),
        ]
        if mode != "local":
            require(not SETUP.exists())
            command += ["--proxy-loopback", "--public-host", mode]
        os.execv(SERVER, command)
    initial = healthy(mode)
    if args == ["health"]:
        return
    if args == ["status"]:
        print("仅本机 · Local only" if mode == "local" else "HTTPS 反代 · HTTPS proxy")
        print("等待初次设置 · Setup pending" if initial else "登录已启用 · Sign-in enabled")
        return
    if args == ["setup-code"]:
        require(initial and sys.stdout.isatty() and sys.stdin.isatty())
        print(SETUP.read_text(encoding="ascii"))
        return
    if len(args) == 2 and args[0] == "configure":
        target = route(args[1])
        require(not initial)
        SETUP.unlink(missing_ok=True)
        write(PREVIOUS, mode)
        write(ROUTE, target)
        return
    raise ValueError


if __name__ == "__main__":
    os.umask(0o077)
    try:
        run(sys.argv[1:])
    except (OSError, ValueError, HTTPException, subprocess.CalledProcessError, sqlite3.Error):
        sys.exit("操作未完成，请核对服务状态和配置。 Check service state and settings.")
