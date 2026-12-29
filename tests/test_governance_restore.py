"""Visibility changes may require local work, never a transfer of model permissions."""

from __future__ import annotations

import json

import httpx
import pytest
from test_governance import NOW, Workspace, _multi_page

from shiwen import devices, maintenance, retrieval, tasks
from shiwen.contracts import Batch, Incoming, ScopePatch
from shiwen.db import Database, day, one, uid, val
from shiwen.gateway import Gateway, Route
from shiwen.ingest import ingest

OTHER = "What makes a sandstone arch?"
EXPLANATION = "Erosion wears away the softer layers of sandstone."


@pytest.fixture
def library(tmp_path):
    data = Workspace(tmp_path / "library.db")
    yield data
    data.client.close()


def _patch(ws, sid, **patch):
    with ws.database.session(write=True) as db:
        return devices.patch_scope(db, sid, ScopePatch(**patch), NOW)


def _gateway(ws, sid):
    calls = []

    def embed(request):
        batch = json.loads(request.content)["input"]
        calls.extend(batch)
        return httpx.Response(
            200,
            json={
                "data": [{"index": i, "embedding": [1, 0, 0]} for i in range(len(batch))],
                "usage": {"prompt_tokens": 7},
            },
        )

    gateway = Gateway(
        ws.database.connect,
        [
            Route(
                id="test",
                model="synthetic",
                kind="compatible",
                operations=["embed"],
                base_url="https://model.invalid/v1",
                auth="none",
                dimensions=3,
                input_micros=1_000_000,
                output_micros=0,
            )
        ],
        clock=lambda: NOW,
        transport=httpx.MockTransport(embed),
    )
    ws.service.pipeline.gateway = gateway
    gateway.configure(
        {
            "embed": "test",
            "allow_paid": True,
            "daily_calls": 12,
            "daily_cost_micros": 100_000,
            "background": True,
        }
    )
    _patch(ws, sid, allow_model=True)
    return calls


def _explicit_repair(ws, sid):
    with ws.database.session() as db:
        plan = maintenance.embedding_plan(db, ws.service.pipeline.gateway)
    with ws.database.session(write=True) as db:
        assert maintenance.schedule(db, NOW, plan, scope_id=sid) == 1
        assert val(db, "SELECT count(*) FROM index_embeddings") == 1
        assert maintenance.step(db, NOW, limit=1)
        return one(db, "SELECT * FROM index_jobs WHERE scope_id=?", (sid,))


def test_reenable_large_source_is_local_restartable_and_fenced(library):
    ws = library
    _multi_page(ws, 135)
    other = ws.scope("work")
    ws.collect(sid=other)
    calls = _gateway(ws, ws.sid)
    _patch(ws, ws.sid, enabled=False)
    _patch(ws, ws.sid, enabled=True)
    with ws.database.session(write=True) as db:
        (item,) = maintenance.jobs(db)
        assert item["scope_id"] == ws.sid and item["state"] == "queued"
        assert not val(db, "SELECT 1 FROM index_embeddings")
        while not val(db, "SELECT processed FROM index_jobs"):
            assert maintenance.step(db, NOW, limit=5)
        assert val(db, "SELECT count(*) FROM search_documents WHERE scope_id=?", (ws.sid,)) == 5
        assert val(db, "SELECT count(*) FROM search_documents WHERE scope_id=?", (other,)) == 2
    _patch(ws, ws.sid, enabled=False)
    with ws.database.session(write=True) as db:
        assert not maintenance.step(db, NOW)
        assert not val(db, "SELECT 1 FROM search_documents WHERE scope_id=?", (ws.sid,))
        assert not val(db, "SELECT 1 FROM visible_messages WHERE scope_id=?", (ws.sid,))
    _patch(ws, ws.sid, enabled=True)
    reopened = Database(ws.database.path)
    reopened.initialize()
    with reopened.session(write=True) as db:
        (new,) = maintenance.jobs(db)
        assert new["generation"] == item["generation"] + 1
        assert not maintenance.action(db, item["id"], "retry", NOW)
        assert maintenance.action(db, new["id"], "cancel", NOW)
        assert maintenance.jobs(db)[0]["can_retry"]
        assert maintenance.action(db, new["id"], "retry", NOW)
    ws.service.pipeline.drain()
    with reopened.session() as db:
        assert val(db, "SELECT count(*) FROM search_documents WHERE scope_id=?", (ws.sid,)) == 135
        assert not val(db, "SELECT 1 FROM index_jobs WHERE scope_id=?", (other,))
        assert not maintenance.jobs(db)[0]["can_retry"]
    assert not calls


