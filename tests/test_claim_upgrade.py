"""Upgrade a detached correction without silently transferring ownership or grades."""

from __future__ import annotations

import pytest
from test_claim_history import CASES, _claims, _confirm, _frozen
from test_end_to_end import ok, run
from test_library_resolution import _rebuild, _send, _split

from shiwen import devices, learning
from shiwen.backup.tables import validate_relations
from shiwen.contracts import ScopePatch
from shiwen.db import insert, rows, uid, update, val
from shiwen.knowledge import Candidate
from shiwen.knowledge.context import _hold


def _legacy_fork(session, words, *, note=""):
    """Recreate a stored v14 pair with the question still pointing at the first answer."""
    reader = session.device("Course", "sync")
    first, change, _ = _claims(words)
    _send(session, reader, "first", first)
    original = _confirm(session)
    _send(session, reader, "later", change)
    db_path = session.client.app.state.service.database
    kid, previous = original["knowledge_id"], original["version_id"]
    at = session.clock[0]
    with db_path.session(write=True) as db:
        [amend] = rows(db, "SELECT * FROM versions WHERE supersedes=?", (previous,))
        claim = _hold(Candidate.model_validate_json(amend["candidate"]))
        assert claim.status == "conflict"
        fork = uid()
        insert(
            db,
            "knowledge",
            id=fork,
            scope_id=session.sid,
            active_id=amend["id"],
            knowledge_key=claim.knowledge_key,
            subject=claim.subject,
            created_at=at,
            note=note,
        )
        update(
            db,
            "versions",
            amend["id"],
            knowledge_id=fork,
            supersedes=None,
            candidate=claim.model_dump_json(),
            hint=claim.hint,
            reviewable=0,
        )
        update(db, "versions", previous, status="confirmed")
        update(db, "knowledge", kid, active_id=previous)
        graded = learning.practice(db, kid, at)
        learning.act(db, graded["id"], "independent", at)
        open_item = learning.practice(db, kid, at)
        validate_relations(db)
        db.execute("ALTER TABLE messages DROP COLUMN split_version")
        db.execute("PRAGMA user_version=14")
    return db_path, original, fork, open_item


@pytest.mark.parametrize("words", CASES)
@pytest.mark.parametrize("disabled", [False, True])
def test_upgrade_preserves_scores_and_invalidates_old_cards(tmp_path, words, disabled):
    with run(tmp_path / "correction.sqlite") as session:
        storage, original, fork, attempt = _legacy_fork(session, words)
        if disabled:
            with storage.session(write=True) as db:
                devices.patch_scope(db, session.sid, ScopePatch(enabled=False), session.clock[0])
        storage.initialize()
        if disabled:
            with storage.session(write=True) as db:
                assert not val(db, "SELECT 1 FROM active_versions")
                assert val(db, "SELECT count(*) FROM versions") == 2
                assert val(db, "SELECT active_id FROM knowledge WHERE id=?", (fork,))
                devices.patch_scope(db, session.sid, ScopePatch(enabled=True), session.clock[0])
        current, count = _frozen(session, 1)
        assert current["knowledge_id"] == original["knowledge_id"] and count == 3
        assert (
            session.client.post(
                "/api/review/" + attempt["id"],
                json={"action": "independent", "version": attempt["version"]},
            ).status_code
            == 409
        )
        for _ in range(2):
            storage.initialize()
            _rebuild(session)
            assert _frozen(session, 1) == (current, count)
            with storage.session() as db:
                assert val(db, "SELECT active_id FROM knowledge WHERE id=?", (fork,)) == ""
                assert val(
                    db, "SELECT count(*) FROM evidence WHERE version_id=?", (current["version_id"],)
                )
                assert rows(
                    db, "SELECT version_id,grade FROM review_attempts WHERE grade IS NOT NULL"
                ) == [{"version_id": original["version_id"], "grade": "independent"}]


def test_an_annotated_alternative_is_never_discarded(tmp_path):
    with run(tmp_path / "notes.sqlite") as session:
        storage, original, fork, _ = _legacy_fork(session, CASES[0], note="Check the rehearsal log.")
        storage.initialize()
        with storage.session() as db:
            validate_relations(db)
            entries = rows(db, "SELECT knowledge_id,status,eligible FROM active_versions")
            assert {r["knowledge_id"] for r in entries} == {fork, original["knowledge_id"]}
            assert all(r["status"] == "conflict" and not r["eligible"] for r in entries)
            assert (
                val(db, "SELECT note FROM knowledge WHERE id=?", (fork,)) == "Check the rehearsal log."
            )


