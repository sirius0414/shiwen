"""Bounded, in-memory access to conversation JSON members of a selected ZIP."""

from __future__ import annotations

import os
import re
import stat
import struct
import zipfile
import zlib
from collections.abc import Iterator
from typing import BinaryIO

from .errors import ClientError

MAX_ARCHIVE = 2 * 1024**3
_MAX_ENTRIES = 20_000
_MAX_DIRECTORY = 8 * 1024**2
_END = struct.Struct("<4s4H2IH")
_NAME = re.compile(r"conversations(?:[-_.]?([0-9]{1,9}))?\.json", re.ASCII | re.IGNORECASE)


def _directory(stream: BinaryIO) -> tuple[int, int]:
    # Bound the directory before ZipFile loads it into memory. Support regular
    # single-disk ZIPs only, including an optional comment.
    size = stream.seek(0, os.SEEK_END)
    if size > MAX_ARCHIVE:
        raise ClientError("snapshot_size")
    if size < _END.size:
        raise ValueError
    start = size - _END.size
    stream.seek(start)
    tail = stream.read(_END.size)
    if not tail.startswith(b"PK\x05\x06") or tail[-2:] != b"\0\0":
        start = max(0, start - 65535)
        stream.seek(start)
        tail = stream.read(size - start)
    end = tail.rfind(b"PK\x05\x06")
    if end < 0 or end + _END.size > len(tail):
        raise ValueError
    _, disk, origin, count, total, length, offset, comment = _END.unpack_from(tail, end)
    if (
        disk
        or origin
        or count != total
        or not total
        or offset + length != start + end
        or end + _END.size + comment != len(tail)
    ):
        raise ValueError
    if length > _MAX_DIRECTORY or total > _MAX_ENTRIES:
        raise ClientError("snapshot_size")
    if length < total * 46:
        raise ValueError
    stream.seek(start + end - 20)
    if stream.read(4) == b"PK\x06\x07":
        # Never allow a ZIP64 locator to override the checked offsets.
        raise ValueError
    return offset, total


def _members(archive: zipfile.ZipFile, limit: int) -> list[zipfile.ZipInfo]:
    selected: dict[int, zipfile.ZipInfo] = {}
    directory = None
    expanded = compressed = 0
    for entry in archive.infolist():
        name = entry.orig_filename
        if name != entry.filename or "\\" in name or ":" in name or any(ord(c) < 32 for c in name):
            raise ValueError
        parts = name.removesuffix("/").split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise ValueError
        match = _NAME.fullmatch(parts[-1])
        if not match:
            continue
        mode = entry.external_attr >> 16
        if (
            len(parts) > 2
            or entry.is_dir()
            or entry.external_attr & 0x10
            or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
            or entry.flag_bits & ~(0x800 | 0x08 | 0x06)
            or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
        ):
            raise ValueError
        index = int(match[1]) if match[1] is not None else -1
        parent = parts[:-1]
        if index in selected or (directory is not None and parent != directory):
            raise ValueError
        directory = parent
        expanded += entry.file_size
        compressed += entry.compress_size
        if expanded > limit or compressed > limit + 1024**2:
            raise ClientError("snapshot_size")
        selected[index] = entry
    # An unnumbered export and its numbered parts are mutually exclusive.
    # Do not guess how to join incomplete or overlapping families.
    if not selected:
        raise ValueError
    if -1 in selected:
        if len(selected) != 1:
            raise ValueError
    elif min(selected) not in (0, 1) or max(selected) - min(selected) + 1 != len(selected):
        raise ValueError
    return [selected[i] for i in sorted(selected)]


def documents(stream: BinaryIO, limit: int) -> Iterator[tuple[str, bytes, bool]]:
    """Yield name, checked bytes and whether this is the only conversation member."""
    try:
        offset, count = _directory(stream)
        with zipfile.ZipFile(stream) as archive:
            if archive.start_dir != offset or len(archive.infolist()) != count:
                raise ValueError
            remaining = limit
            parts = _members(archive, limit)
            for member in parts:
                with archive.open(member) as entry:
                    body = entry.read(remaining + 1)
                if len(body) > remaining:
                    raise ClientError("snapshot_size")
                if len(body) != member.file_size:
                    raise ValueError
                remaining -= len(body)
                yield member.filename, body, len(parts) == 1
                del body
    except (EOFError, OSError, RuntimeError, ValueError, struct.error, zipfile.BadZipFile, zlib.error):
        raise ClientError("invalid_snapshot") from None