def test_mirror_change_does_not_extend_active_embedding_repair(library):
    ws = library
    peer = ws.scope("work")
    ws.collect(mirror=True)
    ws.collect("shadow", sid=peer, mirror=True)
    ws.collect("other", sid=peer, seq=2, question=OTHER, answer=EXPLANATION)
    calls = _gateway(ws, peer)
    prior = _explicit_repair(ws, peer)
    _patch(ws, ws.sid, enabled=False)
    with ws.database.session() as db:
        assert val(db, "SELECT 1 FROM index_restore_turns WHERE message_id=?", (ws.id("shadow", peer),))
        assert val(db, "SELECT 1 FROM index_embeddings WHERE job_id=?", (prior["id"],))
        job = one(db, "SELECT * FROM index_jobs WHERE scope_id=?", (peer,))
        for field in ("id", "generation", "scope_revision", "phase", "cursor"):
            assert job[field] == prior[field]
    ws.service.pipeline.drain()
    assert calls == [OTHER]
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM index_restore_turns")
        assert not val(db, "SELECT 1 FROM index_embeddings")
        assert val(db, "SELECT count(*) FROM search_documents WHERE scope_id=?", (peer,)) == 4
        assert val(db, "SELECT count(*) FROM search_vectors") == 2


def test_adding_mirror_identity_cancels_the_hidden_lease_only(library):
    ws = library
    peer = ws.scope("work")
    ws.collect()
    ws.collect("shadow", sid=peer, mirror=True)
    ws.collect("other", sid=peer, seq=2, question=OTHER, answer=EXPLANATION)
    calls = _gateway(ws, peer)
    hidden = ws.id("shadow", peer)
    keep = ws.id("other", peer)
    with ws.database.session(write=True) as db:
        rev = val(db, "SELECT revision FROM search_documents WHERE doc_id=?", (keep,))
        assert retrieval.put_vector(
            db,
            scope_id=peer,
            doc_type="message",
            doc_id=keep,
            revision=rev,
            model="other-space",
            vector=[1, 0, 0],
        )
        job = tasks.enqueue(db, hidden, NOW, kind="embed")
        lease = tasks.acquire(db, NOW)
        assert lease["id"] == job and tasks.valid(db, lease, NOW)
    ws.collect(mirror=True, drain=False)
    with ws.database.session() as db:
        assert not tasks.valid(db, lease, NOW)
        assert val(db, "SELECT state FROM jobs WHERE id=?", (job,)) == "cancelled"
        assert not val(db, "SELECT 1 FROM search_documents WHERE doc_id=?", (hidden,))
        assert val(db, "SELECT count(*) FROM search_vectors WHERE model='other-space'") == 1
        assert not val(db, "SELECT 1 FROM index_jobs")
    ws.service.pipeline.drain()
    assert not calls


def test_newly_identified_later_copy_cannot_invalidate_the_older_lease(library):
    ws = library
    peer = ws.scope("work")
    ws.collect(mirror=True)
    ws.collect("shadow", sid=peer)
    calls = _gateway(ws, ws.sid)
    _patch(ws, peer, allow_model=True)
    owner, shadow = ws.id(), ws.id("shadow", peer)
    with ws.database.session(write=True) as db:
        primary = tasks.enqueue(db, owner, NOW, kind="embed")
        lease = tasks.acquire(db, NOW)
        secondary = tasks.enqueue(db, shadow, NOW, kind="embed")
        assert lease["id"] == primary
    ws.collect("shadow", sid=peer, mirror=True, drain=False)
    with ws.database.session(write=True) as db:
        assert tasks.valid(db, lease, NOW)
        assert val(db, "SELECT state FROM jobs WHERE id=?", (secondary,)) == "cancelled"
        assert not val(db, "SELECT 1 FROM search_documents WHERE doc_id=?", (shadow,))
        assert val(db, "SELECT count(*) FROM search_documents WHERE scope_id=?", (ws.sid,)) == 2
        assert tasks.complete(db, lease, NOW)
    ws.service.pipeline.drain()
    assert not calls


