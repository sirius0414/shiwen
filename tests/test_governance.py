"""Exercise account-scoped removal and portable views in disposable libraries."""

from __future__ import annotations

import secrets
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from shiwen import (
    auth,
    backup,
    devices,
    governance,
    learning,
    library,
    maintenance,
    projection,
    retrieval,
    tasks,
    wiki,
)
from shiwen.backup.tables import validate_relations
from shiwen.contracts import Batch, DeviceCreate, Incoming, ScopeCreate, ScopePatch
from shiwen.db import Database, Problem, digest, insert, one, put, rows, uid, val
from shiwen.gateway import Gateway
from shiwen.ingest import ingest
from shiwen.worker import Pipeline

NOW = 1_790_301_000
QUESTION = "What causes the seasons on Earth?"
ANSWER = "The Earth's tilted axis changes how much sunlight each region receives."


class Workspace:
    def __init__(self, path):
        self.clock = NOW
        self.database = Database(path)
        self.database.initialize()

        def clock():
            return self.clock

        gateway = Gateway(self.database.connect, clock=clock)
        self.service = SimpleNamespace(
            database=self.database,
            demo=False,
            clock=clock,
            pipeline=Pipeline(self.database, gateway, clock),
        )
        self.app = FastAPI()
        self.app.state.service = self.service
        self.app.add_middleware(auth.Guard)
        self.app.include_router(governance.router, prefix="/api")

        @self.app.exception_handler(Problem)
        def handler(request, exc):
            return JSONResponse({"code": exc.code}, status_code=exc.status)

        self.devices = {}
        self.sid = self.scope("chat")
        self.client = TestClient(self.app, headers={"X-Shiwen": "1"})
        self.authenticate()

    def authenticate(self):
        token = secrets.token_urlsafe(20)
        with self.database.session(write=True) as db:
            insert(db, "sessions", digest=digest("session", token), expires_at=NOW + 86400)
        self.client.cookies.set(auth.COOKIE, token)

    def scope(self, kind):
        data = ScopeCreate(
            kind=kind,
            personal=True,
            account="demo",
            workspace="personal",
            project="seasons",
            first_at=NOW - 1000,
            retention="body",
            label="Workshop",
        )
        with self.database.session(write=True) as db:
            sid = devices.create_scope(db, data, self.clock)
            config = DeviceCreate(label="Local", scope_ids=[sid], permissions=["sync"])
            offer = devices.enroll(db, config, self.clock)
            token = devices.pair(db, offer["code"], self.clock)["token"]
            self.devices[sid] = devices.authorize(db, "Bearer " + token, self.clock, permission="sync")
            return sid

    def collect(
        self,
        thread="a",
        *,
        question=QUESTION,
        answer=ANSWER,
        sid=None,
        mirror=False,
        seq=1,
        revision=1,
        grant=None,
        now=NOW,
        drain=True,
    ):
        sid = sid or self.sid
        common = {"thread_id": thread, "personal": True, "revision": revision}
        batch = [
            Incoming(
                **common,
                role="user",
                text=question,
                message_id=f"q{seq}",
                sent_at=now - 50,
                mirror_id=f"u{seq}" if mirror else None,
            ),
            Incoming(
                **common,
                role="assistant",
                text=answer,
                message_id=f"r{seq}",
                sent_at=now - 49,
                parent_id=f"q{seq}",
                mirror_id=f"v{seq}" if mirror else None,
            ),
        ]
        device = self.devices[sid]
        with self.database.session(write=True) as db:
            scope_revision = grant or val(db, "SELECT revision FROM scopes WHERE id=?", (sid,))
            packet = Batch(
                batch_id=uid(),
                scope_id=sid,
                revision=scope_revision,
                start=NOW - 1000,
                stop=self.clock,
                status="success",
                messages=batch,
            )
            result = ingest(db, device, packet, self.clock)
        if drain:
            self.service.pipeline.drain()
        return result

    def id(self, thread="a", sid=None):
        with self.database.session() as db:
            return val(
                db,
                "SELECT id FROM messages WHERE scope_id=? AND thread_id=? AND role='user' "
                "ORDER BY rowid LIMIT 1",
                (sid or self.sid, thread),
            )

    def entry(self, thread="a"):
        mid = self.id(thread)
        with self.database.session() as db:
            return val(db, "SELECT knowledge_id FROM parts WHERE message_id=?", (mid,))

    def preview(self, key, kind="thread"):
        r = self.client.post("/api/removal/preview", json={"id": key, "kind": kind})
        assert r.status_code == 200, r.text
        return r.json()

    def remove(self, key, plan, *, kind="thread", exclude=True):
        data = {"id": key, "kind": kind, "token": plan["token"], "exclude": exclude}
        return self.client.post("/api/removal", json=data)

    def grade(self, kid):
        with self.database.session(write=True) as db:
            row = learning.practice(db, kid, self.clock)
            learning.act(db, row["id"], "independent", self.clock)
            return row["id"]

    def drain_index(self, limit=64):
        for _ in range(1000):
            with self.database.session(write=True) as db:
                if not maintenance.step(db, self.clock, limit=limit):
                    assert all(j["state"] == "done" for j in maintenance.jobs(db))
                    return
        pytest.fail("index repair did not finish")

    def export(self):
        r = self.client.get("/api/export?format=json")
        assert r.status_code == 200
        assert "attachment" in r.headers["content-disposition"]
        return r.json()


@pytest.fixture
def ws(tmp_path):
    result = Workspace(tmp_path / "scratch.db")
    yield result
    result.client.close()


def test_remove_thread_and_exclude_then_backfill(ws):
    ws.collect()
    mid, kid = ws.id(), ws.entry()
    ws.grade(kid)
    with ws.database.session(write=True) as db:
        for item in rows(db, "SELECT * FROM search_documents"):
            assert retrieval.put_vector(
                db,
                doc_id=item["doc_id"],
                doc_type=item["doc_type"],
                scope_id=item["scope_id"],
                revision=item["revision"],
                model="example",
                vector=[1, 0, 0],
            )
        pending = tasks.enqueue(db, mid, NOW, kind="rules", force=True)
        lease = tasks.acquire(db, NOW)
        assert lease["id"] == pending
        insert(db, "checkpoints", job_id=pending, item_key="segment", result="temporary content")
    plan = ws.preview(mid)
    assert plan["messages"] == 2 and plan["knowledge"] == 1 and plan["versions"] == 1
    assert plan["reviews"] == 1 and plan["evidence"] >= 2 and plan["indexes"] == 2
    assert plan["summary"] == QUESTION and plan["jobs"] == 1 and plan["days"] >= 1
    reply = ws.remove(mid, plan).json()
    assert reply["ok"] and len(reply["receipts"]) == 1
    receipt = reply["receipts"][0]
    assert receipt == {
        "id": receipt["id"],
        "kind": "thread",
        "scope_label": "Workshop",
        "created_at": ws.clock,
    }
    assert ws.remove(mid, plan).status_code == 409
    with ws.database.session() as db:
        for table in (
            "messages",
            "revisions",
            "observations",
            "evidence",
            "versions",
            "knowledge",
            "review_attempts",
            "review_cards",
            "review_changes",
            "review_notice_items",
            "parts",
            "jobs",
            "checkpoints",
            "search_documents",
            "search_vectors",
            "wiki_topics",
            "wiki_members",
            "wiki_suggestions",
        ):
            assert val(db, f"SELECT COUNT(*) FROM {table}") == 0, table
        assert not retrieval.search(db, "seasons", scope_ids=[ws.sid])
        assert not tasks.valid(db, lease, NOW)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        validate_relations(db)
        eid = val(db, "SELECT id FROM exclusions WHERE thread_id='a'")
        assert receipt["id"] == eid
    with pytest.raises(Problem, match="grant_changed"):
        ws.collect(grant=1)
    assert ws.collect()["skipped"] == 2
    assert ws.export()["questions"] == []
    assert ws.client.delete("/api/exclusions/" + eid).json() == {"ok": True}
    assert ws.collect()["accepted"] == 2


