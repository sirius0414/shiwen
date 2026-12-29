"""Exercise a freshly built, trusted ZIP without accessing a user's Shiwen installation."""

from __future__ import annotations

import argparse
import errno
import http.client
import json
import os
import re
import secrets
import select
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from integrity import digest, verify


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def _stop(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        process.send_signal(signal.SIGINT)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def _read(fd: int, pattern: bytes, timeout: float = 20) -> bytes:
    deadline = time.monotonic() + timeout
    output = bytearray()
    while len(output) < 65536:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            break
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        output.extend(chunk)
        match = re.search(pattern, output)
        if match:
            return match[0]
    raise ValueError("missing output")


@contextmanager
def _running_demo(bundle: Path, cwd: Path, env: dict[str, str]) -> Iterator[int]:
    """Launch the double-click entry without Finder or a browser."""
    with subprocess.Popen(
        [bundle / "Demo.command"],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as process:
        try:
            if process.stdout is None:
                raise ValueError("missing stream")
            local = _read(process.stdout.fileno(), rb"http://localhost:[0-9]+/demo/")
            port = int(local.rsplit(b":", 1)[1].split(b"/", 1)[0])
            require(0 < port <= 65535, "demo port")
            yield port
        finally:
            _stop(process)
    require(process.returncode in (0, 130, -signal.SIGINT), "demo exit")


def _demo(bundle: Path, cwd: Path, env: dict[str, str]) -> None:
    """Each launch must publish an already bound, independent loopback address."""

    def check_session(port: int) -> None:
        for path, field in (("/api/session", "temporary"), ("/demo/api/session", "demo")):
            client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                client.request("GET", path, headers={"X-Shiwen": "1"})
                response = client.getresponse()
                require(
                    response.status == 200 and json.loads(response.read())[field] is True,
                    "demo data",
                )
            finally:
                client.close()

    with _running_demo(bundle, cwd, env) as first:
        check_session(first)
        with _running_demo(bundle, cwd, env) as second:
            require(first != second, "duplicate demo port")
            check_session(second)
            check_session(first)
        check_session(first)
    require(not list(Path(env["TMPDIR"]).glob("shiwen-demo-*")), "demo cleanup")


def _backup(exe: Path, cwd: Path, env: dict[str, str]) -> None:
    """Drive a private pseudo-terminal. Never configure scheduling or touch a system vault."""

    attach = "import os, sys; os.login_tty(int(sys.argv[1])); os.execv(sys.argv[2], sys.argv[2:])"

    def drain(source: int, process: subprocess.Popen[bytes]) -> None:
        # Darwin can block terminal teardown while final output is still queued.
        deadline = time.monotonic() + 30
        while process.poll() is None and time.monotonic() < deadline:
            if not select.select([source], [], [], 0.1)[0]:
                continue
            try:
                if not os.read(source, 4096):
                    return
            except OSError as exc:
                if exc.errno == errno.EIO:
                    return
                raise

    def interact(args: list[str], passphrase: bytes, status: int, *, repeat: bool = False) -> None:
        source, slave = os.openpty()
        try:
            command = [str(exe), "backup", "--lang", "en", *args, "synthetic.backup"]
            with subprocess.Popen(
                [sys.executable, "-IB", "-c", attach, str(slave), *command],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                pass_fds=(slave,),
            ) as process:
                try:
                    os.close(slave)
                    slave = -1
                    _read(source, b"Backup passphrase[^)]*\\)")
                    os.write(source, passphrase + b"\n")
                    if repeat:
                        _read(source, b"Repeat the passphrase")
                        os.write(source, passphrase + b"\n")
                    drain(source, process)
                    require(process.wait(timeout=5) == status, "manual backup")
                finally:
                    os.close(source)
                    source = -1
                    _stop(process)
        finally:
            if source >= 0:
                os.close(source)
            if slave >= 0:
                os.close(slave)

    phrase = secrets.token_urlsafe(25).encode("ascii")
    interact(["--db", "synthetic.db", "create"], phrase, 0, repeat=True)
    interact(["verify"], secrets.token_urlsafe(25).encode("ascii"), 1)
    interact(["verify"], phrase, 0)
    interact(["--db", "restored.db", "restore"], phrase, 0)
    require((cwd / "restored.db").is_file(), "restore")


def exercise(bundle: Path, cwd: Path, env: dict[str, str], loopback: bool, terminal: bool) -> None:
    exe = bundle / "shiwen"
    demo = bundle / "Demo.command"

    def check(args: tuple[str, ...], status: int, snippet: str = "", *, program: Path = exe) -> None:
        reply = subprocess.run(
            [program, *args],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=100,
            check=False,
        )
        output = reply.stdout + reply.stderr
        require(reply.returncode == status, "command exit")
        require(snippet.encode("utf-8") in output, "command output")
        require(
            b"Traceback" not in output
            and os.fsencode(cwd) not in output
            and b"sample-private" not in output,
            "unsafe output",
        )
        if "--help" in args or "-h" in args:
            require(b"./shiwen" in output and b"python -m shiwen" not in output, "launcher name")
            if args[0] in ("--help", "-h"):
                for name in (b"backup", b"gateway"):
                    lines = re.findall(rb"(?m)^\s*" + name + rb"\b", output)
                    require(len(lines) == 1, "missing or duplicate subcommand")
                require(output.count(b"--check-installation") == 1, "installation help")
            else:
                require(b"--check-installation" not in output, "wrong command scope")

    for args, text in [
        (("--help",), "--check-installation"),
        (("-h",), "拾问"),
        (("init", "--help"), "--db"),
        (("serve", "--help"), "--setup-file"),
        (("demo", "--help"), "--port"),
        (("gateway", "--help"), "shiwen gateway"),
        (("gateway", "-h"), "离线校验模型目录"),
        (("backup", "--lang", "en", "--help"), "shiwen backup"),
        (("backup", "--lang", "zh-CN", "--help"), "加密备份"),
    ]:
        check(args, 0, text)
    for args in [
        (),
        ("init",),
        ("serve",),
        ("serve", "--db", "sample-private"),
        ("--isolated-demo", "--db", "sample-private"),
        ("demo", "--db", "sample-private"),
    ]:
        check(args, 2)
    check(("sample-private",), 2, "Demo takes no arguments", program=demo)
    require(not list(cwd.iterdir()), "implicit data")
    # Check the localized catalog command without credentials or network access.
    routes = cwd / "sample-private.json"
    args = ("gateway", "--config", routes.name, "--lang", "zh-CN", "check")
    for data, status, snippet in (
        (
            '{"routes":[{"id":"test","kind":"plan","model":"sample","operations":["verify"]}]}',
            0,
            "模型目录格式有效",
        ),
        ('{"routes":[]}', 1, "请检查本机配置"),
    ):
        routes.write_text(data, encoding="utf-8")
        check(args, status, snippet)
        require(routes.read_text(encoding="utf-8") == data, "catalog changed")
    routes.unlink()
    require(not list(cwd.iterdir()), "unexpected catalog state")
    check(("init", "--db", "synthetic.db"), 0, "Library initialized")
    check(("init", "--db", "synthetic.db"), 2, "already_exists")
    check(("backup", "--lang", "en", "--db", "synthetic.db", "status"), 0, "not configured")
    before = digest(cwd / "synthetic.db")

    # A changed document must stop the installation check before starting any server.
    guide = bundle / "README.md"
    original = guide.read_bytes()
    try:
        guide.write_bytes(original + b"\n")
        check(("--check-installation",), 1, "Package files are missing or changed")
    finally:
        guide.write_bytes(original)
    extra = bundle / "unlisted"
    extra.symlink_to(cwd / "synthetic.db")
    try:
        check(("--check-installation",), 1, "Package files are missing or changed")
    finally:
        extra.unlink()
    finder = bundle / ".DS_Store"
    try:
        finder.write_bytes(b"synthetic Finder metadata")
        verify(bundle)
    finally:
        finder.unlink()
    verify(bundle)
    if loopback:
        check(("--check-installation",), 0, "restart checks passed")
        _demo(bundle, cwd, env)
        require(digest(cwd / "synthetic.db") == before, "demo modified library")
    if terminal:
        _backup(exe, cwd, env)
    verify(bundle)


def main(archive: Path, wheel: Path, *, loopback: bool, terminal: bool) -> None:
    from validation import validate

    from build import NAME, PROJECT_FILES, environment, install_application, run

    require(sys.platform == "darwin" and bool(sys.flags.isolated), "isolated macOS required")
    require(archive.is_file() and not archive.is_symlink(), "archive")
    with tempfile.TemporaryDirectory(prefix="shiwen-unpack-") as temporary:
        root = Path(temporary).resolve()
        env = environment(root) | {"PYTHONTZPATH": ""}
        cwd = root / "临时 数据库"
        cwd.mkdir()
        run(["ditto", "-x", "-k", str(archive.resolve()), "临时 program"], root, env)
        bundle = root / "临时 program" / NAME
        verify(bundle)
        source = (bundle / "WHEEL-SHA256").read_text(encoding="utf-8")
        require(source == f"{digest(wheel)}  {wheel.name}\n", "wheel digest")
        reference = root / "reference"
        install_application(reference, wheel, source.split()[0])
        for expected in (reference / "runtime").rglob("*"):
            if expected.is_file() and expected.suffix != ".py":
                path = bundle / "_internal" / expected.relative_to(reference / "runtime")
                require(expected.read_bytes() == path.read_bytes(), "resource mismatch")
        native, modules = validate(bundle, env, PROJECT_FILES)
        exercise(bundle, cwd, env, loopback, terminal)
        print("安装包检查通过。 Package checks passed.")
        print(f"arm64={native} modules={modules} loopback={loopback} terminal={terminal}")


if __name__ == "__main__":
    from build import NAME, ROOT

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, required=True, help="来源 wheel · Source wheel")
    parser.add_argument(
        "--archive", type=Path, default=ROOT / "build/server" / f"{NAME}.zip", help="开发包 · Archive"
    )
    parser.add_argument("--loopback", action="store_true", help="本机回环测试 · Test loopback servers")
    parser.add_argument(
        "--terminal", action="store_true", help="临时终端备份测试 · Isolated manual backup"
    )
    args = parser.parse_args()
    try:
        main(args.archive, args.wheel, loopback=args.loopback, terminal=args.terminal)
    except ValueError as exc:
        raise SystemExit(f"检查失败。 Check failed ({exc}).") from None
    except Exception as exc:  # noqa: BLE001 - suppress any local paths from failed commands
        raise SystemExit(f"检查失败。 Check failed ({type(exc).__name__}).") from None
