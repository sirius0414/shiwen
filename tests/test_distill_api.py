"""End-to-end checks of the foreground flow using a local synthetic HTTP transport."""

from __future__ import annotations

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from test_distill import draft, reading
from test_workflow_gateway import ANSWER, NOW, QUESTION, Workflow, reply

from shiwen import auth
from shiwen.api import create_app
from shiwen.contracts import Batch, Incoming
from shiwen.db import digest
from shiwen.distill.sampling import BUCKETS
from shiwen.ingest import ingest

ROOT = "/api/distillation"


@pytest.fixture
def trial(tmp_path):
    flow = Workflow(tmp_path / "test.sqlite")
    policy = flow.gateway.configure({"generate": "writer", "daily_calls": 500, "calls_per_minute": 500})
    app = create_app(flow.db.path, worker=False, clock=lambda: flow.now)
    app.state.service.gateway = flow.gateway
    with flow.db.session(write=True) as db:
        db.execute(
            "INSERT INTO sessions VALUES (?,?)", (digest("session", "example"), NOW + 86400 * 20)
        )
    with TestClient(app, headers={"X-Shiwen": "1"}) as client:
        client.cookies.set(auth.COOKIE, "example")
        flow.collect()
        flow.worker.drain()
        assert not flow.calls
        yield SimpleNamespace(
            web=client,
            flow=flow,
            options={"language": "en", "expected_revision": policy["revision"], "scopes": [flow.scope]},
        )


def post(trial, path, data, status=200):
    response = trial.web.post(ROOT + path, json=data)
    assert response.status_code == status, response.text
    return response.json()


def sample(trial, **extra):
    selected = post(trial, "/preview", trial.options | extra)
    assert len(selected["groups"]) == 1 and selected["state"] == "preview"
    return selected


def confirm(batch, **extra):
    return {
        "batch": batch["id"],
        "preview_id": batch["preview_id"],
        "max_calls": 10,
        "max_cost_micros": 0,
    } | extra


def begin(trial, batch, **extra):
    reply = post(trial, "/start", confirm(batch, **extra))
    return {"batch": batch["id"], "cursor": reply["batch"]["cursor"], "run": reply["run"]}


def member(batch):
    return {"batch": batch["id"], "group": batch["groups"][0]["id"]}


def skip_request(batch):
    return {
        "batch": batch["id"],
        "group": batch["blocked_group"],
        "preview_id": batch["preview_id"],
    }


def library(flow):
    with flow.db.session() as db:
        return {
            table: [tuple(row) for row in db.execute("SELECT * FROM " + table)]
            for table in (
                "knowledge",
                "versions",
                "messages",
                "revisions",
                "parts",
                "evidence",
                "jobs",
                "review_attempts",
            )
        }


def test_explicit_sample_and_review_are_isolated(trial):
    flow = trial.flow
    old = library(flow)
    seen = []

    def respond(_model, packet):
        seen.append(packet)
        assert flow.scope not in json.dumps(packet) and "thread" not in packet
        return reply(reading(packet) if "core" in packet else draft(packet))

    flow.respond = respond
    batch = sample(trial)
    page = post(trial, "/group", member(batch))
    assert page["report"] is None and page["old"][0]["answer"] == ANSWER
    assert [t["text"] for t in page["parts"]] == [QUESTION, ANSWER]
    assert not seen
    post(trial, "/start", confirm(batch, preview_id="f" * 64), 409)
    action = begin(trial, batch)
    assert not seen
    first = post(trial, "/next", action)
    assert first["usage"]["reading"] == 1 and first["state"] == "active"
    post(trial, "/next", action, 409)
    post(trial, "/pause", {"batch": batch["id"]})
    paused = trial.web.get(ROOT).json()["batch"]
    assert paused["state"] == "paused" and len(seen) == 1
    flow.db.initialize(create=False)
    new = begin(trial, paused)
    assert new["run"] != action["run"]
    post(trial, "/next", new | {"run": action["run"]}, 409)
    complete = post(trial, "/next", new)
    assert complete["state"] == "complete" and len(seen) == 2
    assert complete["usage"]["input_tokens"] == 24 and complete["usage"]["output_tokens"] == 6
    assert complete["usage"]["synthesis"] == 1 and complete["groups"][0]["totals"] == {"draft": 1}
    result = post(trial, "/group", member(batch))
    item = result["report"]["items"][0]
    assert item["claims"][0]["text"] == ANSWER and item["matches"]
    assert item["claims"][0]["evidence"] == [
        {"ref": "r2.1", "role": "assistant", "start": 0, "end": len(ANSWER)}
    ]
    graded = post(trial, "/review", member(batch) | {"review": "useful"})
    assert graded["groups"][0]["review"] == "useful"
    assert library(flow) == old
    post(trial, "/discard", {"batch": batch["id"]})
    assert flow.value("SELECT COUNT(*) FROM distill_cache") == 0
    assert trial.web.get(ROOT).json()["batch"] is None


