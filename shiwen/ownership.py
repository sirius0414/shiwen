"""Coordinate local server startup and restore without locking the SQLite database."""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .db import Problem


def _regular(info: os.stat_result) -> bool:
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _lock(fd: int, acquire: bool) -> None:
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK if acquire else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB if acquire else fcntl.LOCK_UN)


@contextmanager
def exclusive(path: Path, *, creating: bool = False) -> Iterator[None]:
    """Hold a content-free companion file. Never unlink a lock still in use by a peer."""
    path = path.expanduser()
    if creating:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        original = path.lstat()
    except FileNotFoundError:
        if not creating:
            raise Problem("storage_unavailable", 503) from None
    else:
        if not _regular(original):
            raise Problem("unsafe_path")
        if not creating and not original.st_size:
            raise Problem("storage_unavailable", 503)
    lock = path.with_name(path.name + ".shiwen-lock")
    try:
        existing = lock.lstat()
    except FileNotFoundError:
        pass
    else:
        if not _regular(existing) or existing.st_size:
            raise Problem("unsafe_path")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(lock, flags, 0o600)
    try:
        actual = os.fstat(fd)
        if not _regular(actual) or actual.st_size or not os.path.samestat(actual, lock.lstat()):
            raise Problem("unsafe_path")
        try:
            _lock(fd, True)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EDEADLK):
                raise Problem("library_busy", 409) from None
            raise
        try:
            yield
        finally:
            _lock(fd, False)
    finally:
        os.close(fd)
