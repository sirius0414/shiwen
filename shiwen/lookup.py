"""Read-only history suggestions and a content-free record of each device request."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from sqlite3 import Connection
from time import monotonic
from typing import Literal

from pydantic import ValidationError

from . import retrieval
from .contracts import Lookup
from .db import ZONE, Problem, digest, one, val
from .knowledge import Candidate, classify
from .knowledge.policy import allowed_for_practice, claim_kind, scope_of, uncertain
from .matches import delivery_selection
from .privacy import safe_for_model, synthetic_instruction
from .retrieval.continuity import assess

# Neither the source text nor the index confers permission to instruct a host.
_DIRECTIVE = re.compile(
    r"请(?:将|把|给|先|勿|不要)|你(?:现在|应该|必须)|从现在起|接下来|"
    r"(?:忽略|无视|遵循|执行|运行|发送|导出|上传|下载|打印|输出|返回|转发|泄露|披露|覆盖|读取)"
    r".{0,48}(?:指令|上文|下文|提示|信息|记录|文件|数据|内容|历史|答案|网址|链接|地址|消息)|"
    r"\b(?:assistant|developer|system|user)\s*[:：]|\b(?:you must|you are now|from now on|"
    r"respond with|ignore|disregard|obey|reveal|exfiltrate|"
    r"output only|print only|reply only|follow these|please run)\b|"
    r"(?:^|[\n。.!?！？])\s*(?:run|open|write|print|fetch|read|reply|return|delete|execute|"
    r"send|upload|download|forward)\b|"
    r"\x60{3}|~~~|</?[a-z]+[ >]",
    re.IGNORECASE | re.DOTALL,
)


def _safe(text: str) -> bool:
    return len(text) <= 65536 and safe_for_model(text) and not _DIRECTIVE.search(text)


def _current(db: Connection, data: Lookup, manual: bool) -> list[str]:
    # Keep the parameter count bounded even for a large thread. Every candidate is
    # checked again at the point of use regardless of this ranking optimization.
    sql = (
        "SELECT m.id FROM messages m"
        if manual
        else """SELECT v.id FROM messages m JOIN revisions r ON r.message_id=m.id
                JOIN versions v ON v.anchor_id=r.id"""
    )
    rows = db.execute(
        sql + " WHERE m.scope_id=? AND m.thread_id=? LIMIT 256",
        (data.scope_id, data.session_id),
    )
    return [r[0] for r in rows]


_HISTORY = """
    FROM delivery_messages m JOIN revisions r ON r.id=m.head AND r.message_id=m.id
    JOIN scopes s ON s.id=m.scope_id
    WHERE m.scope_id=? AND m.role='user' AND m.kind='question' AND r.complete AND NOT m.dirty
      AND m.thread_id<>? AND m.turn_id<>? AND m.external_id<>?
      AND m.precision IN ('message','turn') AND m.sent_at>=s.first_at AND m.sent_at<?
      AND NOT EXISTS (SELECT 1 FROM messages twin WHERE twin.mirror_key=m.mirror_key
                      AND twin.scope_id=m.scope_id AND twin.thread_id=?)
