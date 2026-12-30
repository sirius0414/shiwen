"""Authenticated selection of server-owned models and explicit per-question work."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from sqlite3 import Connection
from typing import Annotated, Literal

from fastapi import APIRouter, Request
from pydantic import Field

from . import auth, devices, tasks, worker
from .contracts import Identifier, Input, ScopePatch
from .db import Problem, digest, encode, one, val
from .gateway import Gateway, GatewayError, Settings, protocol
from .privacy import safe_for_model

router = APIRouter()
ExpectedRevision = Annotated[int, Field(ge=0, lt=2**63)]


class UpdateModels(Settings):
    expected_revision: ExpectedRevision


PreviewID = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def seal_preview(request: Request, key: bytes, issued: int, *identity: object) -> str:
    """Bind a short-lived, browser-held receipt to the exact foreground request."""
    session = digest("session", request.cookies.get(auth.COOKIE))
    message = encode((issued, session, *identity)).encode()
    return f"{issued:016x}" + hmac.digest(key, message, "sha256").hex()[:48]


class Operation(Input):
    operation: Literal["generate", "embed"]
    expected_revision: ExpectedRevision


class PreviewQuestion(Operation):
    page: int = Field(default=1, ge=1)
    preview_id: PreviewID | None = None


class ProcessQuestion(Operation):
    preview_id: PreviewID


def _problem(error: GatewayError) -> Problem:
    if error.code == "stale":
        return Problem("stale_config", 409)
    if error.code == "disabled":
        return Problem("disabled_model", 409)
    if error.code in {"consent", "authorization"}:
        return Problem(error.code, 403)
    return Problem(error.code, 400)


def _service(request: Request, *, write: bool = False):
    with auth.session(request):
        env = auth.service(request)
        if write and env.demo:
            raise Problem("authorization", 403)
        return env


@router.get("/models")
def models(request: Request):
    env = _service(request)
    if env.demo:
        # Sample libraries never probe the server's vault, model files or endpoints.
        return Gateway(env.database.connect, clock=env.clock).status()
    status = env.gateway.status()
    selected = status["config"]["generate"]
    if (
        selected
        and env.gateway.credentials
        and not env.temporary
        and any(
            r["id"] == selected and r.get("connection") and not r["ready"] for r in status["routes"]
        )
    ):
        from .distill import reconnect

        with auth.session(request) as db:
            recovery = reconnect.offer(db, request, env, selected, status["revision"])
        if recovery:
            status["trial_reconnect"] = recovery
    return status


def settings_changed(request: Request, env, *, renewed: frozenset[str] = frozenset()):
    def on_save(db: Connection, revision: int, reauthorize: bool) -> None:
        # The settings change and stale-job cancellation share one commit.
        if not auth.logged_in(db, request):
            raise Problem("unauthorized", 401)
        if reauthorize:
            scopes = db.execute("SELECT id FROM scopes WHERE allow_model").fetchall()
            for (scope_id,) in scopes:
                if scope_id not in renewed:
                    devices.patch_scope(db, scope_id, ScopePatch(allow_model=False), env.clock())
        db.execute(
            """UPDATE jobs SET state='cancelled',reason='stale_config',lease=lease+1,
                       updated_at=?,lease_until=NULL
               WHERE kind IN ('embed','generate') AND policy<>?
                 AND state NOT IN ('cancelled','skipped','done')""",
            (env.clock(), revision),
        )
        db.execute(
            """DELETE FROM checkpoints WHERE job_id IN
               (SELECT id FROM jobs WHERE kind IN ('embed','generate') AND policy<>?)""",
            (revision,),
        )

    return on_save


@router.put("/models")
def configure_models(data: UpdateModels, request: Request):
    env = _service(request, write=True)
    try:
        return env.gateway.configure(
            data.model_dump(exclude={"expected_revision"}),
            expected_revision=data.expected_revision,
            on_save=settings_changed(request, env),
        )
    except GatewayError as error:
        raise _problem(error) from None


@dataclass(frozen=True, repr=False)
class _Material:
    identity: tuple
    packet: worker.Packet | None
    documents: list[dict]
    partial: tasks.Partial | None = None
    binding: str | None = None
    renewal: tasks.Renewal | None = None


@dataclass(frozen=True, repr=False)
class _Preview:
    material: _Material
    model: str
    signatures: list[str]
    pages: list[dict]
    verify: str | None
    preview_id: str
    supplement: dict[str, int] | None


def _material(db: Connection, message_id: str, data: Operation, model: str) -> _Material:
    if tasks.policy_version(db) != data.expected_revision:
        raise Problem("stale_config", 409)
    source = one(
        db,
        """SELECT s.allow_model,s.paused,s.revision,m.scope_id,m.generation,m.head,m.dirty,m.manual
           FROM visible_messages m JOIN scopes s ON s.id=m.scope_id WHERE m.id=? AND m.role='user'""",
        (message_id,),
        required=True,
    )
    if (
        not source["allow_model"]
        or source["paused"]
        or not val(db, "SELECT 1 FROM delivery_messages WHERE id=?", (message_id,))
    ):
        raise Problem("scope_denied", 403)
    if source["dirty"]:
        raise Problem("stale_version", 409)
    if data.operation not in worker.configured_operations(db, message_id, manual=True):
        if data.operation == "generate" and source["manual"] != "{}":
            raise Problem("manual_override", 409)
        raise Problem("insufficient_evidence", 409)
    identity = (
        message_id,
        source["head"],
        source["scope_id"],
        source["revision"],
        source["generation"],
    )
    if data.operation == "generate":
        state = tasks.generation_state(
            db, message_id, source["generation"], source["revision"], data.expected_revision
        )
        packet = worker.prepare(db, message_id)
        token = (state.renewal.job_id, state.renewal.lease) if state.renewal else None
        return _Material(
            (*identity, packet.locale, token),
            worker.bound_packet(packet, state.binding, manual=state.manual),
            [],
            state.partial,
            state.binding,
            state.renewal,
        )
    text = val(db, "SELECT text FROM revisions WHERE id=?", (source["head"],))
    if not safe_for_model(text):
        raise Problem("protected", 409)
    docs = worker.vector_documents(db, source["scope_id"], message_id, model)
    return _Material(identity, None, docs)


def _preview(request: Request, message_id: str, data: Operation) -> _Preview:
    env = _service(request, write=True)
    gateway = env.gateway
    try:
        # Never call a provider or open the secret store while preparing a preview.
        route = gateway.require_ready(data.operation, expected_revision=data.expected_revision)
        model = gateway.embedding_space() if data.operation == "embed" else ""
        if data.operation == "embed" and not model:
            raise Problem("stale_config", 409)
        with auth.session(request) as db:
            material = _material(db, message_id, data, model)
        verify = None
        supplement = None
        pages = []
        if material.packet:
            packets = worker.generation_pages(material.packet)
            review_enabled = gateway.enabled("verify")
            if material.partial:
                repair = worker.supplement_plan(
                    packets, material.partial.checkpoints, verify=review_enabled
                )
                packets = repair.requests
                signatures = repair.signatures
                missing = {(a.ref, a.start, a.end) for req in packets for a in req.anchors}
                supplement = {"missing": len(missing), "retained": repair.retained}
            else:
                signatures = worker.page_signatures(packets)
                if material.binding is not None:
                    worker.check_binding(material.binding, material.packet.locale, signatures)
            reviewer = None
            if review_enabled:
                reviewer = gateway.require_ready("verify", expected_revision=data.expected_revision)
                verify = reviewer.id
            for packet in packets:
                schema = packet.schema
                payload = packet.payload
                protocol.generation(route, packet.instructions, payload, schema)
                if reviewer and reviewer.id != route.id:
                    protocol.generation(reviewer, packet.instructions, payload, schema)
                pages.append(payload)
        else:
            signatures = worker.vector_signatures(material.documents)
            pages = [
                {"texts": worker.vector_texts(batch)}
                for batch in worker.vector_batches(route, material.documents)
            ]
            if not pages:
                raise Problem("preview_no_pending", 409)
        key = digest(data.expected_revision, data.operation, material.identity, model, signatures)
        return _Preview(material, model, signatures, pages, verify, key, supplement)
    except GatewayError as error:
        raise _problem(error) from None


def _recheck(db: Connection, message_id: str, data: PreviewQuestion | ProcessQuestion, plan: _Preview):
    if data.preview_id is not None and data.preview_id != plan.preview_id:
        raise Problem("stale_version", 409)
    if _material(db, message_id, data, plan.model) != plan.material:
        raise Problem("stale_version", 409)


@router.post("/questions/{id}/preview")
def preview_question(id: Identifier, data: PreviewQuestion, request: Request):
    plan = _preview(request, id, data)
    with auth.session(request) as db:
        _recheck(db, id, data, plan)
        if data.page > len(plan.pages):
            raise Problem("invalid_request")
        return {
            "preview_id": plan.preview_id,
            "revision": data.expected_revision,
            "operation": data.operation,
            "page": data.page,
            "pages": len(plan.pages),
            "payload": plan.pages[data.page - 1],
            "verify": plan.verify,
            "supplement": plan.supplement,
            "renewal": plan.material.renewal is not None,
            "verify_limit": min(worker.REVIEW_LIMIT, len(plan.pages)) if plan.verify else 0,
        }


@router.post("/questions/{id}/process")
def process_question(id: Identifier, data: ProcessQuestion, request: Request):
    plan = _preview(request, id, data)
    env = auth.service(request)
    with auth.session(request, write=True) as db:
        _recheck(db, id, data, plan)
        now = env.clock()
        if plan.material.partial:
            job_id = tasks.start_supplement(db, plan.material.partial, now)
        elif plan.material.renewal:
            job_id = tasks.renew_generation(db, plan.material.renewal, now)
        else:
            job_id = tasks.enqueue(db, id, now, kind=data.operation, manual=True)
        job = one(db, "SELECT state FROM jobs WHERE id=?", (job_id,), required=True)
        if job["state"] == "done":
            raise Problem("duplicate", 409)
        if job["state"] not in {"queued", "running", "retry_wait"}:
            tasks.action(db, job_id, "retry", now)
        if job["state"] != "running":
            db.execute("UPDATE jobs SET manual=1 WHERE id=?", (job_id,))
            # Keep only the approved input fingerprints, never duplicate the packet text.
            binding = (
                worker.generation_binding(plan.material.packet.locale, plan.signatures, manual=True)
                if plan.material.packet
                else encode(plan.signatures)
            )
            db.execute(
                """INSERT INTO checkpoints(job_id,item_key,result) VALUES(?,'preview',?)
                   ON CONFLICT(job_id,item_key) DO UPDATE SET result=excluded.result""",
                (job_id, binding),
            )
    env.pipeline.wake.set()
    return {"queued": True}
