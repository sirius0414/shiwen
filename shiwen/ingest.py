"""Accept immutable, redacted revisions and enqueue only new evidence."""

from __future__ import annotations

from dataclasses import dataclass
from sqlite3 import Connection

from . import (
    context,
    devices,
    exclusions,
    knowledge_exclusion,
    lineage,
    mirrors,
    projection,
    recheck,
    removal,
    replies,
    snapshot_context,
    tasks,
)
from .contracts import Batch, Incoming
from .db import Problem, day, digest, encode, insert, one, uid, update, val
from .knowledge.text import may_join_premise
from .knowledge.types import SPLIT_VERSION
from .privacy import SUMMARY_SIZE, redact, synthetic_instruction

PRECISION = {"unknown": 0, "boundary": 1, "turn": 2, "message": 3}


def _mirror(scope: dict, item: Incoming, text: str) -> str | None:
    if not (
        item.mirror_id and item.complete and item.precision == "message" and item.sent_at is not None
    ):
        return None
    return digest(
        scope["account"],
        scope["workspace"],
        scope["project"],
        item.mirror_id,
        item.role,
        item.sent_at,
        item.branch,
        text,
    )


@dataclass(frozen=True, slots=True)
class _Stored:
    mid: str
    rid: str
    created: bool
    advance: bool
    stronger: bool
    reproject: bool
    conversation_changed: bool


def _metadata(
    db: Connection,
    original: dict,
    item: Incoming,
    observed_at: int,
    updated_at: int | None,
) -> tuple[bool, bool]:
    """Order conversation metadata independently from arrival and message revisions."""
    previous = original["metadata_at"]
    if previous is None:
        # Older libraries recorded the first receipt for each origin, not a
        # source clock. Freeze that lower bound before adding a late observation.
        previous = max(
            original["received_at"],
            val(db, "SELECT max(seen_at) FROM observations WHERE revision_id=?", (original["head"],))
            or 0,
        )
    prior_update = original["thread_updated_at"]
    # Known source clocks outrank unversioned copies in either arrival order.
    # Break equal observations using the revision that provided the title,
    # which can differ from the revision that supplied the latest text.
    prior_revision = original["metadata_revision"] or original["revision"]
    incoming = (updated_at if updated_at is not None else -1, observed_at, item.revision)
    stored = (prior_update if prior_update is not None else -1, previous, prior_revision)
    if incoming < stored:
        if original["metadata_at"] is None:
            update(
                db, "messages", original["id"], metadata_at=previous, metadata_revision=prior_revision
            )
        return False, original["metadata_at"] is None and previous != original["received_at"]
    if (
        incoming > stored
        or original["metadata_at"] is None
        or item.archived != original["archived"]
        or item.title != original["title"]
    ):
        update(
            db,
            "messages",
            original["id"],
            archived=item.archived,
            title=item.title,
            metadata_revision=item.revision,
            metadata_at=observed_at,
            thread_updated_at=updated_at,
        )
    renamed = item.title != original["title"]
    # Equal labels can become authoritative for other messages once a tie
    # resolves. A text revision alone never orders different messages.
    clock_changed = incoming[:2] != stored[:2] or original["metadata_at"] is None
    return renamed, renamed or item.archived != original["archived"] or clock_changed


def _align_conversation(db: Connection, scope: dict, thread: str, branch: str) -> None:
    """Refresh older labels on the same visible branch without copying message clocks."""
    # A late question may be the only item inside this window. The title and
    # archive state belong to the conversation. Never use a tool, hidden mirror,
    # different branch or out-of-range message as evidence.
    if scope["kind"] == "snapshot":
        # Here branch identifies a parent node. Sibling edits can carry
        # different titles and archive states in separate selections.
        return
    target = (scope["id"], thread, branch, scope["first_at"])
    source = """
        FROM visible_messages
        WHERE scope_id=? AND thread_id=? AND branch=? AND role IN ('user','assistant')
          AND sent_at>=?
    """
    latest = one(
        db,
        "SELECT title,archived,coalesce(thread_updated_at,-1) AS source_time,"
        "coalesce(metadata_at,received_at) AS observed"
        + source
        + " ORDER BY source_time DESC,observed DESC,external_id LIMIT 1",
        target,
    )
    if not latest:
        return
    title, archived = latest["title"], latest["archived"]
    earlier = db.execute(
        "SELECT id,role,title"
        + source
        + """
          AND (coalesce(thread_updated_at,-1),coalesce(metadata_at,received_at)) < (?,?)
          AND (title<>? OR archived<>?)""",
        (*target, latest["source_time"], latest["observed"], title, archived),
    ).fetchall()
    if not earlier:
        return
    db.executemany(
        "UPDATE messages SET title=?,archived=? WHERE id=?",
        [(title, archived, row["id"]) for row in earlier],
    )
    for row in earlier:
        if row["role"] == "user" and row["title"] != title:
            projection.index_message(db, row["id"])