def test_deleting_knowledge_keeps_source_and_stops_reprocessing(ws):
    ws.collect()
    mid, kid = ws.id(), ws.entry()
    ws.grade(kid)
    plan = ws.preview(kid, "knowledge")
    assert plan["messages"] == 0 and plan["reviews"] == 1 and plan["knowledge"] == 1
    assert ws.remove(kid, plan, kind="knowledge").status_code == 200
    assert ws.id() == mid
    assert ws.client.post("/api/rebuild", json={"kind": "knowledge"}).json() == {"queued": 1}
    ws.service.pipeline.drain()
    doc = ws.export()
    assert doc["questions"][0]["text"] == QUESTION
    assert doc["knowledge"] == doc["versions"] == doc["reviews"] == []
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM search_documents WHERE doc_type='version'")
        exclusion = one(
            db, "SELECT * FROM exclusions WHERE id IN (SELECT exclusion_id FROM exclusion_receipts)"
        )
        assert exclusion["thread_id"] == "" and len(exclusion["knowledge_key"]) == 64
        assert QUESTION not in str(exclusion)
    assert ws.client.delete("/api/exclusions/" + exclusion["id"]).status_code == 200
    ws.client.post("/api/rebuild", json={"kind": "knowledge"})
    ws.service.pipeline.drain()
    assert ws.entry() not in {None, kid}


@pytest.mark.parametrize(
    "change", ["edit", "grade", "new_answer", "different_thread", "expire", "tamper", "login", "revoke"]
)
def test_changed_preview_is_rejected(ws, change):
    ws.collect()
    ws.collect(
        thread="other", question="Why are stars luminous?", answer="Stars emit light from hot plasma."
    )
    mid, kid = ws.id(), ws.entry()
    plan = ws.preview(mid)
    if change == "edit":
        with ws.database.session(write=True) as db:
            db.execute("UPDATE knowledge SET note='Updated' WHERE id=?", (kid,))
    elif change == "grade":
        ws.grade(kid)
    elif change == "new_answer":
        ws.collect(revision=2, answer="An edited observation.", drain=False)
    elif change == "different_thread":
        mid = ws.id("other")
    elif change == "expire":
        ws.clock += 301
    elif change == "tamper":
        plan["token"] += "1"
    elif change == "login":
        ws.authenticate()
    elif change == "revoke":
        with ws.database.session(write=True) as db:
            devices.patch_scope(db, ws.sid, ScopePatch(enabled=False), NOW)
    response = ws.remove(mid, plan)
    assert response.status_code == 409 and response.json()["code"] == "stale_preview"
    assert ws.id() and ws.id("other")
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM exclusions")


def test_no_exclusion_and_unrelated_attempt_survives(ws):
    ws.collect()
    ws.collect(
        thread="other", question="Why are stars luminous?", answer="Stars emit light from hot plasma."
    )
    a, b = ws.entry(), ws.entry("other")
    ws.grade(a)
    reviewed = ws.grade(b)
    with ws.database.session(write=True) as db:
        insert(
            db,
            "relations",
            id=uid(),
            from_id=a,
            to_id=b,
            kind="related",
            reason="Astronomy",
            boundary="Observed from Earth",
            confirmed=True,
        )
    assert ws.export()["relations"][0]["boundary"] == "Observed from Earth"
    plan = ws.preview(ws.id())
    assert plan["relations"] == 1 and plan["reviews"] == 1
    assert ws.remove(ws.id(), plan, exclude=False).status_code == 200
    data = ws.export()
    assert len(data["reviews"]) == 1 and data["reviews"][0]["id"] == reviewed
    assert data["relations"] == []
    assert ws.collect()["accepted"] == 2


def test_mirrors_are_removed_but_other_turns_survive(ws):
    other = ws.scope("work")
    ws.collect(mirror=True)
    ws.collect("linked", sid=other, mirror=True)
    ws.collect(
        "linked", sid=other, seq=2, question="Where does fog form?", answer="Fog forms near the ground."
    )
    mid = ws.id()
    plan = ws.preview(mid)
    assert plan["mirrors"] == 2 and plan["messages"] == 4
    assert ws.remove(mid, plan).status_code == 200
    data = ws.export()
    assert len(data["questions"]) == 1 and "fog" in data["questions"][0]["text"]
    with ws.database.session() as db:
        assert val(db, "SELECT count(*) FROM messages") == 2
        hidden = val(db, "SELECT id FROM exclusions WHERE knowledge_key LIKE 'mirror:%'")
        main = val(db, "SELECT id FROM exclusions WHERE knowledge_key=''")
    assert ws.client.delete("/api/exclusions/" + hidden).status_code == 404
    assert ws.client.delete("/api/exclusions/" + main).status_code == 200
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM exclusions")


def test_export_filters_hidden_data_and_contains_grade_corrections(ws):
    ws.collect()
    kid = ws.entry()
    aid = ws.grade(kid)
    other = ws.scope("work")
    ws.collect(sid=other, question="What is a sundial?", answer="A sundial uses the sun's shadow.")
    before = ws.export()
    assert len(before["questions"]) == 2
    with ws.database.session(write=True) as db:
        learning.act(db, aid, "miss", NOW + 2, version=1, confirm=True)
        devices.patch_scope(db, other, ScopePatch(enabled=False), NOW)
        db.execute("UPDATE knowledge SET note=? WHERE id=?", ("token=synthetic-placeholder", kid))
        put(db, "prefs", {"locale": "en"})
    data = ws.export()
    assert "sundial" not in str(data) and "synthetic-placeholder" not in str(data)
    assert data["complete"] and len(data["knowledge"]) == len(data["versions"]) == 1
    assert data["reviews"][0]["grade"] == "miss"
    assert data["reviews"][0]["reason"] == "manual"
    assert "format_reason" in data["reviews"][0] and data["reviews"][0]["model"]
    assert data["reviews"][0]["guidance"].startswith("v1/") and data["reviews"][0]["hint2_at"] is None
    assert [c["grade"] for c in data["reviews"][0]["changes"]] == ["independent", "miss"]
    assert "candidate" not in data["versions"][0]
    md = ws.client.get("/api/export?format=markdown")
    assert md.headers["content-type"].startswith("text/markdown")
    assert "## Questions" in md.text and QUESTION in md.text
    assert ANSWER in md.text and "Missed" in md.text
    assert "sundial" not in md.text and "synthetic-placeholder" not in md.text
    hidden = ws.id(sid=other)
    assert (
        ws.client.post("/api/removal/preview", json={"id": hidden, "kind": "thread"}).status_code == 404
    )


