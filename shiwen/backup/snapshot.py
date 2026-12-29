"""Logical snapshots. Only the application's fixed set of columns ever crosses hosts."""

from __future__ import annotations

import hashlib
import io
import math
import os
import re
import sqlite3
import stat
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import BinaryIO

from .codec import BackupError, Writer, encode, records
from .tables import (
    BOUNDARY_TABLES,
    EXCLUSION_TABLES,
    FORMAT_TABLES,
    GUIDANCE_TABLES,
    LEGACY_TABLES,
    METADATA_TABLES,
    MIRROR_TABLES,
    RELATION_TABLES,
    SPLIT_TABLES,
    TABLES,
    TOPIC_TABLES,
    assert_empty,
    finish_restore,
    validate_relations,
    validate_schema,
)

_BLOCK_BYTES = 512 * 1024
_MAX_ROWS = 1024
_SPLIT_LIMIT = 3
_STORAGE_ERRORS = frozenset(
    (
        sqlite3.SQLITE_FULL,
        sqlite3.SQLITE_IOERR,
        sqlite3.SQLITE_CANTOPEN,
        sqlite3.SQLITE_READONLY,
        sqlite3.SQLITE_PERM,
        sqlite3.SQLITE_NOLFS,
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
        sqlite3.SQLITE_AUTH,
    )
)
_SHAPE = [[table.name, list(table.columns)] for table in TABLES]
_LAYOUTS = tuple(
    ([[table.name, list(table.columns)] for table in tables], tables)
    for tables in (
        TABLES,
        BOUNDARY_TABLES,
        METADATA_TABLES,
        EXCLUSION_TABLES,
        GUIDANCE_TABLES,
        MIRROR_TABLES,
        RELATION_TABLES,
        SPLIT_TABLES,
        FORMAT_TABLES,
        TOPIC_TABLES,
        LEGACY_TABLES,
    )
)


def sqlite_failure(error: sqlite3.Error) -> str:
    """Use the low byte of extended SQLite result codes, never driver text."""
    code = getattr(error, "sqlite_errorcode", None)
    if isinstance(code, int) and (code & 0xFF) in _STORAGE_ERRORS:
        return "backup_io"
    return "backup_data"


class InterruptedBackup(Exception):
    """Cooperative stop. A partial archive must never reach the publish step."""


Stop = Callable[[], bool] | None


def checkpoint(stopping: Stop) -> None:
    if stopping and stopping():
        raise InterruptedBackup


def check_destination(directory: Path) -> None:
    if directory.is_symlink() or not directory.is_dir():
        raise BackupError("backup_io")
    if os.name == "posix":
        info = directory.stat(follow_symlinks=False)
        if info.st_uid != os.geteuid() or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise BackupError("backup_io")


