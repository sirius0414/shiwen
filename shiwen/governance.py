"""Session-scoped deletion previews, exports, backup controls and index maintenance."""

from __future__ import annotations

import hmac
import secrets
from collections.abc import Iterator
from sqlite3 import Connection
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import Field

from . import (
    backup,
    knowledge_exclusion,
    maintenance,
    removal,
    tasks,
)
from .auth import COOKIE, service, session
from .contracts import Identifier, Input
from .db import Problem, digest, encode, get, one, prefs, put, rows, uid
from .privacy import redact

router = APIRouter()
_PREVIEW_LIFETIME = 300
_EXPORT_LIMIT = 256 * 1024
# A restart invalidates outstanding previews without persisting user-specific tokens.
_SIGNING_KEY = secrets.token_bytes(32)


class Target(Input):
    kind: Literal["thread", "knowledge"]
    id: Identifier


class Removal(Target):
    token: str = Field(min_length=1, max_length=128)
    exclude: bool


class BackupToggle(Input):
    enabled: bool


class Rebuild(Input):
    kind: Literal["index", "knowledge"]


def _token(request: Request, db: Connection, target: Target, expires: int) -> str:
    payload = encode(
        [
            target.kind,
            target.id,
            expires,
            service(request).demo,
            digest(request.cookies.get(COOKIE, "")),
            removal.fingerprint(db),
        ]
    )
    signature = hmac.digest(_SIGNING_KEY, payload.encode(), "sha256").hex()
    return f"{expires}.{signature}"


@router.post("/removal/preview")
def preview(target: Target, request: Request) -> dict:
    with session(request, write=True) as db:
        origin = removal.plan(db, target.kind, target.id)
        expires = service(request).clock() + _PREVIEW_LIFETIME
        return {
            **removal.counts(db),
            "summary": redact(origin["summary"])[:240],
            "token": _token(request, db, target, expires),
        }


@router.post("/removal")
def remove(data: Removal, request: Request) -> dict:
    with session(request, write=True) as db:
        at = service(request).clock()
        expiry = data.token.partition(".")[0]
        if not (
            data.token.isascii() and expiry.isdecimal() and at < int(expiry) <= at + _PREVIEW_LIFETIME
        ):
            raise Problem("stale_preview", 409)
        try:
            origin = removal.plan(db, data.kind, data.id)
        except Problem as exc:
            if exc.code == "not_found":
                raise Problem("stale_preview", 409) from None
            raise
        if not hmac.compare_digest(_token(request, db, data, int(expiry)), data.token):
            raise Problem("stale_preview", 409)
        receipts = removal.exclude(db, origin, at) if data.exclude else []
        removal.apply(db, origin, at)
        put(db, "export_epoch", uid())
    service(request).pipeline.wake.set()
    return {"ok": True, "receipts": receipts}


@router.delete("/exclusions/{exclusion_id}")
def unexclude(exclusion_id: Identifier, request: Request) -> dict:
    with session(request, write=True) as db:
        record = one(
            db,
            """
            SELECT x.* FROM exclusions x JOIN scopes s ON x.scope_id=s.id AND s.enabled
            WHERE x.id=? AND x.knowledge_key NOT LIKE 'mirror%:%'
        """,
            (exclusion_id,),
            required=True,
        )
        if record["thread_id"]:
            # Removing a tombstone allows a future sync. It never restores old local copies.
            db.execute(
                "DELETE FROM exclusions WHERE scope_id=? AND thread_id=?",
                (record["scope_id"], record["thread_id"]),
            )
            removal.fence(db, record["scope_id"], service(request).clock())
        else:
            knowledge_exclusion.release(db, record["scope_id"], exclusion_id)
            db.execute("DELETE FROM exclusions WHERE id=?", (exclusion_id,))
        put(db, "export_epoch", uid())
    service(request).pipeline.wake.set()
    return {"ok": True}


@router.post("/backup")
def backup_toggle(data: BackupToggle, request: Request) -> dict:
    with session(request, write=True) as db:
        if service(request).demo:
            raise Problem("backup_demo", 403)
        try:
            backup.set_backup_enabled(db, data.enabled)
        except backup.BackupError as exc:
            raise Problem(exc.code, 409) from None
        result = backup.get_backup_status(db, now=service(request).clock())
    service(request).pipeline.wake.set()
    return result


@router.post("/rebuild")
def rebuild(data: Rebuild, request: Request) -> dict:
    plan = None
    if data.kind == "index" and not service(request).demo:
        with session(request) as db:
            plan = maintenance.embedding_plan(db, service(request).pipeline.gateway)
    with session(request, write=True) as db:
        at = service(request).clock()
        count = 0
        if data.kind == "index":
            count = maintenance.schedule(db, at, plan)
        else:
            for (mid,) in db.execute(
                """
                SELECT m.id FROM visible_messages m WHERE m.role='user'
                AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.message_id=m.id AND j.kind='rules'
                  AND j.generation=m.generation AND j.state IN ('running','queued'))
                ORDER BY m.sent_at,m.id
                """
            ):
                # Explicit rule replays do not create evidence or start model calls.
                tasks.enqueue(db, mid, at, kind="rules", manual=True, force=True)
                count += 1
    service(request).pipeline.wake.set()
    return {"queued": count}


