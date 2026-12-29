"""Check the files of the unpacked server without following links outside its directory."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import unicodedata
from pathlib import Path

CHECKSUMS = "SHA256SUMS"
LINKS = "SYMLINKS.json"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(root: Path) -> tuple[dict[str, Path], dict[str, str]]:
    root = root.resolve(strict=True)
    files: dict[str, Path] = {}
    links: dict[str, str] = {}
    names: set[str] = set()
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        canonical = unicodedata.normalize("NFC", name).casefold()
        if not name.isprintable() or "\\" in name or canonical in names:
            raise ValueError("unexpected filename")
        names.add(canonical)
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            target = os.readlink(path)
            # Reject escaping link text before any attempt to resolve the target.
            if (
                os.path.isabs(target)
                or ".." in Path(target).parts
                or not target.isprintable()
                or "\\" in target
            ):
                raise ValueError("unsafe link")
            links[name] = target
        elif stat.S_ISREG(mode):
            if name != CHECKSUMS and path.name != ".DS_Store":
                files[name] = path
        elif not stat.S_ISDIR(mode):
            raise ValueError("unexpected file type")
    if any(not (root / name).exists() for name in links):
        raise ValueError("broken link")
    return files, links


def manifest(root: Path) -> None:
    _, links = inventory(root)
    with (root / LINKS).open("x", encoding="utf-8") as index:
        index.write(json.dumps(links, indent=2, sort_keys=True) + "\n")
    files, _ = inventory(root)
    with (root / CHECKSUMS).open("x", encoding="utf-8") as listing:
        for name, path in files.items():
            listing.write(f"{digest(path)}  {name}\n")


def verify(root: Path) -> None:
    files, links = inventory(root)
    path = root / CHECKSUMS
    if not stat.S_ISREG(path.lstat().st_mode) or path.stat().st_size > 2_097_152:
        raise ValueError("missing manifest")
    expected = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch("([a-f0-9]{64})  (.+)", line)
        if not match or match[2] in expected:
            raise ValueError("invalid manifest")
        expected[match[2]] = match[1]
    # Compare names before reading bodies, so unrelated files are never hashed.
    required = {
        "shiwen",
        LINKS,
        "Demo.command",
        "SHIWEN-LICENSE.txt",
        "WHEEL-SHA256",
        "_internal/shiwen/static/index.html",
    }
    if files.keys() != expected.keys() or not required <= files.keys():
        raise ValueError("file list changed")
    if any(digest(path) != expected[name] for name, path in files.items()):
        raise ValueError("file changed")
    if json.loads(files[LINKS].read_text(encoding="utf-8")) != links:
        raise ValueError("link changed")
    if not all(os.access(files[name], os.X_OK) for name in ("shiwen", "Demo.command")):
        raise ValueError("missing executable permission")
