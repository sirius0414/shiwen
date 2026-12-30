"""Cold starts and ambiguous deliveries on an isolated, owner-managed connection."""

import json
from copy import deepcopy

import httpx
from fastapi.testclient import TestClient
from test_connections import KEY, SETUP, ref, send, state
from test_connections import owner as owner  # noqa: PLC0414 - shared pytest fixture
from test_distill import draft, reading
from test_distill_api import ROOT, begin, confirm, library, member, populate_buckets, post, skip_request
from test_gateway import RESPONSE

from shiwen import auth, devices
from shiwen.api import create_app
from shiwen.contracts import ScopeCreate, ScopePatch
from shiwen.db import Problem
from shiwen.distill import session


def setup_trial(owner, count=5, *, restored=False):
    populate_buckets(owner.flow, restored=restored)
    saved = send(owner, body=SETUP | {"daily_calls": 200, "reasoning_effort": "low"})
    owner.flow.patch(allow_model=True)
    request = {
        "language": "en",
        "scopes": [owner.flow.scope],
        "expected_revision": saved["revision"],
        "include_restored": restored,
        "count": count,
    }
    batch = post(owner, "/preview", request)
    assert len(batch["groups"]) == count
    return saved, batch


def renew(owner, saved):
    offer = state(owner)["trial_reconnect"]
    assert offer["sources"] == ["Sky"]
    return ref(saved) | {
        "preview_id": offer["preview_id"],
        "api_key": "new-example",
        "allow_charges": True,
        "authorize_sources": True,
    }


def simulate(owner, *, timeout=0, synthesize=0):
    def reply(request):
        body = json.loads(request.content)
        assert body["reasoning"] == {"effort": "low"}
        packet = json.loads(body["input"][0]["content"])
        owner.calls.append((request.headers["authorization"], packet))
        if len(owner.calls) == timeout:
            raise httpx.ReadTimeout("test")
        if "core" in packet:
            result = reading(packet, "candidate" if len(owner.calls) == synthesize else "record")
        else:
            result = draft(packet)
        obj = deepcopy(RESPONSE)
        obj["output"][1]["content"][0]["text"] = json.dumps(result)
        return httpx.Response(200, json=obj)

    owner.env.gateway.transport = httpx.MockTransport(reply)


def test_cold_start_preserves_work_and_skips_only_the_uncertain_delivery(owner):
    saved, batch = setup_trial(owner)
    simulate(owner, synthesize=2, timeout=3)
    before = library(owner.flow)
    action = begin(owner, batch)
    for _ in range(3):
        paused = post(owner, "/next", action)
        action["cursor"] = paused["cursor"]
    assert paused["reason"] == "unknown_usage"
    assert paused["blocked_group"] == paused["groups"][1]["id"]
    graded = post(owner, "/review", member(batch) | {"review": "useful"})
    assert graded["usage"]["uncertain"] == 1
    assert "trial_reconnect" not in state(owner)
    previous = post(owner, "/group", member(batch))
    assert previous["report"]["items"][0]["status"] == "record"
    app = create_app(owner.flow.db.path, worker=False, clock=lambda: owner.flow.now)
    with TestClient(app, base_url="http://localhost", headers={"X-Shiwen": "1"}) as fresh:
        fresh.cookies.set(auth.COOKIE, "primary")
        owner.web = fresh
        owner.env = app.state.service
        simulate(owner)
        assert not state(owner)["routes"][0]["ready"]
        assert post(owner, "/group", member(batch)) == previous
        request = renew(owner, saved)
        assert KEY not in json.dumps(state(owner))
        send(owner, "", SETUP | ref(saved), "trial_reconnect_required")
        assert fresh.get(ROOT).json()["batch"] == graded and not owner.env.gateway.credentials._memory
        updated = send(owner, "/reconnect", request)
        assert updated["revision"] > saved["revision"]
        assert state(owner)["routes"][0]["ready"] and "trial_reconnect" not in state(owner)
        current = fresh.get(ROOT).json()["batch"]
        assert current["id"] == batch["id"] and current["created"] == batch["created"]
        assert current["groups"] == graded["groups"] and current["usage"] == graded["usage"]
        assert current["max_calls"] == graded["max_calls"]
        assert current["preview_id"] != graded["preview_id"]
        assert post(owner, "/group", member(batch)) == previous
        post(owner, "/next", action, 409)
        post(owner, "/start", confirm(current), 409)
        post(owner, "/skip", skip_request(graded), 409)
        skipped = post(owner, "/skip", skip_request(current))
        assert skipped["state"] == "paused" and not skipped["blocked_group"]
        assert skipped["usage"] == graded["usage"]
        assert len(owner.calls) == 3
        assert skipped["groups"][1]["totals"]["unconfirmed"] == 1
        post(owner, "/start", confirm(current), 409)
        owner.env.gateway.credentials.revoke()
        send(owner, "/reconnect", renew(owner, updated))
        again = fresh.get(ROOT).json()["batch"]
        assert again["groups"] == skipped["groups"] and again["usage"] == skipped["usage"]
        assert not again["blocked_group"] and post(owner, "/group", member(batch)) == previous
        action = begin(owner, again, max_calls=3)
        limited = post(owner, "/next", action)
        assert limited["reason"] == "trial_limit" and len(owner.calls) == 3
        owner.flow.now += 61
        action = begin(owner, limited)
        for _ in range(3):
            completed = post(owner, "/next", action)
            action["cursor"] = completed["cursor"]
        assert completed["state"] == "complete"
        assert completed["usage"]["uncertain"] == 1 and completed["usage"]["calls"] == 6
        assert len(owner.calls) == 6
        assert [k for k, _ in owner.calls] == ["Bearer " + KEY] * 3 + ["Bearer new-example"] * 3
        assert len({json.dumps(p) for _, p in owner.calls}) == 6
        assert completed["groups"][0]["review"] == "useful"
        assert library(owner.flow) == before
        with owner.env.database.session() as db:
            dump = "\n".join(db.iterdump())
            assert "new-example" not in dump and KEY not in dump
        post(owner, "/discard", {"batch": batch["id"]})
        assert not owner.flow.value("SELECT 1 FROM local_config WHERE key='distill.material_policy'")


