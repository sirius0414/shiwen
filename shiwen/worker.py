"""Resumable extraction. Model input, network calls and business commits are separate stages."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, replace
from typing import NoReturn

from pydantic import ValidationError

from . import (
    context,
    knowledge,
    library,
    maintenance,
    practice_upgrade,
    projection,
    retrieval,
    tasks,
    wiki,
)
from .db import Database, Problem, digest, encode, insert, one, prefs, rows, update, val
from .distill.session import expire as expire_distillation
from .gateway import Gateway, GatewayError, RequestTooLarge, Route, protocol
from .knowledge import Analysis, Message
from .privacy import safe_for_model

log = logging.getLogger("shiwen.worker")
REVIEW_LIMIT = 2
MAINTENANCE_INTERVAL = 1.0
MAINTENANCE_AFTER_JOBS = 8
MODEL_AFTER_RULES = 8
BACKUP_INTERVAL = 60.0
SHUTDOWN_TIMEOUT = 10.0


@dataclass(frozen=True)
class Packet:
    question: Message
    answers: tuple[Message, ...]
    locale: str


def _message(record: dict) -> Message:
    return Message(
        ref=record["head"],
        role=record["role"],
        text=record["text"],
        complete=bool(record["complete"]),
        split_version=record["split_version"] if record["role"] == "user" else 1,
    )


def prepare(db: sqlite3.Connection, message_id: str) -> Packet:
    q = one(
        db,
        """SELECT m.*,r.text,r.complete FROM visible_messages m JOIN revisions r ON r.id=m.head
        WHERE m.id=? AND m.role='user'""",
        (message_id,),
        required=True,
    )
    target = q["scope_id"], q["thread_id"], q["branch"]
    answers = rows(
        db,
        """SELECT m.head,m.role,r.text,r.complete FROM turn_replies m
        JOIN revisions r ON r.id=m.head WHERE m.scope_id=? AND m.thread_id=? AND m.branch=?
        AND m.parent_id=? AND m.role='assistant' ORDER BY m.sent_at,m.received_at,m.id""",
        (*target, q["external_id"]),
    )
    return Packet(_message(q), tuple(map(_message, answers)), prefs(db).locale)


def reconcile(
    db: sqlite3.Connection, mid: str, packet: Packet, initial: Analysis | None = None
) -> tuple[Analysis, context.Supplement]:
    if initial is None:
        initial = knowledge.analyze_turn(packet.question, packet.answers, locale=packet.locale)
    triggers = knowledge.context_reasons(packet.question, packet.answers, initial)
    local = context.read(db, mid, triggers)
    return context.resolve(packet.question, packet.answers, initial, packet.locale, local), local


def configured_operations(
    db: sqlite3.Connection, message_id: str, *, manual: bool = False
) -> list[str]:
    """Check source permission and evidence completeness in the caller's snapshot."""
    source = one(
        db,
        """
        SELECT m.manual,m.kind,m.dirty,
               (SELECT min(CASE WHEN a.sent_at>=s.first_at AND a.day IS NOT NULL
                    AND a.precision IN ('message','turn') THEN ar.complete ELSE 0 END)
                FROM turn_replies a JOIN revisions ar ON ar.id=a.head
                WHERE a.scope_id=m.scope_id AND a.thread_id=m.thread_id AND a.branch=m.branch
                  AND a.parent_id=m.external_id AND a.role='assistant') AS answers_complete
        FROM delivery_messages m JOIN scopes s ON s.id=m.scope_id JOIN revisions r ON r.id=m.head
        WHERE m.id=? AND m.role='user' AND NOT s.paused AND s.allow_model AND r.complete
    """,
        (message_id,),
    )
    if not source or source["dirty"] or source["answers_complete"] == 0:
        return []
    settings = json.loads(
        val(db, "SELECT settings FROM gateway_settings WHERE singleton=1", default="{}")
    )
    if not settings.get("daily_calls") or (not manual and not settings.get("background")):
        return []
    kinds = []
    if (
        settings.get("generate")
        and source["answers_complete"]
        and source["kind"] == "question"
        and not json.loads(source["manual"])
    ):
        kinds.append("generate")
    if settings.get("embed"):
        kinds.append("embed")
    return kinds


