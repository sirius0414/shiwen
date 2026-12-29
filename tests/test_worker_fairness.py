"""A busy extraction loop must still advance local maintenance and expire drafts."""

from types import SimpleNamespace

import pytest
import test_workflow_gateway as scenario

from shiwen import maintenance, tasks, worker
from shiwen.db import insert, one, rows, val


@pytest.fixture
def busy(tmp_path, monkeypatch):
    flow = scenario.Workflow(tmp_path / "worker.sqlite")
    flow.gateway.configure(scenario.POLICY | {"background": False})
    flow.collect(
        question=scenario.QUESTION + " What causes tides?",
        answer=scenario.ANSWER + " " + scenario.TIDES,
    )
    assert flow.worker.drain() == 1
    flow.restart()
    flow.tick = 0.0
    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=lambda: flow.tick))
    flow.question_id = flow.job("rules")["message_id"]
    return flow


def _busy_step(flow):
    # Ensure a normal job is ready at the start of every iteration.
    with flow.db.session(write=True) as db:
        tasks.enqueue(db, flow.question_id, flow.now, force=True, manual=True)
        assert val(db, "SELECT count(*) FROM jobs WHERE state='queued'") == 1
    assert flow.worker.run_one()
    return flow.job("rules")["state"]


def _index(flow):
    with flow.db.session() as db:
        return one(db, "SELECT state,phase,cursor,processed FROM index_jobs", required=True)


def test_busy_queue_progresses_index_until_completion_without_starving_regular_work(busy):
    with busy.db.session(write=True) as db:
        assert maintenance.schedule(db, busy.now) == 1
    steps = 0
    pages = 0
    for _ in range(120):
        prior = _index(busy)
        status = _busy_step(busy)
        current = _index(busy)
        if status == "done":
            assert current == prior
            steps += 1
            assert steps <= 8
        else:
            assert status == "queued" and current != prior
            assert steps == 8
            steps = 0
            pages += 1
            if current["state"] == "done":
                break
    assert pages >= 4 and _index(busy)["state"] == "done"
    assert _index(busy)["processed"] == 3
    assert not busy.calls
    assert _busy_step(busy) == "done"


def test_one_second_of_continuous_work_triggers_a_page_even_before_eight_jobs(busy):
    with busy.db.session(write=True) as db:
        maintenance.schedule(db, busy.now)
    assert _busy_step(busy) == "done"
    busy.tick = 0.999
    assert _busy_step(busy) == "done" and _index(busy)["state"] == "queued"
    busy.tick = 1.0
    assert _busy_step(busy) == "queued" and _index(busy)["state"] == "running"
    page = _index(busy)
    busy.tick = 3.0
    assert _busy_step(busy) == "done" and _index(busy) == page
    busy.tick = 4.1
    assert _busy_step(busy) == "queued" and _index(busy) != page
    assert not busy.calls


def test_busy_worker_clears_expired_comparison_drafts_at_startup_and_each_minute(busy):
    expiry = 7 * 86400

    def pending():
        with busy.db.session() as db:
            return [row["id"] for row in rows(db, "SELECT id FROM comparison_drafts ORDER BY id")]

    with busy.db.session(write=True) as db:
        a, b = rows(db, "SELECT version_id FROM active_versions")
        for name, remaining in (("expired", 0), ("soon", 60), ("fresh", 61)):
            insert(
                db,
                "comparison_drafts",
                id=name,
                scope_id=busy.scope,
                from_version_id=a["version_id"],
                to_version_id=b["version_id"],
                proposal='{"kind":"insufficient","reason":"","boundary":""}',
                created_at=busy.now - expiry + remaining,
            )
    assert _busy_step(busy) == "done"
    assert pending() == ["fresh", "soon"]
    busy.now += 59
    busy.tick += 59
    assert _busy_step(busy) == "done"
    assert pending() == ["fresh", "soon"]
    busy.now += 1
    busy.tick += 1
    assert _busy_step(busy) == "done"
    assert pending() == ["fresh"]
    busy.now += 60
    busy.tick += 60
    assert not busy.worker.run_one()
    assert not pending() and not busy.calls


@pytest.fixture
def backlog(tmp_path, monkeypatch):
    from shiwen.contracts import Batch, Incoming
    from shiwen.ingest import ingest

    flow = scenario.Workflow(tmp_path / "queue.sqlite")
    flow.gateway.configure(scenario.POLICY | {"embed": "vector"})
    messages = []
    for i in range(24):
        common = {"personal": True, "thread_id": f"topic-{i}"}
        messages.extend(
            [
                Incoming(
                    **common,
                    role="user",
                    message_id="prompt",
                    sent_at=flow.now - 64 + i * 2,
                    text=f"What causes seasons on planet {i}?",
                ),
                Incoming(
                    **common,
                    role="assistant",
                    message_id="answer",
                    parent_id="prompt",
                    sent_at=flow.now - 63 + i * 2,
                    text=f"Axial tilt changes sunlight across seasons on planet {i}.",
                ),
            ]
        )
    with flow.db.session(write=True) as db:
        batch = Batch(
            batch_id="import",
            scope_id=flow.scope,
            revision=1,
            status="success",
            start=flow.now - 64,
            stop=flow.now,
            messages=messages,
        )
        assert ingest(db, flow.device, batch, flow.now)["accepted"] == len(messages)
        assert val(db, "SELECT count(*) FROM jobs WHERE state='queued' AND kind='rules'") == 24
    process = flow.worker._process
    flow.order = []

    def observe(task):
        flow.order.append((task["kind"], task["message_id"]))
        return process(task)

    monkeypatch.setattr(flow.worker, "_process", observe)
    return flow


