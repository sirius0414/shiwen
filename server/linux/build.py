"""Assemble an offline Linux server for one CPython ABI and processor."""

from __future__ import annotations

import argparse
import gzip
import json
import re
import struct
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from portable_bundle import PROJECT_FILES, install_application, prepare, source, wheels
from portable_inventory import digest, files, manifest, require, verify_manifest

sys.path.pop(0)
MACHINES = {"x86_64": 62, "aarch64": 183}
VERSIONS = ("3.11", "3.12", "3.13", "3.14")
REQUIRED = {
    "shiwen",
    "SHIWEN-LICENSE.txt",
    "WHEEL-SHA256",
    "runtime/check_server.py",
    "runtime/start.py",
    "runtime/portable_inventory.py",
    "runtime/target.json",
    "runtime/packages/keyring/__init__.py",
    "runtime/packages/secretstorage/__init__.py",
    "runtime/packages/jeepney/__init__.py",
    "runtime/packages/fsrs/__init__.py",
    "runtime/packages/httpx/__init__.py",
    "runtime/packages/uvicorn/__init__.py",
    "runtime/packages/fastapi/__init__.py",
    "runtime/packages/tzdata/zoneinfo/Asia/Shanghai",
    "runtime/packages/certifi/cacert.pem",
    *("runtime/" + name for name in PROJECT_FILES),
}
LAUNCH = """#!/bin/sh
set -eu
case "$0" in
  */*) base=${0%/*} ;;
  *) base=. ;;
esac
if ! command -v python@PYTHON@ >/dev/null 2>&1; then
  echo '需要 Python @PYTHON@。 Python @PYTHON@ required.' >&2
  exit 1
fi
exec python@PYTHON@ -I -S -B -X utf8 "$base/runtime/start.py" "$@"
"""


def target_info(machine: str, version: str) -> dict:
    require(machine in MACHINES and version in VERSIONS, "Unsupported Linux runtime")
    return {"machine": machine, "python": [int(v) for v in version.split(".")]}


def verify(folder: Path, machine: str, version: str) -> None:
    verify_manifest(folder)
    require(
        json.loads((folder / "runtime" / "target.json").read_bytes()) == target_info(machine, version),
        "Incorrect runtime declaration",
    )
    require(
        (folder / "shiwen").read_bytes() == LAUNCH.replace("@PYTHON@", version).encode("utf-8"),
        "Incorrect launcher",
    )
    remaining = REQUIRED.copy()
    libraries = {"_ffi", "_cffi_backend", "_rust", "_pydantic_core", "rpds"}
    abi = version.replace(".", "")
    for name, item in files(folder):
        remaining.discard(name)
        require(
            not name.startswith(("runtime/shiwen/client/", "runtime/packages/bin/"))
            and item.suffix not in {".pth", ".pyc", ".pyd", ".dll", ".exe"}
            and item.name != "direct_url.json",
            "Unexpected build artifact",
        )
        if ".so" in item.suffixes:
            with item.open("rb") as stream:
                header = stream.read(20)
            require(
                header.startswith(b"\x7fELF\x02\x01")
                and len(header) == 20
                and struct.unpack_from("<H", header, 18)[0] == MACHINES[machine],
                "Wrong ELF target",
            )
            match = re.search(r"\.cpython-(\d+\w*)-", item.name)
            require(not match or match[1] == abi, "Wrong Python ABI")
            libraries.discard(item.name.partition(".")[0])
    require(not libraries and not remaining, "Incomplete Linux package")


def archive(folder: Path, target: Path, name: str) -> None:
    members = [*files(folder), ("SHA256SUMS", folder / "SHA256SUMS")]
    with (
        target.open("xb") as output,
        gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w|", format=tarfile.PAX_FORMAT) as tar,
    ):
        for path, item in members:
            info = tarfile.TarInfo(name + "/" + path)
            info.mode = 0o755 if path == "shiwen" else 0o644
            info.size = item.stat().st_size
            with item.open("rb") as stream:
                tar.addfile(info, stream)


def build(options: argparse.Namespace) -> None:
    machine, version = options.arch, options.python
    name = f"shiwen-server-linux-{machine}-cp{version.replace('.', '')}"
    output = options.output or ROOT / "build" / "server" / (name + ".tar.gz")
    prepare(output, None)
    with tempfile.TemporaryDirectory(prefix="shiwen-linux-") as tmp:
        work = Path(tmp)
        folder = work / name
        runtime = folder / "runtime"
        runtime.mkdir(parents=True)
        install_application(folder, options.wheel, options.wheel_sha256)
        wheels(
            runtime,
            work,
            options.offline,
            server=True,
            platform=machine + "-manylinux_2_28",
            python=version,
        )
        source(HERE / "start.py", runtime / "start.py")
        for entry in ("portable_inventory.py", "check_server.py"):
            source(ROOT / "scripts" / entry, runtime / entry)
        for lang in ("README.md", "README.zh-CN.md"):
            source(HERE / lang, folder / lang)
        (folder / "shiwen").write_bytes(LAUNCH.replace("@PYTHON@", version).encode("utf-8"))
        spec = target_info(machine, version)
        (runtime / "target.json").write_bytes(json.dumps(spec).encode("ascii"))
        (folder / "SHA256SUMS").write_bytes(manifest(folder))
        verify(folder, machine, version)
        archive(folder, output, name)
    print(output.name, digest(output))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", required=True, type=Path)
    parser.add_argument("--wheel-sha256")
    parser.add_argument("--arch", choices=tuple(MACHINES), required=True)
    parser.add_argument("--python", choices=VERSIONS, default="3.12")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--offline", action="store_true", help="Use only cached dependencies")
    build(parser.parse_args())


if __name__ == "__main__":
    main()