def test_only_current_owner_can_renew_the_exact_route_and_sources(owner):
    saved, batch = setup_trial(owner)
    owner.web.cookies.set(auth.COOKIE, "other")
    assert "trial_reconnect" not in state(owner)
    owner.env.gateway.credentials.revoke()
    request = renew(owner, saved)
    owner.web.cookies.set(auth.COOKIE, "primary")
    send(owner, "/reconnect", request, "stale_preview")
    request = renew(owner, saved)
    for consent in ("allow_charges", "authorize_sources"):
        send(owner, "/reconnect", request | {consent: False}, "consent")
    send(owner, "/reconnect", request | {"api_key": ""}, "connection_key")
    for field, value in (
        ("model", "changed"),
        ("base_url", "https://other.invalid/v1"),
        ("remember", True),
        ("daily_calls", 300),
    ):
        assert owner.web.post(
            "/api/models/connections/reconnect", json=request | {field: value}
        ).is_error
    assert not owner.env.gateway.credentials._memory and not owner.calls
    with owner.env.database.session(True) as db:
        devices.patch_scope(db, owner.flow.scope, ScopePatch(label="Different"), owner.flow.now)
    send(owner, "/reconnect", request, "stale_preview")
    assert owner.web.get(ROOT).json()["batch"]["id"] == batch["id"]
    request["preview_id"] = state(owner)["trial_reconnect"]["preview_id"]
    owner.flow.patch(allow_model=False)
    assert "trial_reconnect" not in state(owner)
    send(owner, "/reconnect", request, "stale_preview")
    assert all(g["state"] == "stale" for g in owner.web.get(ROOT).json()["batch"]["groups"])
    assert not owner.env.gateway.credentials._memory and not owner.calls


def test_renewal_does_not_extend_trial_or_reuse_restored_message_approval(owner):
    saved, batch = setup_trial(owner, 1, restored=True)
    original = post(owner, "/group", member(batch))
    assert original["approvals"]
    owner.env.gateway.credentials.revoke()
    saved = send(owner, "/reconnect", renew(owner, saved))
    current = owner.web.get(ROOT).json()["batch"]
    post(owner, "/start", confirm(current, approvals=list(original["approvals"].values())), 403)
    detail = post(owner, "/group", member(batch))
    assert detail["approvals"] != original["approvals"]
    begin(owner, current, approvals=list(detail["approvals"].values()))
    owner.env.gateway.credentials.revoke()
    send(owner, "/reconnect", renew(owner, saved))
    assert owner.web.get(ROOT).json()["batch"]["state"] == "paused"
    owner.flow.now += session.LIFETIME
    with owner.env.database.session(True) as db:
        db.execute("UPDATE sessions SET expires_at=?", (owner.flow.now + 60,))
    assert owner.web.get(ROOT).json()["batch"] is None
    assert not owner.calls