@pytest.mark.parametrize("defer", [False, True])
def test_continuous_import_grants_model_and_vector_fifo_slots(backlog, defer):
    flow = backlog
    with flow.db.session(write=True) as db:
        assert maintenance.schedule(db, flow.now) == 1
    for _ in range(8):
        assert flow.worker.run_one()
    assert not flow.calls
    first = flow.order[0][1]
    if defer:
        with flow.db.session(write=True) as db:
            db.execute(
                "UPDATE jobs SET next_at=? WHERE kind='generate' AND message_id=?",
                (flow.now + 1, first),
            )
    for _ in range(40):
        if len(flow.order) >= 19:
            break
        assert flow.worker.run_one()
    # No additional due work should jump ahead of a pending vector at the same time.
    assert _index(flow)["state"] in {"running", "done"}
    earlier, later = ("embed", "generate") if defer else ("generate", "embed")
    assert [k for k, _ in flow.order] == ["rules"] * 8 + [earlier] + ["rules"] * 8 + [later, "rules"]
    assert flow.order[8] == (earlier, first)
    assert flow.order[17] == (later, flow.order[1][1] if defer else first)
    assert [model for model, _ in flow.calls] == (
        ["vector", "writer"] if defer else ["writer", "vector"]
    )
    assert flow.value("SELECT count(*) FROM jobs WHERE state='queued' AND kind='rules'") == 7
    assert flow.gateway.status()["usage"]["calls"] == 2


@pytest.mark.parametrize("stage", ["queued", "claimed", "reserved"])
@pytest.mark.parametrize("kind", ["generate", "embed"])
def test_fair_slot_never_dispatches_a_revoked_job(backlog, monkeypatch, kind, stage):
    flow = backlog
    for _ in range(8):
        assert flow.worker.run_one()
    if kind == "embed":
        with flow.db.session(write=True) as db:
            db.execute("UPDATE jobs SET next_at=? WHERE kind='generate'", (flow.now + 1,))
    first = flow.order[0][1]
    if stage == "queued":
        flow.patch(allow_model=False)
    elif stage == "claimed":
        process = flow.worker._process

        def revoke(task):
            assert task["kind"] == kind
            flow.patch(allow_model=False)
            process(task)

        monkeypatch.setattr(flow.worker, "_process", revoke)
    else:
        reserve = flow.gateway._reserve

        def revoke(*args, **kwargs):
            attempt = reserve(*args, **kwargs)
            flow.patch(allow_model=False)
            return attempt

        monkeypatch.setattr(flow.gateway, "_reserve", revoke)
    flow.worker.run_one()
    if stage != "queued":
        assert flow.order[-1] == (kind, first)
    with flow.db.session() as db:
        assert (
            val(db, "SELECT state FROM jobs WHERE message_id=? AND kind=?", (first, kind))
            == "cancelled"
        )
        assert val(db, "SELECT count(*) FROM gateway_attempts WHERE state='unsent'") == int(
            stage == "reserved"
        )
        assert not val(db, "SELECT count(*) FROM checkpoints")
    assert not flow.calls and not flow.gateway.status()["usage"]["calls"]


@pytest.mark.parametrize("grant", ["approved", "withdrawn", "text_only"])
def test_busy_worker_preserves_explicit_index_grant_and_cancellation(busy, grant):
    busy.gateway.configure(scenario.POLICY | {"generate": None, "embed": "vector"})
    with busy.db.session() as db:
        plan = maintenance.embedding_plan(db, busy.gateway)
        assert plan
    with busy.db.session(write=True) as db:
        assert maintenance.schedule(db, busy.now, None if grant == "text_only" else plan)
        for _ in range(20):
            if val(db, "SELECT count(*) FROM index_embedding_tasks") or not maintenance.step(
                db, busy.now
            ):
                break
        assert val(db, "SELECT count(*) FROM index_embedding_tasks") == int(grant != "text_only")
        if grant == "withdrawn":
            job_id = val(db, "SELECT id FROM index_jobs")
            assert maintenance.action(db, job_id, "cancel", busy.now)
    for _ in range(11):
        with busy.db.session(write=True) as db:
            tasks.enqueue(db, busy.question_id, busy.now, force=True, manual=True)
        assert busy.worker.run_one()
    assert [model for model, _ in busy.calls] == (["vector"] if grant == "approved" else [])
    if grant == "withdrawn":
        assert busy.job("embed")["state"] == "cancelled"
    assert busy.value("SELECT count(*) FROM gateway_attempts") == int(grant == "approved")