def test_index_rebuild_preserves_grades_and_manual_edits(ws):
    ws.collect()
    kid = ws.entry()
    aid = ws.grade(kid)
    with ws.database.session(write=True) as db:
        vid = val(db, "SELECT active_id FROM knowledge WHERE id=?", (kid,))
        library.edit(db, kid, vid, {"note": "Study with diagram"}, NOW)
        retrieval.delete_scope(db, ws.sid)
    r = ws.client.post("/api/rebuild", json={"kind": "index"})
    assert r.json() == {"queued": 1}
    ws.drain_index()
    with ws.database.session() as db:
        assert retrieval.search(db, "seasons", scope_ids=[ws.sid])
    assert ws.client.post("/api/rebuild", json={"kind": "knowledge"}).json() == {"queued": 1}
    ws.service.pipeline.drain()
    doc = ws.export()
    assert doc["reviews"][0]["id"] == aid
    assert doc["knowledge"][0]["note"] == "Study with diagram"


def test_backup_toggle_cannot_set_paths_or_credentials(ws):
    assert ws.client.post("/api/backup", json={"enabled": True}).json() == {
        "code": "backup_not_configured"
    }
    assert (
        ws.client.post("/api/backup", json={"enabled": True, "directory": "elsewhere"}).status_code
        == 422
    )
    with ws.database.session(write=True) as db:
        insert(
            db,
            "backup_settings",
            id=1,
            directory="unpublished",
            secret_id=uid(),
            enabled=0,
            interval_days=7,
            keep=2,
            last_success=NOW - 20,
        )
    info = ws.client.post("/api/backup", json={"enabled": True}).json()
    assert info["enabled"] and info["last_at"] == NOW - 20 and info["keep"] == 2
    assert "unpublished" not in str(info)
    assert not ws.client.post("/api/backup", json={"enabled": False}).json()["enabled"]
    ws.service.demo = True
    assert ws.client.post("/api/backup", json={"enabled": True}).status_code == 403


def test_all_operations_require_a_browser_session(ws):
    ws.client.cookies.clear()
    assert (
        ws.client.post("/api/removal/preview", json={"kind": "thread", "id": "missing"}).status_code
        == 401
    )
    assert (
        ws.client.post(
            "/api/removal", json={"kind": "thread", "id": "none", "token": "x", "exclude": True}
        ).status_code
        == 401
    )
    assert ws.client.delete("/api/exclusions/missing").status_code == 401
    assert ws.client.get("/api/export").status_code == 401
    assert ws.client.post("/api/backup", json={"enabled": True}).status_code == 401
    assert ws.client.post("/api/rebuild", json={"kind": "knowledge"}).status_code == 401
    ws.client.headers.clear()
    assert ws.client.get("/api/export").status_code == 403


@pytest.mark.parametrize("removed", ["a", "b"])
def test_independently_supported_version_keeps_only_its_own_grades(ws, removed):
    ws.collect()
    kid = ws.entry()
    original = ws.grade(kid)
    ws.collect("b", now=NOW - 60)
    assert ws.entry("b") == kid
    before = ws.export()
    assert len(before["versions"]) == 2
    by_message = {v["question_id"]: v["id"] for v in before["versions"]}
    kept_id = ws.id("b" if removed == "a" else "a")
    mid = ws.id(removed)
    preview = ws.preview(mid)
    assert preview["preserved"] == 1 and preview["knowledge"] == 0
    assert preview["versions"] == 1 and preview["reviews"] == int(removed == "a")
    reply = ws.remove(mid, preview).json()
    assert reply["ok"] and [r["kind"] for r in reply["receipts"]] == ["thread"]
    after = ws.export()
    assert len(after["knowledge"]) == len(after["versions"]) == 1
    assert after["knowledge"][0]["id"] == kid
    assert after["knowledge"][0]["version_id"] == by_message[kept_id]
    assert after["knowledge"][0]["ask_count"] == 1
    assert after["versions"][0]["question_id"] == kept_id
    if removed == "a":
        assert not after["reviews"] and after["knowledge"][0]["status"] == "review"
    else:
        assert [r["id"] for r in after["reviews"]] == [original]
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM search_documents WHERE doc_id=?", (by_message[mid],))
        assert val(db, "SELECT 1 FROM search_documents WHERE doc_id=?", (by_message[kept_id],))
        validate_relations(db)


def test_same_count_modified_grade_and_vector_invalidate_preview(ws):
    ws.collect()
    mid, kid = ws.id(), ws.entry()
    aid = ws.grade(kid)
    plan = ws.preview(mid)
    with ws.database.session(write=True) as db:
        learning.act(db, aid, "miss", NOW + 1, version=1, confirm=True)
    assert ws.remove(mid, plan).status_code == 409
    with ws.database.session(write=True) as db:
        revision = val(db, "SELECT revision FROM search_documents WHERE doc_id=?", (mid,))
        for vector in ([1, 0], [0, 1]):
            assert retrieval.put_vector(
                db,
                doc_id=mid,
                doc_type="message",
                scope_id=ws.sid,
                revision=revision,
                model="sample",
                vector=vector,
            )
    plan = ws.preview(mid)
    with ws.database.session(write=True) as db:
        assert retrieval.put_vector(
            db,
            doc_id=mid,
            doc_type="message",
            scope_id=ws.sid,
            revision=revision,
            model="sample",
            vector=[1, 0],
        )
    assert ws.remove(mid, plan).status_code == 409
    assert ws.client.post("/api/rebuild", json={"kind": "index"}).status_code == 200
    ws.drain_index()
    with ws.database.session() as db:
        assert val(db, "SELECT count(*) FROM search_vectors") == 1