def _active(db: sqlite3.Connection, task: dict, at: int) -> bool:
    if not tasks.valid(db, task, at):
        return False
    if task["kind"] == "rules":
        return True
    manual = bool(task["manual"])
    if not manual and not maintenance.allows_restored_job(db, task):
        return False
    return task["kind"] in configured_operations(db, task["message_id"], manual=manual)


def _require_evidence(db: sqlite3.Connection, message_id: str, packet: Packet) -> None:
    # A mirror can hide one of several answers without replacing the question.
    current = db.execute(
        """SELECT a.head FROM visible_messages q JOIN turn_replies a
        ON a.scope_id=q.scope_id AND a.thread_id=q.thread_id AND a.branch=q.branch
        AND a.parent_id=q.external_id AND a.role='assistant'
        WHERE q.id=? AND q.head=? AND q.role='user' ORDER BY a.sent_at,a.received_at,a.id""",
        (message_id, packet.question.ref),
    )
    if tuple(r[0] for r in current) != tuple(a.ref for a in packet.answers):
        raise Problem("stale", 409)


def generation_pages(packet: Packet) -> tuple[knowledge.ModelRequest, ...]:
    """Construct the same redacted pages for preview and execution."""
    if (
        not packet.question.complete
        or not packet.answers
        or not all(a.complete for a in packet.answers)
    ):
        raise Problem("insufficient_evidence")
    if not all(safe_for_model(m.text) for m in (packet.question, *packet.answers)):
        raise Problem("protected")
    try:
        requests = knowledge.model_requests(packet.question, packet.answers, locale=packet.locale)
    except ValueError as error:
        if str(error) == "too_many_segments":
            raise Problem("too_large", 413) from None
        raise
    if not requests:
        raise Problem("insufficient_evidence")
    return requests


def page_signatures(requests: tuple[knowledge.ModelRequest, ...]) -> list[str]:
    return [digest(req.request_id, req.payload, req.instructions, req.schema) for req in requests]


def generation_binding(locale: str, signatures: list[str], *, manual: bool) -> str:
    # This marker grants no permission. Always recheck the source, settings and lease.
    return encode({"locale": locale, "manual": manual, "fingerprint": digest(signatures)})


def bound_packet(packet: Packet, binding: str | None, *, manual: bool) -> Packet:
    """Keep the original model language through retries and UI language changes."""
    if binding is None:
        return packet
    try:
        value = json.loads(binding)
    except ValueError:
        raise Problem("stale_version", 409) from None
    if (
        not isinstance(value, dict)
        or value.get("locale") not in ("en", "zh-CN")
        or value.get("manual") is not manual
    ):
        raise Problem("stale_version", 409)
    return replace(packet, locale=value["locale"])


def check_binding(binding: str | None, locale: str, signatures: list[str]) -> None:
    if binding not in (
        generation_binding(locale, signatures, manual=True),
        generation_binding(locale, signatures, manual=False),
    ):
        raise Problem("stale_version", 409)


@dataclass(frozen=True, repr=False)
class SupplementPlan:
    previous: tuple[Analysis, ...]
    requests: tuple[knowledge.ModelRequest, ...]
    signatures: list[str]
    retained: int


def supplement_plan(
    original: tuple[knowledge.ModelRequest, ...],
    prior: tuple[tuple[str, str], ...],
    *,
    verify: bool,
) -> SupplementPlan:
    """Bind a narrow approval to the complete earlier evidence and validated receipts."""
    saved = dict(prior)
    approval = saved.pop("preview", None)
    current = page_signatures(original)
    if set(saved) != {req.request_id for req in original}:
        raise Problem("stale_version", 409)
    check_binding(approval, original[0].locale, current)
    try:
        previous = tuple(Analysis.model_validate_json(saved[req.request_id]) for req in original)
    except ValueError:
        raise Problem("supplement_unavailable", 409) from None
    requested = knowledge.missing_requests(original, previous)
    if not requested:
        raise Problem("supplement_unavailable", 409)
    # Two individually grounded answers can still disagree across pages. A reviewer may
    # receive only the new packets. Never resend prior material or bypass its review.
    retained = knowledge.aggregate_proposals(original, previous).parts
    if verify and any(p.status in {"conflict", "uncertain"} for p in retained):
        raise Problem("supplement_unavailable", 409)
    proof = digest("supplement-v2", current, prior)
    return SupplementPlan(previous, requested, [proof, *page_signatures(requested)], len(retained))


