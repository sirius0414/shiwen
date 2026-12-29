"""Shared build tools for the Windows x64 server and desktop client."""

from __future__ import annotations

import re
import struct
import subprocess
import urllib.request
import zipfile
from pathlib import Path

from portable_inventory import digest, files, require

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
# https://www.python.org/downloads/release/python-31411/
PYTHON = "python-3.14.11-embed-amd64.zip"
URL = "https://www.python.org/ftp/python/3.14.11/" + PYTHON
CHECKSUM = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
SEARCH_PATH = b"python314.zip\n.\npackages\npackages\\win32\npackages\\win32\\lib\n"
SERVER_SEARCH_PATH = b"python314.zip\n.\npackages\n"


def x64(path: Path) -> None:
    with path.open("rb") as stream:
        header = stream.read(64)
        require(len(header) == 64 and header[:2] == b"MZ", "Invalid PE header")
        stream.seek(struct.unpack_from("<I", header, 60)[0])
        require(stream.read(6) == b"PE\0\0\x64\x86", "Wrong target architecture")


def runtime(folder: Path, archive: Path | None, work: Path, *, server: bool) -> None:
    if archive is None:
        archive = work / PYTHON
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(URL, timeout=90) as reply:
            require(reply.geturl() == URL, "Unexpected Python download location")
            content = reply.read(16 * 1024 * 1024 + 1)
            require(len(content) <= 16 * 1024 * 1024, "Unexpected Python archive size")
            archive.write_bytes(content)
    require(digest(archive) == CHECKSUM, "Wrong CPython archive or SHA-256 checksum")
    with zipfile.ZipFile(archive) as zipped:
        for item in zipped.infolist():
            name = item.filename
            require(re.fullmatch(r"[\w.-]+", name) and name not in (".", ".."), "Invalid archive entry")
            if name in {"python.exe", "pythonw.exe", "python.cat", "python314._pth"}:
                continue
            with (folder / name).open("xb") as destination:
                destination.write(zipped.read(item))
    (folder / "python314._pth").write_bytes(SERVER_SEARCH_PATH if server else SEARCH_PATH)


def launcher(target: Path, work: Path, *, server: bool) -> None:
    subprocess.run(
        [
            "zig",
            "cc",
            "-target",
            "x86_64-windows-gnu",
            "-std=c17",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-municode",
            "-s",
            *(["-DSHIWEN_SERVER"] if server else []),
            HERE / "windows_launcher.c",
            "-o",
            target,
        ],
        cwd=work,
        check=True,
    )


def archive(folder: Path, path: Path, *, root: str) -> None:
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as package:
        for name, item in [*files(folder), ("SHA256SUMS", folder / "SHA256SUMS")]:
            entry = zipfile.ZipInfo(root + "/" + name)
            entry.external_attr = 0o100644 << 16
            package.writestr(entry, item.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(path) as package:
        require(package.testzip() is None, "Damaged package")
    print("SHA-256", digest(path))