@pytest.mark.parametrize("operation", ["logout", "revoke", "remove"])
@pytest.mark.parametrize("output", ["json", "markdown"])
def test_export_stops_before_releasing_a_page_after_access_changes(ws, monkeypatch, operation, output):
    ws.collect()
    with ws.database.session(write=True) as db:
        put(db, "prefs", {"locale": "zh-CN"})
    mid = ws.id()
    original = governance._batch
    target = ws.preview(mid)

    def intercept(*args):
        batch = original(*args)
        if batch and args[1] == "questions":
            if operation == "remove":
                assert ws.remove(mid, target).status_code == 200
            else:
                with ws.database.session(write=True) as db:
                    if operation == "logout":
                        db.execute("DELETE FROM sessions")
                    else:
                        devices.patch_scope(db, ws.sid, ScopePatch(enabled=False), NOW)
        return batch

    monkeypatch.setattr(governance, "_batch", intercept)
    payload = ws.client.get("/api/export?format=" + output)
    assert QUESTION not in payload.text and ANSWER not in payload.text
    if output == "json":
        assert payload.json()["complete"] is False
    else:
        assert payload.text.endswith("## 导出未完成\n")


def test_rebuild_deduplicates_pending_work_and_skips_revoked_scopes(ws):
    ws.collect()
    other = ws.scope("work")
    ws.collect(sid=other)
    with ws.database.session(write=True) as db:
        devices.patch_scope(db, other, ScopePatch(enabled=False), NOW)
    assert ws.client.post("/api/rebuild", json={"kind": "knowledge"}).json() == {"queued": 1}
    assert ws.client.post("/api/rebuild", json={"kind": "knowledge"}).json() == {"queued": 0}
    assert ws.service.pipeline.drain() == 1
    assert ws.client.post("/api/rebuild", json={"kind": "index"}).json() == {"queued": 1}
    ws.drain_index()
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM search_documents WHERE scope_id=?", (other,))


def test_disabled_mirror_removed_without_grant_or_reveal(ws):
    other = ws.scope("work")
    ws.collect(mirror=True)
    ws.collect("linked", sid=other, mirror=True)
    with ws.database.session(write=True) as db:
        devices.patch_scope(db, other, ScopePatch(enabled=False), NOW)
    mid = ws.id()
    plan = ws.preview(mid)
    assert plan["mirrors"] == plan["disabled_mirrors"] == 2
    assert other not in str(plan) and "linked" not in str(plan)
    assert ws.remove(mid, plan).status_code == 200
    with ws.database.session(write=True) as db:
        assert val(db, "SELECT count(*) FROM messages WHERE scope_id=?", (other,)) == 0
        assert not val(db, "SELECT enabled FROM scopes WHERE id=?", (other,))
        devices.patch_scope(db, other, ScopePatch(enabled=True), NOW)
        main = val(db, "SELECT id FROM exclusions WHERE knowledge_key=''")
    ws.service.pipeline.drain()
    assert ws.export()["questions"] == []
    assert ws.collect("linked", sid=other, mirror=True)["skipped"] == 2
    assert ws.client.delete("/api/exclusions/" + main).status_code == 200
    ws.service.pipeline.drain()
    assert not ws.export()["questions"]
    assert ws.collect("linked", sid=other, mirror=True)["accepted"] == 2
    assert len(ws.export()["questions"]) == 1
    with ws.database.session() as db:
        assert retrieval.search(db, "seasons", scope_ids=[other])


def test_remove_then_back_up_and_verify_restored_library(ws, tmp_path):
    ws.collect()
    ws.collect(
        "b",
        question="Why does a prism make a rainbow?",
        answer="Dispersion separates light into different colors.",
    )
    removed_id = ws.id()
    # The original reply uses an implicit link. Keep the grade on a version
    # the owner has actually checked before testing the archive round trip.
    kid = ws.entry("b")
    with ws.database.session(write=True) as db:
        version = val(db, "SELECT active_id FROM knowledge WHERE id=?", (kid,))
        library.edit(db, kid, version, {"status": "confirmed"}, NOW)
    aid = ws.grade(kid)
    assert ws.remove(removed_id, ws.preview(removed_id)).status_code == 200
    archive = tmp_path / "export.shiwen"
    phrase = secrets.token_urlsafe(32)
    with closing(ws.database.connect()) as db:
        meta = backup.create_backup(db, archive, phrase, now=NOW)
    restored = Database(tmp_path / "empty.db")
    restored.initialize()
    with closing(restored.connect()) as db:
        result = backup.restore_backup(db, archive, phrase, now=NOW + 1)
        assert meta["counts"] == result["counts"]
        assert not val(db, "SELECT 1 FROM sessions UNION ALL SELECT 1 FROM devices")
        assert val(db, "SELECT count(*) FROM visible_messages") == 0
        assert not val(db, "SELECT 1 FROM messages WHERE id=?", (removed_id,))
        assert val(db, "SELECT count(*) FROM exclusions") == 1
        assert val(db, "SELECT count(*) FROM review_cards") == 1
        assert val(db, "SELECT grade FROM review_attempts WHERE id=?", (aid,)) == "independent"
        assert (
            val(
                db,
                "SELECT status FROM versions WHERE id=(SELECT version_id FROM review_attempts WHERE id=?)",
                (aid,),
            )
            == "confirmed"
        )
        validate_relations(db)
    with restored.session(write=True) as db:
        devices.patch_scope(db, ws.sid, ScopePatch(enabled=True), NOW + 2)
        assert len(retrieval.search(db, "prism", scope_ids=[ws.sid])) >= 1
        assert not retrieval.search(db, "seasons", scope_ids=[ws.sid])
        assert val(db, "SELECT count(*) FROM active_versions") == 1
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_atomic_roll_back_on_projection_failure(ws, monkeypatch):
    ws.collect()
    mid, kid = ws.id(), ws.entry()
    grade = ws.grade(kid)
    plan = ws.preview(mid)

    def unavailable(*args, **kwargs):
        raise Problem("storage", 503)

    with monkeypatch.context() as context:
        context.setattr(wiki, "refresh", unavailable)
        assert ws.remove(mid, plan).status_code == 503
    assert ws.id() == mid and ws.entry() == kid
    data = ws.export()
    assert data["reviews"][0]["id"] == grade
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM exclusions")
        assert retrieval.search(db, "seasons", scope_ids=[ws.sid])
        validate_relations(db)
    assert ws.remove(mid, plan).status_code == 200


def test_remove_source_lookup_events_and_retain_unrelated_metadata(ws):
    ws.collect()
    mid = ws.id()
    with ws.database.session(write=True) as db:
        for key, thread, selected in (
            ("hit", "elsewhere", mid),
            ("empty", "a", None),
            ("keep", "b", None),
        ):
            insert(
                db,
                "lookups",
                id=key,
                scope_id=ws.sid,
                session_digest=digest(ws.sid, thread),
                message_id=selected,
                at=NOW,
                status="none",
            )
    assert ws.remove(mid, ws.preview(mid)).status_code == 200
    with ws.database.session() as db:
        assert rows(db, "SELECT id FROM lookups") == [{"id": "keep"}]


