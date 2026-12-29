"""Transactional maintenance of the private, rebuildable document projection."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from .terms import folded, scope_token, stream
from .types import DOCUMENT_TYPES, Document

_GENERATION = 2
# SQLite 3.46.1 fixed false integrity errors after secure deletion emptied
# one of several FTS5 segments. Keep secure deletion and all checks enabled.
_LEGACY_SECURE_DELETE = (3, 42, 0) <= sqlite3.sqlite_version_info < (3, 46, 1)
_CREATE_FTS = """
    CREATE VIRTUAL TABLE search_terms USING fts5(
        allowed, title, aliases, detail, content='', detail=column
    )
"""
FIELDS = """d.doc_id, d.doc_type, d.scope_id, d.text, d.body, d.aliases, d.conditions,
            d.revision, d.verified, d.blocked, d.occurred_at"""


def unpack(row) -> Document:
    aliases = json.loads(row[5])
    if not isinstance(aliases, list):
        raise TypeError("invalid indexed aliases")
    return Document(
        row[0],
        row[1],
        row[2],
        row[3],
        row[4],
        tuple(aliases),
        row[6],
        row[7],
        bool(row[8]),
        bool(row[9]),
        row[10],
    )


def restrictions(
    scopes: Iterable[str],
    doc_types: Iterable[str] | None = None,
    exclude_ids: Iterable[str] = (),
    include_ids: Iterable[str] | None = None,
) -> tuple[str, list[str]]:
    """Apply visibility in SQL before ranking, vector decoding or candidate limits."""
    clauses = []
    values = []
    for field, items, op in (
        ("d.scope_id", scopes, "IN"),
        ("d.doc_type", DOCUMENT_TYPES if doc_types is None else doc_types, "IN"),
        ("d.doc_id", exclude_ids, "NOT IN"),
    ):
        if isinstance(items, (str, bytes)):
            raise TypeError("filter values must be a collection")
        keys = tuple(dict.fromkeys(items))
        if not keys:
            if op == "IN":
                return "0", []
            continue
        if any(not isinstance(k, str) or not k for k in keys):
            raise ValueError("invalid document filter")
        slots = ",".join("?" for _ in keys)
        clauses.append(f"{field} {op} ({slots})")
        values.extend(keys)
    if include_ids is not None:
        if isinstance(include_ids, (str, bytes)):
            raise TypeError("filter values must be a collection")
        keys = list(include_ids)
        if not keys:
            return "0", []
        if any(not isinstance(k, str) or not k for k in keys):
            raise ValueError("invalid document filter")
        # One bound parameter even for a topic with thousands of members.
        clauses.append("d.doc_id IN (SELECT value FROM json_each(?))")
        values.append(json.dumps(keys, ensure_ascii=False, separators=(",", ":")))
    return " AND ".join(clauses), values


@contextmanager
def _write(db: sqlite3.Connection) -> Iterator[None]:
    # A top-level RELEASE would commit the caller's first write under legacy sqlite3.
    if not db.in_transaction and db.isolation_level is not None:
        db.execute("BEGIN IMMEDIATE")
    db.execute("SAVEPOINT search_update")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK TO search_update")
        raise
    finally:
        db.execute("RELEASE search_update")


def fts_available(db: sqlite3.Connection) -> bool:
    row = db.execute("SELECT generation FROM search_format WHERE singleton=1").fetchone()
    return bool(row and row[0] == _GENERATION)


def _compact(db: sqlite3.Connection) -> None:
    db.execute("INSERT INTO search_terms(search_terms) VALUES('optimize')")


def _finish_deletions(db: sqlite3.Connection) -> None:
    if not _LEGACY_SECURE_DELETE:
        return
    # An empty last segment cannot be merged. Clear that segment explicitly,
    # but never clear any postings if even one document is still indexed.
    if db.execute("SELECT 1 FROM search_terms LIMIT 1").fetchone():
        _compact(db)
    else:
        db.execute("INSERT INTO search_terms(search_terms) VALUES('delete-all')")


def init_schema(db: sqlite3.Connection) -> None:
    """Run inside the application's schema transaction. No executescript or implicit commit."""
    sql = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    with _write(db):
        statement = ""
        for line in sql.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                db.execute(statement)
                statement = ""
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='search_terms'").fetchone()
        if not exists:
            try:
                db.execute(_CREATE_FTS)
            except sqlite3.OperationalError as exc:
                if "no such module: fts5" not in str(exc).lower():
                    raise
                db.execute("DELETE FROM search_format")
                return
            if sqlite3.sqlite_version_info >= (3, 42, 0):
                db.execute("INSERT INTO search_terms(search_terms,rank) VALUES('secure-delete',1)")
            db.execute("DELETE FROM search_format")
        else:
            # An existing FTS index must still be writable for reliable deletions.
            db.execute("SELECT rowid FROM search_terms LIMIT 0")
        if not fts_available(db):
            _refresh(db)
        elif exists:
            _finish_deletions(db)


