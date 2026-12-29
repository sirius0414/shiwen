"""Match knowledge exclusions against their original, redacted source occurrences."""

from __future__ import annotations

import re
from sqlite3 import Connection

from . import knowledge_exclusion, lineage
from .contracts import Incoming
from .db import Problem, digest, rows, uid, val
from .knowledge import Candidate, Evidence
from .knowledge.policy import identity, scope_of, subject_of
from .knowledge.split_compat import changes, counterparts
from .knowledge.text import identifier, part_key


def extend_thread(db: Connection) -> None:
    """Follow source-bound identities and replies, never similar text or a reply's parent."""
    db.execute("CREATE TEMP TABLE rm_related AS " + lineage.related(include_replies=True))
    db.execute("INSERT OR IGNORE INTO rm_message SELECT value,1 FROM rm_related WHERE NOT is_key")


def _locator(sid: str, thread: str, branch: str, external: str, role: str) -> str:
    prefix = "mirror-turn:" if role == "user" else "mirror-item:"
    return prefix + digest(sid, thread, branch, external)


def exclude_mirrors(db: Connection, sid: str, thread: str) -> None:
    """Keep the keys private. Restoring a thread removes all its dependent markers."""

    def identifiers():
        for (key,) in db.execute("SELECT value FROM rm_related WHERE is_key ORDER BY value"):
            yield uid(), sid, thread, "mirror:" + key
        for row in db.execute("""
                SELECT m.scope_id,m.thread_id,m.branch,m.external_id,m.role
                FROM rm_message x CROSS JOIN messages m ON m.id=x.id WHERE x.mirror
        """):
            yield uid(), sid, thread, _locator(*row)

    db.executemany(
        """INSERT INTO exclusions(id,scope_id,thread_id,knowledge_key) VALUES(?,?,?,?)
            ON CONFLICT(scope_id,thread_id,knowledge_key) DO NOTHING""",
        identifiers(),
    )


def _existing(db: Connection, sid: str, item: Incoming) -> set[str]:
    """Validate a late identity against the immutable local copy before extending a rule."""
    source = (sid, item.thread_id, item.branch, item.message_id)
    local = db.execute(
        """SELECT id,role,parent_id,sent_at,precision FROM messages
           WHERE scope_id=? AND thread_id=? AND branch=? AND external_id=?""",
        source,
    ).fetchone()
    if not local:
        if item.role != "user":
            return set()
        # The parent can arrive in a later batch than its answers.
        return {
            r[0]
            for r in db.execute(
                """SELECT id FROM messages WHERE scope_id=? AND thread_id=? AND branch=?
               AND parent_id=? AND role IN ('assistant','tool')""",
                source,
            )
        }
    mid, role, parent, sent_at, precision = local
    if (
        role != item.role
        or parent != item.parent_id
        or (precision == "message" and sent_at != item.sent_at)
    ):
        raise Problem("identity_conflict", 409)
    same = val(
        db,
        "SELECT text=? FROM revisions WHERE message_id=? AND revision=? AND complete=1",
        (item.text, mid, item.revision),
    )
    if same == 0:
        raise Problem("revision_conflict", 409)
    # A revision not present on this host cannot prove that an unrelated
    # entry with a reused identifier is the same copy.
    if same is None and not val(
        db, "SELECT 1 FROM revisions WHERE message_id=? AND complete AND text=?", (mid, item.text)
    ):
        raise Problem("identity_conflict", 409)
    return {mid}


def bind_delayed(
    db: Connection, sid: str, candidates: list[tuple[Incoming, str | None]]
) -> dict[tuple[str, str], set[str]]:
    """Record only verified aliases, returning local copies that have now been identified."""
    matches: dict[tuple[str, str], set[str]] = {}
    for item, key in candidates:
        if not key:
            continue
        owners = db.execute(
            """SELECT scope_id,thread_id FROM exclusions
               WHERE knowledge_key<>'' AND knowledge_key=? AND thread_id<>''""",
            ("mirror:" + key,),
        ).fetchall()
        if not owners:
            continue
        local = _existing(db, sid, item)
        locator = _locator(sid, item.thread_id, item.branch, item.message_id, item.role)
        for owner, thread in owners:
            if local:
                matches.setdefault((owner, thread), set()).update(local)
            db.execute(
                """INSERT INTO exclusions(id,scope_id,thread_id,knowledge_key) VALUES(?,?,?,?)
                   ON CONFLICT(scope_id,thread_id,knowledge_key) DO NOTHING""",
                (uid(), owner, thread, locator),
            )
    return matches


def blocked_copy(db: Connection, sid: str, item: Incoming, key: str | None) -> bool:
    locator = _locator(sid, item.thread_id, item.branch, item.message_id, item.role)
    parent = None
    if item.role != "user" and item.parent_id:
        parent = _locator(sid, item.thread_id, item.branch, item.parent_id, "user")
    return bool(
        val(
            db,
            "SELECT 1 FROM exclusions WHERE knowledge_key<>'' AND knowledge_key IN (?,?,?)",
            (locator, parent, "mirror:" + key if key else None),
        )
    )


