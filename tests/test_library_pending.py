"""A new source can put a checked conclusion on hold before the worker sees it."""

from __future__ import annotations

import pytest
from test_end_to_end import ok, run
from test_library_resolution import EARLY, LABEL, LATE, Q, _rebuild, _send, _turn

from shiwen import catalog, library, pending, retrieval, tasks, wiki
from shiwen.db import rows, val


def _snapshot(s, kid, mid, expected):
    client = s.client
    detail = ok(client.get("/api/knowledge/" + kid))
    assert detail["pending_update"] is expected
    assert detail["questions"][0]["pending_update"] is expected
    for query in ("", Q):
        [note] = ok(client.post("/api/knowledge", json={"query": query}))["items"]
        assert note["id"] == kid and note["pending_update"] is expected
    question = ok(client.get("/api/questions/" + mid))
    assert question["pending_update"] is expected
    assert question["parts"][0]["pending_update"] is expected
    listed = ok(client.post("/api/questions", json={"status": question["status"]}))["items"]
    [original] = [entry for entry in listed if entry["id"] == mid]
    assert original["pending_update"] is expected
    for locale in ("zh-CN", "en"):
        path = "/api/wiki?locale=" + locale
        [page] = ok(client.get(path))["topics"]
        assert page["pending_update"] is expected
        assert page["entries"][0]["pending_update"] is expected
        if expected:
            assert kid not in page["practice_ids"]
        for narrow in (False, True):
            found = ok(client.post(path, json={"topic_id": page["id"], "directory_only": narrow}))
            assert found["topic_pending_update"] is expected
            assert found["directory"]["items"][0]["pending_update"] is expected
            if not narrow:
                assert found["topics"] == [page]
    return detail


@pytest.mark.parametrize("source", ["new_reply", "changed_reply", "user_correction"])
def test_source_hold_is_visible_before_a_rule_commit_and_cleared_afterward(tmp_path, source):
    with run(tmp_path / "pending.sqlite") as s:
        device = s.device("Review notes", "sync")
        first, second = _turn(True)
        _send(s, device, "initial", first)
        database = s.client.app.state.service.database
        with database.session(write=True) as db:
            kid, vid, mid = db.execute(
                "SELECT knowledge_id,version_id,message_id FROM parts"
            ).fetchone()
            library.edit(db, kid, vid, {"status": "confirmed"}, s.clock[0])
        before = _snapshot(s, kid, mid, False)
        assert before["eligible"] and before["status"] == "confirmed"
        if source == "changed_reply":
            second = [first[1] | {"revision": 2, "text": LATE}]
        elif source == "user_correction":
            second = [
                first[0] | {"message_id": "later", "sent_at": first[1]["sent_at"] + 20, "text": LATE}
            ]
        ok(s.post(device, "ingest", **s.batch("change", second)))
        interim = _snapshot(s, kid, mid, True)
        assert interim["status"] == "confirmed" and not interim["eligible"]
        assert interim["answer"] == EARLY and interim["version_id"] == vid
        assert interim["versions"][0]["historical"] is (source == "changed_reply")
        s.drain()
        after = _snapshot(s, kid, mid, False)
        assert after["status"] == "conflict" and not after["eligible"]


@pytest.mark.parametrize("detach_current", [True, False])
def test_a_user_amendment_shares_the_prior_question_but_never_becomes_an_assistant(
    tmp_path, detach_current
):
    with run(tmp_path / "amendment.sqlite") as s:
        device = s.device("Review notes", "sync")
        first, _ = _turn(True)
        _send(s, device, "one", first)
        _send(
            s,
            device,
            "two",
            [first[0] | {"message_id": "later", "sent_at": first[1]["sent_at"] + 20, "text": LATE}],
        )
        database = s.client.app.state.service.database
        with database.session(write=True) as db:
            kid, vid = db.execute("SELECT id,active_id FROM knowledge").fetchone()
            choice = vid if detach_current else val(db, "SELECT id FROM versions WHERE id<>?", (vid,))
            child = library.resolve(db, kid, vid, choice, "split", LABEL, s.clock[0])
        for turn in range(2):
            if turn:
                _rebuild(s)
            with database.session() as db:
                notes = rows(db, "SELECT knowledge_id,answer,eligible,ask_count FROM active_versions")
                assert {n["knowledge_id"] for n in notes} == {kid, child}
                assert all(n["ask_count"] == 1 for n in notes)
                [revised] = [n for n in notes if n["answer"] == LATE]
                assert not revised["eligible"]
                for key in (kid, child):
                    [question] = catalog.knowledge(db, key, s.clock[0])["questions"]
                    assert question["text"] == Q
                assert (
                    val(db, "SELECT count(*) FROM messages WHERE kind='question' AND role='user'") == 1
                )


