"""Keep pytest scratch data private to one checkout and one test run."""

from __future__ import annotations

import os
import re
import secrets
import shutil
import signal
import stat
import tempfile
import threading
import warnings
from contextlib import ExitStack
from pathlib import Path
from typing import BinaryIO

import pytest

ROOT = Path(__file__).resolve().parent / ".shiwen-pytest"


def _private_directory(path: Path) -> os.stat_result:
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or (os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077))
    ):
        raise pytest.UsageError("Unsafe test directory / 测试目录不安全")
    return info


def _lock(file: BinaryIO) -> None:
    # The OS drops this lock even if the test process is killed.
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _stamp(run: Path) -> bytes:
    info = _private_directory(run)
    return f"shiwen-pytest-v1 {run.name} {info.st_dev} {info.st_ino}\n".encode()


def _remove(run: Path, lock: BinaryIO) -> None:
    # Keep the lock outside the tree so Windows can remove the tree while locked.
    marker = run.with_suffix(".lock")
    try:
        with lock:
            lock.seek(0)
            if not os.path.samestat(marker.lstat(), os.fstat(lock.fileno())):
                return
            if lock.read(256) != _stamp(run):
                return
            shutil.rmtree(run)
        marker.unlink(missing_ok=True)
    except FileNotFoundError:
        pass
    except (OSError, pytest.UsageError):
        warnings.warn("Test cleanup deferred / 测试目录将在下次运行时重试清理", stacklevel=2)


def _recover() -> None:
    for run in ROOT.glob("run-*"):
        if not re.fullmatch(r"run-[0-9a-f]{24}", run.name):
            continue
        marker = run.with_suffix(".lock")
        try:
            _private_directory(run)
            info = marker.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                continue
            with marker.open("r+b") as lock:
                _lock(lock)
                _remove(run, lock)
        except (FileNotFoundError, BlockingIOError, PermissionError, pytest.UsageError):
            # A concurrent run owns it, it just finished, or ownership is unknown.
            continue


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Choose a fresh basetemp before pytest initializes its temporary path factory."""
    if config.option.basetemp is not None:
        return

    ROOT.mkdir(mode=0o700, exist_ok=True)
    _private_directory(ROOT)
    _recover()

    cleanup = ExitStack()
    config.add_cleanup(cleanup.close)
    run = ROOT / f"run-{secrets.token_hex(12)}"
    lock = cleanup.enter_context(run.with_suffix(".lock").open("x+b"))
    _lock(lock)
    run.mkdir(mode=0o700)
    lock.write(_stamp(run))
    lock.flush()
    cleanup.callback(_remove, run, lock)

    # pytest clears basetemp on first use. Never pass it an existing workspace.
    config.option.basetemp = str(run / "pytest")
    temp = run / "tmp"
    temp.mkdir(mode=0o700)
    patch = cleanup.enter_context(pytest.MonkeyPatch.context())
    for key in ("TMPDIR", "TEMP", "TMP"):
        patch.setenv(key, str(temp))
    patch.setattr(tempfile, "tempdir", str(temp))

    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
            if sig is not None and signal.getsignal(sig) == signal.SIG_DFL:
                signal.signal(sig, signal.default_int_handler)
                cleanup.callback(signal.signal, sig, signal.SIG_DFL)