def _split_version(db: Connection, sid: str, item: Incoming, key: str | None) -> int:
    """Share the original prompt boundaries across verified copies, including a prior head."""
    if item.role != "user":
        return 1
    version = SPLIT_VERSION
    if may_join_premise(item.text):
        version = exclusions.keep_previous_split(db, sid, item.text) or version
    if not key or version == 1:
        return version
    prior = val(
        db,
        """SELECT min(split_version) FROM (
           SELECT m.split_version FROM messages m WHERE m.mirror_key=? AND m.role='user'
           UNION ALL SELECT m.split_version FROM prior_mirrors x CROSS JOIN messages m ON m.id=x.message_id
             WHERE x.mirror_key=? AND m.role='user'
           UNION ALL SELECT m.split_version FROM restored_mirrors x CROSS JOIN messages m ON m.id=x.message_id
             WHERE x.mirror_key=? AND m.role='user'
        )""",
        (key, key, key),
    )
    return min(version, prior) if prior else version


def _revision(
    db: Connection,
    device: dict,
    scope: dict,
    item: Incoming,
    key: str | None,
    at: int,
    observed_at: int,
) -> _Stored:
    text = item.text
    updated_at = item.thread_updated_at
    if updated_at is not None and updated_at > at + 1:
        # Source clocks can run ahead. Never install a future watermark.
        updated_at = None
    renamed = False
    conversation_changed = True
    source = (scope["id"], item.thread_id, item.branch, item.message_id)
    original = one(
        db,
        """SELECT m.*,r.revision AS revision,r.complete AS complete FROM messages m
        JOIN revisions r ON m.head=r.id WHERE m.scope_id=? AND m.thread_id=? AND m.branch=? AND m.external_id=?""",
        source,
    )
    mid = original["id"] if original else uid()
    stronger = attach = False
    rev = one(
        db,
        """SELECT id,text FROM revisions WHERE message_id=? AND revision=? AND complete=?""",
        (mid, item.revision, item.complete),
    )
    snapshot_link = scope["kind"] == "snapshot" and item.role == "user"
    if (
        snapshot_link
        and item.parent_id
        and (item.parent_id != item.branch or item.parent_id == item.message_id)
    ):
        raise Problem("identity_conflict", 409)
    if original:
        # Pre-link snapshots stored the same parent node as the branch, but
        # did not certify a direct reply. Never replace a conflicting link.
        if original["role"] != item.role or (
            original["parent_id"] != item.parent_id
            and not (snapshot_link and original["parent_id"] in (None, item.branch))
        ):
            raise Problem("identity_conflict", 409)
        if original["precision"] == item.precision == "message" and original["sent_at"] != item.sent_at:
            raise Problem("identity_conflict", 409)
        if rev and rev["text"] != text:
            raise Problem("revision_conflict", 409)
    rid = rev["id"] if rev else uid()
    calendar = (
        day(item.sent_at)
        if item.sent_at is not None and item.precision in {"message", "turn"}
        else None
    )
    advance = not original or (item.revision, item.complete) > (
        original["revision"],
        original["complete"],
    )
    if not original:
        insert(
            db,
            "messages",
            id=mid,
            scope_id=scope["id"],
            thread_id=item.thread_id,
            external_id=item.message_id,
            branch=item.branch,
            turn_id=item.turn_id,
            role=item.role,
            title=item.title,
            parent_id=item.parent_id,
            archived=item.archived,
            metadata_revision=item.revision,
            metadata_at=observed_at,
            thread_updated_at=updated_at,
            split_version=_split_version(db, scope["id"], item, key),
            received_at=at,
            sent_at=item.sent_at,
            precision=item.precision,
            day=calendar,
            head=rid,
            mirror_key=key,
            status="queued" if item.role == "user" else "stored",
        )
    else:
        stronger = PRECISION[item.precision] > PRECISION[original["precision"]]
        if (
            snapshot_link
            and not original["parent_id"]
            and item.parent_id
            and item.complete
            and item.precision == "message"
            and (advance or rid == original["head"])
        ):
            update(db, "messages", mid, parent_id=item.parent_id)
            stronger = True
        elif snapshot_link and advance and original["parent_id"] and not item.parent_id:
            # A different head must bring its own evidence. An older replay
            # cannot clear the link attached to a newer revision.
            update(db, "messages", mid, parent_id=None)
        same_evidence = (
            item.complete
            and original["complete"]
            and item.precision == original["precision"] == "message"
            and (item.revision != original["revision"])
            and (bool(key) != bool(original["mirror_key"]))
            and val(db, "SELECT 1 FROM revisions WHERE id=? AND text=?", (original["head"], text))
        )
        if advance:
            # A revision number alone does not invalidate identical, complete
            # evidence from the same immutable source and precise instant.
            current_key = original["mirror_key"] if same_evidence and key is None else key
            update(db, "messages", mid, head=rid, mirror_key=current_key)
        if stronger:
            update(db, "messages", mid, sent_at=item.sent_at, precision=item.precision, day=calendar)
        attach = (
            not advance
            and (rid == original["head"] or same_evidence)
            and key is not None
            and original["mirror_key"] is None
        )
        if attach:
            update(db, "messages", mid, mirror_key=key)
        renamed, conversation_changed = _metadata(db, original, item, observed_at, updated_at)
        # Resolving a missing sent time can make a record eligible for the
        # first time, even if its title and both clocks remain unchanged.
        conversation_changed = conversation_changed or stronger or attach
    if original and not advance and not attach and key and key != original["mirror_key"]:
        # A late older revision must not replace the head. Its exact identity
        # is still relevant to future removal and transfer of this message.
        restored = val(db, "SELECT 1 FROM restored_messages WHERE message_id=?", (mid,))
        table = "restored_mirrors" if restored else "prior_mirrors"
        db.execute(f"INSERT OR IGNORE INTO {table}(mirror_key,message_id) VALUES(?,?)", (key, mid))
    if not rev:
        insert(
            db,
            "revisions",
            id=rid,
            message_id=mid,
            revision=item.revision,
            text=text,
            complete=item.complete,
            received_at=at,
        )
    db.execute(
        "INSERT OR IGNORE INTO observations VALUES(?,?,?,?)", (rid, device["id"], device["label"], at)
    )
    refresh = item.role == "user" and not advance and (stronger or attach or renamed)
    return _Stored(mid, rid, original is None, advance, stronger, refresh, conversation_changed)