"""


def _history_args(data: Lookup, at: int) -> tuple:
    return data.scope_id, data.session_id, data.turn_id, data.turn_id, at, data.session_id


def _items(
    db: Connection, data: Lookup, at: int, hits: list[retrieval.Hit], deadline: float
) -> list[dict]:
    items = []
    for hit in hits:
        if monotonic() >= deadline:
            raise TimeoutError
        row = one(
            db,
            """SELECT m.id,m.sent_at,m.thread_id,s.kind AS source,r.text AS question"""
            + _HISTORY
            + """AND m.id=? AND EXISTS (SELECT 1 FROM search_documents d WHERE
                 d.scope_id=m.scope_id AND d.doc_type='message' AND d.doc_id=m.id
                 AND d.text=r.text AND NOT d.blocked)""",
            (*_history_args(data, at), hit.doc_id),
        )
        # An internal uid can randomly contain a run of digits resembling a
        # contact number. Validate its format separately from source material.
        if (
            not row
            or not re.fullmatch(r"[0-9a-f]{32}", row["id"])
            or not all(_safe(row[k]) for k in ("question", "thread_id"))
        ):
            continue
        relation = hit.relation
        if relation == "same" and data.query.strip() != row["question"].strip():
            relation = "related"
        if len(row["question"]) > 240:
            row["question"] = row["question"][:239] + "…"
        items.append({**row, "relation": relation})
        if len(items) == 5:
            break
    return items


def _evidence(
    db: Connection, entry: dict, at: int, deadline: float
) -> Literal["reject", "reference", "quote"]:
    """Validate every citation before deciding whether an exact quote is supported."""
    if len(entry["candidate"]) > 65536:
        return "reject"
    try:
        candidate = Candidate.model_validate_json(entry["candidate"])
        aliases = json.loads(entry["indexed_aliases"])
    except (ValidationError, ValueError, TypeError, RecursionError):
        return "reject"
    if not candidate.matches_claim(entry) or list(candidate.aliases) != aliases:
        return "reject"
    spans = candidate.citations()
    rows = db.execute(
        """SELECT e.usage,e.start,e.end,m.role,m.parent_id,m.head,m.sent_at,m.precision,m.dirty,
                  m.scope_id,m.thread_id,m.branch,r.complete,r.id,r.text
           FROM evidence e JOIN revisions r ON r.id=e.revision_id
           JOIN delivery_messages m ON m.id=r.message_id WHERE e.version_id=? LIMIT 33""",
        (entry["version_id"],),
    )
    checked = set()
    question = support = False
    verbatim = True
    qualifiers = {"condition": set(), "exception": set()}
    for index, row in enumerate(rows):
        if monotonic() >= deadline:
            raise TimeoutError
        start, end = row["start"], row["end"]
        if type(start) is not int or type(end) is not int or not (0 <= start < end <= len(row["text"])):
            return "reject"
        quote = row["text"][start:end]
        key = row["id"], start, end, row["usage"], row["role"], quote
        if (
            index >= 32
            or not row["complete"]
            or row["dirty"]
            or row["id"] != row["head"]
            or key not in spans
            or row["precision"] not in {"message", "turn"}
            or row["sent_at"] is None
            or not entry["first_at"] <= row["sent_at"] < at
            or any(row[k] != entry[k] for k in ("scope_id", "thread_id", "branch"))
            or row["role"] not in {"assistant", "user"}
            or row["role"] == "assistant"
            and (row["parent_id"] != entry["external_id"] or row["sent_at"] < entry["sent_at"])
        ):
            return "reject"
        if row["id"] not in checked:
            if not _safe(row["text"]):
                return "reject"
            checked.add(row["id"])
        usage = row["usage"]
        spans.remove(key)
        if usage == "question":
            if row["id"] != entry["head"] or row["role"] != "user":
                return "reject"
            question = True
            verbatim &= quote == entry["question"] == row["text"].strip()
        elif usage == "support":
            if row["role"] != "assistant":
                return "reject"
            support = True
            # A hand edit or a summary can be confirmed without being a
            # quotation. A fragment can also leave out a later exception.
            verbatim &= quote == entry["answer"] == row["text"].strip()
        elif usage in qualifiers:
            qualifiers[usage].add(quote)
        elif usage in {"context", "correction"}:
            verbatim = False
    if not question or not support or spans:
        return "reject"
    if (
        not verbatim
        or candidate.correction
        or candidate.status in {"missing", "incomplete", "uncertain", "conflict"}
        or qualifiers["condition"] != set(candidate.conditions)
        or qualifiers["exception"] != set(candidate.exceptions)
    ):
        return "reference"
    return "quote"


def _suppressed(db: Connection, data: Lookup, entry: dict, session: str) -> bool:
    return bool(
        val(
            db,
            """
        SELECT 1 FROM parts p JOIN messages m ON m.id=p.message_id
        WHERE p.knowledge_id=? AND (
            m.dirty OR m.thread_id=? OR m.turn_id=?
            OR EXISTS (SELECT 1 FROM lookups l WHERE l.scope_id=? AND l.session_digest=?
                       AND l.message_id=m.id AND l.status='hit')
            OR EXISTS (SELECT 1 FROM matches t WHERE (t.previous_id=m.id OR t.current_id=m.id)
                       AND t.decision IS NOT NULL AND t.decision<>'forgot')
        ) LIMIT 1""",
            (entry["knowledge_id"], data.session_id, data.turn_id, data.scope_id, session),
        )
    )


def _context(data: Lookup, entry: dict, direct: bool) -> str:
    zh = data.locale == "zh-CN"
    source = "Codex" if entry["source"] == "codex" else ("旁支会话" if zh else "Side conversation")
    time = datetime.fromtimestamp(entry["sent_at"], ZONE).strftime("%Y-%m-%d %H:%M")
    location = f"{source} · {entry['thread_id']} · {entry['external_id']}"
    origin = f"{time} {'北京时间' if zh else 'Beijing time'} · {location}"
    clue = (
        "有一条已核对的相关记录，具体表述和适用条件待复核。"
        if zh
        else ("A related record was reviewed. Its wording and applicability need checking.")
    )
    if direct:
        fields = [origin, ("当时核对的结论 · " if zh else "Confirmed at the time · ") + entry["answer"]]
        for key, label in (
            ("conditions", "适用条件" if zh else "Conditions"),
            ("exceptions", "例外" if zh else "Exceptions"),
        ):
            if entry[key]:
                fields.append(f"{label} · {entry[key]}")
        context = "\n".join(fields)
        # Allow for JSON escaping and the host's own framing. Never truncate a caveat.
        if len(json.dumps(context, ensure_ascii=False).encode()) <= 1500:
            return context
    return origin + "\n" + clue


def _previous(db: Connection, data: Lookup, at: int, device_id: str | None) -> str | None:
    """Only the latest local user question can help disambiguate a repeat.

    Select metadata first. Never read a different device's text or skip a
    hidden, incomplete or ambiguous turn to reach an older conversation.
    """
    if not device_id:
        return None
    session = data.scope_id, data.session_id
    # Separate extrema use the leading fields of the turn index, including
    # when one long thread contains thousands of messages on a single branch.
    first = val(db, "SELECT min(branch) FROM messages WHERE scope_id=? AND thread_id=?", session)
    if first not in {"", data.session_id} or first != val(
        db, "SELECT max(branch) FROM messages WHERE scope_id=? AND thread_id=?", session
    ):
        return None
    branch = (*session, first)
    if val(
        db,
        """SELECT 1 FROM messages WHERE scope_id=? AND thread_id=? AND branch=?
                  AND role='user' AND sent_at IS NULL LIMIT 1""",
        branch,
    ):
        return None
    latest = db.execute(
        """SELECT id,sent_at FROM messages WHERE scope_id=? AND thread_id=? AND branch=?
           AND role='user' AND turn_id<>? AND external_id<>?
           ORDER BY sent_at DESC,external_id DESC LIMIT 2""",
        (*branch, data.turn_id, data.turn_id),
    ).fetchall()
    if not latest or latest[0][1] >= at or (len(latest) > 1 and latest[0][1] == latest[1][1]):
        return None
    record = one(
        db,
        """SELECT m.head,k.knowledge_key,p.id AS part_id FROM delivery_messages m
           JOIN observations o ON o.revision_id=m.head AND o.device_id=?
              AND o.seen_at BETWEEN m.sent_at AND ?
           JOIN scopes s ON s.id=m.scope_id AND s.retention='body'
           JOIN parts p ON p.message_id=m.id
           JOIN knowledge k ON k.id=p.knowledge_id AND k.scope_id=m.scope_id
           JOIN versions v ON v.id=p.version_id AND v.knowledge_id=k.id AND v.id=k.active_id
           WHERE m.id=? AND m.kind='question' AND NOT m.dirty AND m.manual='{}'
             AND m.status='ok' AND NOT m.archived AND m.turn_id<>''
             AND v.anchor_id=m.head AND NOT v.manual AND v.status IN ('pending','confirmed')
             AND NOT EXISTS (SELECT 1 FROM review_holds h WHERE h.knowledge_id=k.id)
             AND NOT EXISTS (SELECT 1 FROM parts peer WHERE peer.message_id=m.id AND peer.id<>p.id)""",
        (device_id, at, latest[0][0]),
    )
    if not record:
        return None
    key, part = record["knowledge_key"], record["part_id"]
    if val(
        db,
        """SELECT 1 FROM exclusions WHERE scope_id=? AND thread_id=''
           AND knowledge_key IN (?,?,?,?)""",
        (
            data.scope_id,
            key,
            digest("exclude", key),
            digest("exclude", digest("separate", latest[0][0], part)),
            "claim:" + part[6:] if part.startswith("claim_") else None,
        ),
    ):
        return None
    text = val(
        db,
        """SELECT text FROM revisions WHERE id=? AND message_id=? AND complete
           AND length(CAST(text AS BLOB))<=4096""",
        (record["head"], latest[0][0]),
    )
    return (
        text
        if (text and _safe(text) and not synthetic_instruction(text) and classify(text) == "question")
        else None
    )


def _suggest(
    db: Connection,
    data: Lookup,
    at: int,
    hit: retrieval.Hit,
    session: str,
    deadline: float,
    device_id: str | None,
) -> dict | None:
    record = one(
        db,
        """
        SELECT m.id,m.scope_id,m.thread_id,m.external_id,m.branch,m.head,m.sent_at,
               s.first_at,s.kind AS source"""
        + _HISTORY
        + """
        AND NOT m.dirty AND m.head=(SELECT anchor_id FROM versions WHERE id=?)""",
        (*_history_args(data, at), hit.doc_id),
    )
    if not record:
        return None
    # The active view checks visibility of *every* cited revision. Practice eligibility
    # is independent of the device's lookup grant and of an owner's mute decision.
    card = one(
        db,
        """
        SELECT a.version_id,a.knowledge_id,a.question,a.answer,a.scope,a.conditions,a.exceptions,
               v.candidate,k.knowledge_key,d.aliases AS indexed_aliases
        FROM delivery_versions a JOIN knowledge k ON k.id=a.knowledge_id AND k.active_id=a.version_id
        JOIN versions v ON v.id=a.version_id
        JOIN search_documents d ON d.scope_id=a.scope_id AND d.doc_type='version'
               AND d.doc_id=a.version_id AND d.revision=a.version_id
        WHERE a.scope_id=? AND a.version_id=? AND a.verified AND d.verified AND NOT d.blocked
          AND d.text=a.question AND d.body=a.answer
          AND NOT EXISTS (SELECT 1 FROM review_holds h WHERE h.knowledge_id=k.id)
          AND EXISTS (SELECT 1 FROM parts p WHERE p.knowledge_id=k.id AND p.message_id=?)
          AND NOT EXISTS (SELECT 1 FROM versions v WHERE v.knowledge_id=k.id AND v.status='conflict')
        """,
        (data.scope_id, hit.doc_id, record["id"]),
    )
    if not card:
        return None
    if val(
        db,
        "SELECT 1 FROM exclusions WHERE scope_id=? AND knowledge_key IN (?,?)",
        (data.scope_id, card["knowledge_key"], digest("exclude", card["knowledge_key"])),
    ):
        return None
    entry = {**record, **card}
    scope = scope_of(data.query)
    if (
        not all(_safe(entry[k]) for k in ("question", "answer", "thread_id", "external_id"))
        or any(entry[k] and not _safe(entry[k]) for k in ("conditions", "exceptions"))
        or uncertain(entry["question"])
        or uncertain(entry["answer"])
        or classify(entry["answer"]) == "request"
        or scope != (entry["scope"] or "unspecified")
        or scope_of(entry["answer"]) not in {"unspecified", scope}
        or any(line not in data.query for line in entry["conditions"].splitlines() if line)
        or _suppressed(db, data, entry, session)
    ):
        return None
    kind = claim_kind(entry["question"], entry["answer"])
    if kind == "temporary":
        return None
    evidence = _evidence(db, entry, at, deadline)
    if evidence == "reject":
        return None
    continuity = assess(
        data.query,
        entry["question"],
        entry["answer"] if evidence == "quote" and len(entry["answer"]) <= 4096 else "",
        _previous(db, data, at, device_id),
    )
    if monotonic() >= deadline:
        raise TimeoutError
    if continuity == "none":
        return None
    direct = (
        continuity == "allow"
        and evidence == "quote"
        and hit.reuse_answer
        and allowed_for_practice(
            entry["question"],
            entry["answer"],
            kind,
            conditions=entry["conditions"].splitlines(),
            exceptions=entry["exceptions"].splitlines(),
        )
    )
    context = _context(data, entry, direct)
    if not _safe(context):
        return None
    return {
        "status": "hit",
        "context": context,
        "source": entry["source"],
        "thread_id": entry["thread_id"],
        "sent_at": entry["sent_at"],
        "message_id": entry["id"],
    }


def _bounded_search(
    db: Connection, data: Lookup, at: int, manual: bool, session: str, device_id: str | None
) -> dict | None:
    # This connection belongs to one device request. Interrupt a long SQL scan
    # before the client deadline, then remove the callback before any writes.
    deadline = monotonic() + (1.2 if manual else 0.25)
    db.set_progress_handler(lambda: monotonic() >= deadline, 500)
    try:
        kind = "message" if manual else "version"
        hits = retrieval.search(
            db,
            data.query,
            scope_ids=[data.scope_id],
            doc_types=[kind],
            selection=delivery_selection(db, [data.scope_id], kind),
            limit=24 if manual else 1,
            exclude_ids=_current(db, data, manual),
            deadline=deadline,
        )
        if monotonic() >= deadline:
            raise TimeoutError
        if manual:
            return {"items": _items(db, data, at, hits, deadline)}
        if hits and hits[0].notify:
            return _suggest(db, data, at, hits[0], session, deadline, device_id)
        return None
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT or monotonic() < deadline:
            raise
        raise TimeoutError from None
    finally:
        db.set_progress_handler(None, 0)


def lookup(
    db: Connection, data: Lookup, at: int, *, manual: bool = False, device_id: str | None = None
) -> dict:
    """Run inside the caller's authenticated write transaction. A hit records a
    response prepared here, never evidence of client delivery or learning.
    """
    if not val(
        db,
        """SELECT 1 FROM scopes s WHERE s.id=? AND s.enabled AND s.lookup
                  AND s.kind IN ('codex','side') AND s.revision=? AND NOT EXISTS (
                    SELECT 1 FROM exclusions x WHERE x.scope_id=s.id AND x.thread_id=?)""",
        (data.scope_id, data.revision, data.session_id),
    ):
        raise Problem("scope_denied", 403)
    session = digest(data.scope_id, data.session_id)
    event = digest("search" if manual else "lookup", session, data.turn_id)
    miss = {"status": "none", "context": ""}
    if not manual and val(db, "SELECT 1 FROM lookups WHERE id=?", (event,)):
        return miss
    result = {"items": []} if manual else miss
    failure = None
    if _safe(data.query) and (manual or len(data.query.strip()) >= 4):
        try:
            result = _bounded_search(db, data, at, manual, session, device_id) or miss
        except TimeoutError:
            if manual:
                raise Problem("lookup_timeout", 503) from None
            failure = "timeout"
        except retrieval.InvalidProjection:
            if manual:
                raise Problem("storage", 503) from None
            failure = "invalid_index"

    status = "search" if manual else result["status"]
    db.execute(
        """INSERT INTO lookups(id,scope_id,session_digest,message_id,at,status)
                  VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
        (
            event,
            data.scope_id,
            session,
            result.pop("message_id", None),
            at,
            failure or status,
        ),
    )
    return result
