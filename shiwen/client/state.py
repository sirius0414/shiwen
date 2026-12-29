"""Encrypted device state and one outstanding upload per source."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, Self
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from keyring.errors import KeyringError

from ..vault import secure_backend
from .errors import ClientError
from .transport import server_origin


class Vault(Protocol):
    def set_password(self, service: str, username: str, password: str) -> None: ...
    def get_password(self, service: str, username: str) -> str | None: ...
    def delete_password(self, service: str, username: str) -> None: ...


def native_vault() -> Vault:
    try:
        if sys.platform in {"darwin", "win32"}:
            return secure_backend()
    except (ImportError, RuntimeError, KeyringError, OSError, ValueError):
        raise ClientError("vault_unavailable") from None
    raise ClientError("platform_unavailable")


def default_folder() -> Path:
    if sys.platform == "win32":
        return (
            Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
            / "Shiwen"
            / "Device"
        )
    return Path.home() / "Library" / "Application Support" / "Shiwen" / "Device"


@dataclass(frozen=True, slots=True)
class Connection:
    server: str = field(repr=False)
    device_id: str
    token: str = field(repr=False)


def _file(folder: Path, *, create: bool) -> Path:
    if create:
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = folder / "client.sqlite3"
    if not create and not path.is_file():
        raise ClientError("not_paired")
    sidecars = (path.with_name(path.name + suffix) for suffix in ("-journal", "-wal", "-shm"))
    for entry in (folder, path, *sidecars):
        try:
            info = entry.lstat()
        except FileNotFoundError:
            continue
        regular = (
            stat.S_ISDIR(info.st_mode)
            if entry == folder
            else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        )
        if not regular or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ClientError("unsafe_folder")
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ClientError("unsafe_folder")
    if create and not path.exists():
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
    return path


def _database(folder: Path, *, create: bool, readonly: bool = False) -> sqlite3.Connection:
    file = _file(folder, create=create)
    mode = "ro" if readonly else "rw"
    db = sqlite3.connect(
        file.resolve().as_uri() + "?mode=" + mode, uri=True, timeout=2, isolation_level=None
    )
    db.execute("PRAGMA trusted_schema=OFF")
    if readonly:
        db.execute("PRAGMA query_only=ON")
        return db
    db.execute("PRAGMA secure_delete=ON")
    db.execute("PRAGMA synchronous=EXTRA")
    if create:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS encryption(
               id INTEGER PRIMARY KEY CHECK(id=1), key_id TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS entries(
               kind TEXT NOT NULL, name TEXT NOT NULL, ciphertext BLOB NOT NULL,
               PRIMARY KEY(kind,name)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS runtime(
                id INTEGER PRIMARY KEY CHECK(id=1),
                paused INTEGER NOT NULL DEFAULT 0,
                background INTEGER NOT NULL DEFAULT 0,
                last_attempt INTEGER,
                last_success INTEGER,
                next_due INTEGER,
                status TEXT NOT NULL DEFAULT 'idle'
            );
            """
        )
    return db


def _ref(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


def _service(key_id: str) -> str:
    if len(key_id) != 32 or any(c not in "0123456789abcdef" for c in key_id):
        raise ClientError("invalid_state")
    return "Shiwen.device." + key_id


def local_status(folder: Path) -> dict[str, Any]:
    """No network requests, credential access or file creation on startup."""
    empty = {
        "paired": False,
        "paused": False,
        "background": False,
        "last_attempt": None,
        "last_success": None,
        "next_due": None,
        "status": "idle",
        "pending": 0,
    }
    if not (folder / "client.sqlite3").is_file():
        return empty
    with closing(_database(folder, create=False, readonly=True)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            """SELECT paused,background,last_attempt,last_success,next_due,status,
                      (SELECT count(*) FROM entries WHERE kind='pending') AS pending
               FROM runtime WHERE id=1 AND EXISTS (SELECT 1 FROM encryption)"""
        ).fetchone()
        if not row:
            return empty
        progress = {}
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_counts'"
        ).fetchone():
            count, units, batches = db.execute(
                """SELECT count(*),sum(c.units),sum(c.batches) FROM scan_counts c
                   JOIN entries e ON e.kind='scan' AND e.name=c.ref"""
            ).fetchone()
            if count:
                progress = {"in_progress": True, "confirmed_units": units, "confirmed_batches": batches}
        return {
            **dict(row),
            **progress,
            "paired": True,
            "paused": bool(row["paused"]),
            "background": bool(row["background"]),
        }


