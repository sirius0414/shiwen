"""Authorize one narrower follow-up after a complete but partial model response."""

from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
import test_workflow_gateway as scenario

from shiwen import library, tasks
from shiwen.db import Problem, one, put, val
from shiwen.knowledge import Analysis

flow = scenario.flow
web = scenario.web
QUESTION, ANSWER = scenario.QUESTION, scenario.ANSWER
TIDES = scenario.TIDES
SECOND = "What causes tides?"


def _narrow(packet, **changes):
    assert len(packet["parts"]) == 1
    part = packet["parts"][0]["ref"]
    ref = packet["sources"][0]["ref"]
    return scenario.proposal(packet, part=part, support=[ref], **changes)


def _initial(flow, web, *, manual=False, three=False, **options):
    flow.gateway.configure(scenario.POLICY | {"background": not manual} | options)
    question, answer = QUESTION + " " + SECOND, ANSWER + " " + TIDES
    if three:
        question = f"1. {QUESTION}\n2. {SECOND}\n3. Why do stars shine?"
        answer = f"1. {ANSWER}\n2. {TIDES}\n3. Nuclear fusion releases energy."
    flow.collect(question=question, answer=answer)
    assert flow.worker.run_one()
    mid = flow.job("rules")["message_id"]
    url = f"/api/questions/{mid}"
    spec = {"operation": "generate", "expected_revision": flow.gateway.revision()}
    first = web.post(url + "/preview", json=spec).json()
    assert first["supplement"] is None and not flow.calls
    original = spec | {"preview_id": first["preview_id"]}
    if manual:
        assert web.post(url + "/process", json=original).is_success
    before = flow.versions()
    flow.respond = lambda model, packet: scenario.reply(
        scenario.proposal(packet, aliases=["Axial tilt"])
    )
    assert flow.worker.drain() == 1
    assert flow.job()["reason"] == "partial_proposal" and flow.job()["state"] == "needs_review"
    assert flow.versions() == before and len(flow.calls) == 1
    assert not flow.worker.drain()
    result = web.post(url + "/preview", json=spec)
    assert result.is_success, result.text
    followup = result.json()
    assert followup["supplement"] == {"missing": 2 if three else 1, "retained": 1}
    assert followup["preview_id"] != first["preview_id"]
    assert web.post(url + "/process", json=original).json()["code"] == "stale_version"
    assert len(flow.calls) == 1
    flow.respond = lambda model, packet: scenario.reply(_narrow(packet))
    return url, spec | {"preview_id": followup["preview_id"]}, followup


@pytest.mark.parametrize("manual", [False, True])
def test_an_independent_manual_job_reuses_the_saved_part_without_resending(flow, web, manual):
    url, spec, preview = _initial(flow, web, manual=manual)
    primary = flow.job()
    payload = preview["payload"]
    assert payload["parts"] == [{"ref": "p2", "text": SECOND}]
    assert payload["sources"] == [{"ref": "s2", "role": "assistant", "usage": "support", "text": TIDES}]
    saved = Analysis.model_validate_json(
        flow.value("SELECT result FROM checkpoints WHERE item_key <> 'preview'")
    )
    assert len(saved.parts) == 1 and saved.parts[0].aliases == ("Axial tilt",)
    with flow.db.session(write=True) as db, pytest.raises(Problem, match="duplicate"):
        tasks.action(db, primary["id"], "retry", flow.now)
    assert web.post(url + "/process", json=spec).json() == {"queued": True}
    child = flow.job()
    assert child["manual"] and child["id"] != primary["id"] and child["kind"] == "generate"
    assert child["policy"] == primary["policy"]
    assert web.post(url + "/process", json=spec).status_code == 409
    assert flow.worker.drain() == 1 and flow.job()["state"] == "done"
    assert len(flow.calls) == 2 and flow.calls[1] == ("writer", payload)
    assert flow.gateway.status()["usage"]["calls"] == 2
    assert flow.value("SELECT count(*) FROM checkpoints") == 0
    assert flow.value("SELECT count(*) FROM active_versions") == 2
    with flow.db.session() as db:
        row = one(
            db,
            """SELECT v.candidate FROM versions v JOIN active_versions a
            ON a.version_id=v.id WHERE v.question=?""",
            (QUESTION,),
            required=True,
        )
        first = type(saved.parts[0]).model_validate_json(row["candidate"])
        assert first == saved.parts[0]
        assert val(db, "SELECT answer FROM active_versions WHERE question=?", (SECOND,)) == TIDES
    assert web.post(url + "/process", json=spec).json()["code"] == "duplicate"
    assert not flow.worker.drain() and len(flow.calls) == 2