@contextmanager
def transaction(db: sqlite3.Connection, *, write: bool = False) -> Iterator[None]:
    if db.in_transaction:
        raise BackupError("backup_transaction")
    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _check(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise BackupError("backup_relations")
    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise BackupError("backup_data")
    validate_relations(db)


def _block(writer: Writer, table_id: int, values: list[bytes]) -> None:
    writer.write(b"R", b"[" + encode(table_id) + b",[" + b",".join(values) + b"]]")


def _write(db: sqlite3.Connection, writer: Writer, now: int, owner: str, stopping: Stop = None) -> dict:
    with transaction(db):
        checkpoint(stopping)
        validate_schema(db)
        if stopping:
            db.set_progress_handler(lambda: int(stopping()), 10_000)
        try:
            _check(db)
        except sqlite3.Error:
            checkpoint(stopping)
            raise
        finally:
            if stopping:
                db.set_progress_handler(None, 0)
        checkpoint(stopping)
        writer.write(b"H", encode([now, owner, _SHAPE, _SPLIT_LIMIT]))
        counts = {}
        for i, table in enumerate(TABLES):
            count = size = 0
            block = []
            for row in table.rows(db):
                checkpoint(stopping)
                item = encode(list(row))
                if block and (size + len(item) > _BLOCK_BYTES or len(block) >= _MAX_ROWS):
                    _block(writer, i, block)
                    block.clear()
                    size = 0
                block.append(item)
                size += len(item)
                count += 1
            if block:
                _block(writer, i, block)
            counts[table.name] = count
        writer.write(b"E", encode(list(counts.values())))
    return {"created_at": now, "owner": owner, "counts": counts}


def _valid_cell(value: object) -> bool:
    return (
        value is None
        or isinstance(value, str)
        or (type(value) is int and -(2**63) <= value < 2**63)
        or (type(value) is float and math.isfinite(value))
    )


def _consume(
    stream: BinaryIO, phrase: str, db: sqlite3.Connection | None, stopping: Stop = None
) -> dict:
    checkpoint(stopping)
    frames = records(stream, phrase)
    _, metadata = next(frames)
    if len(metadata) == 3:
        # Earlier archives never described version 3, even with all current columns.
        tables = next((tables for shape, tables in _LAYOUTS if shape == metadata[2]), None)
        if tables is None:
            raise BackupError("backup_format")
        split_limit = 2
    elif (
        len(metadata) == 4
        and type(metadata[3]) is int
        and metadata[3] == _SPLIT_LIMIT
        and metadata[2] == _SHAPE
    ):
        tables = TABLES
        split_limit = _SPLIT_LIMIT
    else:
        raise BackupError("backup_format")
    created_at, owner = metadata[:2]
    if type(created_at) is not int or not 0 <= created_at < 2**63:
        raise BackupError("backup_invalid")
    if not isinstance(owner, str) or (owner and not re.fullmatch("[0-9a-f]{24}", owner)):
        raise BackupError("backup_invalid")
    counts = {t.name: 0 for t in tables}
    previous_index = 0
    for kind, value in frames:
        checkpoint(stopping)
        if kind == b"E":
            if any(type(n) is not int for n in value) or value != list(counts.values()):
                raise BackupError("backup_counts")
            return {"created_at": created_at, "owner": owner, "counts": counts}
        if len(value) != 2:
            raise BackupError("backup_invalid")
        i, rows = value
        if type(i) is not int or not previous_index <= i < len(tables):
            raise BackupError("backup_format")
        previous_index = i
        table = tables[i]
        if not isinstance(rows, list) or not 0 < len(rows) <= _MAX_ROWS:
            raise BackupError("backup_invalid")
        for row in rows:
            if (
                not isinstance(row, list)
                or len(row) != len(table.columns)
                or not all(map(_valid_cell, row))
            ):
                raise BackupError("backup_data")
        table.check_links(rows, split_limit=split_limit)
        if db is not None:
            table.insert(db, rows)
        counts[table.name] += len(rows)
    raise BackupError("backup_invalid")


class _Observed(io.BufferedReader):
    """Digest exactly the bytes consumed by the authenticated reader."""

    def __init__(self, path: Path):
        super().__init__(io.FileIO(path, "rb"))
        self.checksum = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        data = super().read(size)
        self.checksum.update(data)
        return data


def inspect_archive(
    path: Path,
    passphrase: str,
    db: sqlite3.Connection | None = None,
    *,
    stopping: Stop = None,
    checked: Callable[[bytes], None] | None = None,
) -> dict:
    try:
        if path.is_symlink() or not path.is_file():
            raise BackupError("backup_io")
        if checked is not None:
            with _Observed(path) as observed:
                result = _consume(observed, passphrase, db, stopping)
                checked(observed.checksum.digest())
                return result
        with path.open("rb") as stream:
            return _consume(stream, passphrase, db, stopping)
    except OSError:
        raise BackupError("backup_io") from None
    except sqlite3.Error as exc:
        raise BackupError(sqlite_failure(exc)) from None
    except UnicodeError:
        raise BackupError("backup_data") from None


@contextmanager
def stage(
    db: sqlite3.Connection,
    output: Path,
    phrase: str,
    now: int,
    owner: str,
    stopping: Stop = None,
    checked: Callable[[bytes], None] | None = None,
) -> Iterator[tuple[Path, dict]]:
    """Read one SQLite snapshot, then re-open the encrypted output before publication."""
    temporary = None
    try:
        if output.exists() or output.is_symlink():
            raise BackupError("backup_exists")
        check_destination(output.parent)
        checkpoint(stopping)
        with tempfile.NamedTemporaryFile(mode="wb", dir=output.parent, delete=False) as stream:
            temporary = Path(stream.name)
            expected = _write(db, Writer(stream, phrase), now, owner, stopping)
            stream.flush()
            os.fsync(stream.fileno())
        if inspect_archive(temporary, phrase, stopping=stopping, checked=checked) != expected:
            raise BackupError("backup_counts")
        yield temporary, expected
    except FileExistsError:
        raise BackupError("backup_exists") from None
    except OSError:
        raise BackupError("backup_io") from None
    except sqlite3.Error as exc:
        raise BackupError(sqlite_failure(exc)) from None
    finally:
        if temporary:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                raise BackupError("backup_io") from None


def publish(temporary: Path, output: Path) -> None:
    """Publish the already synced file with no race-prone overwrite check."""
    if os.name == "nt":
        os.rename(temporary, output)
    else:
        os.link(temporary, output)
        directory = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def create_backup(
    db: sqlite3.Connection, path: Path, passphrase: str, *, now: int | None = None
) -> dict:
    now = int(time.time()) if now is None else now
    with stage(db, Path(path), passphrase, now, "") as (temporary, metadata):
        publish(temporary, Path(path))
        return metadata


def restore_backup(
    db: sqlite3.Connection, path: Path, passphrase: str, *, now: int | None = None
) -> dict:
    """Roll back the entire replay on any authentication, schema or integrity failure."""
    now = int(time.time()) if now is None else now
    try:
        with transaction(db, write=True):
            validate_schema(db)
            assert_empty(db)
            db.execute("PRAGMA defer_foreign_keys=ON")
            metadata = inspect_archive(Path(path), passphrase, db)
            _check(db)
            for table in TABLES:
                actual = db.execute(f"SELECT COUNT(*) FROM {table.name}").fetchone()[0]
                if actual != metadata["counts"].get(table.name, 0):
                    raise BackupError("backup_counts")
            finish_restore(db, now)
            _check(db)
            return metadata
    except sqlite3.Error as exc:
        raise BackupError(sqlite_failure(exc)) from None
    except (ValueError, TypeError, OverflowError):
        raise BackupError("backup_data") from None


@contextmanager
def _rehearsal(directory: Path | None) -> Iterator[sqlite3.Connection]:
    if directory is None:
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
            yield db
        return

    # Spilling an unencrypted library to disk always requires a deliberate choice.
    try:
        directory = directory.expanduser()
        check_destination(directory)
        if os.name == "posix" and directory.lstat().st_mode & 0o077:
            raise BackupError("backup_private_directory")
        parent = directory.resolve(strict=True)
        with tempfile.TemporaryDirectory(prefix=".shiwen-verify-", dir=parent) as folder:
            store = Path(folder) / "rehearsal.db"
            os.close(os.open(store, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            with closing(sqlite3.connect(store, isolation_level=None)) as db:
                db.execute("PRAGMA cache_size=-8192")
                yield db
    except (OSError, sqlite3.Error):
        raise BackupError("backup_scratch") from None


def verify_backup(
    db: sqlite3.Connection | None, path: Path, passphrase: str, *, scratch_dir: Path | None = None
) -> dict:
    """Exercise the real restore path in memory or on an explicitly selected local volume."""
    from ..db import initialize_connection

    try:
        if db is not None:
            validate_schema(db)
        with _rehearsal(scratch_dir) as scratch:
            scratch.row_factory = sqlite3.Row
            scratch.execute("PRAGMA temp_store=MEMORY")
            initialize_connection(scratch)
            return restore_backup(scratch, path, passphrase)
    except sqlite3.Error as exc:
        raise BackupError(sqlite_failure(exc)) from None
