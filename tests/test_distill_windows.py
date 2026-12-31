"""Explicit foreground boundaries with a synthetic provider and synthetic library."""

import json

import httpx
from test_distill import reading
from test_distill_api import (
    ROOT,
    begin,
    confirm,
    member,
    populate_buckets,
    post,
    skip_request,
)
from test_distill_api import trial as trial  # noqa: PLC0414 - shared fixture
from test_workflow_gateway import ANSWER, reply

from shiwen.contracts import Batch, Incoming
from shiwen.ingest import ingest


def status(trial):
    return trial.web.get(ROOT).json()["batch"]


def advance_window(trial, batch, proofs=()):
    action = begin(trial, batch, max_calls=100, approvals=list(proofs))
    while True:
        view = post(trial, "/next", action)
        if view["state"] != "active":
            return view, action
        action["cursor"] = view["cursor"]


def approvals(trial, batch, window):
    return [
        proof
        for g in batch["groups"]
        if g["window"] == window
        for proof in post(trial, "/group", {"batch": batch["id"], "group": g["id"]})[
            "approvals"
        ].values()
    ]


def test_all_branches_are_a_stable_partition_and_each_window_requires_fresh_consent(trial):
    populate_buckets(trial.flow)
    opts = trial.options | {"mode": "all", "include_restored": True}
    first = post(trial, "/preview", opts)
    assert first["mode"] == "all" and first["available"] == len(first["groups"]) == 51
    assert first["window"] == {"index": 1, "first": 1, "last": 40, "total": 2}
    assert all((g["intact"], g["excerpts"], g["turns"]) == (1, 0, 1) for g in first["groups"])
    p1, p2 = approvals(trial, first, 1), approvals(trial, first, 2)
    assert len(p1) == 40 and len(p2) == 11
    assert post(trial, "/start", confirm(first, approvals=p1 + p2), 403)["code"] == "restored_protected"
    assert not trial.flow.calls
    trial.flow.respond = lambda _, payload: reply(reading(payload, "record"))
    second, old = advance_window(trial, first, p1)
    assert second["state"] == "paused" and second["reason"] == "next_window"
    assert second["window"] == {"index": 2, "first": 41, "last": 51, "total": 2}
    assert [g["state"] for g in second["groups"]] == ["done"] * 40 + ["queued"] * 11
    assert status(trial) == second
    post(trial, "/next", old | {"cursor": second["cursor"]}, 409)
    post(trial, "/start", confirm(second, approvals=p1), 403)
    assert len(trial.flow.calls) == 40
    grade = post(trial, "/review", member(first) | {"review": "useful"})
    done, _ = advance_window(trial, grade, p2)
    assert done["state"] == "complete" and done["usage"]["calls"] == 51
    assert done["groups"][0]["review"] == "useful"
    assert len({json.dumps(p) for _, p in trial.flow.calls}) == 51
    post(trial, "/discard", {"batch": done["id"], "forget": False})
    replay = post(trial, "/preview", opts)
    previous = [(g["bucket"], g["window"], g["position"]) for g in first["groups"]]
    assert [(g["bucket"], g["window"], g["position"]) for g in replay["groups"]] == previous
    assert post(trial, "/start", confirm(replay, approvals=p1), 403)["code"] == "restored_protected"
    replay, _ = advance_window(trial, replay, approvals(trial, replay, 1))
    assert replay["reason"] == "next_window" and replay["usage"]["calls"] == 0
    assert len(trial.flow.calls) == 51


def test_crossing_a_window_after_revocation_never_uses_the_old_run(trial):
    populate_buckets(trial.flow, restored=False)
    batch = post(trial, "/preview", trial.options | {"mode": "all", "count": 1})
    action = begin(trial, batch)
    with trial.flow.db.session(write=True) as db:
        db.execute(
            "UPDATE messages SET generation=generation+1 WHERE id=(SELECT anchor FROM distill_groups WHERE position=1)"
        )
    stopped = post(trial, "/next", action)
    assert stopped["state"] == "paused" and stopped["reason"] == "next_window"
    assert stopped["groups"][0]["state"] == "stale" and stopped["window"]["index"] == 2
    post(trial, "/next", action | {"cursor": stopped["cursor"]}, 409)
    assert not trial.flow.calls


def test_all_counts_missing_anchors_without_exposing_unavailable_questions(trial):
    populate_buckets(trial.flow, restored=False)
    with trial.flow.db.session(write=True) as db:
        db.execute("UPDATE messages SET precision='unknown' WHERE thread_id='concept-1'")
        db.execute(
            "UPDATE revisions SET complete=0 WHERE id IN (SELECT head FROM messages WHERE thread_id='concept-2' AND role='user')"
        )
    view = post(trial, "/preview", trial.options | {"mode": "all"})
    assert view["available"] == 51 and len(view["groups"]) == 49
    assert view["skipped"] == {"no_anchor": 2}
    assert view["held"] == {"time_unavailable": 1, "insufficient_evidence": 1}
    assert not trial.flow.calls