def test_concurrent_confirmation_can_only_create_one_followup(flow, web):
    url, spec, _ = _initial(flow, web)
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: web.post(url + "/process", json=spec).status_code, range(2)))
    assert sorted(statuses) == [200, 409]
    assert flow.value("SELECT count(*) FROM jobs WHERE kind='generate'") == 2
    assert flow.worker.drain() == 1 and len(flow.calls) == 2


@pytest.mark.parametrize("mode", ["wrong_part", "also_first", "wrong_support", "duplicate", "empty"])
def test_narrow_receipt_cannot_override_a_retained_entry_or_request_another_round(flow, web, mode):
    url, spec, _ = _initial(flow, web)
    assert web.post(url + "/process", json=spec).is_success
    before = flow.versions()

    def malicious(model, packet):
        body = _narrow(packet)
        item = body["items"][0]
        if mode == "wrong_part":
            item["part"] = "p1"
        elif mode == "also_first":
            body["items"].append(item | {"part": "p1"})
        elif mode == "wrong_support":
            item["support"] = ["s1"]
        elif mode == "duplicate":
            body["items"].append(item.copy())
        else:
            body["items"] = []
        return scenario.reply(body)

    flow.respond = malicious
    flow.worker.drain()
    child = flow.job()
    if mode in {"empty", "duplicate"}:
        assert child["state"] == "needs_review" and child["reason"] == "invalid_supplement"
    else:
        assert child["state"] == "blocked" and child["reason"] == "invalid_output"
    assert flow.versions() == before
    assert web.post(url + "/process", json=spec).status_code == 409
    with flow.db.session(write=True) as db, pytest.raises(Problem, match="duplicate"):
        tasks.action(db, child["id"], "retry", flow.now)
    assert not flow.worker.drain() and len(flow.calls) == 2


def test_completed_pages_survive_interruption_without_repeating_a_model_call(flow, web, monkeypatch):
    class PowerLoss(BaseException):
        pass

    url, spec, first = _initial(flow, web, three=True)
    second = web.post(url + "/preview", json=spec | {"page": 2}).json()
    assert first["pages"] == 2 and first["preview_id"] == second["preview_id"]
    assert first["payload"]["parts"][0]["ref"] == "p2"
    assert second["payload"]["parts"][0]["ref"] == "p3"
    assert web.post(url + "/process", json=spec).is_success
    before = flow.versions()
    original = flow.worker._save

    def interrupt(*args):
        original(*args)
        raise PowerLoss

    monkeypatch.setattr(flow.worker, "_save", interrupt)
    with pytest.raises(PowerLoss):
        flow.worker.run_one()
    assert flow.versions() == before
    flow.restart()
    flow.now = flow.job()["lease_until"] + 1
    assert flow.worker.drain() == 1 and flow.job()["state"] == "done"
    assert [packet for _, packet in flow.calls[1:]] == [first["payload"], second["payload"]]
    assert flow.gateway.status()["usage"]["calls"] == 3
    assert flow.value("SELECT count(*) FROM checkpoints") == 0