def test_topic_membership_changes_invalidate_preview_and_remove_empty_history(ws):
    ws.collect()
    ws.collect("b", question="Where do rainbows form?", answer="Sunlight bends in water droplets.")
    a, b = ws.entry(), ws.entry("b")
    key = uid()
    with ws.database.session(write=True) as db:
        insert(
            db,
            "topic_changes",
            id=key,
            scope_id=ws.sid,
            ordinal=1,
            kind="create",
            source_id="",
            target_id=uid(),
            title="Observations",
            created_at=NOW,
        )
        insert(db, "topic_items", change_id=key, knowledge_id=a)
    preview = ws.preview(ws.id())
    with ws.database.session(write=True) as db:
        insert(db, "topic_items", change_id=key, knowledge_id=b)
    assert ws.remove(ws.id(), preview).status_code == 409
    (topic,) = ws.export()["topic_changes"]
    assert topic["title"] == "Observations" and set(topic["knowledge_ids"]) == {a, b}
    assert ws.remove(ws.id(), ws.preview(ws.id())).status_code == 200
    assert ws.export()["topic_changes"][0]["knowledge_ids"] == [b]
    assert ws.remove(ws.id("b"), ws.preview(ws.id("b"))).status_code == 200
    assert ws.export()["topic_changes"] == []
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM topic_changes")


def _multi_page(ws, count):
    with ws.database.session(write=True) as db:
        db.executemany(
            """
            INSERT INTO messages(id,scope_id,thread_id,external_id,branch,turn_id,role,title,
            received_at,sent_at,precision,head,status)
            VALUES(?,?,'bulk',?,'','','user','',?,?,'message',?,'stored')
        """,
            ((f"q{i:06}", ws.sid, f"u{i}", NOW, NOW - i, f"r{i:06}") for i in range(count)),
        )
        db.executemany(
            """
            INSERT INTO revisions VALUES(?,?,1,?,1,?)
        """,
            ((f"r{i:06}", f"q{i:06}", f"Observation number {i}?", NOW) for i in range(count)),
        )


def test_large_page_and_bulk_cleanup(ws):
    _multi_page(ws, 1100)
    assert ws.client.post("/api/rebuild", json={"kind": "index"}).json()["queued"] == 1
    ws.drain_index()
    data = ws.export()
    assert data["complete"] and len({q["id"] for q in data["questions"]}) == 1100
    plan = ws.preview("q000000")
    assert plan["messages"] == plan["indexes"] == 1100
    assert ws.remove("q000000", plan).status_code == 200
    assert ws.export()["questions"] == []
    with ws.database.session() as db:
        assert not retrieval.search(db, "observation", scope_ids=[ws.sid])
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_export_does_not_continue_after_first_page_and_scope_revocation(ws, monkeypatch):
    _multi_page(ws, 133)
    original = governance._batch

    def intercept(*args):
        if args[1] == "questions" and args[2]:
            with ws.database.session(write=True) as db:
                devices.patch_scope(db, ws.sid, ScopePatch(enabled=False), NOW)
        return original(*args)

    monkeypatch.setattr(governance, "_batch", intercept)
    document = ws.export()
    assert not document["complete"]
    assert [m["id"] for m in document["questions"]] == [f"q{i:06}" for i in range(64)]


def test_index_repair_restart_and_generation_fence(ws):
    _multi_page(ws, 7)
    with ws.database.session(write=True) as db:
        assert maintenance.schedule(db, NOW) == 1
        assert maintenance.schedule(db, NOW) == 0
        while not val(db, "SELECT processed FROM index_jobs"):
            assert maintenance.step(db, NOW, limit=2)
        (job,) = maintenance.jobs(db)
        assert job["processed"] == 2 and job["state"] == "running"
        assert val(db, "SELECT count(*) FROM search_documents") == 2
        assert maintenance.action(db, job["id"], "cancel", NOW)
        assert not maintenance.step(db, NOW)
    reopened = Database(ws.database.path)
    reopened.initialize()
    with reopened.session(write=True) as db:
        assert maintenance.action(db, job["id"], "retry", NOW + 1)
        assert maintenance.step(db, NOW + 1, limit=2)
        assert val(db, "SELECT processed FROM index_jobs") == 4
    ws.clock = NOW + 2
    ws.drain_index(limit=2)
    with reopened.session(write=True) as db:
        (done,) = maintenance.jobs(db)
        assert done["processed"] == 7
        assert val(db, "SELECT count(*) FROM search_documents") == 7
        assert maintenance.schedule(db, NOW + 2) == 1
        (fresh,) = maintenance.jobs(db)
        assert fresh["id"] != job["id"] and fresh["generation"] == job["generation"] + 1
        assert not maintenance.action(db, job["id"], "cancel", NOW + 2)
        assert maintenance.step(db, NOW + 2, limit=2)
        assert maintenance.step(db, NOW + 2, limit=2)
        assert val(db, "SELECT count(*) FROM search_documents") == 7
        assert len(retrieval.search(db, "observation", scope_ids=[ws.sid])) == 7
        devices.patch_scope(db, ws.sid, ScopePatch(enabled=False), NOW + 2)
        assert not maintenance.jobs(db)
        assert not maintenance.step(db, NOW + 3)
        assert not val(db, "SELECT 1 FROM search_documents")
        assert val(db, "SELECT state FROM index_jobs") == "cancelled"
        assert val(db, "SELECT cursor FROM index_jobs") == ""
        devices.patch_scope(db, ws.sid, ScopePatch(enabled=True), NOW + 4)
        with pytest.raises(Problem, match="grant_changed"):
            maintenance.action(db, fresh["id"], "retry", NOW + 4)


def test_index_repair_retries_and_rolls_back_whole_page(ws, monkeypatch):
    _multi_page(ws, 3)
    with ws.database.session(write=True) as db:
        maintenance.schedule(db, NOW)
        for _ in range(3):
            assert maintenance.step(db, NOW)
        (job,) = maintenance.jobs(db)
        assert job["phase"] == "messages"
    actual = projection.index_message

    def fail(db, mid):
        actual(db, mid)
        if mid == "q000001":
            raise sqlite3.OperationalError("synthetic busy condition")

    with monkeypatch.context() as m:
        m.setattr(maintenance, "monotonic", lambda: 0.0)
        m.setattr(projection, "index_message", fail)
        for attempt, at in enumerate([NOW, NOW + 2, NOW + 6], 1):
            with ws.database.session(write=True) as db:
                assert maintenance.step(db, at)
                assert not val(db, "SELECT 1 FROM search_documents")
                (state,) = maintenance.jobs(db)
                assert state["attempts"] == attempt
                assert state["state"] == ("failed" if attempt == 3 else "retry_wait")
                assert state["reason"] == "storage" and state["processed"] == 0
                assert not maintenance.step(db, at + 1)
    with ws.database.session(write=True) as db:
        assert maintenance.action(db, job["id"], "retry", NOW)
    ws.drain_index()
    with ws.database.session() as db:
        assert val(db, "SELECT count(*) FROM search_documents") == 3


