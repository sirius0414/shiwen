"""Isolated, explicit recovery of a timed-out foreground request."""

import httpx
import pytest
from test_connections import owner as owner  # noqa: PLC0414 - shared pytest fixture
from test_connections import send
from test_distill import draft, reading
from test_distill_api import ROOT, begin, confirm, library, member, post, sample, skip_request
from test_distill_api import trial as trial  # noqa: PLC0414 - shared pytest fixture
from test_trial_reconnect import renew, setup_trial, simulate
from test_trial_repeat import finish, repeat
from test_workflow_gateway import reply

from shiwen.gateway.transport import request


def timeout(*_):
    raise httpx.ReadTimeout("synthetic delay")


def consent(batch):
    return {"confirmed_timeout": batch["timeout_retry"]["confirmation"]}


def test_only_foreground_extraction_waits_longer(trial):
    sent = []

    def capture(req):
        sent.append(req.extensions["timeout"])
        return trial.flow.dispatch(req)

    trial.flow.gateway.transport = httpx.MockTransport(capture)
    trial.flow.respond = lambda _, p: reply(reading(p, "record"))
    finish(trial, sample(trial), 1)
    assert sent[0]["connect"] == 6 and sent[0]["read"] == 70
    with request(
        httpx.MockTransport(lambda _: httpx.Response(200)), "GET", "https://example.invalid"
    ) as r:
        assert r.request.extensions["timeout"]["read"] == 30


def test_renewed_comparison_can_retry_only_its_interrupted_synthesis(owner):
    saved, original = setup_trial(owner, count=3)
    simulate(owner)
    done = finish(owner, original, 3)
    before = library(owner.flow)
    again = repeat(owner, done)
    simulate(owner, synthesize=5, timeout=6)
    action = begin(owner, again)
    for _ in range(3):
        owner.flow.now += 61
        paused = post(owner, "/next", action)
        action["cursor"] = paused["cursor"]
    assert paused["timeout_retry"]["position"] == 2
    assert paused["timeout_retry"]["stage"] == "draft"
    assert paused["usage"]["calls"] == 3 and paused["usage"]["uncertain"] == 1
    assert paused["previous_usage"] == done["usage"]
    first = post(owner, "/group", member(again))
    owner.env.gateway.credentials.revoke()
    send(owner, "/reconnect", renew(owner, saved))
    ready = owner.web.get(ROOT).json()["batch"]
    assert ready["id"] == again["id"]
    assert ready["groups"] == paused["groups"] and ready["usage"] == paused["usage"]
    post(owner, "/start", confirm(ready, **consent(paused)), 409)
    post(owner, "/start", confirm(ready), 409)
    post(owner, "/start", confirm(ready, **consent(ready), max_calls=11), 409)
    renewed = begin(owner, ready, **consent(ready))
    post(owner, "/start", confirm(ready, **consent(ready)), 409)
    assert len(owner.calls) == 6
    owner.flow.now += 61
    recovered = post(owner, "/next", renewed)
    assert recovered["groups"][1]["state"] in ("done", "held")
    assert not recovered["blocked_group"] and not recovered.get("timeout_retry")
    assert owner.calls[6][1] == owner.calls[5][1]
    post(owner, "/next", renewed, 409)
    end = post(owner, "/next", renewed | {"cursor": recovered["cursor"]})
    assert end["state"] == "complete" and len(owner.calls) == 8
    assert end["usage"]["calls"] == 5 and end["usage"]["uncertain"] == 1
    assert end["usage"]["reading"] == 3 and end["usage"]["synthesis"] == 2
    assert end["previous_usage"] == done["usage"]
    assert post(owner, "/group", member(again)) == first
    assert before == library(owner.flow)


def test_each_timed_out_step_needs_a_fresh_confirmation(trial):
    trial.flow.respond = timeout
    before = sample(trial)
    post(trial, "/start", confirm(before, confirmed_timeout="0" * 64), 409)
    first = post(trial, "/next", begin(trial, before))
    assert first["timeout_retry"]["stage"] == "read"
    post(trial, "/start", confirm(first), 409)
    post(trial, "/start", confirm(first, **consent(first), max_cost_micros=10), 409)
    trial.flow.respond = lambda _, p: reply(reading(p))
    restarted = begin(trial, first, **consent(first))
    read = post(trial, "/next", restarted)
    assert not read["blocked_group"] and read["usage"]["uncertain"] == 1
    trial.flow.respond = timeout
    second = post(trial, "/next", restarted | {"cursor": read["cursor"]})
    assert second["timeout_retry"]["stage"] == "draft"
    assert second["usage"]["uncertain"] == 2
    post(trial, "/start", confirm(second, **consent(first)), 409)
    trial.flow.respond = lambda _, p: reply(draft(p))
    end = post(trial, "/next", begin(trial, second, **consent(second)))
    assert end["state"] == "complete" and not end["repeatable"]
    assert end["usage"]["calls"] == 4 and end["usage"]["uncertain"] == 2
    assert end["usage"]["input_tokens"] == 24 and end["usage"]["output_tokens"] == 6
    assert trial.flow.calls[0] == trial.flow.calls[1]
    assert trial.flow.calls[2] == trial.flow.calls[3]
    assert post(trial, "/group", member(end))["usage"] == end["usage"]


def test_no_third_attempt_or_cross_trial_retry(trial):
    trial.flow.respond = timeout
    paused = post(trial, "/next", begin(trial, sample(trial)))
    second = post(trial, "/next", begin(trial, paused, **consent(paused)))
    assert second["blocked_group"] and not second.get("timeout_retry")
    post(trial, "/start", confirm(second, **consent(paused)), 409)
    post(trial, "/start", confirm(second), 409)
    post(trial, "/discard", {"batch": second["id"]})
    blocked = post(trial, "/next", begin(trial, sample(trial)))
    assert blocked["blocked_group"] and not blocked.get("timeout_retry")
    post(trial, "/start", confirm(blocked, **consent(paused)), 409)
    skipped = post(trial, "/skip", skip_request(blocked))
    assert skipped["state"] == "complete" and len(trial.flow.calls) == 2


@pytest.mark.parametrize("case", ["limit", "disconnect", "unmetered", "reserved", "source"])
def test_only_a_confirmed_timeout_with_remaining_budget_can_be_retried(trial, case):
    def fail(*args):
        if case == "disconnect":
            raise httpx.ReadError("test")
        if case == "unmetered":
            body = reply(reading(args[1], "record")).json()
            del body["usage"]
            return httpx.Response(200, json=body)
        timeout()

    trial.flow.respond = fail
    batch = sample(trial)
    paused = post(trial, "/next", begin(trial, batch, max_calls=1 if case == "limit" else 10))
    if case == "reserved":
        with trial.flow.db.session(write=True) as db:
            db.execute("UPDATE gateway_attempts SET state='reserved' WHERE state='uncertain'")
    if case == "source":
        trial.flow.patch(allow_model=False)
    current = trial.web.get(ROOT).json()["batch"]
    assert not current.get("timeout_retry")
    supplied = paused.get("timeout_retry", {}).get("confirmation", "0" * 64)
    post(trial, "/start", confirm(current, confirmed_timeout=supplied), 409)
    assert len(trial.flow.calls) == 1