@pytest.mark.parametrize("failure", ["disconnect", "unknown", "budget"])
def test_followup_retries_only_unbilled_work_and_stays_narrow(flow, web, failure):
    url, spec, preview = _initial(flow, web, daily_calls=1 if failure == "budget" else 20)
    assert web.post(url + "/process", json=spec).is_success
    before = flow.versions()

    def fail(model, packet):
        if failure == "disconnect":
            raise httpx.ConnectError("synthetic offline")
        raise httpx.ReadError("synthetic interrupted reply")

    flow.respond = fail
    flow.worker.drain()
    task = flow.job()
    assert flow.versions() == before
    assert web.post(url + "/process", json=spec).status_code == 409
    if failure == "unknown":
        assert task["reason"] == "unknown_usage"
        with flow.db.session(write=True) as db, pytest.raises(Problem, match="unknown_usage"):
            tasks.action(db, task["id"], "retry", flow.now)
        assert not flow.worker.drain() and len(flow.calls) == 2
        assert flow.gateway.status()["usage"]["uncertain"] == 1
        return
    assert task["reason"] == ("offline" if failure == "disconnect" else "budget")
    assert flow.gateway.status()["usage"]["calls"] == 1
    if failure == "budget":
        assert len(flow.calls) == 1
        flow.now += 86400
    flow.respond = lambda model, packet: scenario.reply(_narrow(packet))
    with flow.db.session(write=True) as db:
        tasks.action(db, task["id"], "retry", flow.now)
    assert flow.worker.drain() == 1
    assert flow.job()["id"] == task["id"] and flow.job()["state"] == "done"
    assert all(payload == preview["payload"] for _, payload in flow.calls[1:])
    assert len(flow.calls) == (2 if failure == "budget" else 3)


@pytest.mark.parametrize("change", ["grant", "policy", "locale", "parent", "source"])
def test_followup_approval_binds_parent_and_entire_evidence(flow, web, change):
    url, spec, _ = _initial(flow, web, manual=True)
    if change == "grant":
        flow.patch(allow_model=False)
        flow.patch(allow_model=True)
    elif change == "policy":
        config = scenario.POLICY | {
            "expected_revision": flow.gateway.revision(),
            "generate": "reviewer",
        }
        assert web.put("/api/models", json=config).is_success
    elif change == "source":
        flow.collect(
            question=QUESTION + " " + SECOND,
            answer=ANSWER + " Gravitational pull changes tides.",
            batch_id="later",
            revision=2,
        )
        flow.worker.drain()
    else:
        with flow.db.session(write=True) as db:
            if change == "parent":
                db.execute("DELETE FROM checkpoints WHERE item_key<>'preview'")
            else:
                put(db, "prefs", {"locale": "zh-CN"})
    response = web.post(url + "/process", json=spec)
    assert response.status_code == 409
    assert not flow.worker.drain() and len(flow.calls) == 1


def test_review_is_restricted_to_the_followup_packet(flow, web):
    url, spec, preview = _initial(flow, web, verify="reviewer")
    assert preview["verify_limit"] == 1
    assert web.post(url + "/process", json=spec).is_success
    flow.respond = lambda model, packet: scenario.reply(_narrow(packet, decision="conflict"))
    flow.worker.drain()
    assert flow.calls[1:] == [("writer", preview["payload"]), ("reviewer", preview["payload"])]
    assert flow.job()["state"] == "done"


def test_owner_edits_after_initial_response_still_win(flow, web):
    url, spec, _ = _initial(flow, web)
    assert web.post(url + "/process", json=spec).is_success
    with flow.db.session(write=True) as db:
        item = one(db, "SELECT * FROM active_versions WHERE question=?", (QUESTION,), required=True)
        library.edit(
            db,
            item["knowledge_id"],
            item["version_id"],
            {"answer": "A tilted axis changes illumination."},
            flow.now,
        )
        edited = one(db, "SELECT * FROM active_versions WHERE question=?", (QUESTION,), required=True)
    flow.worker.drain()
    assert flow.job()["state"] == "done" and len(flow.calls) == 2
    with flow.db.session() as db:
        assert (
            one(db, "SELECT * FROM active_versions WHERE question=?", (QUESTION,), required=True)
            == edited
        )


def test_multiple_pages_of_one_missing_question_do_not_repeat_the_retained_sources(flow, web):
    flow.collect(
        question="1. What is reflection?\n2. What is refraction?",
        answer=("1. Reflection sends a ray back.\n2. Refraction bends the ray.\n") * 64,
    )
    flow.worker.drain()
    primary = flow.job()
    assert primary["reason"] == "partial_proposal" and len(flow.calls) == 2
    url = f"/api/questions/{primary['message_id']}"
    spec = {"operation": "generate", "expected_revision": flow.gateway.revision()}
    first = web.post(url + "/preview", json=spec).json()
    assert first["supplement"] == {"missing": 1, "retained": 1} and first["pages"] == 2
    approved = spec | {"preview_id": first["preview_id"]}
    second = web.post(url + "/preview", json=approved | {"page": 2}).json()
    for expected_chunk, entry in enumerate([first, second], 1):
        payload = entry["payload"]
        assert payload["chunk"] == expected_chunk and payload["chunks"] == 2
        assert payload["parts"] == [{"ref": "p2", "text": "2. What is refraction?"}]
        assert [s["ref"] for s in payload["sources"]] == [f"s{i}" for i in range(2, 65, 2)]
        assert all("Reflection" not in s["text"] for s in payload["sources"])
    assert web.post(url + "/process", json=approved).is_success
    flow.respond = lambda model, packet: scenario.reply(_narrow(packet))
    flow.worker.drain()
    assert flow.job()["state"] == "done"
    assert flow.calls[2:] == [("writer", first["payload"]), ("writer", second["payload"])]
    assert flow.gateway.status()["usage"]["calls"] == 4