def test_recovery_rolls_back_the_whole_transaction_on_validation_failure(owner, monkeypatch):
    saved, batch = setup_trial(owner)
    simulate(owner)
    post(owner, "/next", begin(owner, batch))
    paused = post(owner, "/pause", {"batch": batch["id"]})
    owner.env.gateway.credentials.revoke()
    request = renew(owner, saved)

    def reject(*_):
        raise Problem("stale_version", 409)

    monkeypatch.setattr(session, "check_branch", reject)
    send(owner, "/reconnect", request, "stale_version")
    assert owner.web.get(ROOT).json()["batch"] == paused
    assert state(owner)["revision"] == saved["revision"]
    assert not owner.env.gateway.credentials._memory and len(owner.calls) == 1


def test_only_scopes_in_the_verified_trial_are_renewed(owner):
    saved, batch = setup_trial(owner)
    owner.env.gateway.credentials.revoke()
    preview = renew(owner, saved)
    assert state(owner)["trial_reconnect"]["other_sources"] == 0
    other = ScopeCreate(
        kind="chat",
        label="Ocean",
        account="demo",
        workspace="solo",
        project="ocean",
        first_at=owner.flow.now - 20,
        personal=True,
        retention="body",
        allow_model=True,
    )
    with owner.env.database.session(True) as db:
        devices.create_scope(db, other, owner.flow.now)
    send(owner, "/reconnect", preview, "stale_preview")
    assert state(owner)["trial_reconnect"]["other_sources"] == 1
    send(owner, "/reconnect", renew(owner, saved))
    with owner.env.database.session() as db:
        assert dict(db.execute("SELECT label,allow_model FROM scopes")) == {"Ocean": 0, "Sky": 1}
    assert owner.web.get(ROOT).json()["batch"]["groups"] == batch["groups"]
    assert not owner.calls


def test_consecutive_timeouts_require_distinct_confirmations_and_keep_reservations(owner):
    populate_buckets(owner.flow, restored=False)
    saved = send(
        owner,
        body=SETUP
        | {
            "reasoning_effort": "low",
            "input_micros": 1000000,
            "output_micros": 2000000,
            "daily_cost_micros": 1000000,
            "daily_calls": 2,
        },
    )
    owner.flow.patch(allow_model=True)
    preview = post(
        owner,
        "/preview",
        {
            "language": "en",
            "expected_revision": saved["revision"],
            "count": 3,
            "scopes": [owner.flow.scope],
        },
    )
    simulate(owner, timeout=1)

    def step(batch, limit=1000000):
        return post(owner, "/next", begin(owner, batch, max_cost_micros=limit))

    first = step(preview)
    assert first["usage"]["cost_micros"] > 0 and first["blocked_group"] == first["groups"][0]["id"]
    skipped = post(owner, "/skip", skip_request(first))
    stop = step(skipped, first["usage"]["cost_micros"])
    assert stop["reason"] == "trial_limit" and len(owner.calls) == 1
    simulate(owner, timeout=2)
    second = step(stop)
    assert second["blocked_group"] == second["groups"][1]["id"]
    assert second["usage"]["uncertain"] == 2
    assert second["usage"]["cost_micros"] > first["usage"]["cost_micros"]
    post(owner, "/skip", skip_request(first), 409)
    post(owner, "/skip", skip_request(second) | {"group": second["groups"][2]["id"]}, 409)
    second_skip = post(owner, "/skip", skip_request(second))
    owner.env.gateway.credentials.revoke()
    send(owner, "/reconnect", renew(owner, saved))
    current = owner.web.get(ROOT).json()["batch"]
    assert current["groups"] == second_skip["groups"]
    assert not current["blocked_group"] and current["usage"] == second["usage"]
    limited = step(current)
    assert limited["reason"] == "budget" and len(owner.calls) == 2
    assert state(owner)["usage"]["uncertain"] == 2
