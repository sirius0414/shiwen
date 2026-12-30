"""Local credential storage, separate from the transferable library."""

from __future__ import annotations

import secrets
import sqlite3
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from cryptography.fernet import Fernet

from ..vault import secure_backend
from .config import GatewayError, Route, decode, digest, encode

_LOCK_TIMEOUT = 15


def _short_id() -> str:
    return secrets.token_hex(16)


def _begin_edit(conn: sqlite3.Connection) -> None:
    # Only a failure to acquire the initial lock is known to precede token rotation.
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as error:
        primary = getattr(error, "sqlite_errorcode", 0) & 0xFF
        if primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise GatewayError("credential_busy", retryable=True, retry_after=2) from None
        raise


class Vault:
    """Keep only a fixed-size encryption key in the OS store, even for long tokens.

    A separate SQLite file serializes refreshes between the local CLI and server.
    Status reads need no secret.
    """

    def __init__(self, config_path: Path, *, backend=None):
        self.path = config_path.with_name(config_path.name + ".vault.sqlite3")
        self._backend = backend

    @contextmanager
    def _db(self, *, create: bool = False, read: bool = False):
        try:
            if create and not self.path.exists():
                self.path.touch(mode=0o600, exist_ok=False)
            if self.path.is_symlink() or not self.path.is_file():
                raise GatewayError("credential")
            mode = "ro" if read else "rw"
            conn = sqlite3.connect(
                f"{self.path.as_uri()}?mode={mode}",
                uri=True,
                isolation_level=None,
                timeout=_LOCK_TIMEOUT,
            )
            with closing(conn):
                conn.execute("PRAGMA trusted_schema=OFF")
                if not read:
                    conn.execute("PRAGMA secure_delete=ON")
                    _begin_edit(conn)
                if create:
                    conn.execute("CREATE TABLE IF NOT EXISTS vault (id TEXT PRIMARY KEY)")
                    conn.execute(
                        "CREATE TABLE IF NOT EXISTS credentials "
                        "(account TEXT PRIMARY KEY, stamp TEXT, protected BLOB NOT NULL)"
                    )
                    conn.execute("CREATE TABLE IF NOT EXISTS host (id TEXT PRIMARY KEY)")
                    conn.execute(
                        "CREATE TABLE IF NOT EXISTS registrations "
                        "(account TEXT PRIMARY KEY,issued TEXT NOT NULL UNIQUE)"
                    )
                    conn.execute(
                        "CREATE TABLE IF NOT EXISTS choices ("
                        "account TEXT,slug TEXT,label TEXT NOT NULL,PRIMARY KEY(account,slug))"
                    )
                yield conn
                if not read:
                    conn.commit()
        except GatewayError:
            raise
        except Exception:  # noqa: BLE001 - sanitize platform credential provider errors
            raise GatewayError("credential") from None

    def host_id(self) -> str:
        """All account registrations in this local runtime share an opaque host ID."""
        with self._db(create=True) as conn:
            row = conn.execute("SELECT id FROM host").fetchone()
            if row:
                return row[0]
            host = uuid.uuid4().urn
            conn.execute("INSERT INTO host VALUES (?)", (host,))
            return host

    def save_choices(self, route: Route, grant: str, choices: list[tuple[str, str]]) -> None:
        """Only cache public labels for the currently authenticated registration."""
        with self._db() as conn:
            current = conn.execute(
                "SELECT stamp FROM credentials WHERE account=?", (route.account,)
            ).fetchone()
            if not current or not grant or current[0] != grant:
                raise GatewayError("stale")
            account = route.account
            rows = [(account, slug, name) for slug, name in choices]
            if (
                conn.execute(
                    "SELECT * FROM choices WHERE account=? ORDER BY rowid", (account,)
                ).fetchall()
                != rows
            ):
                conn.execute("DELETE FROM choices WHERE account=?", (account,))
                conn.executemany("INSERT INTO choices VALUES (?,?,?)", rows)

    def display_name(self, route: Route, grant: str) -> str | None:
        with self._db(read=True) as conn:
            row = conn.execute(
                """SELECT label FROM choices JOIN credentials USING(account)
                   WHERE account=? AND slug=? AND stamp=?""",
                (route.account, route.model, grant),
            ).fetchone()
            return row[0] if row else None

    def _cipher(self, conn: sqlite3.Connection, create: bool) -> Fernet:
        row = conn.execute("SELECT id FROM vault").fetchone()
        if not row and not create:
            raise GatewayError("credential")
        name = "Shiwen.Gateway." + (row[0] if row else _short_id())
        backend = self._backend or secure_backend()
        if row:
            key = backend.get_password(name, "gateway")
            if not key:
                raise GatewayError("credential")
        else:
            key = Fernet.generate_key().decode("ascii")
            backend.set_password(name, "gateway", key)
            conn.execute("INSERT INTO vault VALUES (?)", (name.rsplit(".", 1)[-1],))
        return Fernet(key.encode("ascii"))

    def stamp(self, route: Route) -> str:
        """A random grant identifier changes on login, removal or key replacement."""
        if not self.path.exists():
            return ""
        with self._db(read=True) as conn:
            row = conn.execute(
                "SELECT stamp FROM credentials WHERE account=?", (route.account,)
            ).fetchone()
            return row[0] if row else ""

    @contextmanager
    def edit(self, route: Route, *, create: bool = False):
        """Commit deliberate grant invalidation even if its caller reports failure."""
        failure = None
        with self._db(create=create) as conn:
            cipher = self._cipher(conn, create)
            row = conn.execute(
                "SELECT protected FROM credentials WHERE account=?", (route.account,)
            ).fetchone()
            if row:
                content = decode(cipher.decrypt(row[0]))
                if content["account"] != route.account:
                    raise GatewayError("credential")
                record = content["record"]
            else:
                record = {}
            initial = encode(record)
            try:
                yield record
            except GatewayError as error:
                failure = error
            if encode(record) != initial:
                if route.kind == "plan":
                    if "client_id" in record:
                        conn.execute(
                            "INSERT INTO registrations VALUES (?,?) ON CONFLICT(account) DO NOTHING",
                            (route.account, digest(record["client_id"])),
                        )
                    if not record.get("grant"):
                        conn.execute("DELETE FROM choices WHERE account=?", (route.account,))
                protected = cipher.encrypt(encode({"account": route.account, "record": record}))
                conn.execute(
                    "INSERT OR REPLACE INTO credentials VALUES (?,?,?)",
                    (route.account, record.get("grant", ""), protected),
                )
        if failure:
            raise failure

    def set_key(self, route: Route, key: str):
        if (
            route.kind == "plan"
            or route.auth != "system"
            or not 1 <= len(key) <= 8192
            or not key.isascii()
            or not key.isprintable()
            or " " in key
        ):
            raise GatewayError("credential")
        with self.edit(route, create=True) as record:
            record.clear()
            record.update(key=key, grant=_short_id())

    def clear_key(self, route: Route):
        if route.kind == "plan" or route.auth != "system":
            raise GatewayError("invalid_config")
        with self.edit(route) as record:
            record.clear()

    def remove_key(self, route: Route) -> None:
        """Forget a retired browser connection even if the OS store is locked."""
        if route.kind != "compatible" or route.auth != "system":
            raise GatewayError("invalid_config")
        if self.path.exists():
            with self._db() as conn:
                conn.execute("DELETE FROM credentials WHERE account=?", (route.account,))