class DeviceState:
    def __init__(self, db: sqlite3.Connection, key: str, key_id: str):
        self.db = db
        self._seal = Fernet(key)
        self._key_id = key_id

    @classmethod
    def create(cls, folder: Path, link: Connection, *, vault: Vault | None = None) -> DeviceState:
        if not link.device_id or not link.token:
            raise ClientError("invalid_pairing")
        origin = server_origin(link.server)
        vault = vault if vault is not None else native_vault()
        key_id = uuid4().hex
        key = Fernet.generate_key().decode("ascii")
        db = _database(folder, create=True)
        saved = False
        try:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM encryption").fetchone():
                raise ClientError("already_paired")
            try:
                vault.set_password(_service(key_id), "device", key)
                saved = True
                if vault.get_password(_service(key_id), "device") != key:
                    raise ClientError("vault_unavailable")
            except (ImportError, RuntimeError, KeyringError, OSError, ValueError):
                raise ClientError("vault_unavailable") from None
            db.execute("INSERT INTO encryption VALUES (1,?)", (key_id,))
            db.execute("INSERT INTO runtime(id) VALUES(1)")
            state = cls(db, key, key_id)
            state.put("link", "", {"server": origin, "device_id": link.device_id, "token": link.token})
            state.put("control", "", {"background": False, "paused": False})
            db.commit()
            return state
        except BaseException:
            db.close()
            if saved:
                try:
                    vault.delete_password(_service(key_id), "device")
                except (ImportError, RuntimeError, KeyringError, OSError, ValueError):
                    raise ClientError("vault_unavailable") from None
            raise

    @classmethod
    def open(cls, folder: Path, *, vault: Vault | None = None) -> DeviceState:
        db = _database(folder, create=False)
        try:
            entry = db.execute("SELECT key_id FROM encryption WHERE id=1").fetchone()
            if entry is None:
                raise ClientError("not_paired")
            service = _service(entry[0])
            vault = vault if vault is not None else native_vault()
            try:
                key = vault.get_password(service, "device")
            except (ImportError, RuntimeError, KeyringError, OSError, ValueError):
                raise ClientError("vault_unavailable") from None
            if not key:
                raise ClientError("vault_unavailable")
            state = cls(db, key, entry[0])
            state.connection()
            return state
        except BaseException:
            db.close()
            raise

    def connection(self) -> Connection:
        link = self.get("link", "")
        if not link:
            raise ClientError("not_paired")
        return Connection(**link)

    def control(self, *, paused: bool | None = None, background: bool | None = None) -> None:
        with self.transaction():
            self._control(paused, background)

    def _control(self, paused: bool | None, background: bool | None) -> None:
        current = self.get("control", "")
        if current is None:
            raise ClientError("invalid_state")
        for name, value in (("paused", paused), ("background", background)):
            if value is not None:
                if type(value) is not bool:
                    raise ClientError("invalid_request")
                current[name] = value
        self.db.execute(
            "UPDATE runtime SET paused=?,background=? WHERE id=1",
            (current["paused"], current["background"]),
        )
        self.put("control", "", current)

    def unauthorized(self) -> None:
        """Apply a definitive device rejection only to the original pairing generation."""
        with self.transaction():
            self._control(None, False)
            # Clear grants and queued ciphertext without opening any project or pending body.
            # Keep the local integration records so the owner can still remove them.
            self.db.execute(
                """DELETE FROM entries WHERE kind IN
                   ('pending','preview','lookup','review','notice','startup','scan','rotation','refresh')"""
            )
            self.db.execute("DROP TABLE IF EXISTS scan_counts")
            self.db.execute("UPDATE runtime SET status='unauthorized',next_due=NULL WHERE id=1")

    def data_version(self) -> int:
        """Compare within one connection to detect commits from another process."""
        return self.db.execute("PRAGMA data_version").fetchone()[0]

    def check_local(self, *, background: bool) -> None:
        flags = self.get("control", "")
        if not flags:
            raise ClientError("not_paired")
        if flags.get("paused") is not False:
            raise ClientError("paused")
        if background and flags.get("background") is not True:
            raise ClientError("background_denied")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.db.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if not self.db.execute(
                "SELECT 1 FROM encryption WHERE key_id=?", (self._key_id,)
            ).fetchone():
                raise ClientError("not_paired")
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def _decode(self, kind: str, ref: str, data: bytes) -> tuple[str, dict[str, Any]]:
        try:
            stored_kind, name, obj = json.loads(self._seal.decrypt(data))
            if stored_kind != kind or _ref(name) != ref or not isinstance(obj, dict):
                raise ValueError
            return name, obj
        except (InvalidToken, ValueError, TypeError):
            raise ClientError("invalid_state") from None

    def put(self, kind: str, name: str, item: dict[str, Any]) -> None:
        encrypted = self._seal.encrypt(
            json.dumps([kind, name, item], ensure_ascii=False, separators=(",", ":")).encode()
        )
        self.db.execute(
            """INSERT INTO entries VALUES (?,?,?)
               ON CONFLICT(kind,name) DO UPDATE SET ciphertext=excluded.ciphertext""",
            (kind, _ref(name), encrypted),
        )

    def get(self, kind: str, name: str) -> dict[str, Any] | None:
        ref = _ref(name)
        row = self.db.execute(
            "SELECT ciphertext FROM entries WHERE kind=? AND name=?", (kind, ref)
        ).fetchone()
        return self._decode(kind, ref, row[0])[1] if row else None

    def all(self, kind: str) -> Iterator[tuple[str, dict[str, Any]]]:
        # Callers can remove entries during iteration. Snapshot the compact references only.
        refs = self.db.execute("SELECT name FROM entries WHERE kind=?", (kind,)).fetchall()
        for (ref,) in refs:
            row = self.db.execute(
                "SELECT ciphertext FROM entries WHERE kind=? AND name=?", (kind, ref)
            ).fetchone()
            if row:
                yield self._decode(kind, ref, row[0])

    def remove(self, kind: str, name: str) -> None:
        self.db.execute("DELETE FROM entries WHERE kind=? AND name=?", (kind, _ref(name)))

    def write_scan(self, name: str, value: dict[str, Any] | None) -> None:
        """Update the encrypted marker and its non-authoritative UI counters together."""
        if not self.db.in_transaction:
            raise ClientError("invalid_state")
        if value is None:
            self.remove("scan", name)
            if self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_counts'"
            ).fetchone():
                self.db.execute("DELETE FROM scan_counts WHERE ref=?", (_ref(name),))
            return
        self.put("scan", name, value)
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS scan_counts(
               ref TEXT PRIMARY KEY, units INTEGER NOT NULL, batches INTEGER NOT NULL
            ) WITHOUT ROWID"""
        )
        self.db.execute(
            """INSERT INTO scan_counts VALUES(?,?,?) ON CONFLICT(ref) DO UPDATE SET
               units=excluded.units, batches=excluded.batches""",
            (_ref(name), value["point"]["count"], value["batches"]),
        )

    def forget(self, *, vault: Vault | None = None) -> None:
        vault = vault if vault is not None else native_vault()
        with self.transaction():
            self.db.execute("DELETE FROM entries")
            self.db.execute("DROP TABLE IF EXISTS scan_counts")
            self.db.execute("DELETE FROM encryption")
            self.db.execute("DELETE FROM runtime")
            try:
                vault.delete_password(_service(self._key_id), "device")
            except (ImportError, RuntimeError, KeyringError, OSError, ValueError):
                raise ClientError("vault_unavailable") from None