def _index_fields(doc: Document) -> tuple[str, ...]:
    return (
        scope_token(doc.scope_id),
        stream(doc.text),
        stream(" ".join(doc.aliases)),
        stream(doc.conditions + " " + doc.body),
    )


def _index(db: sqlite3.Connection, row_id: int, doc: Document) -> None:
    db.execute(
        "INSERT INTO search_terms(rowid,allowed,title,aliases,detail) VALUES(?,?,?,?,?)",
        (row_id, *_index_fields(doc)),
    )


def _remove(db: sqlite3.Connection, row_id: int, doc: Document) -> None:
    # A resumable rebuild may not have reached this document yet.
    if not db.execute("SELECT 1 FROM search_terms WHERE rowid=?", (row_id,)).fetchone():
        return
    # FTS5 contentless tables require the exact old token stream for every column.
    db.execute(
        """INSERT INTO search_terms(search_terms,rowid,allowed,title,aliases,detail)
                  VALUES('delete',?,?,?,?,?)""",
        (row_id, *_index_fields(doc)),
    )


def _refresh(db: sqlite3.Connection) -> int:
    db.execute("INSERT INTO search_terms(search_terms) VALUES('delete-all')")
    count = 0
    for row in db.execute(f"SELECT d.row_id,{FIELDS} FROM search_documents d"):
        _index(db, row[0], unpack(row[1:]))
        count += 1
    db.execute("INSERT OR REPLACE INTO search_format VALUES(1,?)", (_GENERATION,))
    return count


def rebuild(db: sqlite3.Connection) -> int:
    """Recreate term postings from indexed documents without any network requests."""
    with _write(db):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='search_terms'").fetchone():
            return 0
        return _refresh(db)