def test_removal_discards_cancelled_repair_bookmark(ws):
    ws.collect()
    with ws.database.session(write=True) as db:
        assert maintenance.schedule(db, NOW) == 1
        while not val(db, "SELECT cursor FROM index_jobs WHERE phase='check_message'"):
            assert maintenance.step(db, NOW, limit=1)
        (job,) = maintenance.jobs(db)
        assert maintenance.action(db, job["id"], "cancel", NOW)
        assert val(db, "SELECT cursor FROM index_jobs") == ws.id()
    mid = ws.id()
    assert ws.remove(mid, ws.preview(mid)).status_code == 200
    with ws.database.session(write=True) as db:
        assert val(db, "SELECT cursor FROM index_jobs") == ""
        with pytest.raises(Problem, match="grant_changed"):
            maintenance.action(db, job["id"], "retry", NOW + 1)


@pytest.mark.parametrize("phase", ["check_version", "versions"])
def test_removing_entry_during_repair_releases_bookmark_without_losing_other_entries(ws, phase):
    ws.collect()
    ws.collect("b", seq=2, question="Why does sand form?", answer="Rocks break into small grains.")
    with ws.database.session(write=True) as db:
        assert maintenance.schedule(db, NOW) == 1
        while not (cursor := val(db, "SELECT cursor FROM index_jobs WHERE phase=?", (phase,))):
            assert maintenance.step(db, NOW, limit=1)
        kid = val(db, "SELECT knowledge_id FROM versions WHERE id=?", (cursor,)) or cursor
    assert ws.remove(kid, ws.preview(kid, "knowledge"), kind="knowledge").status_code == 200
    with ws.database.session() as db:
        assert val(db, "SELECT cursor FROM index_jobs") != cursor
    ws.drain_index(limit=1)
    with ws.database.session() as db:
        assert val(db, "SELECT count(*) FROM search_documents WHERE doc_type='version'") == 1
        assert val(db, "SELECT count(*) FROM search_documents WHERE doc_type='message'") == 2


def test_index_does_not_restore_after_removal_or_overwrite_remaining_vectors(ws):
    ws.collect()
    with ws.database.session(write=True) as db:
        if not retrieval.fts_available(db):
            pytest.skip("FTS5 unavailable")
        db.execute("INSERT INTO search_terms(search_terms) VALUES('delete-all')")
        assert not val(db, "SELECT count(*) FROM search_terms")
        assert maintenance.schedule(db, NOW) == 1
    ws.drain_index()
    with ws.database.session(write=True) as db:
        assert val(db, "SELECT count(*) FROM search_terms") == 2
        assert retrieval.search(db, "seasons", scope_ids=[ws.sid])
        assert maintenance.schedule(db, NOW) == 1
        assert maintenance.step(db, NOW)
    mid = ws.id()
    assert ws.remove(mid, ws.preview(mid)).status_code == 200
    with ws.database.session(write=True) as db:
        assert not maintenance.step(db, NOW + 1)
        assert not retrieval.search(db, "seasons", scope_ids=[ws.sid])
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_disabled_derived_copy_removed_without_its_text_or_unrelated_scope(ws, tmp_path, monkeypatch):
    hidden = ws.scope("work")
    ws.collect("linked", sid=hidden, mirror=True)
    ws.collect(
        "unrelated",
        sid=hidden,
        seq=2,
        question="Why does sand form?",
        answer="Weathering breaks rocks into small grains.",
    )
    with ws.database.session(write=True) as db:
        kid = val(db, "SELECT knowledge_id FROM parts WHERE message_id=?", (ws.id("linked", hidden),))
        assert kid
        db.execute(
            "UPDATE messages SET title='hidden-label' WHERE scope_id=? AND thread_id='linked'",
            (hidden,),
        )
    ws.grade(kid)
    with ws.database.session(write=True) as db:
        devices.patch_scope(db, hidden, ScopePatch(enabled=False), NOW)
    ws.collect(mirror=True)
    mid = ws.id()
    original = governance.encode

    def check(values):
        assert "hidden-label" not in str(values)
        return original(values)

    monkeypatch.setattr(governance, "encode", check)
    plan = ws.preview(mid)
    assert plan["disabled_mirrors"] == 2 and plan["messages"] == 4 and plan["reviews"] == 1
    assert hidden not in str(plan) and "hidden-label" not in str(plan)
    assert ws.remove(mid, plan).status_code == 200
    assert not ws.export()["questions"]
    with closing(ws.database.connect()) as db:
        assert val(db, "SELECT count(*) FROM messages") == 2
        assert not val(db, "SELECT 1 FROM messages WHERE thread_id='linked'")
        assert not val(db, "SELECT 1 FROM review_attempts")
        assert not val(db, "SELECT 1 FROM versions WHERE knowledge_id=?", (kid,))
        assert not val(db, "SELECT enabled FROM scopes WHERE id=?", (hidden,))
        validate_relations(db)
        stored = backup.create_backup(db, tmp_path / "clean.shiwen", secrets.token_urlsafe(32), now=NOW)
        assert stored["counts"]["messages"] == 2
        assert stored["counts"]["review_attempts"] == 0


_INITIAL = "How does retry jitter work?"
_PRIOR = "Use a random delay of 30 seconds to spread retry traffic."
_CORRECTED = "Correction: random delay should be 50 seconds."


def _correction(ws, sid, thread, *, drain=True, reply=False):
    with ws.database.session(write=True) as db:
        current = val(db, "SELECT revision FROM scopes WHERE id=?", (sid,))
        packet = Batch(
            batch_id=uid(),
            scope_id=sid,
            revision=current,
            start=NOW - 1000,
            stop=NOW,
            status="success",
            messages=[
                Incoming(
                    thread_id=thread,
                    message_id="fix",
                    role="assistant" if reply else "user",
                    parent_id="q1" if reply else None,
                    personal=True,
                    sent_at=NOW - 25,
                    mirror_id="same-fix",
                    text=_CORRECTED,
                )
            ],
        )
        ingest(db, ws.devices[sid], packet, NOW)
        mid = val(db, "SELECT id FROM messages WHERE scope_id=? AND external_id='fix'", (sid,))
    if drain:
        ws.service.pipeline.drain()
    return mid


