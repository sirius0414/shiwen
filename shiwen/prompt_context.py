"""Require a usable question when a source contains a separate premise."""

from __future__ import annotations

from sqlite3 import Connection

from pydantic import ValidationError

from .db import val
from .knowledge import Candidate, Message, questions
from .knowledge.compare import setup_quotes
from .knowledge.rules import local_setup, user_context
from .knowledge.split_compat import fragment
from .knowledge.text import clean_list_prefix
from .learning.exercise import usable_setup


def available(candidate: Candidate) -> bool:
    """The answer and other qualifications must stay hidden until reveal."""
    return usable_setup(
        candidate.question,
        candidate.answer,
        candidate.conditions,
        candidate.exceptions,
        setup_quotes(candidate),
    )


def missing(db: Connection, vid: str) -> bool:
    """Detect an omitted premise in an already authorized, visible version.

    Only the source question can supply the missing evidence. An answer or
    another turn that uses the same words cannot repair the source.
    """
    parts = db.execute(
        """SELECT e.start,e.end,r.id,r.text,m.split_version,v.conditions,
                  CASE WHEN v.manual THEN v.question END
           FROM evidence e CROSS JOIN versions v ON v.id=e.version_id
           CROSS JOIN revisions r ON r.id=e.revision_id
           CROSS JOIN messages m ON m.id=r.message_id
           WHERE e.version_id=? AND e.usage='question' AND (e.start>0 OR m.split_version<3)
             AND e.revision_id=v.anchor_id AND m.head=r.id AND m.role='user' LIMIT 2""",
        (vid,),
    ).fetchall()
    if len(parts) != 1:
        return False
    start, end, ref, text, version, conditions, edited = parts[0]
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text):
        return True
    # Manual versions include edits to the answer or scope alone. Only a
    # rewritten prompt supersedes the original question for this check.
    if edited is not None and clean_list_prefix(edited) != clean_list_prefix(text[start:end]):
        return False
    if fragment(text, version, start, end):
        return True
    if not text[:start].strip():
        return False
    message = Message(ref=ref, role="user", text=text, split_version=version)
    _, spans = questions(message)
    if len(spans) != 1 or (spans[0].start, spans[0].end) != (start, end):
        return False
    clauses = user_context(message, spans)
    if extra := local_setup(message, spans):
        clauses = (*clauses, extra)
    for clause in clauses:
        if clause.end > start:
            continue
        if clause.quote not in conditions.splitlines() or not val(
            db,
            """SELECT 1 FROM evidence WHERE version_id=? AND revision_id=?
                 AND start=? AND end=? AND usage='condition'""",
            (vid, ref, clause.start, clause.end),
        ):
            return True
    return False


def hidden(db: Connection, vid: str) -> bool:
    body = val(
        db,
        """SELECT v.candidate FROM versions v WHERE v.id=? AND EXISTS(
           SELECT 1 FROM evidence e WHERE e.version_id=v.id AND e.revision_id=v.anchor_id
           AND e.usage='condition')""",
        (vid,),
    )
    if not body:
        return False
    try:
        return not available(Candidate.model_validate_json(body))
    except ValidationError:
        return True


def adds_only_setup(old: Candidate, proposal: Candidate) -> bool:
    """Recognize a local repair of a previously uncited premise on the exact same revision."""
    if (
        old.part_id != proposal.part_id
        or old.origin not in {"rules", "model"}
        or proposal.origin not in {"rules", "model"}
        or (old.reason != proposal.reason and "model" in {old.origin, proposal.origin})
        or old.correction
        or proposal.correction
        or old.status not in {"ready", "reference", "uncertain"}
        or proposal.status not in {"ready", "reference", "uncertain"}
        or (old.question, old.answer, old.scope, old.subject, old.exceptions)
        != (proposal.question, proposal.answer, proposal.scope, proposal.subject, proposal.exceptions)
    ):
        return False
    before, after = set(old.evidence), set(proposal.evidence)
    if not before < after:
        return False
    added = after - before
    supplied = set(setup_quotes(proposal))
    if not all(e.usage == "condition" and e.role == "user" and e.quote in supplied for e in added):
        return False
    return set(proposal.conditions) == set(old.conditions) | {e.quote for e in added}