# All exported identifiers refer to the local library. Exclude account aliases, device
# credentials, configuration, raw assistant/tool messages and internal model proposals.
_EXPORT = {
    "questions": """
        SELECT m.id AS id,m.scope_id,s.kind AS source,m.kind,m.day,m.sent_at,m.precision,
               m.title,r.text,m.domain,m.scene,r.revision,r.complete,m.archived
        FROM visible_messages m JOIN revisions r ON r.id=m.head JOIN scopes s ON s.id=m.scope_id
        -- Disqualify the role/time index. It sorts the remaining history again on every page.
        WHERE +m.role='user' AND m.id>?
    """,
    "knowledge": """
        SELECT k.id AS id,k.scope_id,k.active_id AS version_id,k.preference,k.note,
               a.question,a.answer,a.status,a.first_at,a.last_at,a.ask_count
        FROM knowledge k JOIN active_versions a ON k.id=a.knowledge_id WHERE k.id>?
    """,
    "versions": """
        SELECT v.id AS id,v.knowledge_id,v.question,v.answer,v.conditions,v.exceptions,v.reason,
               v.scope,v.domain,v.scene,v.status,v.created_at,v.manual,m.id AS question_id
        FROM versions v JOIN visible_versions a ON a.version_id=v.id
        JOIN revisions r ON r.id=v.anchor_id JOIN visible_messages m ON m.id=r.message_id
        WHERE v.id>?
    """,
    "reviews": """
        SELECT r.id AS id,r.knowledge_id,r.version_id,r.kind,r.reason,r.format_reason,r.model,
               r.day,r.offered_at,r.answered_at,
               r.prompt,r.hint_at,r.hint2_at,r.guidance,r.revealed_at,r.deferred_at,r.invalidated_at,
               r.grade,r.version,
               r.via,r.due,r.interval_seconds,r.predicted
        FROM review_attempts r JOIN visible_versions v ON v.version_id=r.version_id
            AND v.knowledge_id=r.knowledge_id AND r.scope_id=v.scope_id
        WHERE r.id>?
    """,
    "relations": """
        SELECT r.id AS id,r.from_id,r.to_id,r.kind,r.reason,r.confirmed,r.boundary,
            x.from_version_id,x.to_version_id,x.origin
        FROM relations r JOIN active_versions a ON a.knowledge_id=r.from_id
            JOIN active_versions b ON b.knowledge_id=r.to_id AND a.scope_id=b.scope_id
            LEFT JOIN relation_reviews x ON x.relation_id=r.id
        WHERE NOT r.hidden AND r.id>? AND b.status IN ('pending','confirmed')
            AND (a.status IN ('pending','confirmed') OR
                (a.status IN ('review','missing') AND r.kind='contrast' AND r.confirmed
                 AND x.relation_id IS NULL AND EXISTS(
                   SELECT 1 FROM separations p WHERE p.knowledge_id=r.from_id AND p.original_id=r.to_id
                      AND p.relation_id=r.id AND p.created_version_id=a.version_id AND p.decision='scenario')))
            AND (x.relation_id IS NULL OR
            (r.confirmed AND x.from_version_id=a.version_id AND x.to_version_id=b.version_id))
    """,
    "topic_changes": """
        SELECT c.id AS id,c.scope_id,c.ordinal,c.kind,c.source_id,c.target_id,c.title,
               c.created_at,c.undone_at
        FROM topic_changes c WHERE c.id>? AND EXISTS (
            SELECT 1 FROM topic_items i JOIN active_versions a ON a.knowledge_id=i.knowledge_id
            WHERE i.change_id=c.id AND a.scope_id=c.scope_id
        )
    """,
}
_SECTIONS = {
    "questions": ("提问记录", "Questions"),
    "knowledge": ("知识点", "Knowledge"),
    "versions": ("结论版本", "Answer versions"),
    "reviews": ("练习和自评", "Practice and self-assessment"),
    "relations": ("知识关系", "Links"),
    "topic_changes": ("主题调整记录", "Topic changes"),
}
_TEXT_FIELDS = frozenset(
    {
        "title",
        "text",
        "domain",
        "scene",
        "note",
        "question",
        "answer",
        "conditions",
        "exceptions",
        "reason",
        "scope",
        "boundary",
        "prompt",
    }
)
_GRADES = {
    "independent": ("独立答出", "Independent"),
    "assisted": ("借助提示", "Assisted"),
    "miss": ("未答出", "Missed"),
    None: ("未自评", "Ungraded"),
}