@pytest.mark.parametrize("pending", [False, True])
def test_removing_correction_mirror_does_not_reactivate_old_claim(ws, pending):
    retained = ws.scope("work")
    ws.collect(thread="history", sid=retained, question=_INITIAL, answer=_PRIOR)
    with ws.database.session() as db:
        original = one(db, "SELECT * FROM active_versions WHERE scope_id=?", (retained,))
        assert original["eligible"]
    _correction(ws, retained, "history", drain=not pending)
    with ws.database.session(write=True) as db:
        assert not val(db, "SELECT eligible FROM active_versions WHERE scope_id=?", (retained,))
        assert bool(val(db, "SELECT 1 FROM pending_checks")) == pending
        devices.patch_scope(db, retained, ScopePatch(enabled=False), NOW)
    source = _correction(ws, ws.sid, "shared")
    plan = ws.preview(source)
    assert plan["disabled_mirrors"] == 1
    assert ws.remove(source, plan).is_success
    with ws.database.session(write=True) as db:
        assert not val(db, "SELECT 1 FROM pending_checks")
        assert not val(db, "SELECT 1 FROM messages WHERE external_id='fix'")
        assert not val(
            db, "SELECT 1 FROM job_context c LEFT JOIN jobs j ON j.id=c.job_id WHERE j.id IS NULL"
        )
        devices.patch_scope(db, retained, ScopePatch(enabled=True), NOW)
    ws.service.pipeline.drain()
    with ws.database.session() as db:
        active = one(db, "SELECT * FROM active_versions WHERE scope_id=?", (retained,))
        assert active["version_id"] == original["version_id"]
        assert not active["eligible"] and not active["verified"]
        assert active["status"] == "review"
        assert val(db, "SELECT blocked FROM search_documents WHERE doc_id=?", (active["version_id"],))
        assert (
            val(db, "SELECT count(*) FROM evidence WHERE version_id=?", (original["version_id"],)) >= 2
        )
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    exported = ws.export()
    assert _CORRECTED not in str(exported) and _PRIOR in str(exported)


def test_removing_unprocessed_reply_keeps_the_surviving_question_on_hold(ws):
    retained = ws.scope("work")
    ws.collect(thread="history", sid=retained, question=_INITIAL, answer=_PRIOR)
    _correction(ws, retained, "history", reply=True, drain=False)
    with ws.database.session(write=True) as db:
        assert not val(db, "SELECT eligible FROM active_versions WHERE scope_id=?", (retained,))
        devices.patch_scope(db, retained, ScopePatch(enabled=False), NOW)
    ws.collect(thread="source", question=_INITIAL, answer=_PRIOR)
    _correction(ws, ws.sid, "source", reply=True)
    mid = ws.id("source")
    plan = ws.preview(mid)
    assert plan["disabled_mirrors"] == 1
    assert ws.remove(mid, plan).is_success
    with ws.database.session(write=True) as db:
        devices.patch_scope(db, retained, ScopePatch(enabled=True), NOW)
        original = one(db, "SELECT * FROM active_versions")
        assert not original["eligible"] and original["status"] == "review"
        assert original["answer"] == _PRIOR
        assert not val(db, "SELECT 1 FROM messages WHERE external_id='fix'")


def test_context_and_pending_checks_are_bound_to_the_deletion_preview(ws):
    ws.collect(question=_INITIAL, answer=_PRIOR)
    _correction(ws, ws.sid, "a", drain=False)
    key = ws.id()
    plan = ws.preview(key)
    with ws.database.session(write=True) as db:
        assert db.execute("DELETE FROM pending_checks").rowcount
    assert ws.remove(key, plan).status_code == 409
    ws.service.pipeline.drain()
    plan = ws.preview(key)
    with ws.database.session(write=True) as db:
        assert db.execute("UPDATE job_context SET turns=turns+1").rowcount
    assert ws.remove(key, plan).status_code == 409
    assert ws.remove(key, ws.preview(key)).is_success
    with ws.database.session() as db:
        for table in (
            "messages",
            "pending_checks",
            "job_context",
            "jobs",
            "versions",
            "knowledge",
            "evidence",
        ):
            assert not val(db, f"SELECT 1 FROM {table}")


@pytest.mark.parametrize("paused", [False, True])
def test_pending_correction_recheck_precedes_practice_on_restore(ws, tmp_path, paused):
    ws.collect(question=_INITIAL, answer=_PRIOR)
    _correction(ws, ws.sid, "a", drain=False)
    archive = tmp_path / "pending.shiwen"
    phrase = secrets.token_urlsafe(32)
    with closing(ws.database.connect()) as db:
        assert val(db, "SELECT 1 FROM pending_checks")
        assert not val(db, "SELECT eligible FROM active_versions")
        backup.create_backup(db, archive, phrase, now=NOW)
    restored = Database(tmp_path / "recovered.sqlite")
    restored.initialize()
    with closing(restored.connect()) as db:
        backup.restore_backup(db, archive, phrase, now=NOW + 1)
    with restored.session(write=True) as db:
        devices.patch_scope(db, ws.sid, ScopePatch(enabled=True, paused=paused), NOW + 2)
        assert val(db, "SELECT 1 FROM review_holds")
        assert not val(db, "SELECT 1 FROM active_versions WHERE eligible")
        if paused:
            assert not val(db, "SELECT 1 FROM jobs")
            devices.patch_scope(db, ws.sid, ScopePatch(paused=False), NOW + 3)
            assert val(db, "SELECT 1 FROM review_holds")
    pipeline = Pipeline(restored, Gateway(restored.connect, clock=lambda: NOW + 4), lambda: NOW + 4)
    assert pipeline.drain() >= 1
    with restored.session() as db:
        assert not val(db, "SELECT 1 FROM pending_checks")
        assert not val(db, "SELECT 1 FROM active_versions WHERE eligible")
        assert val(db, "SELECT status FROM active_versions") == "conflict"
        assert val(db, "SELECT count(*) FROM versions") == 2


def _split_pair(ws, *, historical_grade=False, extra_source=False):
    from shiwen import separation

    ws.app.include_router(separation.router, prefix="/api")
    ws.collect()
    original = ws.entry()
    earlier = ws.grade(original)
    ws.clock += 600
    ws.collect("b", now=ws.clock)
    assert ws.entry("b") == original
    with ws.database.session(write=True) as db:
        pair = val(db, "SELECT id FROM matches")
        assert pair
        db.execute("UPDATE matches SET decision='scenario',decided_at=? WHERE id=?", (ws.clock, pair))
        if historical_grade:
            # A once-current version may already have been studied before a split.
            current = val(db, "SELECT active_id FROM knowledge")
            prior = val(db, "SELECT version_id FROM parts WHERE message_id=?", (ws.id("b"),))
            library._activate(db, original, prior, ws.clock)
            library.edit(db, original, prior, {"status": "confirmed"}, ws.clock)
            practice = learning.practice(db, original, ws.clock)
            learning.act(db, practice["id"], "assisted", ws.clock)
            library.edit(db, original, prior, {"status": "updated"}, ws.clock)
            library._activate(db, original, current, ws.clock)
    if extra_source:
        ws.collect("c", now=NOW - 200)
        assert ws.entry("c") == original
    path = f"/api/matches/{pair}/separation"
    result = ws.client.post(path + "/preview", json={})
    (choice,) = result.json()["choices"]
    response = ws.client.post(
        path,
        json={
            "part_id": choice["part_id"],
            "token": choice["token"],
            "scope": "Northern hemisphere",
        },
    )
    assert response.status_code == 200, response.text
    split = response.json()["knowledge_id"]
    assert ws.entry("b") == split and ws.entry() == original
    with ws.database.session(write=True) as db:
        created = val(db, "SELECT created_version_id FROM separations")
        library.edit(db, split, created, {"status": "confirmed"}, ws.clock)
    later = ws.grade(split)
    return original, split, earlier, later