def test_vector_results_and_directory_share_the_same_hold_without_changing_manual_preferences(tmp_path):
    with run(tmp_path / "vector.sqlite") as s:
        device = s.device("Review notes", "sync")
        first, second = _turn(True)
        _send(s, device, "one", first)
        database = s.client.app.state.service.database
        with database.session(write=True) as db:
            db.execute("UPDATE scopes SET allow_model=1")
            kid, vid, mid = db.execute(
                "SELECT knowledge_id,version_id,message_id FROM parts"
            ).fetchone()
            library.edit(db, kid, vid, {"preference": "reference"}, s.clock[0])
            revision = val(db, "SELECT revision FROM search_documents WHERE doc_id=?", (vid,))
            assert retrieval.put_vector(
                db,
                scope_id=s.sid,
                doc_id=vid,
                doc_type="version",
                revision=revision,
                model="fixture",
                vector=[1.0, 0.0],
            )
            tasks.enqueue(db, mid, s.clock[0], force=True)
            assert pending.knowledge_ids(db) == set()
            assert not catalog.knowledge(db, kid, s.clock[0])["eligible"]
        ok(s.post(device, "ingest", **s.batch("next", second)))
        with database.session(write=True) as db:
            assert pending.knowledge_ids(db) == {kid}
            page = catalog.browse(
                db,
                catalog.Filter(query="Unrelated phrase"),
                "version",
                ([1.0, 0.0], "fixture", "active"),
            )
            assert page["semantic"] == "active"
            [found] = page["items"]
            assert found["pending_update"] is True and found["id"] == kid
            db.execute("UPDATE scopes SET enabled=0")
            assert not pending.knowledge_ids(db)
            assert not wiki.browse(db, s.clock[0], "en")["topics"]


def test_plain_pages_match_authorized_sort_across_ties_filters_and_revocation(tmp_path):
    from test_wiki import _add as add_note

    from shiwen import projection

    with run(tmp_path / "pages.sqlite") as s:
        database = s.client.app.state.service.database
        with database.session(write=True) as db:
            for sid in ("second", "third"):
                db.execute(
                    """INSERT INTO scopes(id,kind,label,account,workspace,project,first_at,retention)
                   VALUES(?,'snapshot',?,'demo','studio',?,1,'body')""",
                    (sid, sid, sid),
                )
            for n in range(34):
                sid = (s.sid, "second", "third")[n % 3]
                kid = f"sheet-{n}"
                add_note(
                    db,
                    kid,
                    question=f"Why does refraction occur at surface {n}?",
                    sid=sid,
                    at=1 + n // 7,
                )
                projection.index_version(db, kid)
            wiki.refresh(db)
            db.execute("UPDATE scopes SET paused=1 WHERE id='second'")

            def verify():
                expected = rows(db, catalog.KNOWLEDGE + " ORDER BY v.created_at DESC,v.rowid DESC")
                received = []
                for offset in range(0, len(expected) + 8, 7):
                    page = catalog.browse(db, catalog.Filter(offset=offset, limit=7), "version")
                    assert page["total"] == len(expected)
                    received.extend(page["items"])
                assert [r["id"] for r in received] == [v["id"] for v in expected]
                assert all(not item["pending_update"] for item in received)
                assert any(r["scope_id"] == "second" for r in received)
                hits = catalog.browse(db, catalog.Filter(query="refraction", limit=100), "version")
                assert {r["id"] for r in hits["items"]} == {r["id"] for r in received}
                return received

            before = verify()
            assert len(before) == 34
            db.execute("UPDATE scopes SET enabled=0 WHERE id='third'")
            after = verify()
            assert all(r["scope_id"] != "third" for r in after)
            assert [r["id"] for r in before if r["scope_id"] != "third"] == [r["id"] for r in after]
            db.execute("INSERT INTO exclusions(id,scope_id,thread_id) VALUES('x','second','sheet-1')")
            assert "sheet-1" not in {r["id"] for r in verify()}
            selected = catalog.browse(
                db, catalog.Filter(scope_id="second", status="pending"), "version"
            )
            assert selected["total"] == len([r for r in after if r["scope_id"] == "second"]) - 1