def _receipt(row: dict) -> dict:
    return {
        k: row[k] for k in ("batch_id", "scope_id", "status", "accepted", "duplicates", "skipped")
    } | {"complete": bool(row["complete"])}


@dataclass(frozen=True, slots=True)
class Permit:
    revision: int
    scope_id: str
    retention: str
    excluded: frozenset[str]


@dataclass(frozen=True, slots=True)
class Prepared:
    batch: Batch
    fingerprint: str
    skipped: int


def _grant(db: Connection, device: dict, batch: Batch, at: int, background: bool) -> dict:
    scope = devices.require_source(
        db,
        device,
        batch.scope_id,
        batch.revision,
        batch.parent,
        background=batch.background or background,
    )
    if batch.start < scope["first_at"] or (batch.observed_at or batch.stop) > at + 1:
        raise Problem("invalid_window")
    return scope


def preflight(
    db: Connection, device: dict, batch: Batch, at: int, *, background: bool = False
) -> Permit:
    scope = _grant(db, device, batch, at, background)
    excluded = frozenset(
        row[0]
        for row in db.execute(
            "SELECT thread_id FROM exclusions WHERE scope_id IN (?,?) AND thread_id<>''",
            (scope["id"], batch.parent.scope_id if batch.parent else None),
        )
    )
    return Permit(scope["revision"], scope["id"], scope["retention"], excluded)


def prepare(batch: Batch, permit: Permit) -> Prepared:
    """Pure validation and redaction, outside both the database and its writer lock."""
    if permit.scope_id != batch.scope_id or permit.revision != batch.revision:
        raise Problem("grant_changed", 409)
    safe = []
    for item in batch.messages:
        if item.sent_at is not None and not batch.start <= item.sent_at < batch.stop:
            raise Problem("invalid_window")
        if item.automatic or item.thread_id in permit.excluded:
            continue
        summary = permit.retention == "summary" or item.role == "tool"
        if summary and (item.complete or len(item.text) > SUMMARY_SIZE):
            raise Problem("retention_denied", 403)
        # Masking may break a valid notice identifier into unrelated fragments.
        if synthetic_instruction(item.text):
            continue
        text = redact(item.text)
        if text.strip() and not synthetic_instruction(text):
            parent = item.parent_version
            if parent and permit.retention == "summary":
                parent = parent.model_copy(update={"complete": False})
            safe.append(
                item.model_copy(
                    update={
                        "text": text,
                        "title": "" if summary else redact(item.title),
                        "parent_version": parent,
                    }
                )
            )
    return Prepared(
        batch.model_copy(update={"messages": safe}),
        digest(batch.model_dump(exclude={"parent"})),
        len(batch.messages) - len(safe),
    )


