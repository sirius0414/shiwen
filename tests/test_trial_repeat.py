"""Exercise exact sample replay with fictional exchanges, including old checkpoints."""

import json

import pytest
from test_connections import owner as owner  # noqa: PLC0414 - shared pytest fixture
from test_connections import send
from test_distill import reading
from test_distill_api import ROOT, begin, library, member, post, sample
from test_distill_api import trial as trial  # noqa: PLC0414 - shared pytest fixture
from test_trial_reconnect import renew, setup_trial, simulate
from test_workflow_gateway import reply

from shiwen.distill import sampling, session
from shiwen.distill.contract import LEGACY


def repeat(owner, done, status=200):
    return post(owner, "/repeat", {"batch": done["id"], "preview_id": done["preview_id"]}, status)


def finish(owner, batch, calls):
    task = begin(owner, batch, max_calls=100)
    for _ in range(calls):
        owner.flow.now += 18
        done = post(owner, "/next", task)
        task["cursor"] = done["cursor"]
    assert done["state"] == "complete"
    return done


def anchors(flow):
    with flow.db.session() as db:
        return [
            tuple(row)
            for row in db.execute(
                "SELECT position,anchor,bucket,scope_id FROM distill_groups ORDER BY position"
            )
        ]


def test_exact_order_costs_and_grades_survive_renewal(owner, monkeypatch):
    saved, batch = setup_trial(owner, count=5)
    simulated = owner.flow
    simulate(owner)
    # Use the previous fingerprint and request layout, as produced before a restart.
    with simulated.db.session(write=True) as db:
        db.execute("UPDATE distill_batches SET protocol=?", (LEGACY,))
        for g in session.groups(db, batch):
            snap = sampling.load(
                db, g["anchor"], policy=batch["policy"], language="en", protocol=LEGACY
            )
            db.execute("UPDATE distill_groups SET stamp=? WHERE id=?", (snap.stamp, g["id"]))
    before = library(simulated)
    order = anchors(simulated)
    completed = finish(owner, batch, 5)
    post(owner, "/review", member(batch) | {"review": "missing"})
    owner.env.gateway.credentials.revoke()
    updated = send(owner, "/reconnect", renew(owner, saved))
    first = owner.web.get(ROOT).json()["batch"]
    assert first["id"] == completed["id"] and first["repeatable"]
    repeat(owner, completed, 409)
    monkeypatch.setattr(sampling, "select", lambda *a, **kw: pytest.fail("must not sample again"))
    next_batch = repeat(owner, first)
    assert next_batch["previous_usage"] == first["usage"]
    assert next_batch["id"] != first["id"] and next_batch["created"] == first["created"]
    assert not next_batch["usage"]["calls"] and len(owner.calls) == 5
    assert next_batch["state"] == "preview" and not next_batch["max_calls"]
    assert order == anchors(simulated)
    assert all(not g["steps"] and not g["review"] for g in next_batch["groups"])
    previous = post(owner, "/group", member(next_batch))["previous"]
    assert previous["review"] == "missing" and previous["usage"]["calls"] == 1
    assert previous["report"]["items"][0]["status"] == "record"
    post(owner, "/group", member(first), 409)
    owner.env.gateway.credentials.revoke()
    send(owner, "/reconnect", renew(owner, updated))
    ready = owner.web.get(ROOT).json()["batch"]
    assert post(owner, "/group", member(ready))["previous"] == previous
    simulated.now += 61
    second = finish(owner, ready, 5)
    assert not second["repeatable"] and len(owner.calls) == 10
    assert second["usage"] == first["usage"]
    assert second["previous_usage"] == first["usage"]
    assert library(simulated) == before
    repeat(owner, second, 409)


def test_repeat_has_new_cache_and_requires_new_consent(trial):
    trial.flow.respond = lambda _, p: reply(reading(p, copy=True))
    first = finish(trial, sample(trial), 1)
    second = repeat(trial, first)
    assert first["groups"][0]["totals"] == second["groups"][0]["previous_totals"]
    assert post(trial, "/group", member(second))["previous"]["report"]["items"][0]["title"]
    assert trial.flow.value("SELECT count(*) FROM distill_cache WHERE stage='baseline'") == 1
    assert finish(trial, second, 1)["usage"]["calls"] == 1 and len(trial.flow.calls) == 2
    trial.flow.patch(allow_model=False)
    assert trial.flow.value("SELECT count(*) FROM distill_cache") == 0
    post(trial, "/group", member(second), 409)


@pytest.mark.parametrize("change", ["stamp", "missing", "cache"])
def test_failed_repeat_keeps_original_batch(trial, change):
    trial.flow.respond = lambda _, p: reply(reading(p, "record"))
    done = finish(trial, sample(trial), 1)
    with trial.flow.db.session(write=True) as db:
        db.execute(
            {
                "stamp": "UPDATE distill_groups SET stamp='changed'",
                "missing": "DELETE FROM distill_groups",
                "cache": "DELETE FROM distill_cache",
            }[change]
        )
    repeat(trial, trial.web.get(ROOT).json()["batch"], 409)
    assert trial.web.get(ROOT).json()["batch"]["id"] == done["id"] and len(trial.flow.calls) == 1


def test_no_exhaustive_replay_or_inherited_restoration_grant(trial):
    trial.flow.respond = lambda _, p: reply(reading(p, "record"))
    all_groups = finish(trial, sample(trial, mode="all"), 1)
    repeat(trial, all_groups, 409)
    post(trial, "/discard", {"batch": all_groups["id"]})
    with trial.flow.db.session(write=True) as db:
        db.execute("INSERT INTO restored_messages SELECT id FROM messages WHERE role='assistant'")
    first = sample(trial, include_restored=True)
    proof = post(trial, "/group", member(first))["approvals"]["1"]
    done = post(trial, "/next", begin(trial, first, approvals=[proof]))
    fresh = repeat(trial, done)
    assert post(trial, "/group", member(fresh))["approvals"]["1"] != proof
    assert not json.loads(trial.flow.value("SELECT skipped FROM distill_batches"))["approved_end"]