def _pending_titles(db: sqlite3.Connection, scope_id: str, message_id: str, model: str) -> list[dict]:
    # Only the anchor owns a linked version's title. Drive the indexed lookup from
    # that small set so the authorization check never walks a whole account.
    return rows(
        db,
        """
        WITH question AS (
            SELECT head,id,scope_id FROM delivery_messages
            WHERE id=? AND scope_id=? AND role='user'
        ), titles(doc_type,doc_id,title) AS (
            SELECT 'message',q.id,r.text FROM question q JOIN revisions r ON r.id=q.head
            WHERE r.complete
            UNION
            SELECT 'version',v.version_id,v.question FROM question q
            JOIN versions origin ON origin.anchor_id=q.head
            JOIN active_versions v ON v.version_id=origin.id AND v.scope_id=q.scope_id
            JOIN parts p ON p.message_id=q.id AND p.knowledge_id=v.knowledge_id
            WHERE v.status IN ('pending','confirmed')
            AND EXISTS (SELECT 1 FROM delivery_versions dv WHERE dv.version_id=v.version_id)
        )
        SELECT d.doc_id,d.doc_type,d.revision,d.text FROM titles t CROSS JOIN search_documents d
        ON d.doc_type=t.doc_type AND d.doc_id=t.doc_id AND d.text=t.title
        WHERE d.scope_id=? AND NOT d.blocked
        AND NOT EXISTS (SELECT 1 FROM search_vectors s WHERE s.document=d.row_id
          AND s.model=? AND s.revision=d.revision
          AND typeof(s.embedding)='blob' AND typeof(s.dimensions)='integer'
          AND length(s.embedding)=4*s.dimensions) ORDER BY d.doc_type,d.doc_id
    """,
        (message_id, scope_id, scope_id, model),
    )


def vector_documents(db: sqlite3.Connection, scope_id: str, message_id: str, model: str) -> list[dict]:
    documents = _pending_titles(db, scope_id, message_id, model)
    if not all(safe_for_model(d["text"]) for d in documents):
        raise Problem("protected")
    return documents


def vector_signatures(documents: list[dict]) -> list[str]:
    return [digest(d) for d in documents]


def vector_texts(batch: list[dict]) -> list[str]:
    return list(dict.fromkeys(d["text"] for d in batch))


def vector_batches(route: Route, documents: list[dict]) -> Iterator[list[dict]]:
    """Use the serialized byte budget. Never split one question or retry an oversized reply."""

    def bounded(batch: list[dict]) -> Iterator[list[dict]]:
        texts = vector_texts(batch)
        try:
            protocol.embeddings(route, texts, query=True)
        except RequestTooLarge:
            if len(texts) == 1:
                raise
            mid = len(batch) // 2
            yield from bounded(batch[:mid])
            yield from bounded(batch[mid:])
        else:
            yield batch

    for position in range(0, len(documents), 16):
        yield from bounded(documents[position : position + 16])


def _resume_results(
    requests: tuple[knowledge.ModelRequest, ...],
    checkpoints: dict[str, str],
    *,
    supplement: bool,
) -> dict[str, Analysis]:
    """Resume only the contiguous receipts written by this exact sequence of calls."""
    saved = {}
    for key, value in checkpoints.items():
        if supplement and key.startswith("prior:"):
            continue
        try:
            result = Analysis.model_validate_json(value)
        except ValueError:
            raise Problem("stale", 409) from None
        if result.request_id != key.removeprefix("verify:") or result.status == "invalid":
            raise Problem("stale", 409)
        saved[key] = result
    completed = {key for key in saved if not key.startswith("verify:")}
    if completed != {r.request_id for r in requests[: len(completed)]}:
        raise Problem("stale", 409)
    # Reviews can only begin after a complete generation pass.
    if len(saved) > len(completed) and len(completed) != len(requests):
        raise Problem("stale", 409)
    return saved