def test_no_eligible_exchange_still_reports_local_reasons(trial):
    with trial.flow.db.session(write=True) as db:
        db.execute("UPDATE messages SET precision='unknown' WHERE role='user'")
    response = post(trial, "/preview", trial.options | {"mode": "all"}, 409)
    assert response["code"] == "trial_empty"
    assert response["current"] == {
        "skipped": {"no_anchor": 1},
        "available": 1,
        "held": {"time_unavailable": 1},
    }
    assert status(trial) is None and not trial.flow.calls


def test_identical_evidence_does_not_reappear_in_a_second_window(trial):
    flow = trial.flow
    populate_buckets(flow, restored=False)
    with flow.db.session(write=True) as db:
        db.execute("""UPDATE revisions SET text='How bright is a star?'
                   WHERE id IN (SELECT head FROM messages
                       WHERE role='user' AND thread_id IN ('concept-1','concept-2'))""")
    view = post(trial, "/preview", trial.options | {"mode": "all", "count": 1})
    assert view["available"] == 51 and len(view["groups"]) == 50
    assert view["window"]["total"] == 50 and view["skipped"] == {"duplicate": 1}
    assert not flow.calls


def test_uncertain_last_group_stops_and_skip_cannot_open_the_next_window(trial):
    populate_buckets(trial.flow, restored=False)
    batch = post(trial, "/preview", trial.options | {"mode": "all", "count": 1})

    def failed(*args):
        raise httpx.ReadTimeout("synthetic")

    trial.flow.respond = failed
    paused, action = advance_window(trial, batch)
    assert paused["reason"] == "unknown_usage" and paused["blocked_group"] == batch["groups"][0]["id"]
    skipped = post(trial, "/skip", skip_request(paused))
    assert skipped["reason"] == "next_window" and skipped["state"] == "paused"
    assert skipped["window"]["index"] == 2 and skipped["usage"]["uncertain"] == 1
    post(trial, "/next", action | {"cursor": skipped["cursor"]}, 409)
    assert len(trial.flow.calls) == 1


def test_local_coverage_and_receipts_ignore_withheld_turns_and_bind_the_original_snapshot(trial):
    flow = trial.flow
    messages = []
    for i, (q, a) in enumerate(
        (
            ("Where is the notebook?", "The box is [redacted]."),
            ("What about that?", "The second one."),
            ("Why does ice float?", "Ice is less dense than water. [Source]([redacted])"),
        )
    ):
        shared = {"personal": True, "thread_id": "synthetic-thread"}
        messages.extend(
            [
                Incoming(
                    **shared, role="user", message_id=f"q{i}", text=q, sent_at=flow.now - 7 + i * 2
                ),
                Incoming(
                    **shared,
                    role="assistant",
                    message_id=f"a{i}",
                    parent_id=f"q{i}",
                    text=a,
                    sent_at=flow.now - 6 + i * 2,
                ),
            ]
        )
    messages.append(
        Incoming(
            personal=True,
            thread_id="other",
            role="user",
            message_id="solo",
            text="What is snow?",
            sent_at=flow.now - 1,
        )
    )
    with flow.db.session(write=True) as db:
        ingest(
            db,
            flow.device,
            Batch(
                batch_id="mixed",
                scope_id=flow.scope,
                revision=1,
                status="success",
                start=flow.now - 20,
                stop=flow.now,
                messages=messages,
            ),
            flow.now,
        )
    flow.worker.drain()
    with flow.db.session(write=True) as db:
        db.execute("INSERT INTO restored_messages SELECT id FROM messages WHERE role='user'")
    batch = post(trial, "/preview", trial.options | {"mode": "all", "include_restored": True})
    assert len(batch["groups"]) == 1 and batch["available"] == 2
    group = batch["groups"][0]
    assert (group["turns"], group["intact"], group["excerpts"], group["protected"]) == (4, 1, 1, 2)
    assert batch["skipped"] == {"no_reply": 1}
    assert batch["held"] == {"protected": 1, "context_gap": 1, "no_reply": 1}
    page = post(trial, "/group", member(batch))
    assert page["decisions"] == ["intact", "protected", "context_gap", "excerpt"]
    assert set(page["approvals"]) == {"1", "4"}
    assert {p["turn"] for p in page["parts"]} == {1, 4}
    assert all("[redacted]" not in p["text"] for p in page["parts"])
    assert page["parts"][-1]["omitted"] and page["parts"][1]["text"] == ANSWER
    assert not flow.calls
    with flow.db.session(write=True) as db:
        db.execute(
            "UPDATE revisions SET text='Different withheld text [redacted]' WHERE text='The box is [redacted].'"
        )
    post(trial, "/group", member(batch), 409)
    post(trial, "/start", confirm(batch, approvals=list(page["approvals"].values())), 409)
    assert not flow.calls