def _listed(flow, task):
    from shiwen.admin_api import _jobs

    with flow.db.session() as db:
        return next(row for row in _jobs(db) if row["id"] == task["id"])


@pytest.mark.parametrize("code", ["offline", "unknown_usage", "duplicate"])
def test_cancellation_cannot_turn_a_blocked_job_into_an_unapproved_retry(flow, web, code, monkeypatch):
    url, spec, _ = _initial(flow, web)
    primary = flow.job()
    assert not _listed(flow, primary)["can_retry"]
    assert web.post(url + "/process", json=spec).is_success
    assert not _listed(flow, primary)["can_retry"]

    def fail(model, packet):
        if code == "offline":
            raise httpx.ConnectError("synthetic offline")
        raise httpx.ReadError("synthetic disconnect")

    if code == "duplicate":

        class PowerLoss(BaseException):
            pass

        def crash_before_save(*args):
            raise PowerLoss

        monkeypatch.setattr(flow.worker, "_save", crash_before_save)
        with pytest.raises(PowerLoss):
            flow.worker.run_one()
        flow.now = flow.job()["lease_until"] + 1
    else:
        flow.respond = fail
    flow.worker.drain()
    child = flow.job()
    assert child["reason"] == code
    listed = _listed(flow, child)
    assert listed["can_retry"] == (code == "offline")
    assert listed["question_id"] == child["message_id"]
    assert not listed.keys() & {"task_key", "message_id", "manual", "has_preview"}
    with flow.db.session(write=True) as db:
        tasks.action(db, child["id"], "cancel", flow.now)
    current = flow.job()
    assert current["state"] == "cancelled" and not _listed(flow, child)["can_retry"]
    if code != "offline":
        assert current["reason"] == code
    assert flow.value("SELECT count(*) FROM checkpoints") == 0
    with flow.db.session(write=True) as db, pytest.raises(Problem):
        tasks.action(db, child["id"], "retry", flow.now)
    assert web.post(url + "/process", json=spec).status_code == 409
    assert not flow.worker.drain() and len(flow.calls) == 2


def test_job_retry_permissions_require_current_evidence_policy_and_manual_approval():
    task = {
        "kind": "generate",
        "state": "retry_wait",
        "reason": "offline",
        "policy": 8,
        "scope_revision": 4,
        "current_revision": 4,
        "generation": 90,
        "current_generation": 90,
        "manual": 1,
        "has_preview": 1,
        "enabled": 1,
        "paused": 0,
        "allow_model": 1,
    }
    assert tasks.can_retry(task, 8)
    assert not tasks.can_retry(task, 9)
    for invalid in (
        {"current_revision": 5},
        {"current_generation": None},
        {"current_generation": 91},
        {"enabled": 0},
        {"paused": 1},
        {"allow_model": 0},
        {"has_preview": 0},
        {"state": "running"},
        {"state": "done"},
        {"state": "queued"},
        {"state": "cancelled"},
        {"reason": "partial_proposal"},
        {"reason": "supplemented"},
        {"reason": "duplicate"},
        {"reason": "unknown_usage"},
        {"reason": "timeout"},
        {"reason": "provider"},
        {"reason": "invalid_output"},
        {"reason": "protected"},
        {"reason": "invalid_supplement"},
    ):
        assert not tasks.can_retry(task | invalid, 8), invalid