def test_only_the_reply_acquires_a_mirror_identity(library):
    ws = library
    peer = ws.scope("work")
    ws.collect(mirror=True)
    ws.collect("shadow", sid=peer)
    calls = _gateway(ws, peer)
    mid = ws.id("shadow", peer)
    with ws.database.session(write=True) as db:
        assert val(db, "SELECT body FROM search_documents WHERE doc_id=?", (mid,))
        job = tasks.enqueue(db, mid, NOW, kind="embed")
        reply = Incoming(
            personal=True,
            thread_id="shadow",
            message_id="r1",
            parent_id="q1",
            role="assistant",
            sent_at=NOW - 49,
            mirror_id="v1",
            text=val(db, "SELECT body FROM search_documents WHERE doc_id=?", (mid,)),
        )
        packet = Batch(
            batch_id=uid(),
            scope_id=peer,
            revision=val(db, "SELECT revision FROM scopes WHERE id=?", (peer,)),
            start=NOW - 1000,
            stop=NOW,
            status="success",
            messages=[reply],
        )
        ingest(db, ws.devices[peer], packet, NOW)
        assert val(db, "SELECT state FROM jobs WHERE id=?", (job,)) == "cancelled"
        assert val(db, "SELECT body FROM search_documents WHERE doc_id=?", (mid,)) == ""
        assert not val(
            db, "SELECT 1 FROM search_documents WHERE scope_id=? AND doc_type='version'", (peer,)
        )
    ws.service.pipeline.drain()
    assert not calls


def _many_twins(ws, count):
    peer = ws.scope("work")
    _multi_page(ws, count)
    with ws.database.session(write=True) as db:
        db.execute("UPDATE messages SET mirror_key='mirror'||id WHERE scope_id=?", (ws.sid,))
        db.execute(
            """
            INSERT INTO messages(id,scope_id,thread_id,external_id,branch,turn_id,role,title,received_at,
                sent_at,precision,day,head,status,mirror_key)
            SELECT 'peer'||id,?,thread_id,external_id,branch,turn_id,role,title,received_at,sent_at,
                precision,day,'peer'||head,status,mirror_key FROM messages WHERE scope_id=?
        """,
            (peer, ws.sid),
        )
        db.execute("""
            INSERT INTO revisions SELECT 'peer'||id,'peer'||message_id,revision,text,complete,received_at
            FROM revisions WHERE id LIKE 'r%'
        """)
    return peer


def test_large_mirror_set_runs_only_for_changed_turns_and_hides_as_one_operation(library):
    ws = library
    peer = _many_twins(ws, 41)
    ws.collect("other", sid=peer, seq=2, question=OTHER, answer=EXPLANATION)
    _patch(ws, ws.sid, enabled=False)
    with ws.database.session(write=True) as db:
        (job,) = maintenance.jobs(db)
        assert job["scope_id"] == peer
        assert val(db, "SELECT count(*) FROM index_restore_turns") == 41
        assert maintenance.step(db, NOW, limit=4)
        assert val(db, "SELECT count(*) FROM index_restore_turns WHERE pending=0") == 4
        assert maintenance.action(db, job["id"], "cancel", NOW)
        assert not maintenance.step(db, NOW)
        assert maintenance.action(db, job["id"], "retry", NOW)
    ws.drain_index(limit=4)
    with ws.database.session() as db:
        assert maintenance.jobs(db)[0]["processed"] == 41
        assert val(db, "SELECT count(*) FROM search_documents WHERE scope_id=?", (peer,)) == 43
        assert not val(db, "SELECT 1 FROM index_restore_turns")
        assert not val(db, "SELECT 1 FROM index_restores")
        assert not val(db, "SELECT 1 FROM jobs WHERE state='queued' AND NOT manual")
    _patch(ws, ws.sid, enabled=True)
    with ws.database.session() as db:
        assert val(db, "SELECT count(*) FROM search_documents WHERE scope_id=?", (ws.sid,)) == 41
        assert val(db, "SELECT count(*) FROM search_documents WHERE scope_id=?", (peer,)) == 2
        assert not val(db, "SELECT 1 FROM jobs WHERE state='queued'")
    # The new owner is readable immediately even if a cancelled maintenance
    # page on the former owner would otherwise still have a bookmark.
    _patch(ws, peer, enabled=False)
    with ws.database.session(write=True) as db:
        assert not val(db, "SELECT 1 FROM index_restore_turns")
        assert not val(db, "SELECT 1 FROM index_restores")
        assert not maintenance.step(db, NOW)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert val(db, "PRAGMA integrity_check") == "ok"