def _part_marker(mid: str, part: str) -> str:
    # Existing libraries and archives store a digest of the reviewed span.
    return digest("exclude", digest("separate", mid, part))


def _anchor(candidate: Candidate) -> Evidence | None:
    """A later user correction belongs to that message, not the question it amends."""
    return next(
        (
            e
            for e in candidate.evidence
            if e.role == "user"
            and e.usage in {"question", "correction"}
            and part_key(e) == candidate.part_id
        ),
        None,
    )


def claim_marker(db: Connection, mid: str, candidate: Candidate) -> str | None:
    """Identify one answer to a question, independently of either revision number."""
    question = _anchor(candidate)
    if not question or not question.quote:
        return None
    support = {e.ref for e in candidate.evidence if e.usage == "support" and e.role == "assistant"}
    if len(support) != 1:
        return None
    source = val(db, "SELECT message_id FROM revisions WHERE id=?", (support.pop(),))
    text = val(db, "SELECT text FROM revisions WHERE message_id=? AND id=?", (mid, question.ref))
    if not source or text is None:
        return None
    ordinal = text.count(question.quote, 0, question.start)
    return "claim:" + digest(mid, question.quote, ordinal, source)


def pending_key(kid: str) -> str:
    """A shared unresolved entry must survive removal of any one occurrence."""
    return digest("unresolved-entry", kid)


def unassigned_key(db: Connection, kid: str, key: str) -> bool:
    """Recognize both shared entries and older markers tied to one source span."""
    if key == pending_key(kid):
        return True
    return any(
        key == digest("unresolved-attribution", mid, part)
        for mid, part in db.execute(
            """SELECT r.message_id,json_extract(v.candidate,'$.part_id')
            FROM versions v JOIN revisions r ON r.id=v.anchor_id WHERE v.knowledge_id=?""",
            (kid,),
        )
        if isinstance(part, str)
    )


def removal_keys(db: Connection, default_key: str) -> dict[str, str]:
    """Record exactly one independently reversible marker per removed split."""
    keys = {}
    for mid, part in db.execute("""
        SELECT x.message_id,coalesce(p.id,x.part_id) FROM separations x
        LEFT JOIN parts p ON p.message_id=x.message_id AND p.knowledge_id=x.knowledge_id
        WHERE x.id IN (SELECT id FROM rm_split WHERE removed)
    """):
        if not part.startswith("claim_"):
            keys[_part_marker(mid, part)] = "part"
            continue
        # The answer slot already contains the stable source digest. The
        # original version may have been detached or edited in the meantime.
        marker = re.fullmatch(r"claim_([a-f0-9]{64})", part)
        if marker is None:
            # A question-wide fallback would remove its peer.
            raise Problem("missing_evidence", 409)
        keys["claim:" + marker[1]] = "claim"
    if keys:
        return keys
    # An earlier undifferentiated topic may contain several independent
    # occurrences after a scenario was split. Each needs its own receipt.
    occurrences = list(
        db.execute(
            """SELECT k.id,p.message_id,p.id FROM rm_entry removed
        JOIN knowledge k ON k.id=removed.id AND k.knowledge_key=?
        JOIN parts p ON p.knowledge_id=k.id
        WHERE removed.replacement IS NULL AND p.id NOT GLOB 'history_*'
        AND p.id NOT GLOB 'basis_*' AND p.id NOT GLOB 'claim_*'""",
            (default_key,),
        )
    )
    if any(unassigned_key(db, kid, default_key) for kid in {item[0] for item in occurrences}):
        return {_part_marker(mid, slot): "part" for _, mid, slot in occurrences}
    return {digest("exclude", default_key): "knowledge"}


def list_visible(db: Connection) -> list[dict]:
    """Return user-reversible markers only. Old digests do not distinguish a part from a topic."""
    return rows(
        db,
        """SELECT x.id,x.scope_id,CASE WHEN s.enabled THEN x.thread_id ELSE '' END AS thread_id,r.created_at,
                  coalesce(r.kind, CASE WHEN x.thread_id<>'' THEN 'thread'
                                      WHEN x.knowledge_key GLOB 'claim:*' THEN 'claim'
                                      ELSE 'unknown' END) AS kind
           FROM exclusions x JOIN scopes s ON s.id=x.scope_id LEFT JOIN exclusion_receipts r ON r.exclusion_id=x.id
           WHERE x.knowledge_key NOT LIKE 'mirror%:%'
           ORDER BY r.created_at DESC,x.rowid DESC""",
    )