@pytest.mark.parametrize("change", ["cancel", "checkpoints", "source", "grant", "policy"])
def test_queued_followup_must_still_have_original_evidence_and_consent_before_sending(
    flow, web, change
):
    url, spec, _ = _initial(flow, web, manual=True)
    assert web.post(url + "/process", json=spec).is_success
    child = flow.job()
    if change == "grant":
        flow.patch(allow_model=False)
    elif change == "policy":
        config = scenario.POLICY | {
            "expected_revision": flow.gateway.revision(),
            "generate": "reviewer",
        }
        assert web.put("/api/models", json=config).is_success
    elif change == "source":
        flow.collect(
            question=QUESTION + " " + SECOND,
            answer=ANSWER + " Lunar gravity causes tides.",
            batch_id="revised",
            revision=2,
        )
    else:
        with flow.db.session(write=True) as db:
            if change == "cancel":
                tasks.action(db, child["id"], "cancel", flow.now)
            else:
                db.execute("DELETE FROM checkpoints WHERE item_key LIKE 'prior:%'")
    flow.worker.drain()
    assert len(flow.calls) == 1 and flow.gateway.status()["usage"]["calls"] == 1
    assert flow.value("SELECT count(*) FROM checkpoints") == 0
    assert not _listed(flow, child)["can_retry"]


def test_a_dispute_visible_only_after_aggregation_cannot_bypass_a_required_review(flow, web):
    flow.gateway.configure(scenario.POLICY | {"verify": "reviewer"})
    flow.collect(
        question="1. What is reflection?\n2. What is refraction?",
        answer=("1. Reflection sends a ray back.\n2. Refraction bends the ray.\n") * 32
        + ("1. Light bounces off a surface.\n2. Refraction bends the ray.\n") * 32,
    )
    flow.worker.drain()
    task = flow.job()
    assert task["reason"] == "partial_proposal"
    with flow.db.session() as db:
        receipts = [
            Analysis.model_validate_json(r[0])
            for r in db.execute("SELECT result FROM checkpoints WHERE item_key<>'preview'")
        ]
    assert len(receipts) == 2 and all(
        a.parts[0].status not in {"uncertain", "conflict"} for a in receipts
    )
    assert receipts[0].parts[0].answer != receipts[1].parts[0].answer
    url = f"/api/questions/{task['message_id']}/preview"
    data = {"operation": "generate", "expected_revision": flow.gateway.revision()}
    response = web.post(url, json=data)
    assert response.status_code == 409 and response.json()["code"] == "supplement_unavailable"
    assert not flow.worker.drain() and len(flow.calls) == 2


@pytest.mark.parametrize("manual", [True, False])
def test_reopened_supplement_keeps_the_original_language_without_reusing_stale_approval(
    flow, web, manual
):
    url, spec, old = _initial(flow, web, manual=manual)
    with flow.db.session(write=True) as db:
        put(db, "prefs", {"locale": "zh-CN"})
    assert web.post(url + "/process", json=spec).json()["code"] == "stale_version"
    fresh = web.post(
        url + "/preview", json={"operation": "generate", "expected_revision": spec["expected_revision"]}
    ).json()
    assert fresh["preview_id"] != old["preview_id"] and fresh["payload"] == old["payload"]
    assert fresh["payload"]["locale"] == "en" and fresh["supplement"]["missing"] == 1
    assert web.post(url + "/process", json=spec | {"preview_id": fresh["preview_id"]}).is_success
    flow.restart()
    assert flow.worker.drain() == 1 and flow.job()["state"] == "done"
    assert len(flow.calls) == 2 and flow.calls[1] == ("writer", old["payload"])


@pytest.mark.parametrize("field", ["schema", "instructions"])
def test_drift_in_first_round_only_blocks_the_supplement_preview(flow, web, monkeypatch, field):
    from shiwen.knowledge import ModelRequest

    url, spec, _ = _initial(flow, web)
    original = getattr(ModelRequest, field).fget

    def changed(packet):
        value = original(packet)
        if packet.parent_request_id:
            return value
        return value | {"description": "new version"} if field == "schema" else value + "\nnew version"

    monkeypatch.setattr(ModelRequest, field, property(changed))
    for operation in ("/preview", "/process"):
        result = web.post(url + operation, json=spec)
        assert result.status_code == 409 and result.json()["code"] == "stale_version"
    assert not flow.worker.drain() and len(flow.calls) == 1