def ingest(db: Connection, device: dict, batch: Batch, at: int) -> dict:
    permit = preflight(db, device, batch, at)
    return store(db, device, prepare(batch, permit), at)


def store(
    db: Connection,
    device: dict,
    prepared: Prepared,
    at: int,
    *,
    background: bool = False,
    replay: bool = False,
) -> dict:
    """The device grant, exclusions and idempotency receipt are authoritative at commit."""
    batch = prepared.batch
    scope = _grant(db, device, batch, at, background)
    payload = prepared.fingerprint
    prior = one(
        db, "SELECT * FROM receipts WHERE device_id=? AND batch_id=?", (device["id"], batch.batch_id)
    )
    history = scope["kind"] in recheck.HISTORY_KINDS
    unavailable = not history and scope["kind"] != "snapshot"
    if prior:
        if prior["fingerprint"] != payload:
            raise Problem("batch_conflict", 409)
        # Older senders may have reported a complete scan for a delivery-only source.
        # Preserve the original receipt and its idempotent row counts.
        if unavailable and prior["status"] == "success":
            return _receipt({**prior, "status": "partial", "complete": False})
        if replay and prior["complete"] and history:
            devices.defer_replay(db, device["id"], batch, at)
        return _receipt(prior)

    stats = {"accepted": 0, "duplicates": 0, "skipped": prepared.skipped}
    partial = False
    uncertain_time = False
    affected: set[tuple[str, str, str]] = set()
    retimed: set[tuple[str, str, str]] = set()
    candidates = []
    for item in batch.messages:
        if val(
            db,
            "SELECT 1 FROM exclusions WHERE scope_id IN (?,?) AND thread_id=?",
            (scope["id"], batch.parent.scope_id if batch.parent else None, item.thread_id),
        ):
            stats["skipped"] += 1
            continue
        candidates.append((item, _mirror(scope, item, item.text)))
    guarded = bool(candidates) and val(
        db,
        """SELECT 1 FROM exclusions
        WHERE knowledge_key<>'' AND knowledge_key GLOB 'mirror*:*' AND thread_id<>''""",
    )
    if guarded:
        # Reconcile the whole batch before accepting any row. A reply can
        # precede a late identity or belong to a different turn entirely.
        for (owner, thread), mids in exclusions.bind_delayed(db, scope["id"], candidates).items():
            removal.enforce_thread(db, owner, thread, mids, at)
    incoming = []
    for item, mirror in candidates:
        if guarded and exclusions.blocked_copy(db, scope["id"], item, mirror):
            stats["skipped"] += 1
            continue
        if not item.complete and scope["retention"] != "summary" and item.role != "tool":
            partial = True
        if item.role != "tool" and (item.sent_at is None or item.precision in {"boundary", "unknown"}):
            uncertain_time = True
        incoming.append((item, mirror))
    owners = mirrors.for_batch(
        db,
        scope["id"],
        (
            (
                item.thread_id,
                item.branch,
                item.message_id,
                item.parent_id if item.role == "assistant" else None,
                key,
            )
            for item, key in incoming
            if item.role != "tool"
        ),
    )
    items = [item for item, _ in incoming]
    links = replies.parents(items, snapshot=scope["kind"] == "snapshot")
    before = replies.active(db, scope["id"], items, snapshot=scope["kind"] == "snapshot")
    observed_at = batch.observed_at or batch.stop
    stored = [
        (_revision(db, device, scope, item, key, at, observed_at), item) for item, key in incoming
    ]
    replies.record(db, ((r.rid, parent) for (r, _), parent in zip(stored, links, strict=True)))
    after = replies.active(db, scope["id"], items, snapshot=scope["kind"] == "snapshot")
    current_replies = {child for child, _ in after}
    lineage.protect_migration(db, {key for _, key in incoming if key})
    identified = {result.mid for (result, _), (_, key) in zip(stored, incoming, strict=True) if key}
    if identified:
        knowledge_exclusion.on_identities(db, identified, at)
    local = owners.refresh(db, at, created={r.mid for r, _ in stored if r.created})
    for thread, branch in {
        (item.thread_id, item.branch)
        for record, item in stored
        if record.conversation_changed and item.role != "tool"
    }:
        _align_conversation(db, scope, thread, branch)
    for record, item in stored:
        mid = record.mid
        if record.reproject:
            projection.index_message(db, mid)
            projection.match_question(db, mid)
            for (kid,) in db.execute(
                "SELECT knowledge_id FROM parts WHERE message_id=? AND knowledge_id IS NOT NULL",
                (mid,),
            ):
                projection.index_version(db, kid)
        if not val(db, "SELECT 1 FROM visible_messages WHERE id=?", (mid,)):
            stats["duplicates"] += 1
            continue
        outcome = "accepted" if record.advance else "duplicates"
        stats[outcome] += 1
        if item.role == "assistant" and mid not in current_replies:
            # A reply to another revision is history. It cannot trigger a
            # repeat model call or disturb a current review.
            continue
        if (record.advance or record.stronger) and item.role != "tool":
            (affected if record.advance else retimed).add(
                (
                    item.thread_id,
                    item.branch,
                    item.message_id if item.role == "user" else item.parent_id,
                )
            )
    # An answer can arrive before its question or in an entirely different batch.
    parents = set()
    direct = set()
    for thread, branch, external in affected | retimed:
        parent = val(
            db,
            """SELECT id FROM visible_messages WHERE scope_id=? AND thread_id=?
            AND branch=? AND external_id=? AND role='user'""",
            (scope["id"], thread, branch, external),
        )
        if parent:
            parents.add(parent)
            if (thread, branch, external) in affected:
                direct.add(parent)
    changed = replies.changed(before, after)
    # A reply can explicitly cite both the old and new prompt. Its id,
    # contents and edge then stay the same while the old claim loses its
    # anchor. Invalidate that projection even before the local worker runs.
    changed.update(
        row.mid for row, item in stored if row.advance and not row.created and item.role == "user"
    )
    if changed:
        changed.intersection_update(
            row[0]
            for row in db.execute(
                """SELECT q.id FROM json_each(?) ids CROSS JOIN visible_messages q ON q.id=ids.value""",
                (encode(sorted(changed)),),
            )
        )
        parents.update(changed)
        replies.invalidate(db, changed, at)
    # Re-evaluate references locally. A neighbouring edit is no authorization for another model call.
    referents = set()
    origins = set()
    if scope["kind"] == "snapshot":
        origins = snapshot_context.ambiguous_origins(
            db, [r.mid for r, item in stored if r.created and item.role == "assistant"]
        )
    for mid in parents | origins:
        referents.update(context.successors(db, mid))
    for (parent,) in db.execute(
        """SELECT m.id FROM messages m JOIN json_each(?) p ON m.id=p.value
                ORDER BY m.sent_at,m.external_id,m.id""",
        (encode(sorted(parents | referents)),),
    ):
        tasks.enqueue(db, parent, at, changed=True, manual=parent in local or parent not in direct)
    incomplete = partial or uncertain_time or unavailable
    status = "partial" if incomplete and batch.status == "success" else batch.status
    full = status == "success" and history
    continuing = devices.in_progress(batch.status, batch.reason)
    # An intermediate receipt acknowledges delivered rows, never a final scan result.
    if history and not continuing:
        devices.mark(db, device["id"], scope["id"], (batch.start, batch.stop), full, batch.request_id)
        if full:
            recheck.acknowledge(db, device["id"], scope, at, (batch.start, batch.stop))
    receipt = dict(
        device_id=device["id"],
        batch_id=batch.batch_id,
        scope_id=scope["id"],
        revision=batch.revision,
        start=batch.start,
        stop=batch.stop,
        status=status,
        reason=(
            batch.reason
            if continuing
            else "preview"
            if partial
            else "unknown_time"
            if uncertain_time
            else "no_history_provider"
            if unavailable and batch.status == "success"
            else batch.reason
        ),
        complete=full,
        created_at=at,
        fingerprint=payload,
        **stats,
    )
    insert(db, "receipts", **receipt)
    if batch.parent:
        insert(
            db,
            "side_receipts",
            device_id=device["id"],
            batch_id=batch.batch_id,
            parent_scope_id=batch.parent.scope_id,
            parent_revision=batch.parent.revision,
        )
    if history and not continuing:
        if replay and full:
            devices.defer_replay(db, device["id"], batch, at)
        elif not replay:
            devices.resolve_replays(db, device["id"], batch)
    return _receipt(receipt)