@pytest.mark.parametrize("remove_original", [True, False])
def test_deleting_one_split_entry_preserves_the_other_and_its_grades(ws, remove_original):
    original, split, earlier, later = _split_pair(ws)
    target, keep, grade = (original, split, later) if remove_original else (split, original, earlier)
    plan = ws.preview(target, "knowledge")
    assert plan["separations"] == int(not remove_original)
    assert plan["detached_separations"] == int(remove_original)
    assert plan["relations"] == 1 and plan["reviews"] == 1
    with ws.database.session(write=True) as db:
        part = val(db, "SELECT part_id FROM separations")
        db.execute("UPDATE separations SET decision='wrong'")
    assert ws.remove(target, plan, kind="knowledge").status_code == 409
    plan = ws.preview(target, "knowledge")
    assert ws.remove(target, plan, kind="knowledge").status_code == 200
    with ws.database.session() as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        validate_relations(db)
        if remove_original:
            split_record = one(db, "SELECT * FROM separations")
            assert split_record["knowledge_id"] == split
            assert not any(split_record[k] for k in ("original_id", "prior_version_id", "relation_id"))
        else:
            assert not val(db, "SELECT 1 FROM separations")
            marker = digest("exclude", digest("separate", ws.id("b"), part))
            assert val(db, "SELECT count(*) FROM exclusions WHERE knowledge_key=?", (marker,)) == 1
    data = ws.export()
    assert [r["id"] for r in data["reviews"]] == [grade]
    assert [k["id"] for k in data["knowledge"]] == [keep]
    assert ws.client.post("/api/rebuild", json={"kind": "knowledge"}).json() == {"queued": 2}
    ws.service.pipeline.drain()
    assert ws.entry("b" if remove_original else "a") == keep
    assert not ws.entry("a" if remove_original else "b")


@pytest.mark.parametrize("old_layout", [False, True])
def test_split_exclusion_covers_the_reviewed_occurrence_after_a_revision(ws, old_layout):
    original, split, earlier, _ = _split_pair(ws)
    with ws.database.session() as db:
        old = val(db, "SELECT part_id FROM separations")
    ws.collect("b", revision=2, now=ws.clock)
    assert ws.entry("b") == split
    with ws.database.session(write=True) as db:
        current = val(db, "SELECT id FROM parts WHERE knowledge_id=?", (split,))
        assert old != current
        assert val(db, "SELECT part_id FROM separations") == current
        if old_layout:
            # Earlier archives may still refer to the initial question span.
            db.execute("UPDATE separations SET part_id=?", (old,))
    assert ws.remove(split, ws.preview(split, "knowledge"), kind="knowledge").status_code == 200
    assert ws.client.post("/api/rebuild", json={"kind": "knowledge"}).json() == {"queued": 2}
    ws.service.pipeline.drain()
    assert not ws.entry("b")
    assert ws.entry() == original
    assert [r["id"] for r in ws.export()["reviews"]] == [earlier]
    with ws.database.session() as db:
        marker = digest("exclude", digest("separate", ws.id("b"), current))
        (rule,) = rows(
            db, "SELECT * FROM exclusions WHERE id IN (SELECT exclusion_id FROM exclusion_receipts)"
        )
        assert rule["knowledge_key"] == marker
        (origin,) = rows(db, "SELECT * FROM exclusions WHERE id<>?", (rule["id"],))
        assert origin["scope_id"] == rule["scope_id"] == ws.sid
        assert origin["knowledge_key"].startswith("mirror-origin:")
        assert origin["knowledge_key"].endswith(":" + rule["id"])


def test_deleting_original_thread_does_not_reactivate_separated_history(ws):
    original, split, _, later = _split_pair(ws)
    mid = ws.id()
    plan = ws.preview(mid)
    assert plan["detached_separations"] == 1 and plan["separations"] == 0
    assert ws.remove(mid, plan).status_code == 200
    with ws.database.session() as db:
        assert val(db, "SELECT active_id FROM knowledge WHERE id=?", (original,)) == ""
        assert not val(db, "SELECT 1 FROM parts WHERE knowledge_id=?", (original,))
        assert val(db, "SELECT status FROM versions WHERE knowledge_id=?", (original,)) == "updated"
        assert val(db, "SELECT count(*) FROM active_versions") == 1
        validate_relations(db)
    data = ws.export()
    assert [k["id"] for k in data["knowledge"]] == [split]
    assert [r["id"] for r in data["reviews"]] == [later]
    mid = ws.id("b")
    second = ws.preview(mid)
    assert second["knowledge"] == 2 and second["separations"] == 1
    assert ws.remove(mid, second).status_code == 200
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM knowledge")
        assert not val(db, "SELECT 1 FROM separations")
        validate_relations(db)


def test_removing_origin_prefers_independent_evidence_over_separated_history(ws):
    original, split, _, later = _split_pair(ws, extra_source=True)
    mid = ws.id()
    assert ws.remove(mid, ws.preview(mid)).status_code == 200
    data = ws.export()
    assert {k["id"] for k in data["knowledge"]} == {original, split}
    active = next(k["version_id"] for k in data["knowledge"] if k["id"] == original)
    assert next(v["question_id"] for v in data["versions"] if v["id"] == active) == ws.id("c")
    assert [r["id"] for r in data["reviews"]] == [later]


def test_archived_grade_survives_encrypted_backup_without_transferring_to_the_split(ws, tmp_path):
    original, split, _, later = _split_pair(ws, historical_grade=True)
    mid = ws.id()
    assert ws.remove(mid, ws.preview(mid)).status_code == 200
    archive = tmp_path / "retained.shiwen"
    phrase = secrets.token_urlsafe(32)
    with closing(ws.database.connect()) as db:
        backup.create_backup(db, archive, phrase, now=ws.clock)
    restored = Database(tmp_path / "restored.db")
    restored.initialize()
    with closing(restored.connect()) as db:
        backup.restore_backup(db, archive, phrase, now=ws.clock + 1)
        validate_relations(db)
        assert val(db, "SELECT active_id FROM knowledge WHERE id=?", (original,)) == ""
        assert (
            val(db, "SELECT grade FROM review_attempts WHERE knowledge_id=?", (original,)) == "assisted"
        )
        assert val(db, "SELECT knowledge_id FROM review_attempts WHERE id=?", (later,)) == split
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
