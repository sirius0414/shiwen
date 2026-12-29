"""Opt-in host-local backup schedule. Only status and pause controls cross the web API."""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import time
from contextlib import suppress
from pathlib import Path

from . import retention
from .codec import BackupError, check_phrase
from .snapshot import (
    InterruptedBackup,
    Stop,
    check_destination,
    checkpoint,
    publish,
    sqlite_failure,
    stage,
    transaction,
)
from .tables import validate_schema

_DAY = 86_400
_COOLDOWN = 900
_LEASE = 6 * 3600
# Only public, categorical outcomes may cross the API or survive an interrupted retry.
_SCHEDULE_ERRORS = frozenset(
    (
        "backup_io",
        "backup_keyring",
        "backup_cleanup",
        "backup_data",
        "backup_demo",
        "backup_counts",
        "backup_format",
        "backup_exists",
        "backup_transaction",
        "backup_invalid",
        "backup_relations",
        "backup_too_large",
        "backup_passphrase",
    )
)


def _safe_error(value: str | None) -> str | None:
    return value if value is None or value in _SCHEDULE_ERRORS else "backup_data"


def _backend():
    from ..vault import secure_backend

    return secure_backend()


def _secret(secret_id: str, action: str, phrase: str | None = None) -> str:
    try:
        vault = _backend()
        service = "Shiwen.Backup." + secret_id
        if action == "forget":
            if vault.get_password(service, "backup") is not None:
                vault.delete_password(service, "backup")
            return ""
        if action == "store":
            vault.set_password(service, "backup", phrase)
        saved = vault.get_password(service, "backup")
        if not saved or (action == "store" and saved != phrase):
            raise BackupError("backup_keyring")
        return saved
    except Exception:  # noqa: BLE001
        # Platform errors may include account information or filesystem details.
        raise BackupError("backup_keyring") from None


def _config(db: sqlite3.Connection) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM backup_settings WHERE id=1").fetchone()


def _due(config: sqlite3.Row, now: int) -> int:
    last = config["last_success"]
    due = now if last is None else last + config["interval_days"] * _DAY
    if config["error"] and config["last_attempt"] is not None:
        due = max(due, config["last_attempt"] + _COOLDOWN)
    return max(due, config["lease_until"] or 0)


def get_backup_status(db: sqlite3.Connection, *, now: int | None = None) -> dict:
    now = int(time.time()) if now is None else now
    config = _config(db)
    enabled = bool(config and config["enabled"])
    running = bool(enabled and (config["lease_until"] or 0) > now)
    last = config["last_success"] if config else None
    error = _safe_error(config["error"]) if config else None
    if not config:
        state = "unconfigured"
    elif not enabled:
        state = "paused"
    elif running:
        state = "running"
    elif error:
        state = "error"
    else:
        state = "ready" if last is None else "ok"
    return {
        "configured": config is not None,
        "enabled": enabled,
        "interval_days": config["interval_days"] if config else 1,
        "keep": config["keep"] if config else 7,
        "last_success": last,
        "last_at": last,
        "last_attempt": config["last_attempt"] if config else None,
        "next_due": _due(config, now) if enabled else None,
        "running": running,
        "error": error,
        "status": state,
    }


def set_backup_enabled(db: sqlite3.Connection, enabled: bool) -> dict:
    if type(enabled) is not bool:
        raise BackupError("backup_settings")
    if not _config(db) and enabled:
        raise BackupError("backup_not_configured")
    db.execute(
        "UPDATE backup_settings SET enabled=?, lease_id=NULL, lease_until=NULL "
        "WHERE id=1 AND enabled<>?",
        (enabled, enabled),
    )
    return get_backup_status(db)


def configure_backup(
    db: sqlite3.Connection,
    directory: Path,
    passphrase: str,
    *,
    interval_days: int = 1,
    keep: int = 7,
) -> dict:
    """Set a new destination and create an independent, host-bound retention series."""
    check_phrase(passphrase)
    if not all(type(n) is int and 1 <= n <= 365 for n in (interval_days, keep)):
        raise BackupError("backup_settings")
    if db.in_transaction:
        raise BackupError("backup_transaction")
    validate_schema(db)
    try:
        directory = Path(directory).expanduser()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        check_destination(directory)
        directory = directory.resolve(strict=True)
    except (OSError, RuntimeError):
        raise BackupError("backup_io") from None
    secret_id = secrets.token_hex(16)
    try:
        _secret(secret_id, "store", passphrase)
        with transaction(db, write=True):
            previous = _config(db)
            db.execute(
                "INSERT OR REPLACE INTO backup_settings "
                "(id, directory, secret_id, enabled, interval_days, keep) VALUES (1, ?, ?, 1, ?, ?)",
                (str(directory), secret_id, interval_days, keep),
            )
    except BaseException:
        with suppress(BackupError):
            _secret(secret_id, "forget")
        raise
    if previous:
        try:
            _secret(previous["secret_id"], "forget")
        except BackupError:
            raise BackupError("backup_previous_secret") from None
    return get_backup_status(db)