def _position(text: str, quote: str, ordinal: int) -> int:
    """Locate a non-overlapping occurrence without a Python loop over repeated text."""
    if ordinal == 0:
        return text.find(quote)
    if text.count(quote) <= ordinal:
        return -1
    # The smallest prefix containing the requested occurrence ends at its
    # final character. Count only in the original string, without slicing it.
    lo, hi = (ordinal + 1) * len(quote), len(text)
    while lo < hi:
        end = (lo + hi) // 2
        if text.count(quote, 0, end) <= ordinal:
            lo = end + 1
        else:
            hi = end
    return lo - len(quote)


def _topic_markers(mid: str, part: str, scope: str) -> tuple[str, str, str]:
    # Keep old span-specific exclusions effective when a later extraction
    # resolves an antecedent or the remaining scenarios have been removed.
    return (
        _part_marker(mid, part),
        digest("exclude", identity(identifier("unresolved", part), scope)),
        digest("exclude", digest("unresolved-attribution", mid, part)),
    )


def _prior_match(db: Connection, sid: str, mid: str, question: Evidence, scope: str) -> bool:
    """Resolve archived span markers without storing a second exclusion or any text."""
    if not question.quote:
        return False
    current = ordinal = None
    for revision, source in db.execute(
        "SELECT id,text FROM revisions WHERE message_id=? AND id<>?", (mid, question.ref)
    ):
        if current is None:
            current = val(
                db, "SELECT text FROM revisions WHERE message_id=? AND id=?", (mid, question.ref)
            )
            if current is None:
                return False
        start = question.start
        if source != current:
            # Extra text before a subquestion can shift its offsets. Repeated
            # identical subquestions remain separate by their order of occurrence.
            if ordinal is None:
                ordinal = current.count(question.quote, 0, start)
            start = _position(source, question.quote, ordinal)
        if start < 0:
            continue
        prior = identifier("part", revision, start, start + len(question.quote))
        if val(
            db,
            "SELECT 1 FROM exclusions WHERE scope_id=? AND thread_id='' AND knowledge_key IN (?,?,?)",
            (sid, *_topic_markers(mid, prior, scope)),
        ):
            return True
    return False


def _topic_excluded(db: Connection, sid: str, span: Evidence, scope: str) -> bool:
    marker = digest("exclude", identity(subject_of(span.quote), scope))
    return bool(
        val(
            db,
            "SELECT 1 FROM exclusions WHERE scope_id=? AND thread_id='' AND knowledge_key=?",
            (sid, marker),
        )
    )


def keep_previous_split(db: Connection, sid: str, text: str) -> int | None:
    """Keep an unremoved neighbour independent when a topic was excluded before a join."""
    if not val(db, "SELECT 1 FROM exclusions WHERE scope_id=? AND thread_id=''", (sid,)):
        return None
    for version in (1, 2):
        if any(
            _topic_excluded(db, sid, member, scope_of(member.quote))
            for _, members in changes(text, earlier=version, later=version + 1)
            for member in members
        ):
            return version
    return None


def excluded(db: Connection, message: dict, candidate: Candidate) -> bool:
    if knowledge_exclusion.excluded(db, message, candidate):
        return True
    sid, mid = message["scope_id"], message["id"]
    if not val(db, "SELECT 1 FROM exclusions WHERE scope_id=? AND thread_id=''", (sid,)):
        return False
    if candidate.knowledge_key.startswith("premise_") and val(
        db,
        "SELECT 1 FROM exclusions WHERE scope_id=? AND thread_id='' AND knowledge_key=?",
        (sid, digest("exclude", identity(candidate.subject, candidate.scope))),
    ):
        # Earlier libraries may have excluded the original undifferentiated topic.
        return True
    if val(
        db,
        "SELECT 1 FROM exclusions WHERE scope_id=? AND thread_id='' AND knowledge_key IN (?,?,?,?)",
        (
            sid,
            digest("exclude", candidate.knowledge_key),
            *_topic_markers(mid, candidate.part_id, candidate.scope),
        ),
    ):
        return True
    question = _anchor(candidate)
    if not question:
        return False
    if val(
        db,
        "SELECT 1 FROM exclusions WHERE scope_id=? AND thread_id='' AND knowledge_key GLOB 'claim:*'",
        (sid,),
    ):
        marker = claim_marker(db, mid, candidate)
        if marker and val(
            db,
            "SELECT 1 FROM exclusions WHERE scope_id=? AND thread_id='' AND knowledge_key=?",
            (sid, marker),
        ):
            return True
    # The answer can introduce a scope that was not known when the prompt
    # arrived. Recheck its exact topic under the other supported grammar.
    if question.usage == "question":
        text = val(db, "SELECT text FROM revisions WHERE id=? AND message_id=?", (question.ref, mid))
        if text and any(
            _topic_excluded(db, sid, alternative, candidate.scope)
            for alternative in counterparts(text, question.start, question.end)
        ):
            return True
    return _prior_match(db, sid, mid, question, candidate.scope)
