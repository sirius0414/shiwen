"""Build a one-directory desktop helper using the isolated collector dependency group."""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "shiwen-client"
SERVER_ONLY = (
    "api",
    "db",
    "worker",
    "devices",
    "tasks",
    "learning",
    "knowledge",
    "gateway",
    "retrieval",
    "backup",
)


def _environment(scratch: Path) -> dict[str, str]:
    safe = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "PATH",
            "SYSTEMROOT",
            "SYSTEMDRIVE",
            "PATHEXT",
            "COMSPEC",
            "LANG",
            "LC_ALL",
            "WINDIR",
            "ARCH",
            "PROGRAMFILES",
            "PROGRAMFILES(X86)",
            "PROGRAMDATA",
            "COMMONPROGRAMFILES",
        }
    }
    for folder in ("cache", "temp", "home"):
        (scratch / folder).mkdir()
    for key in ("HOME", "USERPROFILE", "CFFIXED_USER_HOME", "APPDATA", "LOCALAPPDATA"):
        safe[key] = str(scratch / "home")
    for key in ("TMP", "TMPDIR", "TEMP"):
        safe[key] = str(scratch / "temp")
    safe.update(PYINSTALLER_CONFIG_DIR=str(scratch / "cache"), PYTHONUTF8="1", PYTHONNOUSERSITE="1")
    return safe


def _seal_python_framework(scratch: Path, env: dict[str, str]) -> None:
    """Seal only PyInstaller's freshly assembled framework inside this private build."""

    def require(ok: bool) -> None:
        if not ok:
            raise RuntimeError("Python 框架结构或签名异常。 Unexpected Python framework or signature.")

    def directory(path: Path) -> None:
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid())

    require(scratch.name.startswith(".builder-") and (scratch.lstat().st_mode & 0o077) == 0)
    internal = scratch / NAME / "_internal"
    for parent in (scratch, scratch / NAME, internal):
        directory(parent)
    framework = internal / "Python.framework"
    try:
        framework.lstat()
    except FileNotFoundError:
        return  # The standalone runtime ships libpython directly.

    # Check each real parent before inspecting its children. No extra versions or
    # external links may become inputs to codesign, even via the bundle metadata.
    tag = f"{sys.version_info.major}.{sys.version_info.minor}"
    versions = framework / "Versions"
    version = versions / tag
    resources = version / "Resources"
    signature = version / "_CodeSignature"
    for folder in (framework, versions, version, resources):
        directory(folder)
    require(set(framework.iterdir()) == {framework / "Python", framework / "Resources", versions})
    require(set(versions.iterdir()) == {versions / "Current", version})
    require(set(resources.iterdir()) == {resources / "Info.plist"})
    for link, target in (
        (internal / "Python", f"Python.framework/Versions/{tag}/Python"),
        (framework / "Python", "Versions/Current/Python"),
        (framework / "Resources", "Versions/Current/Resources"),
        (versions / "Current", tag),
    ):
        require(link.is_symlink() and os.readlink(link) == target)

    library = version / "Python"
    files = [library, resources / "Info.plist"]
    entries = set(version.iterdir())
    sealed = signature in entries
    if sealed:
        directory(signature)
        require(set(signature.iterdir()) == {signature / "CodeResources"})
        files.append(signature / "CodeResources")
    require(entries - {signature} == {library, resources})
    for path in files:
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1)
    meta = plistlib.loads((resources / "Info.plist").read_bytes())
    require(meta.get("CFBundleExecutable") == "Python" and meta.get("CFBundlePackageType") == "FMWK")

    def codesign(*args: str | Path) -> bytes:
        return subprocess.run(
            ["/usr/bin/codesign", *args],
            cwd=scratch,
            env=env | {"LC_ALL": "C", "PATH": os.confstr("CS_PATH")},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=60,
        ).stderr

    if not sealed:
        # PyInstaller signs the Mach-O before assembling Python.framework. Check
        # that original signature as a bare library first. Never repair a bad seal.
        with tempfile.TemporaryDirectory(dir=scratch) as probe:
            bare = shutil.copyfile(library, Path(probe) / "Python")
            codesign("--verify", "--strict", bare)
            require(b"Signature=adhoc" in codesign("--display", "-vv", bare).splitlines())
        codesign("--force", "--sign", "-", "--timestamp=none", framework)
    codesign("--verify", "--strict", framework)


def check(exe: Path, env: dict[str, str], scratch: Path) -> None:
    test = subprocess.run(
        [exe, "--state", scratch / "empty", "desktop"],
        cwd=scratch,
        env=env,
        capture_output=True,
        input=b'{"action":"status"}\n',
        timeout=30,
        check=True,
    )
    result = json.loads(test.stdout)
    if result.get("paired") is not False or result.get("ok") is not True:
        raise RuntimeError("unexpected_response")
    # Exercise the dynamically loaded MCP stack without pairing or opening a real device store.
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "smoke", "version": "1"},
        },
    }
    response = subprocess.run(
        [exe, "--state", scratch / "empty", "mcp", "--scope", "smoke"],
        cwd=scratch,
        env=env,
        capture_output=True,
        input=(json.dumps(request) + "\n").encode(),
        timeout=30,
        check=True,
    )
    if b'"serverInfo"' not in response.stdout:
        raise RuntimeError("missing_mcp")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output", type=Path, default=ROOT / "build" / "collector", help="输出目录 · Output directory"
    )
    args = parser.parse_args()
    output = args.output.absolute()
    if output.exists() or output.is_symlink():
        parser.error("输出目录已存在。 Choose an empty destination that does not exist yet.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".builder-", dir=output.parent) as work:
        scratch = Path(work)
        env = _environment(scratch)
        opts = [
            "--noupx",
            "--onedir",
            "--log-level",
            "ERROR",
            "--name",
            NAME,
            "--paths",
            str(ROOT),
            "--copy-metadata",
            "mcp",
            "--copy-metadata",
            "keyring",
            "--hidden-import",
            "tzdata",
            "--distpath",
            str(scratch),
            "--specpath",
            str(scratch),
            "--workpath",
            str(scratch / "work"),
        ]
        for module in (
            *("shiwen." + m for m in SERVER_ONLY),
            "tkinter",
            "IPython",
            "pytest",
            "numpy",
            "fastapi",
        ):
            opts.extend(["--exclude-module", module])
        subprocess.run(
            [sys.executable, "-I", "-m", "PyInstaller", *opts, ROOT / "shiwen" / "client" / "entry.py"],
            env=env,
            cwd=ROOT,
            check=True,
        )
        bundle = scratch / NAME
        if sys.platform == "darwin":
            _seal_python_framework(scratch, env)
        # Test the bundled timezone data even on hosts with a system zoneinfo database.
        check(
            bundle / (NAME + ".exe" if os.name == "nt" else NAME), env | {"PYTHONTZPATH": ""}, scratch
        )
        shutil.move(bundle, output)
    print("采集器构建和启动检查通过。 Collector built and checked.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
