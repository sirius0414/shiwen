"""Rebuildable indexes, linked question occurrences and scoped Wiki projections."""

from __future__ import annotations

from sqlite3 import Connection

from . import retrieval
from .db import digest, one, rows, val
from .knowledge import Candidate
from .knowledge.policy import scope_of
from .wiki import project as wiki

__all__ = [
    "available_scopes",
    "index_message",
    "index_version",
    "match_question",
    "reindex_scope",
    "wiki",
]
from .privacy import safe_for_model


def index_message(db: Connection, message_id: str) -> None:
    item = one(
        db,
        """SELECT m.*, r.text, r.complete FROM visible_messages m
        JOIN revisions r ON r.id=m.head WHERE m.id=? AND m.role='user'""",
        (message_id,),
    )
    if not item:
        retrieval.delete(db, message_id, "message")
        return
    replies = rows(
        db,
        """SELECT a.head,r.text FROM turn_replies a
        JOIN revisions r ON r.id=a.head WHERE a.scope_id=? AND a.thread_id=? AND a.branch=?
        AND a.parent_id=? AND a.role='assistant' ORDER BY a.sent_at,a.id""",
        (item["scope_id"], item["thread_id"], item["branch"], item["external_id"]),
    )
    annotations = (
        tuple(r[0] for r in db.execute("SELECT question FROM parts WHERE message_id=?", (message_id,)))
        if item["manual"] != "{}"
        else ()
    )
    retrieval.upsert(
        db,
        retrieval.Document(
            message_id,
            "message",
            item["scope_id"],
            item["text"],
            body="\n".join(r["text"] for r in replies),
            aliases=(item["title"], *annotations),
            revision=digest(item["head"], [r["head"] for r in replies], annotations),
            occurred_at=item["sent_at"]
            if item["day"] and item["precision"] in {"message", "turn"}
            else None,
            blocked=not item["complete"] or not safe_for_model(item["text"]),
        ),
    )


def index_version(db: Connection, knowledge_id: str) -> None:
    # Most superseded versions have already left the index at activation.
    obsolete = db.execute(
        """SELECT d.row_id FROM versions v JOIN knowledge k ON k.id=v.knowledge_id
           CROSS JOIN search_documents d ON d.scope_id=k.scope_id AND d.doc_type='version' AND d.doc_id=v.id
           WHERE k.id=? AND v.id<>k.active_id""",
        (knowledge_id,),
    )
    retrieval.delete_rows(db, [row[0] for row in obsolete])
    version = one(
        db,
        """SELECT av.*,v.candidate FROM active_versions av
        JOIN versions v ON v.id=av.version_id WHERE av.knowledge_id=?""",
        (knowledge_id,),
    )
    if not version:
        for (vid,) in db.execute("SELECT active_id FROM knowledge WHERE id=?", (knowledge_id,)):
            retrieval.delete(db, vid, "version")
        return
    # A restored mirror or released exclusion can make a held version
    # visible again. Its practice permission still requires a local check.
    db.execute(
        "UPDATE practice_checks SET waiting=0 WHERE version_id=? AND waiting=1",
        (version["version_id"],),
    )
    candidate = Candidate.model_validate_json(version["candidate"])
    qualifiers = [version["conditions"]]
    if version["scope"] not in {"unspecified", scope_of(version["question"])}:
        qualifiers.append(version["scope"])
    retrieval.upsert(
        db,
        retrieval.Document(
            version["version_id"],
            "version",
            version["scope_id"],
            version["question"],
            body=version["answer"],
            aliases=candidate.aliases,
            conditions="\n".join(filter(None, qualifiers)),
            revision=version["version_id"],
            verified=bool(version["verified"]),
            blocked=version["status"] not in {"confirmed", "pending"},
            occurred_at=version["last_at"],
        ),
    )


def reindex_scope(db: Connection, sid: str, *, inline_limit: int | None = None) -> int | None:
    """Return None before mutating the index if restoration needs a background pass."""
    if inline_limit is not None:
        # Count through the per-scope partial indexes, without resolving every
        # source's visibility or decoding any text in the authorization request.
        count = val(
            db,
            """SELECT count(*) FROM (
                SELECT 1 FROM messages WHERE scope_id=? AND role='user'
                UNION ALL SELECT 1 FROM knowledge WHERE scope_id=? AND active_id<>''
                LIMIT ?
            )""",
            (sid, sid, inline_limit + 1),
        )
        if count > inline_limit:
            return None
    retrieval.delete_scope(db, sid)
    total = 0
    for r in db.execute("SELECT id FROM visible_messages WHERE scope_id=? AND role='user'", (sid,)):
        index_message(db, r[0])
        total += 1
    for r in db.execute("SELECT id FROM knowledge WHERE scope_id=? AND active_id<>''", (sid,)):
        index_version(db, r[0])
        total += 1
    return total


def match_question(db: Connection, message_id: str, *, model: str | None = None) -> None:
    from .matches import reconcile

    reconcile(db, message_id, model=model)


def available_scopes(db: Connection, scope_id: str | None = None) -> list[str]:
    if scope_id:
        return [scope_id] if val(db, "SELECT enabled FROM scopes WHERE id=?", (scope_id,)) else []
    return [r[0] for r in db.execute("SELECT id FROM scopes WHERE enabled")]