def test_excerpt_reuses_valid_checkpoint_without_another_charge(trial):
    flow = trial.flow
    flow.respond = lambda _, p: reply(reading(p, copy=True))
    batch = sample(trial)
    done = post(trial, "/next", begin(trial, batch))
    assert done["state"] == "complete"
    assert done["groups"][0]["totals"] == {"draft": 1, "excerpts": 1}
    detail = post(trial, "/group", member(batch))
    assert detail["report"]["items"][0]["title"] == QUESTION
    assert len(flow.calls) == 1 and ANSWER not in flow.value("SELECT result FROM distill_cache")
    post(trial, "/discard", {"batch": batch["id"], "forget": False})
    repeated = sample(trial)
    done = post(trial, "/next", begin(trial, repeated))
    assert done["state"] == "complete" and len(flow.calls) == 1 and done["usage"]["calls"] == 0


def test_restored_items_require_individual_proof_and_approval(trial):
    with trial.flow.db.session(write=True) as db:
        db.execute("INSERT INTO restored_messages SELECT id FROM messages WHERE role='assistant'")
    assert post(trial, "/preview", trial.options, 409)["code"] == "trial_empty"
    batch = sample(trial, include_restored=True)
    assert batch["groups"][0]["protected"] == 1
    assert post(trial, "/start", confirm(batch), 403)["code"] == "restored_protected"
    proof = post(trial, "/group", member(batch))["approvals"]["1"]
    post(trial, "/start", confirm(batch, approvals=[proof, proof]), 403)
    action = begin(trial, batch, approvals=[proof])
    assert not trial.flow.calls
    trial.flow.respond = lambda _, p: reply(reading(p, "record"))
    done = post(trial, "/next", action)
    assert done["groups"][0]["totals"] == {"record": 1}
    assert trial.flow.value("SELECT count(*) FROM restored_messages") == 1


@pytest.mark.parametrize(
    "condition", ["protected", "manual", "paused", "denied", "unknown", "incomplete", "excluded"]
)
def test_source_boundaries_before_preview(trial, condition):
    with trial.flow.db.session(write=True) as db:
        match condition:
            case "protected":
                db.execute("UPDATE revisions SET text='[redacted]' WHERE text=?", (ANSWER,))
            case "manual":
                db.execute("UPDATE messages SET manual=? WHERE role='user'", ('{"kind":"request"}',))
            case "paused":
                db.execute("UPDATE scopes SET paused=1")
            case "denied":
                db.execute("UPDATE scopes SET allow_model=0")
            case "unknown":
                db.execute("UPDATE messages SET precision='unknown' WHERE role='assistant'")
            case "incomplete":
                db.execute("UPDATE revisions SET complete=0 WHERE text=?", (ANSWER,))
            case "excluded":
                db.execute(
                    "INSERT INTO exclusions SELECT 'x',scope_id,thread_id,'' FROM messages LIMIT 1"
                )
    res = trial.web.post(ROOT + "/preview", json=trial.options)
    assert res.status_code in (403, 409) and not trial.flow.calls


def test_no_selection_until_configured_or_authenticated(trial):
    post(trial, "/preview", trial.options | {"count": 41}, 422)
    post(trial, "/preview", trial.options | {"count": 0}, 422)
    post(trial, "/preview", trial.options | {"text": "Other data"}, 422)
    policy = trial.flow.gateway.configure({"daily_calls": 0})
    error = post(trial, "/preview", trial.options | {"expected_revision": policy["revision"]}, 409)
    assert error["code"] == "disabled_model"
    trial.web.cookies.clear()
    assert trial.web.get(ROOT).status_code == 401
    assert not trial.flow.calls