def test_current_visible_evidence_is_checked_even_without_a_direct_attribution(tmp_path):
    from test_wiki import _add as add_note

    with (
        run(tmp_path / "evidence.sqlite") as s,
        s.client.app.state.service.database.session(write=True) as db,
    ):
        vid = add_note(db, "lamp", sid=s.sid)
        db.execute("UPDATE messages SET status='ok',dirty=1 WHERE id='lamp-user'")
        db.execute(
            "UPDATE messages SET status='stored',parent_id='lamp-user' WHERE id='lamp-assistant'"
        )
        assert not pending.knowledge_ids(db)
        db.execute("""INSERT INTO revisions(id,message_id,revision,text,complete,received_at)
          VALUES('replacement','lamp-assistant',2,'A new description.',1,20)""")
        db.execute("UPDATE messages SET head='replacement' WHERE id='lamp-assistant'")
        assert pending.knowledge_ids(db, s.sid) == {"lamp"}
        assert not pending.knowledge_ids(db, "other")
        db.execute("UPDATE messages SET dirty=0")
        library.edit(db, "lamp", vid, {"status": "stale"}, 30)
        item = catalog.knowledge(db, "lamp", 30)
        assert item["versions"][0]["historical"]
        assert not item["pending_update"] and not item["eligible"]


def _bound_note(db, sid, key, n, *, attach=True):
    from test_wiki import _add as add_note

    vid = add_note(db, key, sid=sid, at=n)
    if attach:
        db.execute(
            """INSERT INTO parts(id,message_id,knowledge_id,version_id,question)
               SELECT ?,?,knowledge_id,id,question FROM versions WHERE id=?""",
            (key + "-part", key + "-user", vid),
        )
    db.execute("UPDATE messages SET parent_id=? WHERE id=?", (key + "-user", key + "-assistant"))
    return vid