def _permission_snapshot(db: Connection) -> str:
    grants = db.execute("SELECT id,revision FROM scopes WHERE enabled ORDER BY id")
    return digest(get(db, "export_epoch", ""), [tuple(row) for row in grants])


def _check_export(db: Connection, expected: str) -> None:
    if _permission_snapshot(db) != expected:
        raise Problem("stale_export", 409)


def _batch(request: Request, section: str, last: str, expected: str) -> list[dict]:
    # Each bounded read acquires a new authorization snapshot. No connection or lock
    # stays open across a network yield, including when the client disconnects.
    with session(request) as db:
        _check_export(db, expected)
        page, used = [], 0
        for source in db.execute(_EXPORT[section] + " ORDER BY id LIMIT 64", (last,)):
            row = dict(source)
            if section == "questions":
                row["archived"] = bool(row["archived"])
            elif section == "reviews":
                row["changes"] = rows(
                    db,
                    """
                    SELECT version,at,via,grade FROM review_changes WHERE review_id=? ORDER BY version
                """,
                    (row["id"],),
                )
            elif section == "topic_changes":
                row["knowledge_ids"] = [
                    r[0]
                    for r in db.execute(
                        """
                    SELECT i.knowledge_id FROM topic_items i JOIN active_versions a
                        ON a.knowledge_id=i.knowledge_id AND a.scope_id=?
                    WHERE i.change_id=? ORDER BY i.knowledge_id
                    """,
                        (row["scope_id"], row["id"]),
                    )
                ]
            page.append(row)
            used += sum(len(v) for v in row.values() if isinstance(v, str))
            if used >= _EXPORT_LIMIT:
                break
    for record in page:
        for name in _TEXT_FIELDS.intersection(record):
            record[name] = redact(record[name])
    return page


def _markdown(section: str, item: dict, language: int) -> str:
    """Indent every untrusted line as literal text, including Markdown links and HTML."""
    text = {
        "questions": ("title", "text", "domain", "scene"),
        "knowledge": ("question", "answer", "note"),
        "versions": ("question", "answer", "conditions", "exceptions", "reason", "scope"),
        "reviews": ("prompt",),
        "relations": ("from_id", "to_id", "reason", "boundary"),
        "topic_changes": ("kind", "title"),
    }
    parts = [item["id"]]
    if item.get("archived"):
        parts.append(("已归档", "Archived")[language])
    if item.get("day"):
        parts.append(item["day"])
    if item.get("version_id"):
        parts.append(item["version_id"])
    if section == "reviews":
        parts.append(_GRADES[item["grade"]][language])
        for change in item["changes"]:
            parts.append(f"{change['at']} · {_GRADES[change['grade']][language]}")
    if section == "topic_changes":
        parts.extend(item["knowledge_ids"])
    if item.get("status"):
        parts.append(item["status"])
    parts.extend(item[field] for field in text[section] if item[field])
    return "\n".join("    " + line for part in parts for line in part.splitlines()) + "\n\n"


def _document(request: Request, markdown: bool, language: int, at: int, expected: str) -> Iterator[str]:
    yield ("# 拾问\n\n", "# Shiwen\n\n")[language] if markdown else f'{{"schema":1,"created_at":{at}'
    for section in _EXPORT:
        yield f"## {_SECTIONS[section][language]}\n\n" if markdown else f',"{section}":['
        last = ""
        while True:
            try:
                batch = _batch(request, section, last, expected)
                if not batch:
                    break
                if markdown:
                    chunk = "".join(_markdown(section, row, language) for row in batch)
                else:
                    chunk = ("," if last else "") + ",".join(map(encode, batch))
                # Formatting and redaction can take time. Recheck in a fresh transaction
                # immediately before handing the entire page to the HTTP transport.
                with session(request) as db:
                    _check_export(db, expected)
            except Problem as exc:
                if exc.code not in {"unauthorized", "stale_export"}:
                    raise
                if markdown:
                    yield ("\n## 导出未完成\n", "\n## Incomplete export\n")[language]
                else:
                    yield '],"complete":false}'
                return
            last = batch[-1]["id"]
            yield chunk
        if not markdown:
            yield "]"
    if not markdown:
        yield ',"complete":true}'


@router.get("/export")
def export(request: Request, format: Literal["json", "markdown"] = "json") -> StreamingResponse:
    if request.headers.get("x-shiwen") != "1":
        raise Problem("origin", 403)
    with session(request) as db:
        language = int(prefs(db).locale == "en")
        at = service(request).clock()
        expected = _permission_snapshot(db)
    markdown = format == "markdown"
    suffix = "md" if markdown else "json"
    return StreamingResponse(
        _document(request, markdown, language, at, expected),
        media_type="text/markdown" if markdown else "application/json",
        headers={"Content-Disposition": f'attachment; filename="shiwen.{suffix}"'},
    )