@pytest.mark.parametrize("change", ["pause", "revoke", "model", "policy", "late", "mixed", "past"])
def test_only_unchanged_pause_continues_fresh_automatic_rules(library, change):
    ws = library
    calls = _gateway(ws, ws.sid)
    if change == "past":
        _patch(ws, ws.sid, first_at=NOW - 3 * 86400)
    ws.collect(drain=False)
    if change == "past":
        # Only the message timestamps need to be from a previous day.
        with ws.database.session(write=True) as db:
            db.execute("UPDATE messages SET day=?,sent_at=sent_at-86400", (day(NOW - 86400),))
    if change == "revoke":
        _patch(ws, ws.sid, enabled=False)
        _patch(ws, ws.sid, enabled=True)
    elif change == "model":
        _patch(ws, ws.sid, allow_model=False)
        _patch(ws, ws.sid, allow_model=True)
    else:
        _patch(ws, ws.sid, paused=True)
        if change == "policy":
            ws.service.pipeline.gateway.configure(
                {
                    "embed": "test",
                    "background": True,
                    "daily_calls": 6,
                    "daily_cost_micros": 100_000,
                    "allow_paid": True,
                }
            )
        if change == "late":
            ws.clock += 86400
        with ws.database.session(write=True) as db:
            devices.patch_scope(
                db,
                ws.sid,
                ScopePatch(paused=False, lookup=True if change == "mixed" else None),
                ws.clock,
            )
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM source_pauses")
        assert val(db, "SELECT manual FROM jobs WHERE kind='rules' AND state='queued'") == int(
            change != "pause"
        )
    ws.service.pipeline.drain()
    assert len(calls) == int(change == "pause")
    assert ws.entry()


def test_sources_share_pages_even_with_identical_clocks_and_permissions_change(library):
    ws = library
    peer = _many_twins(ws, 92)
    with ws.database.session(write=True) as db:
        db.execute("UPDATE messages SET mirror_key=NULL")
    for sid in [peer, ws.sid]:
        _patch(ws, sid, enabled=False)
        _patch(ws, sid, enabled=True)
    with ws.database.session(write=True) as db:
        for _ in range(8):
            assert maintenance.step(db, NOW, limit=3)
        jobs = maintenance.jobs(db)
        assert len(jobs) == 2
        assert {j["processed"] for j in jobs} == {3}
        before = next(j["id"] for j in jobs if j["scope_id"] == peer)
    _patch(ws, peer, paused=True)
    with ws.database.session() as db:
        fresh = next(j for j in maintenance.jobs(db) if j["scope_id"] == peer)
        assert fresh["id"] != before and fresh["state"] == "queued"
        assert not val(db, "SELECT 1 FROM index_embeddings")
    ws.drain_index()
    with ws.database.session() as db:
        assert val(db, "SELECT count(*) FROM search_documents") == 184
        assert not val(db, "SELECT 1 FROM index_restores")


def test_deferred_rules_check_generation_and_current_permission(library):
    ws = library
    calls = _gateway(ws, ws.sid)
    _multi_page(ws, 76)
    with ws.database.session(write=True) as db:
        db.execute("UPDATE messages SET dirty=1,status='queued'")
    _patch(ws, ws.sid, enabled=False)
    _patch(ws, ws.sid, enabled=True)
    with ws.database.session(write=True) as db:
        assert not val(db, "SELECT 1 FROM jobs")
        assert val(db, "SELECT count(*) FROM index_restore_turns") == 76
        db.execute("UPDATE messages SET generation=generation+1 WHERE id='q000075'")
        assert maintenance.step(db, NOW, limit=5)
        assert val(db, "SELECT count(*) FROM jobs") == 4
    _patch(ws, ws.sid, paused=True)
    ws.drain_index()
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM jobs WHERE state='queued'")
    _patch(ws, ws.sid, paused=False)
    ws.drain_index()
    with ws.database.session() as db:
        assert val(db, "SELECT count(*) FROM jobs WHERE state='queued' AND manual") == 76
        assert not val(db, "SELECT 1 FROM jobs WHERE kind<>'rules'")
    assert not calls


def test_late_identity_on_a_superseded_revision_keeps_the_visible_lease(library):
    ws = library
    peer = ws.scope("work")
    ws.collect()
    ws.collect(revision=2, question=OTHER, answer=EXPLANATION)
    ws.collect("shadow", sid=peer, mirror=True)
    calls = _gateway(ws, peer)
    mid = ws.id("shadow", peer)
    with ws.database.session(write=True) as db:
        job = tasks.enqueue(db, mid, NOW, kind="embed")
        lease = tasks.acquire(db, NOW)
        assert lease["id"] == job
    ws.collect(revision=1, mirror=True, drain=False)
    with ws.database.session(write=True) as db:
        assert val(db, "SELECT 1 FROM visible_messages WHERE id=?", (mid,))
        assert tasks.valid(db, lease, NOW)
        tasks.complete(db, lease, NOW)
    ws.service.pipeline.drain()
    assert not calls