def test_revocation_inside_transport_cannot_install_a_result(trial):
    def respond(_model, packet):
        trial.flow.patch(allow_model=False)
        return reply(reading(packet, copy=True))

    trial.flow.respond = respond
    batch = sample(trial)
    end = post(trial, "/next", begin(trial, batch))
    assert end["state"] == "paused" and end["groups"][0]["state"] == "stale"
    assert not trial.flow.value("SELECT count(*) FROM distill_cache")
    post(trial, "/group", member(batch), 409)


def test_new_answer_invalidates_partial_results(trial):
    trial.flow.respond = lambda _, p: reply(reading(p))
    batch = sample(trial)
    action = begin(trial, batch)
    post(trial, "/next", action)
    assert trial.flow.value("SELECT count(*) FROM distill_cache") == 1
    trial.flow.collect(answer="A newer answer.", revision=2, batch_id="revised")
    assert trial.flow.value("SELECT count(*) FROM distill_cache") == 0
    assert trial.web.get(ROOT).json()["batch"]["groups"][0]["state"] == "stale"
    post(trial, "/group", member(batch), 409)
    assert len(trial.flow.calls) == 1


def test_manual_budget_and_unmetered_calls_stop(trial):
    flow = trial.flow
    flow.respond = lambda _, p: reply(reading(p))
    batch = sample(trial)
    action = begin(trial, batch, max_calls=1)
    first = post(trial, "/next", action)
    limit = post(trial, "/next", action | {"cursor": first["cursor"]})
    assert limit["state"] == "paused" and limit["reason"] == "trial_limit"
    assert len(flow.calls) == 1

    def unmetered(_model, p):
        obj = reply(draft(p)).json()
        del obj["usage"]
        return httpx.Response(200, json=obj)

    flow.respond = unmetered
    receipt = post(trial, "/next", begin(trial, limit))
    assert receipt["reason"] == "unknown_usage" and receipt["usage"]["uncertain"] == 1
    post(trial, "/start", confirm(receipt), 409)
    request = skip_request(receipt)
    post(trial, "/skip", request | {"preview_id": batch["preview_id"]}, 409)
    post(trial, "/skip", request | {"group": "1" * 32}, 409)
    skipped = post(trial, "/skip", request)
    assert skipped["usage"] == receipt["usage"]
    assert skipped["state"] == "complete" and not skipped["blocked_group"]
    assert skipped["groups"][0]["totals"]["unconfirmed"] == 1
    assert post(trial, "/group", member(skipped))["report"]["issues"] == ["unknown_usage"]
    post(trial, "/review", member(skipped) | {"review": "useful"}, 409)
    post(trial, "/skip", request, 409)
    post(trial, "/start", confirm(skipped), 409)
    assert len(flow.calls) == 2


def test_unmetered_work_from_an_earlier_trial_is_skipped_without_a_new_charge(trial):
    def timeout(*_):
        raise httpx.ReadTimeout("simulated")

    trial.flow.respond = timeout
    first = sample(trial)
    paused = post(trial, "/next", begin(trial, first))
    assert paused["usage"]["uncertain"] == 1
    post(trial, "/discard", {"batch": first["id"]})
    repeated = sample(trial)
    blocked = post(trial, "/next", begin(trial, repeated))
    assert blocked["blocked_group"] == repeated["groups"][0]["id"]
    assert blocked["usage"]["calls"] == 0
    result = post(trial, "/skip", skip_request(blocked))
    assert result["state"] == "complete" and len(trial.flow.calls) == 1
    assert trial.flow.gateway.status()["usage"]["uncertain"] == 1


def test_branch_is_held_after_an_unverifiable_claim(trial):
    trial.flow.respond = lambda _, p: reply(
        reading(p) if "core" in p else draft(p, "An unrelated claim.")
    )
    batch = sample(trial)
    action = begin(trial, batch)
    first = post(trial, "/next", action)
    retry = post(trial, "/next", action | {"cursor": first["cursor"]})
    assert retry["groups"][0]["state"] == "queued"
    end = post(trial, "/next", action | {"cursor": retry["cursor"]})
    assert end["groups"][0]["state"] == "held"
    assert end["usage"]["synthesis"] == 2
    assert trial.flow.calls[-1][1]["retry"]["cause"] == "missing_quote"
    assert "unrelated" not in json.dumps(trial.flow.calls[-1])
    details = post(trial, "/group", member(batch))
    assert details["report"]["issues"] == ["unsupported_claim"]
    assert "unrelated" not in json.dumps(details)


