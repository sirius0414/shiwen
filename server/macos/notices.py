"""Collect the notices matching the isolated arm64 Python build and its packages."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import re
import shutil
import sqlite3
import sys
import sysconfig
import tarfile
import tempfile
from pathlib import Path

RUNTIME = "3.14.11"
RELEASE = "20261215"
FULL_ARCHIVE = "3a6941beec77f6dae5163b514498f3e802557e9a19c1147d5c8654a327c7c273"
ROOT = Path(__file__).resolve().parents[2]


def _runtime(folder: Path, archive: Path) -> None:
    """The run-only interpreter omits native notices. Read those from the pinned full release."""
    if (
        not sys.flags.isolated
        or sys.prefix == sys.base_prefix
        or sys.platform != "darwin"
        or platform.machine() != "arm64"
        or platform.python_version() != RUNTIME
        or (Path(sys.base_prefix) / "BUILD").read_text().strip() != RELEASE
    ):
        raise ValueError("expected the pinned standalone interpreter")
    if archive.is_symlink() or not archive.is_file():
        raise ValueError("missing runtime archive")
    source = Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"
    shutil.copyfile(source, folder / "PYTHON-LICENSE.txt")
    native = folder / "runtime"
    native.mkdir()
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != FULL_ARCHIVE:
            raise ValueError("runtime archive checksum")
        stream.seek(0)
        found = set()
        valid = False
        with tarfile.open(fileobj=stream, mode="r|zst") as package:
            for member in package:
                if not member.isfile() or not (
                    member.name == "python/PYTHON.json"
                    or re.fullmatch(r"python/licenses/LICENSE\.[\w.-]+\.txt", member.name)
                ):
                    continue
                file = package.extractfile(member)
                if file is None:
                    raise ValueError("runtime metadata")
                if member.name == "python/PYTHON.json":
                    metadata = json.load(file)
                    valid = (
                        metadata["python_version"] == RUNTIME
                        and metadata["target_triple"] == "aarch64-apple-darwin"
                    )
                    continue
                name = Path(member.name).name
                found.add(name)
                (native / name).write_bytes(file.read())
    if not valid or not {"LICENSE.cpython.txt", "LICENSE.openssl-3.txt", "LICENSE.sqlite.txt"} <= found:
        raise ValueError("runtime notices")


def _packages(folder: Path) -> list[str]:
    packages = []
    for dist in sorted(importlib.metadata.distributions(), key=lambda item: item.name.lower()):
        if dist.name.lower() == "shiwen":
            continue
        copied = False
        for item in dist.files or []:
            if not any(part.endswith(".dist-info") for part in item.parts):
                continue
            if not any(
                part.lower().startswith(("license", "copying", "notice", "authors"))
                for part in item.parts
            ):
                continue
            path = Path(dist.locate_file(item))
            if (
                ".." in item.parts
                or item.is_absolute()
                or not path.resolve().is_relative_to(Path(sys.prefix).resolve())
            ):
                raise ValueError("unexpected notice path")
            target = folder / "packages" / str(item)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            copied = True
        if not copied:
            raise ValueError("missing distribution notice")
        packages.append(f"{dist.name} {dist.version}")
    return packages


def collect_notices(bundle: Path, archive: Path, *, collector: bool = False) -> None:
    folder = bundle / "licenses"
    folder.mkdir()
    _runtime(folder, archive)
    lines = ["# 第三方组件 · Third-party notices", ""]
    if not collector:
        shutil.copyfile(bundle / "_internal/shiwen/static/licenses.md", folder / "web.md")
        lines += ["网页许可见 web.md。 See web.md for the web app.", ""]
    lines += [
        "runtime 包含完整 Python 发行版的原生库许可。构建工具和运行依赖的许可位于 packages。",
        "See runtime for the full Python distribution's native notices and packages for build and runtime dependencies.",
        "",
        f"- CPython {RUNTIME} · python-build-standalone {RELEASE}",
        f"- SQLite {sqlite3.sqlite_version} · https://sqlite.org/copyright.html",
        "",
        "## 构建环境与运行依赖 · Build and runtime dependencies",
        "",
        *("- " + name for name in _packages(folder)),
        "",
    ]
    (folder / "README.md").write_text("\n".join(lines), encoding="utf-8")


def add_to_collector(bundle: Path, archive: Path) -> None:
    if bundle.is_symlink() or not (bundle / "shiwen-client").is_file():
        raise ValueError("collector missing")
    for name in ("licenses", "SHIWEN-LICENSE.txt"):
        if (bundle / name).exists() or (bundle / name).is_symlink():
            raise ValueError("use a newly built collector")
    with tempfile.TemporaryDirectory(dir=bundle.parent) as temp:
        root = Path(temp)
        collect_notices(root, archive, collector=True)
        shutil.copyfile(ROOT / "LICENSE", root / "SHIWEN-LICENSE.txt")
        for source in root.iterdir():
            source.rename(bundle / source.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--collector", type=Path, required=True, help="采集器目录 · Collector directory"
    )
    parser.add_argument(
        "--runtime", type=Path, required=True, help="完整运行时归档 · Full runtime archive"
    )
    args = parser.parse_args()
    try:
        add_to_collector(args.collector, args.runtime)
    except (OSError, ValueError, tarfile.TarError) as exc:
        raise SystemExit(f"许可收集失败。 Notice collection failed ({type(exc).__name__}).") from None
