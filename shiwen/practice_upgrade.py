"""Recheck old automatic practice permissions locally, a bounded page at a time."""

from __future__ import annotations

from sqlite3 import Connection
from time import monotonic

from . import learning, projection, prompt_context
from .db import rows, update, val
from .knowledge.policy import allowed_for_practice, claim_kind
from .knowledge.text import clean_list_prefix

_PAGE = 32
_SECONDS = 0.04


def stage(db: Connection) -> None:
    """Use IDs and citation offsets only, including when a source is closed.

    An inactive alternative can become current if its owner resolves a conflict
    or removes a newer source. Defer reading it until it actually returns.
    """
    db.execute("""
        WITH candidates AS (
            SELECT k.scope_id,v.id,v.id<>k.active_id AS inactive,
                   NOT v.manual AND k.active_id=v.id AND v.status='pending' AND v.reviewable AS check_answer,
                   EXISTS (
                      SELECT 1 FROM evidence e WHERE e.version_id=v.id AND e.revision_id=v.anchor_id
                      AND e.usage='question' AND (e.start>0 OR EXISTS (
                          SELECT 1 FROM revisions r JOIN messages m ON m.id=r.message_id
                          WHERE r.id=e.revision_id AND m.split_version<3
                      ))
                   ) AS check_prompt
            FROM versions v JOIN knowledge k ON k.id=v.knowledge_id
        )
        INSERT INTO practice_checks(scope_id,version_id,waiting,check_prompt)
        SELECT scope_id,id,inactive,check_prompt FROM candidates WHERE check_prompt OR check_answer
        ON CONFLICT(version_id) DO UPDATE SET waiting=excluded.waiting,check_prompt=excluded.check_prompt
        WHERE practice_checks.waiting<>excluded.waiting OR practice_checks.check_prompt<>excluded.check_prompt
    """)


def hold_old_split(db: Connection, kid: str, vid: str, anchor_id: str) -> None:
    """A late reply or a re-extraction can produce a new version on an old split."""
    if not val(
        db,
        """SELECT 1 FROM revisions r JOIN messages m ON m.id=r.message_id
                       WHERE r.id=? AND m.split_version<3 AND m.role='user'""",
        (anchor_id,),
    ):
        return
    if prompt_context.missing(db, vid):
        db.execute(
            """INSERT OR IGNORE INTO practice_checks(scope_id,version_id,waiting,check_prompt)
               SELECT scope_id,?,1,1 FROM knowledge WHERE id=?""",
            (vid, kid),
        )


def inherit(db: Connection, previous: str, current: str) -> None:
    """Editing an answer or its scope cannot supply a missing question premise."""
    held = db.execute(
        """SELECT k.scope_id,prior.question,v.question,p.check_prompt FROM practice_checks p
           JOIN versions prior ON prior.id=p.version_id
           JOIN versions v ON v.id=?
           JOIN knowledge k ON k.id=v.knowledge_id
           WHERE p.version_id=?""",
        (current, previous),
    ).fetchone()
    if held and clean_list_prefix(held[1]) == clean_list_prefix(held[2]):
        db.execute(
            "INSERT OR IGNORE INTO practice_checks(scope_id,version_id,check_prompt) VALUES(?,?,?)",
            (held[0], current, held[3]),
        )


def count(db: Connection) -> int:
    """Count local work in enabled sources without loading a question or an answer."""
    return val(
        db,
        """SELECT count(*) FROM scopes s CROSS JOIN practice_checks p
        ON p.scope_id=s.id AND p.waiting=0 WHERE s.enabled""",
    )


def _allowed(db: Connection, vid: str) -> bool:
    question, answer, conditions, exceptions = db.execute(
        "SELECT question,answer,conditions,exceptions FROM versions WHERE id=?", (vid,)
    ).fetchone()
    return allowed_for_practice(
        question,
        answer,
        claim_kind(question, answer),
        conditions=conditions.splitlines(),
        exceptions=exceptions.splitlines(),
    ) and not (conditions and prompt_context.hidden(db, vid))


def step(db: Connection, at: int, scope_id: str | None = None) -> bool:
    """Check automatic answers and hold incomplete prompts until a new version supplies the premise."""
    # Avoid preparing the visibility query while only dormant checks remain.
    if not val(
        db,
        """SELECT 1 FROM scopes s CROSS JOIN practice_checks p
           ON p.scope_id=s.id AND p.waiting=0
           WHERE s.enabled AND (? IS NULL OR s.id=?) LIMIT 1""",
        (scope_id, scope_id),
    ):
        return False
    page = rows(
        db,
        """SELECT p.version_id,v.knowledge_id,
                  (k.active_id=v.id) AS current,
                  (NOT v.manual AND v.status='pending' AND v.reviewable) AS check_answer,
                  EXISTS(SELECT 1 FROM visible_versions x WHERE x.version_id=v.id) AS visible
           FROM scopes s CROSS JOIN practice_checks p ON p.scope_id=s.id
           JOIN versions v ON v.id=p.version_id JOIN knowledge k ON k.id=v.knowledge_id
           WHERE s.enabled AND p.waiting=0 AND (? IS NULL OR s.id=?)
           ORDER BY s.rowid,p.version_id LIMIT ?""",
        (scope_id, scope_id, _PAGE),
    )
    deadline = monotonic() + _SECONDS
    for item in page:
        vid = item["version_id"]
        wait = not (item["current"] and item["visible"])
        if not wait:
            wait = prompt_context.missing(db, vid)
            decline = item["check_answer"] and (wait or not _allowed(db, vid))
            if decline:
                update(db, "versions", vid, status="review", reviewable=0)
                projection.index_version(db, item["knowledge_id"])
            if wait or decline:
                learning.invalidate(db, at, version_id=vid)
        if wait:
            # Hidden mirrors and missing premises can only change on a new
            # projection. Preserve confirmation and completed scores meanwhile.
            db.execute("UPDATE practice_checks SET waiting=1 WHERE version_id=?", (vid,))
        else:
            db.execute("DELETE FROM practice_checks WHERE version_id=?", (vid,))
        if monotonic() >= deadline:
            break
    return bool(page)