def forget_backup(db: sqlite3.Connection) -> None:
    """Stop publication first. If the vault is unavailable the owner can retry cleanup."""
    with transaction(db, write=True):
        config = _config(db)
        if not config:
            return
        set_backup_enabled(db, False)
    _secret(config["secret_id"], "forget")
    db.execute("DELETE FROM backup_settings WHERE id=1 AND secret_id=?", (config["secret_id"],))


def _series(secret_id: str) -> str:
    return hashlib.sha256(secret_id.encode("ascii")).hexdigest()[:24]


def _prune(
    db: sqlite3.Connection,
    lease: str,
    path: Path,
    owner: str,
    phrase: str,
    keep: int,
    stopping: Stop = None,
) -> None:
    # Only the configured series can expire. Manual files and links are never followed.
    pattern = re.compile(rf"shiwen-{owner}-(\d{{12}})-[0-9a-f]{{12}}\.swb")
    candidates = sorted(
        (file for file in path.parent.iterdir() if pattern.fullmatch(file.name) and file < path),
        reverse=True,
    )
    if len(candidates) < keep:
        return
    receipts = retention.Receipts(owner, phrase)
    retained = {path: retention.identity(path.stat(follow_symlinks=False))}
    for old in candidates:
        checkpoint(stopping)
        if old.is_symlink() or not old.is_file():
            continue
        before = retention.identity(old.stat(follow_symlinks=False))
        expected = int(pattern.fullmatch(old.name).group(1))
        preserve = len(retained) < keep
        try:
            if not receipts.verified(old, phrase, expected, retained=preserve, stopping=stopping):
                continue
        except BackupError as exc:
            if exc.code == "backup_io":
                # An unavailable copy must not count against the retention limit.
                raise OSError from None
            continue
        if not retention.unchanged(old, before):
            continue
        if preserve:
            retained[old] = before
            continue
        # If another process moved or changed a counted copy, retain the older
        # archive too. No further files should expire on an uncertain snapshot.
        if not all(retention.unchanged(file, stamp) for file, stamp in retained.items()):
            raise OSError
        with transaction(db, write=True):
            active = _config(db)
            if not active or not active["enabled"] or active["lease_id"] != lease:
                return
            checkpoint(stopping)
            if retention.unchanged(old, before):
                old.unlink()


def run_scheduled_backup(
    db: sqlite3.Connection, *, now: int | None = None, stopping: Stop = None
) -> dict:
    """Run at most one due backup using a dedicated connection with no outer transaction."""
    try:
        return _run_due(db, int(time.time()) if now is None else now, stopping)
    except sqlite3.Error as exc:
        # Opening or releasing a lease can itself fail on an unavailable volume.
        raise BackupError(sqlite_failure(exc)) from None


def _run_due(db: sqlite3.Connection, now: int, stopping: Stop) -> dict:
    config = _config(db)
    if not config or not config["enabled"] or now < _due(config, now) or (stopping and stopping()):
        return get_backup_status(db, now=now)
    lease = secrets.token_hex(16)
    with transaction(db, write=True):
        config = _config(db)
        if not config or not config["enabled"] or now < _due(config, now) or (stopping and stopping()):
            return get_backup_status(db, now=now)
        db.execute(
            "UPDATE backup_settings SET last_attempt=?, lease_id=?, lease_until=? WHERE id=1",
            (now, lease, now + _LEASE),
        )

    directory = Path(config["directory"])
    owner = _series(config["secret_id"])
    output = directory / f"shiwen-{owner}-{now:012d}-{secrets.token_hex(6)}.swb"
    error = None
    try:
        if not directory.is_dir() or directory.resolve(strict=True) != directory:
            raise BackupError("backup_io")
        checkpoint(stopping)
        phrase = _secret(config["secret_id"], "read")
        checksums: list[bytes] = []
        with (
            stage(db, output, phrase, now, owner, stopping, checksums.append) as (temporary, _),
            transaction(db, write=True),
        ):
            active = _config(db)
            if not active or not active["enabled"] or active["lease_id"] != lease:
                return get_backup_status(db, now=now)
            checkpoint(stopping)
            publish(temporary, output)
            db.execute("UPDATE backup_settings SET last_success=?, error=NULL WHERE id=1", (now,))
        retention.Receipts(owner, phrase).remember(output, checksums[0])
        try:
            _prune(db, lease, output, owner, phrase, config["keep"], stopping)
        except (OSError, sqlite3.Error):
            error = "backup_cleanup"
    except InterruptedBackup:
        # Keep a prior failure visible until a successful publication clears it.
        current = _config(db)
        error = current["error"] if current else None
    except BackupError as exc:
        error = exc.code
    except (OSError, RuntimeError):
        error = "backup_io"
    except sqlite3.Error as exc:
        error = sqlite_failure(exc)
    db.execute(
        "UPDATE backup_settings SET lease_id=NULL, lease_until=NULL, error=? WHERE id=1 AND lease_id=?",
        (_safe_error(error), lease),
    )
    return get_backup_status(db, now=now)