@pytest.mark.parametrize("active", [True, False])
def test_unassigned_repeat_needs_a_scope_even_after_the_same_text_is_resubmitted(tmp_path, active):
    with run(tmp_path / "repeat.sqlite") as session:
        storage, reader, parent, child = _split(session, active=active)
        _, _, other = _claims(CASES[0])
        _send(session, reader, "another", other)
        _send(session, reader, "latest", [item | {"revision": 2} for item in other])
        _rebuild(session)
        with storage.session() as db:
            validate_relations(db)
            [current] = rows(
                db, "SELECT * FROM active_versions WHERE knowledge_id NOT IN (?,?)", (parent, child)
            )
            assert current["status"] == "review" and not current["eligible"]
        url = "/api/knowledge/" + current["knowledge_id"]
        data = {"version_id": current["version_id"], "status": "confirmed"}
        rejection = session.client.patch(url, json=data)
        assert rejection.status_code == 409 and rejection.json()["code"] == "different_scope_required"
        approved = ok(session.client.patch(url, json=data | {"scope": "Evening practice"}))
        assert approved["scope"] == "Evening practice" and approved["eligible"]


@pytest.mark.parametrize("discard", ["recap", "dawn"])
def test_losing_one_source_cannot_decide_which_scenario_the_others_describe(tmp_path, discard):
    with run(tmp_path / "thread.sqlite") as session:
        storage, reader, original, detached = _split(session, active=True, grade=True)
        _, _, other = _claims(CASES[0])
        for i, thread in enumerate(("recap", "dawn", "noon")):
            entries = [r | {"thread_id": thread, "sent_at": r["sent_at"] + i * 20} for r in other]
            _send(session, reader, thread, entries)
        with storage.session(write=True) as db:
            # A pre-split set of independent occurrences may share one pending attribution.
            linked = rows(
                db,
                """SELECT m.id,m.thread_id,p.knowledge_id,p.version_id FROM messages m
                JOIN parts p ON p.message_id=m.id WHERE m.thread_id<>'stage' ORDER BY m.sent_at""",
            )
            assert len(linked) == 3 and len({r["knowledge_id"] for r in linked}) == 3
            shared = linked[0]["knowledge_id"]
            for item in linked[1:]:
                update(db, "versions", item["version_id"], knowledge_id=shared, status="updated")
                db.execute("UPDATE parts SET knowledge_id=? WHERE message_id=?", (shared, item["id"]))
                db.execute("DELETE FROM knowledge WHERE id=?", (item["knowledge_id"],))
            validate_relations(db)
            mid = next(r["id"] for r in linked if r["thread_id"] == discard)
        target = {"id": mid, "kind": "thread"}
        preview = ok(session.client.post("/api/removal/preview", json=target))
        ok(
            session.client.post(
                "/api/removal", json=target | {"token": preview["token"], "exclude": True}
            )
        )
        session.drain()
        _rebuild(session)
        with storage.session() as db:
            validate_relations(db)
            assert {r[0] for r in db.execute("SELECT knowledge_id FROM active_versions")} == {
                original,
                detached,
                shared,
            }
            [current] = rows(db, "SELECT * FROM active_versions WHERE knowledge_id=?", (shared,))
            assert (
                current["ask_count"] == 2 and current["status"] == "review" and not current["eligible"]
            )
            assert val(db, "SELECT count(*) FROM review_attempts WHERE grade='independent'") == 1
        denial = session.client.patch(
            "/api/knowledge/" + shared,
            json={"version_id": current["version_id"], "status": "confirmed"},
        )
        assert denial.status_code == 409 and denial.json()["code"] == "different_scope_required"


def test_upgrade_does_not_scan_every_record_for_each_question(tmp_path):
    from test_learning import _add

    from shiwen import claim_upgrade
    from shiwen.db import Database

    store = Database(tmp_path / "small.db")
    store.initialize()
    with store.session(write=True) as db:

        def measure():
            count = 0

            def tick():
                nonlocal count
                count += 1
                return 0

            db.set_progress_handler(tick, 100)
            try:
                claim_upgrade.reconcile(db, 1_825_000_000)
            finally:
                db.set_progress_handler(None, 0)
            return count

        for i in range(96):
            _add(db, f"item-{i}")
        first = measure()
        for i in range(96, 384):
            _add(db, f"item-{i}")
        # Four times as many rows. Leave headroom for different SQLite planners.
        assert 0 < measure() < 8 * first