def test_a_busy_queue_uses_the_same_scope_job_and_evidence_checks_as_a_sparse_one(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(pending, "_QUEUE_LIMIT", 12)
    with (
        run(tmp_path / "busy.sqlite") as s,
        s.client.app.state.service.database.session(write=True) as db,
    ):
        # Untouched queued turns deliberately have no current rule job.
        for n in range(15):
            _bound_note(db, s.sid, f"waiting-{n}", n)
        keys = (
            "live",
            "queued",
            "retry",
            "done",
            "wrong_generation",
            "held",
            "reply",
            "prompt",
            "idle",
        )
        for n, key in enumerate(keys):
            _bound_note(db, s.sid, key, n + 100, attach=key not in {"reply", "prompt"})
        db.execute("UPDATE messages SET dirty=1 WHERE id IN ('live-user','reply-user','prompt-user')")
        db.execute("INSERT INTO pending_checks VALUES('live-user','held-user')")
        for key, state in (
            ("queued", "queued"),
            ("retry", "retry_wait"),
            ("done", "done"),
            ("wrong_generation", "running"),
        ):
            jid = tasks.enqueue(db, key + "-user", s.clock[0])
            db.execute(
                "UPDATE jobs SET state=?,generation=generation+? WHERE id=?",
                (state, int(key == "wrong_generation"), jid),
            )
        for mid in ("reply-assistant", "prompt-user"):
            head = mid + "-v2"
            db.execute(
                """INSERT INTO revisions(id,message_id,revision,text,complete,received_at)
                         VALUES(?,?,2,'Revised measurement.',1,200)""",
                (head, mid),
            )
            db.execute("UPDATE messages SET head=? WHERE id=?", (head, mid))
        expected = {"live", "queued", "retry", "held", "reply", "prompt"}
        assert pending.knowledge_ids(db, s.sid) == expected
        chosen = pending.SourceUpdates(db, s.sid)
        assert chosen.waiting is None
        assert chosen.entries(keys) == expected
        assert catalog.question(db, "held-user")["parts"][0]["pending_update"]
        for key in keys:
            assert catalog.question(db, key + "-user", detail=False)["pending_update"] is (
                key in expected
            )
        assert catalog.knowledge(db, "reply", s.clock[0], detail=False)["pending_update"]
        page = catalog.browse(db, catalog.Filter(scope_id=s.sid, limit=len(keys)), "version")
        assert {item["id"] for item in page["items"] if item["pending_update"]} == expected
        db.execute("UPDATE scopes SET paused=1 WHERE id=?", (s.sid,))
        assert pending.SourceUpdates(db, s.sid).entries(keys) == expected
        db.execute("UPDATE scopes SET enabled=0 WHERE id=?", (s.sid,))
        assert not pending.SourceUpdates(db, s.sid).entries(keys)
        assert not catalog.browse(db, catalog.Filter(), "version")["items"]


def test_pinned_article_reports_a_change_beyond_the_probe_even_when_the_filter_excludes_it(
    tmp_path, monkeypatch
):
    from test_wiki import CACHE, _add

    monkeypatch.setattr(pending, "_QUEUE_LIMIT", 18)
    with (
        run(tmp_path / "busy-topic.sqlite") as s,
        s.client.app.state.service.database.session(write=True) as db,
    ):
        for n in range(39):
            _bound_note(db, s.sid, f"lens-{n}", n)
        _add(db, "network", *CACHE, sid=s.sid, at=99)
        wiki.refresh(db)
        [(tid,)] = db.execute("SELECT topic_id FROM wiki_members WHERE knowledge_id='lens-0'")
        [(other, title)] = db.execute(
            "SELECT id,title_en FROM wiki_topics WHERE scope_id=? AND id<>?", (s.sid, tid)
        )
        ids = wiki.members(db, tid)
        assert len(ids) == 39
        pending_id = ids[-1]
        db.execute("UPDATE messages SET dirty=1 WHERE id=?", (pending_id + "-user",))
        assert pending.knowledge_ids(db) == {pending_id}
        db.execute("PRAGMA query_only=ON")
        for directory_only in (True, False):
            result = wiki.browse(
                db, s.clock[0], "en", topic_id=tid, query=title, limit=1, directory_only=directory_only
            )
            assert result["topic_pending_update"] is True
            [listed] = result["directory"]["items"]
            assert listed["id"] == other and listed["pending_update"] is False
            if not directory_only:
                [active] = result["topics"]
                assert active["pending_update"] is True
                assert pending_id not in active["practice_ids"]
                assert [e["id"] for e in active["entries"] if e["pending_update"]] == [pending_id]
        # A manually curated membership must win over the old automatic one,
        # even when the same directory contains storage-backed headings.
        effective = [
            {"id": tid, "knowledge_ids": ids[:-1]},
            {"id": other},
            {"id": "extra", "knowledge_ids": [pending_id]},
        ]
        assert pending.SourceUpdates(db).topics(effective) == {"extra"}


def test_busy_page_needs_no_full_queue_when_each_visible_topic_has_a_changed_member(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(pending, "_QUEUE_LIMIT", 24)
    with (
        run(tmp_path / "busy-lookup.sqlite") as s,
        s.client.app.state.service.database.session(write=True) as db,
    ):
        for n in range(30):
            _bound_note(db, s.sid, f"item-{n}", n)
        wiki.refresh(db)
        db.execute("UPDATE messages SET dirty=1 WHERE role='user'")

        def unexpected_scan(*args):
            pytest.fail("A bounded page lookup must not materialize every waiting knowledge ID")

        monkeypatch.setattr(pending, "knowledge_ids", unexpected_scan)
        db.execute("PRAGMA query_only=ON")
        view = wiki.browse(db, s.clock[0], "en", directory_only=True)
        assert view["directory"]["items"][0]["pending_update"]
        for kind in ("message", "version"):
            result = catalog.browse(db, catalog.Filter(limit=10, offset=10), kind)
            assert len(result["items"]) == 10 and all(x["pending_update"] for x in result["items"])