def upsert(db: sqlite3.Connection, doc: Document) -> bool:
    """Return whether the projection changed. Keep embeddings across identical retries."""
    key = (doc.scope_id, doc.doc_type, doc.doc_id)
    with _write(db):
        row = db.execute(
            f"""SELECT d.row_id,{FIELDS} FROM search_documents d
                WHERE d.scope_id=? AND d.doc_type=? AND d.doc_id=?""",
            key,
        ).fetchone()
        previous = unpack(row[1:]) if row else None
        if previous == doc:
            return False
        terms_changed = not previous or (
            previous.text,
            previous.body,
            previous.aliases,
            previous.conditions,
        ) != (doc.text, doc.body, doc.aliases, doc.conditions)
        update_terms = terms_changed and fts_available(db)
        if previous:
            if update_terms:
                _remove(db, row[0], previous)
            if doc.blocked or terms_changed or doc.revision != previous.revision:
                db.execute("DELETE FROM search_vectors WHERE document=?", (row[0],))
        data = (
            doc.revision,
            doc.text,
            doc.body,
            json.dumps(doc.aliases, ensure_ascii=False),
            doc.conditions,
            int(doc.verified),
            int(doc.blocked),
            doc.occurred_at,
            folded(doc.text) if len(doc.text) <= 4096 else "",
        )
        if previous:
            row_id = row[0]
            db.execute(
                """UPDATE search_documents
                          SET revision=?, text=?, body=?, aliases=?, conditions=?, verified=?,
                              blocked=?, occurred_at=?, folded_title=? WHERE row_id=?""",
                (*data, row_id),
            )
        else:
            cur = db.execute(
                """INSERT INTO search_documents(
                                   scope_id,doc_type,doc_id,revision,text,body,aliases,conditions,
                                   verified,blocked,occurred_at,folded_title
                               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (*key, *data),
            )
            row_id = cur.lastrowid
        if update_terms:
            _index(db, row_id, doc)
            if previous:
                _finish_deletions(db)
        return True


def _delete_where(db: sqlite3.Connection, where: str, args: tuple, *, bulk: bool = False) -> int:
    with _write(db):
        indexed = fts_available(db)
        refresh = False
        compact = False
        if bulk and indexed:
            removing = db.execute(
                f"SELECT count(*) FROM search_documents d WHERE {where}", args
            ).fetchone()[0]
            if removing >= 128:
                total = db.execute("SELECT count(*) FROM search_documents").fetchone()[0]
                # Secure FTS deletion revisits every segment for every affected token.
                # Compact small batches, or rebuild the remaining postings in one pass.
                refresh = removing * 6 >= total
                compact = True
        if indexed and not refresh:
            for row in db.execute(
                f"SELECT d.row_id,{FIELDS} FROM search_documents d WHERE {where}", args
            ):
                if compact:
                    _compact(db)
                    compact = False
                _remove(db, row[0], unpack(row[1:]))
        db.execute(
            f"""DELETE FROM search_vectors WHERE document IN (
                       SELECT d.row_id FROM search_documents d WHERE {where})""",
            args,
        )
        removed = db.execute(f"DELETE FROM search_documents AS d WHERE {where}", args).rowcount
        if refresh:
            _refresh(db)
        elif indexed and removed:
            _finish_deletions(db)
        return removed


def delete(
    db: sqlite3.Connection, doc_id: str, doc_type: str | None = None, *, scope_id: str | None = None
) -> int:
    filters = ["d.doc_id=?"]
    args = [doc_id]
    if doc_type is not None:
        filters.append("d.doc_type=?")
        args.append(doc_type)
    if scope_id is not None:
        filters.append("d.scope_id=?")
        args.append(scope_id)
    return _delete_where(db, " AND ".join(filters), tuple(args))


def delete_scope(db: sqlite3.Connection, scope_id: str) -> int:
    return _delete_where(db, "d.scope_id=?", (scope_id,), bulk=True)


def _keys(row_ids: Iterable[int]) -> Iterator[int]:
    for key in row_ids:
        if type(key) is not int or not 0 < key < 2**63:
            raise ValueError("invalid projection row")
        yield key


def delete_rows(db: sqlite3.Connection, row_ids: Iterable[int]) -> int:
    """Remove a selection from the same write transaction that read its row IDs.

    These are transient projection keys. Never cache them or accept them from
    a device. Keep the selection in SQLite to avoid parameter limits.
    """
    if not db.in_transaction:
        raise ValueError("row selection requires an active transaction")

    with _write(db):
        db.execute("CREATE TEMP TABLE IF NOT EXISTS search_removing(id INTEGER PRIMARY KEY)")
        db.execute("DELETE FROM temp.search_removing")
        db.executemany(
            "INSERT OR IGNORE INTO temp.search_removing VALUES(?)", ((k,) for k in _keys(row_ids))
        )
        count = _delete_where(db, "d.row_id IN temp.search_removing", (), bulk=True)
        db.execute("DELETE FROM temp.search_removing")
        return count


def refresh_rows(db: sqlite3.Connection, row_ids: Iterable[int]) -> int:
    """Refresh one bounded batch of lexical postings without touching vectors."""
    if not db.in_transaction:
        raise ValueError("row selection requires an active transaction")
    keys = tuple(dict.fromkeys(_keys(row_ids)))
    if len(keys) > 256:
        raise ValueError("oversized projection batch")
    if not keys or not fts_available(db):
        return 0
    slots = ",".join("?" for _ in keys)
    sql = f"SELECT d.row_id,{FIELDS} FROM search_documents d WHERE d.row_id IN ({slots})"
    with _write(db):
        for row in db.execute(sql, keys):
            _remove(db, row[0], unpack(row[1:]))
        count = 0
        for row in db.execute(sql, keys):
            _index(db, row[0], unpack(row[1:]))
            count += 1
        if count:
            _finish_deletions(db)
        return count
