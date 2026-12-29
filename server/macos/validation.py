"""Inspect the unpacked build before delivery. Only use archives built from trusted code."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

from integrity import inventory
from PyInstaller.archive.readers import CArchiveReader


def _native(path: Path, env: dict[str, str]) -> None:
    def read(*args: str) -> str:
        return subprocess.check_output(
            [*args, str(path)], env=env, stderr=subprocess.DEVNULL, timeout=20, text=True
        )

    if read("lipo", "-archs").strip() != "arm64":
        raise ValueError("architecture mismatch")
    versions = re.findall(r"minos\s+([0-9.]+)", read("otool", "-l"))
    if len(versions) != 1 or tuple(map(int, versions[0].split("."))) > (11, 0, 0):
        raise ValueError("unexpected macOS requirement")
    for line in read("otool", "-L").splitlines()[1:]:
        dep = line.strip().split(" (compatibility")[0]
        if not dep.startswith(
            ("@rpath/", "@loader_path/", "@executable_path/", "/usr/lib/", "/System/Library/")
        ):
            raise ValueError("external library dependency")
    read("codesign", "--verify", "--strict")


def _markers(root: Path) -> set[bytes]:
    project = Path(__file__).resolve().parents[2]
    paths = {project, root, Path(sys.prefix), Path(sys.base_prefix)}
    if root.parent.parent.name.startswith("shiwen-freeze-"):
        paths.add(root.parent.parent)
    if len(project.parts) > 3 and project.parts[1] == "Users":
        paths.add(Path(*project.parts[:3]))
    return {
        str(path).encode(encoding).lower()
        for candidate in paths
        for path in (candidate, candidate.resolve())
        for encoding in ("utf-8", "utf-16le", "utf-16be")
    }


def validate(bundle: Path, env: dict[str, str], project_files: set[str]) -> tuple[int, int]:
    """Check nested archives, native images, local paths and client separation."""
    markers = _markers(bundle)
    native = 0

    def inspect(name: str, value: bytes) -> None:
        name_raw = os.fsencode(name).lower()
        content = value.lower()
        if any(marker in name_raw or marker in content for marker in markers):
            raise ValueError("local path")

    files, links = inventory(bundle)
    for name, target in links.items():
        inspect(name, os.fsencode(target))
    for name, path in files.items():
        body = path.read_bytes()
        inspect(name, body)
        if body[:4] in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe") or path.suffix in (".so", ".dylib"):
            _native(path, env)
            native += 1
        if path.suffix == ".zip":
            with zipfile.ZipFile(path) as nested:
                for item in nested.infolist():
                    inspect(item.filename, nested.read(item))
    packaged = CArchiveReader(str(bundle / "shiwen"))
    modules = set()
    for name, info in packaged.toc.items():
        if info[-1] == "z":
            pyz = packaged.open_embedded_archive(name)
            for module in pyz.toc:
                modules.add(module)
                inspect(module, pyz.extract(module, raw=True) or b"")
        else:
            inspect(name, packaged.extract(name) or b"")
    required = {
        "keyring.backends.macOS",
        "check_server",
        "tzdata.zoneinfo.Asia",
        "httpx",
        "uvicorn",
        "fsrs",
        "certifi",
        "cryptography",
        "fastapi",
        "jwt",
        "argon2",
    }
    for name in project_files:
        if name.endswith(".py"):
            required.add(name.removesuffix(".py").removesuffix("/__init__").replace("/", "."))
        elif "_internal/" + name not in files:
            raise ValueError("missing application resource")
    forbidden = ("shiwen.client", "mcp", "numpy", "onnxruntime", "tokenizers")
    if not required <= modules or any(
        name == part or name.startswith(part + ".") for name in modules for part in forbidden
    ):
        raise ValueError("unexpected module set")
    expected = {
        "_internal/libpython3.14.dylib",
        "_internal/tzdata/zoneinfo/Asia/Shanghai",
        "_internal/certifi/cacert.pem",
    }
    if not native or not expected <= files.keys():
        raise ValueError("missing native runtime")
    return native, len(modules)
