"""One SQLite authority. Keep network operations outside write transactions."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import unicodedata
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import retrieval
from .contracts import Settings
from .privacy import MASK, contains_mask

ZONE = ZoneInfo("Asia/Shanghai")
ROOT = Path(__file__).parent
SCHEMA_VERSION = 17
APPLICATION_ID = 0x5357454E
PRACTICE_VIEW_MARKER = "/* practice-rules-v7 */"
Params = Sequence[object]


class Problem(Exception):
    def __init__(self, code: str, status: int = 400, current: Any = None):
        super().__init__(code)
        self.code, self.status, self.current = code, status, current


def day(at: int) -> str:
    return datetime.fromtimestamp(at, ZONE).date().isoformat()


def midnight(value: str) -> int:
    return int(datetime.combine(date.fromisoformat(value), time(), ZONE).timestamp())


def uid() -> str:
    return secrets.token_hex(16)


def encode(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, sort_keys=True, allow_nan=False)


def digest(*parts: object) -> str:
    return hashlib.sha256(encode(parts).encode()).hexdigest()


def one(
    db: sqlite3.Connection, sql: str, params: Params = (), *, required: bool = False
) -> dict | None:
    row = db.execute(sql, params).fetchone()
    if row is None and required:
        raise Problem("not_found", 404)
    return dict(row) if row is not None else None


def rows(db: sqlite3.Connection, sql: str, params: Params = ()) -> list[dict]:
    return [dict(row) for row in db.execute(sql, params)]


def val(db: sqlite3.Connection, sql: str, params: Params = (), default: Any = None) -> Any:
    record = db.execute(sql, params).fetchone()
    return record[0] if record else default


def insert(db: sqlite3.Connection, table: str, **fields: object) -> None:
    # Table and column names are internal constants. Values are always bound.
    columns = ",".join(fields)
    placeholders = ",".join("?" for _ in fields)
    db.execute(
        f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",
        tuple(fields.values()),
    )


def update(db: sqlite3.Connection, table: str, key: str, **fields: object) -> None:
    if fields:
        columns = ",".join(f"{name}=?" for name in fields)
        db.execute(f"UPDATE {table} SET {columns} WHERE id=?", (*fields.values(), key))


def get(db: sqlite3.Connection, key: str, default: Any = None) -> Any:
    result = val(db, "SELECT value FROM local_config WHERE key=?", (key,))
    return json.loads(result) if result is not None else default


def put(db: sqlite3.Connection, key: str, value: Any) -> None:
    db.execute(
        "INSERT INTO local_config VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, encode(value)),
    )


def prefs(db: sqlite3.Connection) -> Settings:
    return Settings.model_validate(get(db, "prefs", {}))


def wal_safe(version: tuple[int, ...]) -> bool:
    # Older builds have a WAL reset race between separate connections.
    return version >= (3, 51, 3) or version in {(3, 44, 6), (3, 50, 7)}


def _readable(text: str) -> bool:
    """Words, numbers and standalone symbols may carry meaning. Punctuation alone cannot."""
    for char in text:
        if char.isalnum() or unicodedata.category(char).startswith("S"):
            return True
    return False


def _valid_excerpt(text: str, size: int) -> bool:
    return isinstance(text, str) and len(text) == size and _readable(text)


def _practice_text(*fields: str) -> bool:
    # One scan and a non-whitespace delimiter. Separate fields must never
    # supply halves of a single redaction marker.
    try:
        text = "|".join(fields)
    except TypeError:
        return False
    return (
        MASK not in text and not contains_mask(text) and _readable(fields[0]) and _readable(fields[1])
    )


def register_functions(db: sqlite3.Connection) -> None:
    """Install read-only view dependencies, including for read-only inspection connections."""
    db.create_function("shiwen_practice_text", 5, _practice_text, deterministic=True)
    db.create_function("shiwen_valid_excerpt", 2, _valid_excerpt, deterministic=True)


def _script(db: sqlite3.Connection, name: str) -> None:
    # executescript can commit a caller's transaction. Keep migrations atomic.
    statement = ""
    for line in (ROOT / name).read_text(encoding="utf-8").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        raise Problem("invalid_schema", 500)


def _upgrade_v1(db: sqlite3.Connection) -> None:
    if not {"scopes", "relations", "messages", "revisions", "knowledge", "versions", "jobs"} <= {
        r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")
    }:
        raise Problem("unknown_database", 409)
    for view in (
        "delivery_versions",
        "delivery_messages",
        "active_versions",
        "visible_versions",
        "practice_holds",
        "review_sources",
        "review_holds",
        "visible_messages",
        "permitted_messages",
    ):
        db.execute(f"DROP VIEW IF EXISTS {view}")
    if "boundary" not in {r[1] for r in db.execute("PRAGMA table_info(relations)")}:
        db.execute("ALTER TABLE relations ADD COLUMN boundary TEXT NOT NULL DEFAULT ''")
    if "manual" not in {r[1] for r in db.execute("PRAGMA table_info(jobs)")}:
        db.execute("ALTER TABLE jobs ADD COLUMN manual INTEGER NOT NULL DEFAULT 0")
    if val(db, "SELECT 1 FROM sqlite_schema WHERE name='wiki_state'"):
        db.execute("DELETE FROM wiki_state")


def _upgrade_split_version(db: sqlite3.Connection) -> None:
    """Keep historical parser choices and rowids without rebuilding foreign keys."""
    fields = {r[1] for r in db.execute("PRAGMA table_info(messages)")}
    prior = "split_version" in fields
    if prior:
        if val(
            db,
            """SELECT 1 FROM messages
               WHERE typeof(split_version)<>'integer' OR split_version NOT IN (1,2) LIMIT 1""",
        ):
            raise Problem("invalid_schema", 500)
        db.execute("ALTER TABLE messages RENAME COLUMN split_version TO prior_split_version")
    # The absence of type affinity prevents SQLite coercing '3' or 3.0 to 3.
    db.execute(
        "ALTER TABLE messages ADD COLUMN split_version NOT NULL DEFAULT 1 "
        "CHECK(typeof(split_version)='integer' AND split_version IN (1,2,3))"
    )
    if prior:
        db.execute("UPDATE messages SET split_version=2 WHERE prior_split_version=2")
        db.execute("ALTER TABLE messages DROP COLUMN prior_split_version")


def initialize_connection(db: sqlite3.Connection) -> None:
    register_functions(db)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA secure_delete=ON")
    db.execute("BEGIN IMMEDIATE")
    try:
        version = val(db, "PRAGMA user_version")
        if version > SCHEMA_VERSION:
            raise Problem("newer_schema", 409)
        app_id = val(db, "PRAGMA application_id")
        if app_id != APPLICATION_ID and (app_id != 0 or version >= 2):
            raise Problem("unknown_database", 409)
        if not version and val(
            db, "SELECT 1 FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ):
            raise Problem("unknown_database", 409)
        if version and not val(
            db, "SELECT 1 FROM sqlite_schema WHERE name='local_config' AND type='table'"
        ):
            raise Problem("unknown_database", 409)
        if version == 1:
            _upgrade_v1(db)
        # Preserve in-flight local checks from an earlier development build.
        queue_fields = {r[1] for r in db.execute("PRAGMA table_info(practice_checks)")}
        if queue_fields and "waiting" not in queue_fields:
            db.execute(
                "ALTER TABLE practice_checks ADD COLUMN waiting INTEGER NOT NULL DEFAULT 0 CHECK(waiting IN (0,1))"
            )
            db.execute("DROP INDEX IF EXISTS practice_by_scope")
            db.execute("CREATE INDEX practice_by_scope ON practice_checks(scope_id,waiting,version_id)")
        if queue_fields and "check_prompt" not in queue_fields:
            db.execute(
                "ALTER TABLE practice_checks ADD COLUMN check_prompt INTEGER NOT NULL DEFAULT 0 "
                "CHECK(check_prompt IN (0,1))"
            )
        # A development database can have current tables and an older
        # predicate. Refresh the view and local checks only once.
        old_practice_view = version >= 16 and not val(
            db,
            """SELECT instr(sql,?) FROM sqlite_schema
               WHERE type='view' AND name='visible_versions'""",
            (PRACTICE_VIEW_MARKER,),
        )
        if 2 <= version < SCHEMA_VERSION or old_practice_view:
            for view in ("delivery_versions", "active_versions", "visible_versions", "practice_holds"):
                db.execute(f"DROP VIEW IF EXISTS {view}")
            if version < 13:
                db.execute("DROP VIEW IF EXISTS review_sources")
            if old_practice_view:
                for view in ("turn_replies", "detached_support", "current_parent_edges"):
                    db.execute(f"DROP VIEW IF EXISTS {view}")
                if version == SCHEMA_VERSION:
                    _script(db, "schema.sql")
        if version < SCHEMA_VERSION:
            if 0 < version < 10:
                db.execute("DROP VIEW IF EXISTS visible_messages")
            for name in ("schema.sql", "learning/schema.sql", "gateway/schema.sql", "comparisons.sql"):
                _script(db, name)
            if 0 < version < 14:
                fields = {r[1] for r in db.execute("PRAGMA table_info(messages)")}
                for name in ("metadata_at", "thread_updated_at"):
                    if name not in fields:
                        db.execute(
                            f"ALTER TABLE messages ADD COLUMN {name} INTEGER"
                            f" CHECK({name} >= 0 AND {name} < 32503680000)"
                        )
                if "metadata_revision" not in fields:
                    db.execute(
                        "ALTER TABLE messages ADD COLUMN metadata_revision INTEGER CHECK(metadata_revision > 0)"
                    )
            if version == 7:
                db.execute("""INSERT OR IGNORE INTO comparison_slots
                      SELECT id,id,scope_id,from_version_id,to_version_id FROM comparison_drafts""")
            db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        elif not val(db, "SELECT 1 FROM sqlite_schema WHERE name='review_manual_requests'"):
            _script(db, "learning/schema.sql")
        if 0 < version < 17:
            _upgrade_split_version(db)
        review_fields = {r[1] for r in db.execute("PRAGMA table_info(review_attempts)")}
        if "format_reason" not in review_fields:
            db.execute("""ALTER TABLE review_attempts ADD COLUMN format_reason TEXT
                   CHECK(format_reason IN ('advance','retry','simplify','consolidate'))""")
        if "guidance" not in review_fields:
            db.execute("""ALTER TABLE review_attempts ADD COLUMN guidance TEXT
                   CHECK(length(guidance) BETWEEN 1 AND 64)""")
        if "hint2_at" not in review_fields:
            db.execute("""ALTER TABLE review_attempts ADD COLUMN hint2_at INTEGER
                   CHECK(hint2_at IS NULL OR (
                       guidance IS NOT NULL AND hint_at IS NOT NULL AND hint2_at >= hint_at
                       AND hint_at >= offered_at AND (answered_at IS NULL OR hint2_at <= answered_at)
                   ))""")
        _script(db, "wiki.sql")
        _script(db, "maintenance.sql")
        if (
            val(
                db,
                "SELECT count(*) FROM sqlite_schema WHERE type='table' AND name IN ('gateway_connections','gateway_unpriced')",
            )
            != 2
        ):
            _script(db, "gateway/schema.sql")
        _script(db, "distill/schema.sql")
        if 0 < version < 14 and "request_id" not in {
            r[1] for r in db.execute("PRAGMA table_info(backfills)")
        }:
            db.execute("ALTER TABLE backfills ADD COLUMN request_id TEXT NOT NULL DEFAULT ''")
            db.execute("UPDATE backfills SET request_id=lower(hex(randomblob(16)))")
        retrieval.init_schema(db)
        if 0 < version < 13:
            from . import knowledge_exclusion, lineage

            at = int(datetime.now(ZONE).timestamp())
            lineage.protect_migration(db)
            if version < 10:
                from . import mirrors

                mirrors.upgrade(db, at)
            knowledge_exclusion.backfill(db, at)
        if 0 < version < 16 or old_practice_view:
            from . import replies, snapshot_context

            at = int(datetime.now(ZONE).timestamp())
            replies.reconcile(db, at)
            if version == 15 or old_practice_view:
                snapshot_context.reconcile(db, at)
        if 0 < version < 17 or old_practice_view:
            from . import practice_upgrade

            at = int(datetime.now(ZONE).timestamp())
            if version < 15:
                from . import claim_upgrade

                claim_upgrade.reconcile(db, at)
            practice_upgrade.stage(db)
            practice_upgrade.step(db, at)
        db.commit()
    except BaseException:
        db.rollback()
        raise


class Database:
    def __init__(self, path: Path):
        self.path = Path(path).expanduser()
        self._identity: tuple[int, int] | None = None

    def connect(self) -> sqlite3.Connection:
        # Use mode=rw so a vanished mount never becomes an empty replacement library.
        if self._identity is not None:
            try:
                current = self.path.stat(follow_symlinks=False)
            except OSError:
                raise Problem("storage_unavailable", 503) from None
            if (current.st_dev, current.st_ino) != self._identity:
                raise Problem("storage_changed", 503)
        uri = self.path.absolute().as_uri() + "?mode=rw"
        db = sqlite3.connect(uri, uri=True, timeout=8, isolation_level=None)
        register_functions(db)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute(
            "PRAGMA synchronous=FULL"
            if wal_safe(sqlite3.sqlite_version_info)
            else "PRAGMA synchronous=EXTRA"
        )
        return db

    def initialize(self, *, create: bool = True, new_only: bool = False) -> None:
        if not create and not self.path.is_file():
            raise Problem("storage_unavailable", 503)
        if create:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise Problem("unsafe_path")
        if create:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
            except FileExistsError:
                if new_only:
                    raise Problem("already_exists", 409) from None
            else:
                os.close(fd)
        current = self.path.stat(follow_symlinks=False)
        if not create and current.st_size == 0:
            raise Problem("storage_unavailable", 503)
        self._identity = current.st_dev, current.st_ino
        with closing(self.connect()) as db:
            initialize_connection(db)
            mode = "WAL" if wal_safe(sqlite3.sqlite_version_info) else "DELETE"
            db.execute(f"PRAGMA journal_mode={mode}")

    @contextmanager
    def session(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        with closing(self.connect()) as db:
            if not write:
                db.execute("PRAGMA query_only=ON")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
