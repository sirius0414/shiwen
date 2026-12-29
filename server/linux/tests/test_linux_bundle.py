"""Exercise Linux packaging using synthetic files on any development host."""

from __future__ import annotations

import io
import json
import os
import runpy
import struct
import sys
import tarfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

HERE = Path(__file__).resolve().parents[1]
BUILD = runpy.run_path(str(HERE / "build.py"))
ENTRY = runpy.run_path(str(HERE / "start.py"))
ABI = "3.12"


def save(root: Path, name: str, data: bytes) -> None:
    item = root / name
    item.parent.mkdir(parents=True, exist_ok=True)
    item.write_bytes(data)


def seal(root: Path) -> None:
    save(root, "SHA256SUMS", BUILD["manifest"](root))


def bundle(directory: Path, machine: str) -> Path:
    folder = directory / "空 格"
    for name in BUILD["REQUIRED"]:
        save(folder, name, b"fixture")
    spec = BUILD["target_info"](machine, ABI)
    save(folder, "runtime/target.json", json.dumps(spec).encode("ascii"))
    save(folder, "shiwen", BUILD["LAUNCH"].replace("@PYTHON@", ABI).encode())
    for library in ("_ffi", "_cffi_backend", "_rust", "_pydantic_core", "rpds"):
        data = b"\x7fELF\x02\x01" + bytes(12) + struct.pack("<H", BUILD["MACHINES"][machine])
        save(folder, f"runtime/packages/{library}.cpython-312-{machine}-linux-gnu.so", data)
    seal(folder)
    return folder


@pytest.mark.parametrize("machine", tuple(BUILD["MACHINES"]))
def test_deterministic_archive_has_only_relative_files_and_one_launcher(tmp_path, machine):
    folder = bundle(tmp_path, machine)
    BUILD["verify"](folder, machine, ABI)
    first, second = tmp_path / "a.tar.gz", tmp_path / "b.tar.gz"
    BUILD["archive"](folder, first, "app")
    os.utime(folder / "shiwen", (123456, 123456))
    BUILD["archive"](folder, second, "app")
    assert first.read_bytes() == second.read_bytes()
    with tarfile.open(first) as package:
        contents = package.getmembers()
        assert {item.name for item in contents} == {
            "app/SHA256SUMS",
            *("app/" + path for path, _ in BUILD["files"](folder)),
        }
        for item in contents:
            assert item.isfile() and item.mtime == 0
            assert not (item.uid or item.gid or item.uname or item.gname)
            assert item.mode == (0o755 if item.name == "app/shiwen" else 0o644)
    with pytest.raises(FileExistsError):
        BUILD["archive"](folder, second, "app")


@pytest.mark.parametrize(
    "issue",
    ["declaration", "architecture", "abi", "launcher", "artifact", "collector", "missing", "contents"],
)
def test_mismatched_environment_never_passes_verification(tmp_path, issue):
    folder = bundle(tmp_path, "x86_64")
    native = next((folder / "runtime/packages").glob("*.so"))
    match issue:
        case "declaration":
            save(folder, "runtime/target.json", b'{"machine":"aarch64","python":[3,12]}')
        case "architecture":
            native.write_bytes(native.read_bytes()[:18] + struct.pack("<H", 183))
        case "abi":
            native.rename(native.with_name(native.name.replace("312", "312t")))
        case "launcher":
            save(folder, "shiwen", b"launcher")
        case "artifact":
            save(folder, "runtime/packages/unused.pth", b"unused")
        case "collector":
            save(folder, "runtime/shiwen/client/__init__.py", b"")
        case "missing":
            (folder / "runtime/shiwen/comparisons.sql").unlink()
        case "contents":
            save(folder, "unexpected", b"")
    if issue != "contents":
        seal(folder)
    with pytest.raises(ValueError):
        BUILD["verify"](folder, "x86_64", ABI)


def test_runtime_requires_isolation_compatible_python_and_glibc():
    check = ENTRY["supported"]
    flags = SimpleNamespace(isolated=1, no_site=1, dont_write_bytecode=1, utf8_mode=1)
    system = SimpleNamespace(
        platform="linux",
        implementation=SimpleNamespace(name="cpython"),
        flags=flags,
        abiflags="",
        version_info=(3, 12, 1),
    )
    host = SimpleNamespace(
        uname=lambda: SimpleNamespace(machine="x86_64"), confstr=lambda _: "glibc 2.28"
    )
    target = BUILD["target_info"]("x86_64", ABI)
    with patch.dict(check.__globals__, {"sys": system, "os": host}):
        assert check(target)
        assert not check(None)
        assert not check(target | {"python": [3, 11]})
        assert not check(target | {"machine": "aarch64"})
        for name in vars(flags):
            with patch.object(flags, name, 0):
                assert not check(target)
        with patch.object(system, "abiflags", "t"):
            assert not check(target)
        for version in ("glibc 2.27", "musl", None):
            with patch.object(host, "confstr", return_value=version):
                assert not check(target)


def test_launcher_bilingual_help_and_unsupported_arguments_are_private():
    with redirect_stdout(io.StringIO()) as help_text:
        assert ENTRY["run"](["--help"]) == 0
    assert "样例" in help_text.getvalue() and "sample" in help_text.getvalue()
    assert help_text.getvalue().count("./shiwen gateway") == 1
    assert help_text.getvalue().count("./shiwen backup") == 1
    with redirect_stderr(io.StringIO()) as error:
        assert ENTRY["run"](["-c", "fixture"]) == 2
    assert "fixture" not in error.getvalue()


def test_commands_use_the_wheel_dispatcher_with_the_linux_name():
    entry = SimpleNamespace(main=lambda args, *, prog: (args, prog))
    with patch.dict(sys.modules, {"shiwen.__main__": entry}):
        for name in ("demo", "serve", "init", "gateway", "backup"):
            args = [name, "--help"]
            assert ENTRY["run"](args) == (args, "./shiwen")
