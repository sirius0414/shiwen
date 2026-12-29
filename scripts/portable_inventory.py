"""Hash a portable application tree without following symbolic links or junctions."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path, PurePosixPath


def require(valid: object, error: str) -> None:
    if not valid:
        raise ValueError(error)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def regular(path: Path) -> os.stat_result:
    info = path.lstat()
    require(
        not stat.S_ISLNK(info.st_mode)
        and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
        "Unexpected link",
    )
    return info


def walk(folder: Path):
    for item in folder.iterdir():
        info = regular(item)
        if stat.S_ISDIR(info.st_mode):
            yield from walk(item)
        else:
            require(stat.S_ISREG(info.st_mode), "Unexpected file")
            yield item


def files(folder: Path):
    names = set()
    require(stat.S_ISDIR(regular(folder).st_mode), "Expected a portable directory")
    for item in sorted(walk(folder), key=lambda p: p.relative_to(folder).as_posix()):
        name = item.relative_to(folder).as_posix()
        require(name.casefold() not in names, "Duplicate filename")
        names.add(name.casefold())
        require(
            not any(c in name for c in "\r\n:\\") and ".." not in PurePosixPath(name).parts,
            "Invalid file name",
        )
        if name != "SHA256SUMS":
            yield name, item


def manifest(folder: Path) -> bytes:
    return "".join(f"{digest(item)}  {name}\n" for name, item in files(folder)).encode("utf-8")


def verify_manifest(folder: Path) -> None:
    # Compare names before hashing. A misplaced user file must never be opened.
    members = list(files(folder))
    index = folder / "SHA256SUMS"
    require(0 < index.stat().st_size <= 4_194_304, "Invalid content manifest")
    lines = index.read_text(encoding="utf-8").splitlines()
    require(len(lines) == len(members), "Unexpected contents")
    for line, (name, _) in zip(lines, members, strict=True):
        require(line[64:] == "  " + name, "Invalid content manifest")
    for line, (_, path) in zip(lines, members, strict=True):
        require(line[:64] == digest(path), "Invalid file hash")
