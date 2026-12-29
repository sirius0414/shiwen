"""Validate explicitly selected personal conversation snapshots."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from collections import Counter
from collections.abc import Callable, Container, Iterator
from pathlib import Path
from typing import Any

from ..contracts import Incoming, ParentVersion, Window
from ..privacy import redact, synthetic_instruction
from . import snapshot_archive
from .collector import PageReader
from .errors import ClientError
from .plan import ClientScope
from .sources import SourcePage, external_id

_MAX_SIZE = 128 * 1024 * 1024
_UNAVAILABLE = frozenset(
    {
        "sharedconversationid",
        "shareid",
        "shared",
        "iscollaborative",
        "isgroupchat",
        "isgroup",
        "islocked",
        "isdeleted",
        "tenant",
        "tenantid",
        "tenantname",
        "corporation",
        "company",
        "companyid",
        "organisation",
        "organisationid",
        "organisationname",
        "businessid",
        "corporateid",
        "teamworkspaceid",
        "sharedworkspaceid",
    }
)
_HIDDEN = frozenset({"isusersystemmessage", "isvisuallyhiddenfromconversation", "issummary"})
_NONPERSONAL = frozenset(
    {
        "business",
        "enterprise",
        "team",
        "company",
        "corporate",
        "managed",
        "education",
        "edu",
        "organization",
        "organisation",
        "organizational",
        "org",
        "group",
        "shared",
        "public",
        "unknown",
        "unverified",
        "unresolved",
        "ambiguous",
        "企业",
        "团队",
        "组织",
        "共享",
    }
)
Record = dict[str, Any]
_TYPE_WORDS = re.compile(r"[\W_]+|(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_OWNER_IDS = frozenset({"id", "accountid", "ownerid", "owneraccountid"})


def _field(name: str) -> str:
    return name.replace("_", "").replace("-", "").lower()


def _foreign_type(value: object) -> bool:
    if not isinstance(value, str):
        return value is not None
    return not value.strip() or any(word.lower() in _NONPERSONAL for word in _TYPE_WORDS.split(value))


def _foreign_owner(value: Record) -> bool:
    return any(
        _foreign_type(item)
        for key, item in value.items()
        if _field(key) in ("type", "kind", "plan", "plantype", "accountplan")
    )


def _owner_matches(value: object, scope: ClientScope, depth: int) -> bool:
    # A declared owner must identify this account. A label or a subscription
    # name alone cannot establish who the owner is.
    if isinstance(value, str):
        return value == scope.account
    if not isinstance(value, dict) or _foreign_owner(value):
        return False
    ids = [v for k, v in value.items() if _field(k) in _OWNER_IDS]
    return bool(ids) and all(v == scope.account for v in ids) and _permitted(value, scope, depth + 1)


def _permitted(
    data: Record, scope: ClientScope, depth: int = 0, *, ownership_only: bool = False
) -> bool:
    from .codex.messages import foreign_or_generated

    if depth > 4 or foreign_or_generated(data, ownership_only=ownership_only):
        return False
    expected = {
        "accountid": scope.account,
        "ownerid": scope.account,
        "owneraccountid": scope.account,
        "workspaceownerid": scope.account,
        "workspaceid": scope.workspace,
        "projectid": scope.project,
    }
    for key, value in data.items():
        field = _field(key)
        if field in (
            "accounttype",
            "accountkind",
            "projecttype",
            "projectkind",
            "accountplan",
            "ownertype",
            "ownerkind",
            "plantype",
        ) and _foreign_type(value):
            return False
        if field in _UNAVAILABLE and value:
            return False
        if not ownership_only and field in _HIDDEN and value:
            return False
        if field in expected and value is not None and value != expected[field]:
            return False
        if field in ("workspace", "account", "project") and value is not None:
            if isinstance(value, dict):
                if _foreign_owner(value) or not _permitted(value, scope, depth + 1):
                    return False
                if field == "workspace" and value.get("type", "personal") not in (
                    "personal",
                    "private",
                ):
                    return False
                value = value.get("id")
            if value != expected[field + "id"]:
                return False
        if field == "owner" and not _owner_matches(value, scope, depth):
            return False
        if field == "workspacerouting":
            if not isinstance(value, dict) or not _permitted(value, scope, depth + 1):
                return False
            for name, item in value.items():
                if _field(name) in ("type", "kind") and item not in ("personal", "private"):
                    return False
                if _field(name) == "id" and item != scope.workspace:
                    return False
        if field in ("author", "metadata") and not _permitted(
            value, scope, depth + 1, ownership_only=ownership_only
        ):
            return False
    return True


def _timestamp(value: object) -> int | None:
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value < 32503680000:
        raise ValueError
    return int(value)


def _text(message: Record) -> tuple[str, bool]:
    content = message.get("content")
    if not isinstance(content, dict) or content.get("content_type") not in ("text", "multimodal_text"):
        raise ValueError
    parts = content.get("parts")
    if not isinstance(parts, list):
        raise TypeError
    pieces = [item for item in parts if isinstance(item, str)]
    text = "".join(pieces)
    complete = (
        len(pieces) == len(parts)
        and not message.get("truncated")
        and message.get("status") in (None, "finished_successfully", "complete", "completed")
    )
    return text, complete


def _allowed_message(node: Any, scope: ClientScope) -> Record | None:
    if not isinstance(node, dict) or not _permitted(node, scope):
        return None
    message = node.get("message")
    if not isinstance(message, dict) or not _permitted(message, scope):
        return None
    author = message.get("author")
    if not isinstance(author, dict):
        return None
    if author.get("role") not in ("user", "assistant"):
        return None
    if message.get("channel") not in (None, "final") or message.get("recipient") not in (None, "all"):
        return None
    return message


def _parent(mapping: Record, start: str, users: Container[str], scope: ClientScope) -> str | None:
    # Tools and hidden intermediate model events may separate a visible answer from its question.
    seen: set[str] = set()
    current = start
    while isinstance(current, str) and current and current not in seen and len(seen) < 256:
        if current in users:
            return current
        seen.add(current)
        node = mapping.get(current)
        if not _within_scope(node, scope):
            return None
        message = node.get("message")
        if not isinstance(message, dict):
            return None
        author = message.get("author")
        if not isinstance(author, dict) or author.get("role") not in ("tool", "assistant"):
            return None
        current = node.get("parent")
    return None


def thread_id(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    thread = data.get("conversation_id") or data.get("conversationId") or data.get("id")
    if not external_id(thread) or any(
        data.get(key, thread) != thread for key in ("id", "conversation_id", "conversationId")
    ):
        return None
    return thread


def _ancestry(mapping: Record, leaf: str) -> list[str]:
    path = []
    visited = set()
    current = leaf
    while current is not None:
        if not external_id(current) or current in visited:
            raise ValueError
        node = mapping.get(current)
        if not isinstance(node, dict) or node.get("id", current) != current:
            raise ValueError
        visited.add(current)
        path.append(current)
        current = node.get("parent")
    return list(reversed(path))


def _path(mapping: Record, data: Record, scope: ClientScope) -> list[str]:
    """Follow parent pointers. Array order and the first child do not indicate the active path."""
    active = data.get("current_node", data.get("currentNode"))
    if data.get("currentNode", active) != active:
        raise ValueError
    if active is not None:
        return _ancestry(mapping, active)

    # Older single-path exports may omit a cursor. Never guess between sibling edits or replies.
    visible = {k: message for k, node in mapping.items() if (message := _allowed_message(node, scope))}
    users = {key for key, msg in visible.items() if msg["author"]["role"] == "user"}
    candidates = users | {
        key
        for key in visible.keys() - users
        if _parent(mapping, mapping[key].get("parent"), users, scope)
    }
    ancestors = set()
    for key in candidates:
        parent = mapping[key].get("parent")
        while isinstance(parent, str) and parent not in ancestors and parent in mapping:
            ancestors.add(parent)
            node = mapping[parent]
            if not isinstance(node, dict):
                raise TypeError
            parent = node.get("parent")
    leaves = candidates - ancestors
    if len(leaves) != 1:
        raise ValueError
    active_path = _ancestry(mapping, leaves.pop())
    if not candidates.issubset(active_path):
        raise ValueError
    return active_path


def _within_scope(node: Any, scope: ClientScope) -> bool:
    if not isinstance(node, dict) or not _permitted(node, scope, ownership_only=True):
        return False
    message = node.get("message")
    return message is None or _permitted(message, scope, ownership_only=True)


def _authorized_path(mapping: Record, path: list[str], scope: ClientScope) -> tuple[list[str], bool]:
    # Never link a later question through a foreign ancestor, even if that
    # ancestor is an empty root or a tool without a visible message.
    for i, key in enumerate(path):
        if not _within_scope(mapping[key], scope):
            return path[:i], True
    # A shared heading or timestamp could also come from an omitted branch.
    # A different branch does not invalidate the selected personal messages.
    if len(mapping) != len(path):
        active = set(path)
        if any(not _within_scope(node, scope) for k, node in mapping.items() if k not in active):
            return path, True
    return path, False


def conversation_page(data: Record, scope: ClientScope, window: Window) -> SourcePage:
    thread = thread_id(data)
    if not thread:
        return SourcePage(status="unreadable", code="snapshot_id")
    if thread in scope.excluded_threads:
        return SourcePage()
    if not _permitted(data, scope):
        return SourcePage(status="partial", code="snapshot_scope")
    mapping = data.get("mapping")
    if not isinstance(mapping, dict) or not mapping:
        return SourcePage(status="unreadable", code="snapshot_shape")
    try:
        path = _path(mapping, data, scope)
    except (ValueError, TypeError):
        return SourcePage(status="unreadable", code="snapshot_branch")
    path, mixed_scope = _authorized_path(mapping, path, scope)
    title = data.get("title") if not mixed_scope else None
    title = redact(title)[:512] if isinstance(title, str) else ""
    try:
        updated = _timestamp(data.get("update_time")) if not mixed_scope else None
    except (ValueError, OverflowError):
        # An optional conversation clock must not hide valid messages.
        updated = None
    users: dict[str, Incoming] = {}
    accepted_replies: dict[str, Incoming] = {}
    rows: list[Incoming] = []
    skipped = False
    deferred = False
    seen = set()
    # _ancestry always visits parents before their children.
    for key in path:
        node = mapping[key]
        raw = _allowed_message(node, scope)
        if not raw:
            continue
        role = raw["author"]["role"]
        raw_id = raw.get("id")
        if not external_id(raw_id):
            return SourcePage(status="unreadable", code="snapshot_id")
        if raw_id in seen:
            return SourcePage(status="unreadable", code="snapshot_branch")
        seen.add(raw_id)
        try:
            # The preview freezes an exclusive upper bound, including when
            # export and preview share a second. Never inspect excluded text.
            sent = _timestamp(raw.get("create_time"))
            if sent is not None and sent < window.start:
                continue
            if sent is not None and sent >= window.stop:
                deferred = True
                continue
            parent = None
            if role == "assistant":
                parent_key = _parent(mapping, node.get("parent"), users, scope)
                if parent_key is None:
                    skipped = True
                    continue
                parent = users[parent_key]
            text, complete = _text(raw)
            # Don't certify an invisible parent that the upload filter would drop.
            visible = any(c.isprintable() and not c.isspace() for c in text)
            if not visible or synthetic_instruction(text):
                skipped = True
                continue
            if raw.get("metadata", {}).get("attachments"):
                complete = False
            branch = parent.branch if parent else node.get("parent") or ""
            # A shared parent is not a common timeline. Certify only an
            # immediate, visible answer from this selected path and window.
            linked = parent or accepted_replies.get(branch)
            message = Incoming(
                thread_id=thread,
                message_id=raw["id"],
                role=role,
                text=text,
                sent_at=sent,
                personal=True,
                parent_id=linked.message_id if linked else None,
                parent_version=(
                    ParentVersion(revision=linked.revision, complete=linked.complete)
                    if linked
                    else None
                ),
                turn_id=parent.message_id if parent else raw["id"],
                branch=branch,
                title=title,
                archived=data.get("is_archived", data.get("isArchived", False)),
                thread_updated_at=updated,
                complete=complete,
                revision=raw.get("revision", 1),
            )
        except (KeyError, ValueError, TypeError, OverflowError):
            skipped = True
            continue
        if role == "user":
            users[key] = message
        rows.append(message)
        if role == "assistant" and key == raw_id and sent is not None and complete:
            accepted_replies[key] = message
    # Keep ancestors before descendants across batch boundaries. A missing or
    # skewed clock must not let a reply arrive before a conflicting question.
    if deferred:
        # Conversation metadata may already reflect the newer, omitted turn.
        rows = [m.model_copy(update={"title": "", "thread_updated_at": None}) for m in rows]
        skipped = True
    if mixed_scope:
        return SourcePage(tuple(rows), "partial", "snapshot_scope")
    return (
        SourcePage(tuple(rows), "partial", "snapshot_incomplete")
        if skipped
        else SourcePage(tuple(rows))
    )


def _unique(pairs: list[tuple[str, Any]]) -> Record:
    result: Record = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _identity(info: os.stat_result, limit: int) -> tuple[int, ...]:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ClientError("invalid_snapshot")
    if info.st_size > limit:
        raise ClientError("snapshot_size")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def parse_records(body: bytes) -> list[Any]:
    data = json.loads(body, object_pairs_hook=_unique)
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and "mapping" in data:
        return [data]
    raise ValueError


def read_document(
    path: Path, *, visit: Callable[[bytes, bool], None] | None = None
) -> tuple[list[Any], str]:
    """Read all records, or visit one member at a time without retaining its bytes.

    A visitor receives the raw JSON and whether this is the only conversation part.
    Use its results only after all file identity and fingerprint checks complete.
    """
    suffix = path.suffix.lower()
    if suffix not in (".json", ".zip") or os.name == "nt" and path.drive.startswith("\\\\"):
        raise ClientError("invalid_snapshot")
    limit = snapshot_archive.MAX_ARCHIVE if suffix == ".zip" else _MAX_SIZE
    try:
        identity = _identity(path.lstat(), limit)
        flags = (
            os.O_RDONLY
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        fingerprint = hashlib.sha256(
            os.fsencode(path.resolve(strict=True)) + b"\0" + repr(identity).encode()
        )
        with os.fdopen(os.open(path, flags), "rb") as stream:
            if _identity(os.fstat(stream.fileno()), limit) != identity:
                raise ClientError("snapshot_changed")
            if suffix == ".zip":
                records = []
                for name, body, single in snapshot_archive.documents(stream, _MAX_SIZE):
                    # Bind consent to every conversation shard, never to unrelated
                    # attachments, account data or other entries in the archive.
                    fingerprint.update(name.encode("utf-8") + b"\0")
                    fingerprint.update(len(body).to_bytes(8, "big"))
                    fingerprint.update(body)
                    if visit is not None:
                        visit(body, single)
                    else:
                        records.extend(parse_records(body))
                    del body
            else:
                body = stream.read(_MAX_SIZE + 1)
                if len(body) != identity[2]:
                    raise ClientError("snapshot_changed")
                fingerprint.update(body)
                records = []
                if visit is not None:
                    visit(body, True)
                else:
                    records = parse_records(body)
            if (
                _identity(os.fstat(stream.fileno()), limit) != identity
                or _identity(path.lstat(), limit) != identity
            ):
                raise ClientError("snapshot_changed")
        return records, fingerprint.hexdigest()
    except (OSError, RuntimeError, ValueError):
        raise ClientError("invalid_snapshot") from None


def document_pages(
    records: list[Any], scope: ClientScope, window: Window, *, selected: set[str] | None = None
) -> Iterator[tuple[str | None, SourcePage]]:
    counts = Counter(thread_id(row) for row in records)
    for row in records:
        thread = thread_id(row)
        if selected is not None and thread not in selected:
            continue
        if not thread or counts[thread] != 1:
            yield None, SourcePage(status="unreadable", code="snapshot_id")
        else:
            yield thread, conversation_page(row, scope, window)


def selected_file(path: Path, *, personal: bool) -> PageReader:
    if personal is not True:
        raise ClientError("personal_required")
    if path.suffix.lower() == ".zip":
        raise ClientError("snapshot_zip_preview")

    def read(scope: ClientScope, window: Window, check: Callable[[], None]) -> Iterator[SourcePage]:
        if scope.kind != "snapshot":
            raise ClientError("snapshot_required")
        check()
        records, _ = read_document(path)
        if not records:
            yield SourcePage()
        for _, page in document_pages(records, scope, window):
            check()
            yield page

    return read