@pytest.mark.parametrize("change", ["unchanged", "policy", "cancel", "late"])
def test_deferred_pause_resume_is_fenced_again_for_each_page(library, change):
    ws = library
    calls = _gateway(ws, ws.sid)
    _multi_page(ws, 76)
    with ws.database.session(write=True) as db:
        db.execute("UPDATE messages SET day=?,status='queued'", (day(NOW),))
        for i in range(76):
            tasks.enqueue(db, f"q{i:06}", NOW)
    _patch(ws, ws.sid, paused=True)
    _patch(ws, ws.sid, paused=False)
    with ws.database.session(write=True) as db:
        assert maintenance.step(db, NOW, limit=3)
        assert val(db, "SELECT count(*) FROM jobs WHERE state='queued' AND NOT manual") == 3
        if change == "cancel":
            job = maintenance.jobs(db)[0]
            maintenance.action(db, job["id"], "cancel", NOW)
            maintenance.action(db, job["id"], "retry", NOW)
    if change == "policy":
        ws.service.pipeline.gateway.configure(
            {
                "embed": "test",
                "background": True,
                "daily_calls": 6,
                "daily_cost_micros": 100_000,
                "allow_paid": True,
            }
        )
    at = NOW + 86400 if change == "late" else NOW
    with ws.database.session(write=True) as db:
        assert maintenance.step(db, at, limit=3)
        assert val(db, "SELECT count(*) FROM jobs WHERE state='queued' AND manual") == (
            0 if change == "unchanged" else 3
        )
        while maintenance.step(db, at):
            pass
        assert not val(db, "SELECT 1 FROM source_pauses")
        assert not val(db, "SELECT 1 FROM jobs WHERE kind<>'rules'")
    assert not calls


def test_deletion_and_unexclude_continue_other_local_restores_without_paid_tasks(library):
    ws = library
    ws.collect()
    mid = ws.id()
    _multi_page(ws, 76)
    calls = _gateway(ws, ws.sid)
    with ws.database.session(write=True) as db:
        db.execute("UPDATE messages SET status='queued' WHERE thread_id='bulk'")
    _patch(ws, ws.sid, enabled=False)
    _patch(ws, ws.sid, enabled=True)
    with ws.database.session(write=True) as db:
        old = maintenance.jobs(db)[0]["id"]
        assert maintenance.step(db, NOW, limit=3)
        assert val(db, "SELECT count(*) FROM index_restore_turns WHERE pending") == 73
    assert ws.remove(mid, ws.preview(mid)).status_code == 200
    with ws.database.session() as db:
        current = maintenance.jobs(db)[0]
        assert current["id"] != old and current["state"] == "queued"
        assert val(db, "SELECT count(*) FROM index_restore_turns WHERE pending") == 73
        eid = val(db, "SELECT id FROM exclusions WHERE thread_id='a'")
    assert ws.client.delete("/api/exclusions/" + eid).status_code == 200
    with ws.database.session() as db:
        fresh = maintenance.jobs(db)[0]
        assert fresh["id"] != current["id"]
        assert not val(db, "SELECT 1 FROM index_embeddings")
    ws.drain_index()
    with ws.database.session() as db:
        assert val(db, "SELECT count(*) FROM jobs WHERE state='queued' AND manual") == 76
        assert not val(db, "SELECT 1 FROM jobs WHERE kind<>'rules'")
        assert val(db, "SELECT count(*) FROM search_documents") == 76
        assert not val(db, "SELECT 1 FROM search_documents WHERE doc_id=?", (mid,))
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert not calls


def test_fence_keeps_only_pending_mirrors_from_a_user_initiated_repair(library):
    ws = library
    peer = _many_twins(ws, 41)
    ws.collect("delete", sid=peer)
    ws.collect("keep", sid=peer, seq=2, question=OTHER, answer=EXPLANATION)
    mid = ws.id("delete", peer)
    calls = _gateway(ws, peer)
    prior = _explicit_repair(ws, peer)
    _patch(ws, ws.sid, enabled=False)
    with ws.database.session(write=True) as db:
        assert maintenance.step(db, NOW, limit=4)
        assert val(db, "SELECT count(*) FROM index_restore_turns WHERE pending") == 37
    assert ws.remove(mid, ws.preview(mid)).status_code == 200
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM index_embeddings")
        assert val(db, "SELECT count(*) FROM index_restore_turns WHERE pending") == 37
        assert maintenance.jobs(db)[0]["id"] != prior["id"]
        assert val(db, "SELECT mode FROM index_restores") == "turns"
    ws.drain_index()
    with ws.database.session() as db:
        assert val(db, "SELECT count(*) FROM search_documents WHERE scope_id=?", (peer,)) == 43
        assert not val(db, "SELECT 1 FROM jobs WHERE state='queued' AND NOT manual")
        assert not val(db, "SELECT 1 FROM index_restore_turns")
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert not calls