def _check_vector_preview(db: sqlite3.Connection, task: dict, signatures: list[str]) -> None:
    allowed = val(
        db, "SELECT result FROM checkpoints WHERE job_id=? AND item_key='preview'", (task["id"],)
    )
    if not allowed:
        raise Problem("stale", 409)
    try:
        previous = json.loads(allowed)
    except ValueError:
        raise Problem("stale", 409) from None
    # A resumed embedding job can already have committed a subset of its titles.
    if (
        not isinstance(previous, list)
        or not all(isinstance(key, str) for key in previous)
        or not set(signatures).issubset(previous)
    ):
        raise Problem("stale", 409)


class Pipeline:
    def __init__(self, database: Database, gateway: Gateway, clock: Callable[[], int]):
        self.database = database
        self.gateway = gateway
        self.clock = clock
        self.wake = threading.Event()
        self.stop = threading.Event()
        self._lifecycle = threading.Lock()
        self._thread: threading.Thread | None = None
        self._backup_thread: threading.Thread | None = None
        self._busy_jobs = 0
        self._rules_since_model_check = 0
        self._maintenance_due = 0.0
        self._practice_first = True
        self._cleanup_due = 0.0

    def _authorized(self, task: dict, packet: Packet) -> bool:
        with self.database.session() as db:
            if self.stop.is_set() or not _active(db, task, self.clock()):
                return False
            _require_evidence(db, task["message_id"], packet)
            return True

    def _save(self, task: dict, packet: Packet, key: str, result: Analysis) -> None:
        with self.database.session(write=True) as db:
            now = self.clock()
            if not _active(db, task, now):
                raise Problem("stale", 409)
            _require_evidence(db, task["message_id"], packet)
            insert(db, "checkpoints", job_id=task["id"], item_key=key, result=result.model_dump_json())
            update(db, "jobs", task["id"], lease_until=now + tasks.LEASE_SECONDS)

    def _expired_approval(self, task: dict, packet: Packet) -> NoReturn:
        # Old jobs can lack a local receipt even after the provider was paid. Since
        # pages are sent in order, check the first page under both prior languages.
        if tasks.is_supplement(task):
            raise Problem("stale", 409)
        with self.database.session() as db:
            if val(
                db, "SELECT 1 FROM checkpoints WHERE job_id=? AND item_key<>'preview'", (task["id"],)
            ):
                raise Problem("stale", 409)
        first = [generation_pages(replace(packet, locale=locale))[0] for locale in ("en", "zh-CN")]
        self.gateway.require_unbilled(
            "generate", [digest(task["task_key"], req.request_id) for req in first]
        )
        raise Problem("review_inputs_again", 409)

    def _generate(self, task: dict, packet: Packet) -> Analysis:
        original = generation_pages(packet)
        with self.database.session() as db:
            checkpoints = dict(
                db.execute(
                    "SELECT item_key,result FROM checkpoints WHERE job_id=? ORDER BY item_key",
                    (task["id"],),
                )
            )
        binding = checkpoints.pop("preview", None)
        supplement = None
        if tasks.is_supplement(task):
            prior = tuple(
                (k.removeprefix("prior:"), v) for k, v in checkpoints.items() if k.startswith("prior:")
            )
            if not task["manual"] or not prior:
                raise Problem("stale", 409)
            try:
                supplement = supplement_plan(original, prior, verify=self.gateway.enabled("verify"))
            except Problem:
                raise Problem("stale", 409) from None
        requests = supplement.requests if supplement else original
        signatures = supplement.signatures if supplement else page_signatures(requests)
        expected = generation_binding(packet.locale, signatures, manual=bool(task["manual"]))
        if binding is None and not task["manual"] and not checkpoints and task["attempts"] == 1:
            # Persist before dispatch, including an automatic run interrupted before its
            # first receipt. UI language changes must never produce a new paid request.
            with self.database.session(write=True) as db:
                if not _active(db, task, self.clock()):
                    raise Problem("stale", 409)
                _require_evidence(db, task["message_id"], packet)
                insert(db, "checkpoints", job_id=task["id"], item_key="preview", result=expected)
        elif binding != expected:
            self._expired_approval(task, packet)
        saved = _resume_results(requests, checkpoints, supplement=supplement is not None)
        results = []
        for req in requests:
            if req.request_id in saved:
                results.append(saved[req.request_id])
                continue
            output = self.gateway.generate(
                task_id=digest(task["task_key"], req.request_id),
                operation="generate",
                instructions=req.instructions,
                payload=req.payload,
                schema=req.schema,
                authorize=lambda: self._authorized(task, packet),
                background=not task["manual"],
                expected_revision=task["policy"],
            )
            result = knowledge.validate_proposal(req, output)
            if supplement and (result.status != "ok" or result.issues or result.pending):
                raise Problem("invalid_supplement")
            if result.status == "invalid":
                raise Problem("invalid_proposal")
            self._save(task, packet, req.request_id, result)
            results.append(result)
        if supplement:
            try:
                merged = knowledge.apply_supplements(original, supplement.previous, requests, results)
            except ValueError:
                raise Problem("invalid_supplement") from None
            aggregate = knowledge.aggregate_proposals(original, merged)
        else:
            aggregate = knowledge.aggregate_proposals(requests, results)
        if aggregate.status == "need_context":
            raise Problem("insufficient_evidence")
        if aggregate.status == "no_knowledge":
            raise Problem("no_knowledge")
        if aggregate.status in {"invalid", "partial", "incomplete"} or aggregate.pending:
            raise Problem("invalid_supplement" if supplement else "partial_proposal")

        # A separately configured reviewer may veto, never grant a stronger status.
        disputed = {p.part_id for p in aggregate.parts if p.status in {"uncertain", "conflict"}}
        relevant = []
        if disputed and self.gateway.enabled("verify"):
            relevant = [
                (req, result)
                for req, result in zip(requests, results, strict=True)
                if any(p.part_id in disputed for p in result.parts)
            ][:REVIEW_LIMIT]
        reviewed = {key for key in saved if key.startswith("verify:")}
        if reviewed != {"verify:" + req.request_id for req, _ in relevant[: len(reviewed)]}:
            raise Problem("stale", 409)
        for req, earlier in relevant:
            key = "verify:" + req.request_id
            if key in saved:
                if saved[key] != earlier:
                    raise Problem("needs_review")
                continue
            output = self.gateway.generate(
                task_id=digest(task["task_key"], "verify", req.request_id),
                operation="verify",
                instructions=req.instructions,
                payload=req.payload,
                schema=req.schema,
                authorize=lambda: self._authorized(task, packet),
                background=not task["manual"],
                expected_revision=task["policy"],
            )
            verify = knowledge.validate_proposal(req, output)
            if verify != earlier:
                raise Problem("needs_review")
            self._save(task, packet, key, verify)
        return aggregate

    def _embed(self, task: dict) -> str:
        model = self.gateway.embedding_space()
        if not model:
            raise Problem("disabled")
        route = self.gateway.require_ready("embed", expected_revision=task["policy"])
        with self.database.session() as db:
            documents = vector_documents(db, task["scope_id"], task["message_id"], model)
            if task["manual"]:
                _check_vector_preview(db, task, vector_signatures(documents))
        for batch in vector_batches(route, documents):
            self._embed_batch(task, model, batch)
        return model

    def _embed_batch(self, task: dict, model: str, batch: list[dict]) -> None:
        # Both indexed titles and future searches are questions, including for E5.
        texts = vector_texts(batch)
        identity = [(d["doc_type"], d["doc_id"], d["revision"]) for d in batch]

        def require_batch(db: sqlite3.Connection) -> None:
            current = _pending_titles(db, task["scope_id"], task["message_id"], model)
            if not all(d in current for d in batch):
                raise Problem("stale", 409)

        def authorized() -> bool:
            with self.database.session() as db:
                if self.stop.is_set() or not _active(db, task, self.clock()):
                    return False
                require_batch(db)
                return True

        vectors = self.gateway.embed(
            task_id=digest(task["task_key"], model, identity),
            texts=texts,
            query=True,
            authorize=authorized,
            background=not task["manual"],
            expected_revision=task["policy"],
        )
        lookup = dict(zip(texts, vectors, strict=True))
        with self.database.session(write=True) as db:
            now = self.clock()
            if not _active(db, task, now):
                raise Problem("stale")
            require_batch(db)
            for d in batch:
                if not retrieval.put_vector(
                    db,
                    scope_id=task["scope_id"],
                    doc_id=d["doc_id"],
                    doc_type=d["doc_type"],
                    revision=d["revision"],
                    model=model,
                    vector=lookup[d["text"]],
                ):
                    raise Problem("stale")
            update(db, "jobs", task["id"], lease_until=now + tasks.LEASE_SECONDS)

    def _process(self, task: dict) -> None:
        with self.database.session() as db:
            if not _active(db, task, self.clock()):
                raise Problem("stale")
            packet = prepare(db, task["message_id"])
            if task["kind"] == "generate":
                binding = val(
                    db,
                    "SELECT result FROM checkpoints WHERE job_id=? AND item_key='preview'",
                    (task["id"],),
                )
        kind = task["kind"]
        if kind == "generate":
            try:
                packet = bound_packet(packet, binding, manual=bool(task["manual"]))
            except Problem:
                self._expired_approval(task, packet)
        local = None
        if kind == "embed":
            if not safe_for_model(packet.question.text):
                raise Problem("protected")
            space = self._embed(task)
            result = None
        else:
            first = (
                self._generate(task, packet)
                if kind == "generate"
                else knowledge.analyze_turn(packet.question, packet.answers, locale=packet.locale)
            )
            if knowledge.context_reasons(packet.question, packet.answers, first):
                with self.database.session() as db:
                    if not _active(db, task, self.clock()):
                        raise Problem("stale")
                    result, local = reconcile(db, task["message_id"], packet, first)
            else:
                result = first
        with self.database.session(write=True) as db:
            now = self.clock()
            if not _active(db, task, now):
                raise Problem("stale")
            if result:
                _require_evidence(db, task["message_id"], packet)
                if local and local.triggers:
                    local.record(db, task["id"])
                library.apply(
                    db, task["message_id"], result, now, model=kind == "generate", local=local
                )
            if kind == "embed":
                projection.match_question(db, task["message_id"], model=space)
            if (
                kind == "rules"
                and not task["manual"]
                and not maintenance.restored_question(db, task["message_id"])
            ):
                for followup in configured_operations(db, task["message_id"]):
                    if followup == "generate" and (
                        not packet.answers or not result or result.kind != "question"
                    ):
                        continue
                    tasks.enqueue(db, task["message_id"], now, kind=followup)
            tasks.complete(db, task, now)

    def _maintain(self, db: sqlite3.Connection, at: int) -> bool:
        first, second = (practice_upgrade.step, maintenance.step)
        if not self._practice_first:
            first, second = second, first
        self._practice_first = not self._practice_first
        return first(db, at) or second(db, at)

    def run_one(self) -> bool:
        if self.stop.is_set():
            return False
        with self.database.session(write=True) as db:
            if self.stop.is_set():
                return False
            at = self.clock()
            tick = time.monotonic()
            if tick >= self._cleanup_due:
                db.execute("DELETE FROM comparison_drafts WHERE created_at<=?", (at - 7 * 86400,))
                expire_distillation(db, at)
                self._cleanup_due = tick + 60
            # Interleave one bounded index page between regular tasks. Never interrupt
            # a model call or hold its lease while another job repairs an index.
            due = self._busy_jobs >= MAINTENANCE_AFTER_JOBS or (
                self._busy_jobs > 0 and tick >= self._maintenance_due
            )
            if due:
                self._busy_jobs = 0
                if self._maintain(db, at):
                    return True
            # A continuous import must not starve already eligible model work.
            # A maintenance page does not reset this independent rule counter.
            prefer_model = self._rules_since_model_check >= MODEL_AFTER_RULES
            task = tasks.acquire(db, at, prefer_model=prefer_model)
            if prefer_model or not task or task["kind"] != "rules":
                self._rules_since_model_check = 0
            if not task:
                self._busy_jobs = 0
                return not due and self._maintain(db, at)
            if task["kind"] == "rules":
                self._rules_since_model_check += 1
            if not self._busy_jobs:
                self._maintenance_due = tick + MAINTENANCE_INTERVAL
            self._busy_jobs += 1
        try:
            self._process(task)
            return True
        except GatewayError as error:
            code = error.code
            state = "skipped" if error.fallback_to_rules else "blocked"
            delay = (
                (error.retry_after or 2 ** task["attempts"])
                if error.retryable and state != "skipped"
                else None
            )
        except Problem as error:
            code = error.code
            state = "cancelled" if code in {"stale", "not_found"} else "needs_review"
            delay = None
        except (ValueError, ValidationError):
            code, state, delay = "invalid_input", "needs_review", None
        except sqlite3.OperationalError:
            code, state, delay = "storage", "retry_wait", 2 ** task["attempts"]
        except Exception as error:  # noqa: BLE001
            # Keep source text, validation inputs, prompts and provider errors out of logs.
            log.error("Task failure (%s)", type(error).__name__)
            code, state, delay = "internal", "failed", None
        with self.database.session(write=True) as db:
            now = self.clock()
            if task["kind"] != "rules" and not _active(db, task, now):
                # Policy or source revocation during a call also invalidates all receipts.
                state, code, delay = "cancelled", "stale", None
            if (
                tasks.complete(db, task, now, state, code, retry_after=delay)
                and task["kind"] == "rules"
            ):
                update(db, "messages", task["message_id"], status=state)
        return True

    def drain(self, limit: int = 10000) -> int:
        count = 0
        while count < limit and not self.stop.is_set() and self.run_one():
            count += 1
        # Coalesce invalidations while importing a large history.
        if count < limit and not self.stop.is_set():
            with self.database.session(write=True) as db:
                wiki.refresh(db, at=self.clock())
        return count

    def _run(self) -> None:
        next_refresh = 0.0
        while not self.stop.is_set():
            try:
                worked = self.run_one()
                if self.stop.is_set():
                    return
                if time.monotonic() >= next_refresh:
                    with self.database.session(write=True) as db:
                        wiki.refresh(db, at=self.clock())
                    next_refresh = time.monotonic() + (5 if worked else 2)
                if worked:
                    continue
            except Exception as error:  # noqa: BLE001
                log.error("Background service (%s)", type(error).__name__)
            self.wake.wait(2)
            self.wake.clear()

    def _run_backups(self) -> None:
        # The database lease owns cross-process exclusion. No files or host IDs
        # are needed for coordination, and the extraction loop never waits on I/O.
        while not self.stop.is_set():
            next_check = time.monotonic() + BACKUP_INTERVAL
            try:
                from .backup import run_scheduled_backup

                with closing(self.database.connect()) as db:
                    if self.stop.is_set():
                        return
                    run_scheduled_backup(db, now=self.clock(), stopping=self.stop.is_set)
            except Exception:  # noqa: BLE001
                # Platform errors can contain paths and credential-store identifiers.
                log.error("Scheduled backup check failed")
            self.stop.wait(max(0.0, next_check - time.monotonic()))

    def start(self) -> None:
        with self._lifecycle:
            # A closed instance must never clear the cancellation signal of a
            # previous thread, including one still waiting on the operating system.
            if self.stop.is_set():
                return
            if not self._thread or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="shiwen-worker", daemon=True)
                self._thread.start()
            if not self._backup_thread or not self._backup_thread.is_alive():
                self._backup_thread = threading.Thread(
                    target=self._run_backups, name="shiwen-backup", daemon=True
                )
                self._backup_thread.start()

    def shutdown(self) -> None:
        deadline = time.monotonic() + SHUTDOWN_TIMEOUT
        with self._lifecycle:
            self.stop.set()
            self.wake.set()
            threads = (self._backup_thread, self._thread)
        for thread in threads:
            if thread and thread is not threading.current_thread() and thread.is_alive():
                thread.join(timeout=max(0.0, deadline - time.monotonic()))