def test_preview_expires_and_is_bound_to_the_browser(trial):
    batch = sample(trial)
    with trial.flow.db.session(write=True) as db:
        db.execute(
            "INSERT INTO sessions VALUES (?,?)", (digest("session", "replacement"), NOW + 86400 * 20)
        )
    trial.web.cookies.set(auth.COOKIE, "replacement")
    post(trial, "/start", confirm(batch), 409)
    trial.flow.now += 7 * 86400
    assert trial.web.get(ROOT).json()["batch"] is None
    assert not trial.flow.calls


def test_step_is_unique_and_pause_prevents_the_next_request(trial):
    pending, release = Event(), Event()

    def respond(_model, packet):
        pending.set()
        assert release.wait(8)
        return reply(reading(packet))

    trial.flow.respond = respond
    batch = sample(trial)
    action = begin(trial, batch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(post, trial, "/next", action)
        try:
            assert pending.wait(5)
            assert post(trial, "/next", action, 409)["code"] == "trial_busy"
            paused = post(trial, "/pause", {"batch": batch["id"]})
            assert paused["busy"] and paused["state"] == "paused"
            assert not paused["blocked_group"]
            post(trial, "/skip", member(paused) | {"preview_id": paused["preview_id"]}, 409)
            post(trial, "/start", confirm(paused), 409)
            post(trial, "/discard", {"batch": batch["id"]}, 409)
        finally:
            release.set()
        finished = task.result(timeout=8)
    assert finished["state"] == "paused" and not finished["busy"]
    post(trial, "/next", action | {"cursor": finished["cursor"]}, 409)
    assert len(trial.flow.calls) == 1
    trial.flow.respond = lambda _, p: reply(draft(p))
    assert post(trial, "/next", begin(trial, finished))["state"] == "complete"
    assert len(trial.flow.calls) == 2


def test_limit_and_retry_share_gateway_accounting(trial):
    flow = trial.flow
    policy = flow.gateway.configure({"generate": "writer", "daily_calls": 4, "calls_per_minute": 1})
    trial.options["expected_revision"] = policy["revision"]
    flow.respond = lambda _, p: reply(reading(p) if "core" in p else draft(p))
    batch = sample(trial)
    action = begin(trial, batch)
    first = post(trial, "/next", action)
    delayed = post(trial, "/next", action | {"cursor": first["cursor"]})
    assert delayed["reason"] == "rate_limit" and delayed["usage"]["calls"] == 1
    assert delayed["state"] == "active" and len(flow.calls) == 1
    flow.now += delayed["retry_after"] + 1
    done = post(trial, "/next", action | {"cursor": delayed["cursor"]})
    assert done["state"] == "complete" and done["usage"]["calls"] == len(flow.calls) == 2


def test_paid_trial_reserves_the_next_call_before_dispatch(trial):
    flow = trial.flow
    flow.gateway.routes["writer"] = flow.gateway.routes["writer"].model_copy(
        update={"input_micros": 1000000, "output_micros": 1000000}
    )
    policy = flow.gateway.configure(
        {"generate": "writer", "daily_calls": 10, "daily_cost_micros": 1000000, "allow_paid": True}
    )
    trial.options["expected_revision"] = policy["revision"]
    flow.respond = lambda _, p: reply(reading(p, "record"))
    batch = sample(trial)
    post(trial, "/start", confirm(batch), 409)
    reserve = batch["groups"][0]["reservation"]
    assert reserve > 1
    blocked = post(trial, "/next", begin(trial, batch, max_cost_micros=reserve - 1))
    assert blocked["reason"] == "trial_limit" and not flow.calls
    done = post(trial, "/next", begin(trial, blocked, max_cost_micros=reserve))
    assert done["usage"]["calls"] == 1 and done["usage"]["cost_micros"] == 15


def test_cleanup_and_unrelated_deletion_do_not_affect_current_work(trial):
    flow = trial.flow
    flow.respond = lambda _, p: reply(reading(p, "record"))
    batch = sample(trial)
    post(trial, "/next", begin(trial, batch))
    with flow.db.session(write=True) as db:
        db.execute("INSERT INTO exclusions VALUES('x',?,'unrelated','')", (flow.scope,))
    assert post(trial, "/group", member(batch))["report"]["items"][0]["status"] == "record"
    flow.now += 7 * 86400
    flow.worker._cleanup_due = 0
    flow.worker.run_one()
    assert not flow.value("SELECT count(*) FROM distill_cache")
    assert not flow.value("SELECT count(*) FROM distill_batches")
    assert flow.value("SELECT count(*) FROM gateway_attempts") == 1


def populate_buckets(flow, *, restored=True):
    messages = []
    for i in range(10):
        for tag, text in (
            ("concept", f"Why does a planet named Dawn{i} have seasons?"),
            ("project", f"Deploy the map project named Apple{i}."),
            ("context", f"Earlier, how was the Moon{i} orbit measured?"),
            ("conflict", f"Why do the stars in Aurora{i} look brighter?"),
            ("unmapped", f"Added field notes for garden Pine{i}."),
        ):
            shared = {"personal": True, "thread_id": f"{tag}-{i}"}
            messages.append(Incoming(**shared, role="user", message_id="q", sent_at=NOW - 9, text=text))
            messages.append(
                Incoming(
                    **shared,
                    role="assistant",
                    message_id="a",
                    parent_id="q",
                    sent_at=NOW - 7,
                    text=ANSWER,
                )
            )
    with flow.db.session(write=True) as db:
        ingest(
            db,
            flow.device,
            Batch(
                batch_id="examples",
                scope_id=flow.scope,
                revision=1,
                status="success",
                start=NOW - 20,
                stop=NOW,
                messages=messages,
            ),
            NOW,
        )
    flow.worker.drain()
    with flow.db.session(write=True) as db:
        db.execute("""UPDATE versions SET status='conflict' WHERE anchor_id IN (
                      SELECT head FROM messages WHERE thread_id GLOB 'conflict-*')""")
        if restored:
            db.execute(
                """INSERT INTO restored_messages SELECT id FROM messages WHERE role='assistant'"""
            )


def test_full_preview_balances_distinct_threads_and_keeps_unmapped_material(trial):
    flow = trial.flow
    populate_buckets(flow)
    before = library(flow)
    batch = post(trial, "/preview", trial.options | {"include_restored": True, "language": "zh-CN"})
    assert Counter(g["bucket"] for g in batch["groups"]) == dict.fromkeys(BUCKETS, 8)
    assert (
        flow.value(
            "SELECT count(DISTINCT thread_id) FROM messages m JOIN distill_groups g ON g.anchor=m.id"
        )
        == 40
    )
    assert not flow.calls
    proofs = []
    for group in batch["groups"]:
        detail = post(trial, "/group", {"batch": batch["id"], "group": group["id"]})
        proofs.extend(detail["approvals"].values())
    assert len(set(proofs)) == 40
    post(trial, "/start", confirm(batch, approvals=proofs[1:]), 403)
    action = begin(trial, batch, approvals=proofs, max_calls=40)
    flow.respond = lambda _, p: reply(reading(p, "record"))
    for _ in range(40):
        batch = post(trial, "/next", action)
        action["cursor"] = batch["cursor"]
    assert batch["state"] == "complete" and batch["usage"]["calls"] == 40
    assert len(flow.calls) == 40 and all(p["language"] == "zh-CN" for _, p in flow.calls)
    assert all(g["totals"] == {"record": 1} for g in batch["groups"])
    assert library(flow) == before


def test_retry_schema_and_budget_use_only_a_validated_field_path(trial):
    def respond(_, packet):
        result = reading(packet, "record")
        if not packet.get("retry"):
            result["items"][0]["route"] = "provider-content"
        return reply(result)

    trial.flow.respond = respond
    batch = sample(trial)
    action = begin(trial, batch, max_calls=1)
    first = post(trial, "/next", action)
    limit = post(trial, "/next", action | {"cursor": first["cursor"]})
    assert limit["reason"] == "trial_limit" and limit["usage"]["calls"] == 1
    done = post(trial, "/next", begin(trial, limit))
    assert done["state"] == "complete" and done["usage"]["calls"] == 2
    detail = post(trial, "/group", member(done))
    assert detail["report"]["diagnostics"][0]["outcome"] == "recovered"
    assert trial.flow.calls[-1][1]["retry"] == {"cause": "connection_schema", "field": "items.1.route"}
    assert "provider-content" not in json.dumps(detail)
