"""Short-lived receipts for byte-identical, previously checked scheduled archives."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import stat
import threading
from collections import OrderedDict
from pathlib import Path

from .snapshot import Stop, checkpoint, inspect_archive

# Recheck every byte, even when timestamps and file size have not changed. Never
# reuse a receipt across process restarts, passphrase changes or backup series.
_KEY = secrets.token_bytes(32)
_RECEIPTS: OrderedDict[tuple[bytes, str], bytes] = OrderedDict()
_LOCK = threading.Lock()
_LIMIT = 512


def identity(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _digest(path: Path, stopping: Stop) -> bytes:
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            checkpoint(stopping)
            checksum.update(block)
    return checksum.digest()


class Receipts:
    def __init__(self, owner: str, phrase: str):
        self.owner = owner
        self._binding = hmac.digest(_KEY, owner.encode("ascii") + phrase.encode("utf-8"), "sha256")

    def remember(self, path: Path, checksum: bytes) -> None:
        key = self._binding, path.name
        with _LOCK:
            _RECEIPTS[key] = checksum
            _RECEIPTS.move_to_end(key)
            if len(_RECEIPTS) > _LIMIT:
                _RECEIPTS.popitem(last=False)

    def verified(
        self,
        path: Path,
        phrase: str,
        timestamp: int,
        *,
        retained: bool,
        stopping: Stop,
    ) -> bool:
        # A file about to be removed always gets a full authenticated decode.
        if retained:
            with _LOCK:
                prior = _RECEIPTS.get((self._binding, path.name))
            if prior is not None:
                return prior == _digest(path, stopping)
        checksums: list[bytes] = []
        metadata = inspect_archive(path, phrase, stopping=stopping, checked=checksums.append)
        if metadata["owner"] != self.owner or metadata["created_at"] != timestamp:
            return False
        if retained:
            self.remember(path, checksums[0])
        return True


def unchanged(path: Path, expected: tuple[int, ...]) -> bool:
    current = path.stat(follow_symlinks=False)
    return stat.S_ISREG(current.st_mode) and identity(current) == expected
