"""Retroactive practice checks must preserve evidence, authority and scored attempts."""

from contextlib import closing

import pytest
from test_context_control import NOW, Branch

from shiwen import (
    backup,
    devices,
    knowledge,
    knowledge_exclusion,
    learning,
    library,
    practice_upgrade,
    prompt_context,
)
from shiwen.contracts import ScopePatch
from shiwen.db import Database, Problem, insert, one, rows, update, val
from shiwen.gateway import Gateway
from shiwen.worker import Pipeline

QUESTION = "How does retry jitter work?"
RIGHT = "Use a random delay of 30 seconds to spread retry traffic."
WRONG = "The kitchen oven is preheated before baking."


@pytest.fixture()
def store(tmp_path):
    storage = Database(tmp_path / "book.db")
    storage.initialize()
    return storage


def _legacy(s, answer=WRONG, *, scope=None, key="one", question=QUESTION):
    mid = s.add("q", question, 1, thread=key, scope=scope)
    s.add("a", answer, 2, parent="q", thread=key, scope=scope)
    s.process(mid)
    kid, vid = s.db.execute(
        "SELECT knowledge_id,version_id FROM parts WHERE message_id=?", (mid,)
    ).fetchone()
    update(s.db, "versions", vid, status="pending", reviewable=1)
    assert _eligible(s.db, vid)
    return kid, vid


def _eligible(db, vid):
    return val(db, "SELECT eligible FROM visible_versions WHERE version_id=?", (vid,))


def _pending(db):
    return val(db, "SELECT count(*) FROM practice_checks")


def _score(db, kid):
    attempt = learning.practice(db, kid, NOW)
    return learning.act(db, attempt["id"], "independent", NOW + 1)["id"]


def _worker(store):
    return Pipeline(store, Gateway(store.connect), lambda: NOW + 10)


SETUP = "The tray contains three identical cups."
TARGET = "Can you derive the total water volume of the identical cups?"
VOLUME = "The total water volume equals the volume per cup multiplied by the number of cups."


def _omit_setup(db, vid, reviewable=True):
    """An early extraction quoted the literal question but missed its preceding sentence."""
    original = knowledge.Candidate.model_validate_json(
        val(db, "SELECT candidate FROM versions WHERE id=?", (vid,))
    )
    assert SETUP in original.conditions
    prior = original.model_copy(
        update={
            "conditions": (),
            "evidence": tuple(e for e in original.evidence if e.usage != "condition"),
            "reviewable": reviewable,
            "status": "ready" if reviewable else "reference",
        }
    )
    update(db, "versions", vid, conditions="", candidate=prior.model_dump_json(), reviewable=reviewable)
    db.execute("DELETE FROM evidence WHERE version_id=? AND usage='condition'", (vid,))


def _old_prompt(s, *, omit=True, reviewable=True, status="confirmed"):
    kid, vid = _legacy(s, VOLUME, question=f"{SETUP} {TARGET}")
    db = s.db
    if omit:
        _omit_setup(db, vid, reviewable)
    if status != "pending":
        library.edit(db, kid, vid, {"status": status}, NOW)
    assert prompt_context.missing(db, vid) is omit
    return kid, vid


@pytest.mark.parametrize(
    "change",
    [
        {"answer": "Multiply by the number of cups."},
        {"scope": "Laboratory"},
        {"question": "1. " + TARGET},
    ],
)
def test_only_rewriting_the_question_can_release_a_missing_premise(store, change):
    with store.session(write=True) as db:
        kid, old = _old_prompt(Branch(db))
        practice_upgrade.stage(db)
        assert practice_upgrade.step(db, NOW)
        library.edit(db, kid, old, change, NOW + 1)
        current = val(db, "SELECT active_id FROM knowledge WHERE id=?", (kid,))
        assert current != old and not _eligible(db, current)
        assert val(db, "SELECT manual FROM versions WHERE id=?", (current,))
        assert prompt_context.missing(db, current)
        for _ in range(2):
            assert practice_upgrade.step(db, NOW + 2)
            assert not practice_upgrade.count(db) and not _eligible(db, current)
            # A portable archive keeps content and decisions, without the local queue.
            db.execute("DELETE FROM practice_checks")
            practice_upgrade.stage(db)
        assert not learning.daily(db, NOW + 3)


@pytest.mark.parametrize("action", ["accept", "split"])
def test_inactive_choice_cannot_reintroduce_old_missing_premise(store, action):
    with store.session(write=True) as db:
        s = Branch(db)
        mid = s.add("q", f"{SETUP} {TARGET}", 1)
        s.add("a", VOLUME, 2, parent="q")
        s.add("b", "Correction: multiply the individual volume by three.", 3, parent="q")
        s.process(mid)
        kid, active = db.execute("SELECT id,active_id FROM knowledge").fetchone()
        [other] = db.execute(
            "SELECT id FROM versions WHERE status='conflict' AND id<>?", (active,)
        ).fetchone()
        for vid in (active, other):
            _omit_setup(db, vid)
        practice_upgrade.stage(db)
        assert _pending(db) == 2 and practice_upgrade.count(db) == 1
        assert practice_upgrade.step(db, NOW + 1)
        assert not practice_upgrade.count(db)
        owner = library.resolve(db, kid, active, other, action, "Measurements", NOW + 2)
        current = val(db, "SELECT active_id FROM knowledge WHERE id=?", (owner,))
        assert prompt_context.missing(db, current) and not _eligible(db, current)
        while practice_upgrade.step(db, NOW + 3):
            pass
        assert not _eligible(db, current) and not learning.daily(db, NOW + 4)
        assert val(db, "SELECT status FROM versions WHERE id=?", (current,)) == "confirmed"


@pytest.mark.parametrize("reviewable", [True, False])
def test_confirmed_missing_prompt_preserves_history_but_not_practice(store, reviewable):
    with store.session(write=True) as db:
        branch = Branch(db)
        kid, vid = _old_prompt(branch, reviewable=reviewable)
        saved = _score(db, kid)
        offered = learning.practice(db, kid, NOW + 2)["id"]
        db.execute("ALTER TABLE messages DROP COLUMN split_version")
        db.execute("PRAGMA user_version=14")
    for _ in range(2):
        store.initialize(create=False)
        with store.session(write=True) as db:
            assert not practice_upgrade.count(db)
            assert val(db, "SELECT waiting FROM practice_checks WHERE version_id=?", (vid,)) == 1
            assert not val(db, "SELECT eligible FROM delivery_versions WHERE version_id=?", (vid,))
            assert val(db, "SELECT invalidated_at FROM review_attempts WHERE id=?", (offered,))
            assert val(db, "SELECT grade FROM review_attempts WHERE id=?", (saved,)) == "independent"
            assert not val(db, "SELECT invalidated_at FROM review_attempts WHERE id=?", (saved,))
            assert val(db, "SELECT count(*) FROM review_changes") == 1
            assert val(db, "SELECT status FROM versions WHERE id=?", (vid,)) == "confirmed"
            assert not val(db, "SELECT manual FROM versions WHERE id=?", (vid,))
            library.edit(db, kid, vid, {"status": "confirmed"}, NOW + 3)
            assert not _eligible(db, vid)
            assert practice_upgrade.step(db, NOW + 4)
            assert not practice_upgrade.step(db, NOW + 4)
            assert not _eligible(db, vid) and not learning.daily(db, NOW + 10 * 86400)
            for scope_ids in (None, [branch.sid]):
                with pytest.raises(Problem, match="review_unavailable"):
                    learning.practice(db, kid, NOW + 5, scope_ids=scope_ids)
    with store.session(write=True) as db:
        text = "How much water fits in three identical cups of equal capacity?"
        library.edit(db, kid, vid, {"question": text}, NOW + 6)
        current = val(db, "SELECT active_id FROM knowledge WHERE id=?", (kid,))
        assert current != vid and _eligible(db, current)
        practice_upgrade.stage(db)
        assert practice_upgrade.step(db, NOW + 7)
        assert not practice_upgrade.count(db)
        assert learning.practice(db, kid, NOW + 7)["prompt"] == text
        assert val(db, "SELECT version_id FROM review_attempts WHERE id=?", (saved,)) == vid


@pytest.mark.parametrize("status", ["pending", "review", "confirmed"])
def test_late_confirmation_cannot_bypass_a_prefix_check(store, status):
    with store.session(write=True) as db:
        kid, vid = _old_prompt(Branch(db), status=status)
        practice_upgrade.stage(db)
        assert not _eligible(db, vid)
        library.edit(db, kid, vid, {"status": "confirmed"}, NOW + 1)
        assert not _eligible(db, vid)
        assert practice_upgrade.step(db, NOW + 2)
        assert not practice_upgrade.count(db) and not _eligible(db, vid)
        assert not learning.daily(db, NOW + 3)


@pytest.mark.parametrize("omit", [False, True])
def test_restored_confirmation_checks_premises_only_on_reauthorization(
    store, tmp_path, monkeypatch, omit
):
    with store.session(write=True) as db:
        branch = Branch(db)
        kid, vid = _old_prompt(branch, omit=omit)
    archive = tmp_path / "questions.swb"
    phrase = "test isolated premise restoration"
    seen = []
    check = prompt_context.missing

    def observe(db, version):
        seen.append(version)
        return check(db, version)

    monkeypatch.setattr(prompt_context, "missing", observe)
    restored = Database(tmp_path / "restored.db")
    restored.initialize()
    with closing(store.connect()) as source, closing(restored.connect()) as dest:
        backup.create_backup(source, archive, phrase, now=NOW + 1)
        backup.restore_backup(dest, archive, phrase, now=NOW + 2)
    with restored.session(write=True) as db:
        assert not practice_upgrade.step(db, NOW + 3)
        assert not seen
        devices.patch_scope(db, branch.sid, ScopePatch(enabled=True), NOW + 4)
        assert seen == [vid]
        assert bool(_eligible(db, vid)) is not omit
        assert not practice_upgrade.count(db)
        if not omit:
            assert "three identical cups" in learning.practice(db, kid, NOW + 5)["prompt"]
        else:
            assert not learning.daily(db, NOW + 5)


def test_migration_withdraws_only_unscored_mismatch(store):
    with store.session(write=True) as db:
        branch = Branch(db)
        bad, vid = _legacy(branch)
        good, valid = _legacy(branch, RIGHT, scope=branch.other)
        saved = _score(db, bad)
        offered = learning.practice(db, bad, NOW + 2)["id"]
        other = learning.practice(db, good, NOW + 2)["id"]
        old = one(db, "SELECT candidate,answer,anchor_id FROM versions WHERE id=?", (vid,))
        proofs = rows(db, "SELECT * FROM evidence WHERE version_id=? ORDER BY revision_id", (vid,))
        db.execute("ALTER TABLE messages DROP COLUMN split_version")
        db.execute("PRAGMA user_version=14")
    for _ in range(2):
        store.initialize(create=False)
        with store.session(write=True) as db:
            while practice_upgrade.step(db, NOW + 3):
                pass
            assert not _pending(db)
            assert not _eligible(db, vid) and _eligible(db, valid)
            assert one(db, "SELECT candidate,answer,anchor_id FROM versions WHERE id=?", (vid,)) == old
            assert (
                rows(db, "SELECT * FROM evidence WHERE version_id=? ORDER BY revision_id", (vid,))
                == proofs
            )
            assert val(db, "SELECT status FROM versions WHERE id=?", (vid,)) == "review"
            assert val(db, "SELECT invalidated_at FROM review_attempts WHERE id=?", (offered,))
            assert not val(db, "SELECT invalidated_at FROM review_attempts WHERE id=?", (saved,))
            assert val(db, "SELECT grade FROM review_attempts WHERE id=?", (saved,)) == "independent"
            assert val(db, "SELECT count(*) FROM review_changes") == 1
            assert learning.practice(db, good, NOW + 4)["id"] == other
            with pytest.raises(Problem, match="review_unavailable"):
                learning.practice(db, bad, NOW + 4)
            assert val(db, "PRAGMA integrity_check") == "ok"
            assert not rows(db, "PRAGMA foreign_key_check")


def test_queue_excludes_closed_sources_and_respects_human_confirmation(store, monkeypatch):
    seen = []
    real = practice_upgrade.allowed_for_practice

    def guard(q, a, kind, *, conditions, exceptions):
        seen.append(a)
        return real(q, a, kind, conditions=conditions, exceptions=exceptions)

    monkeypatch.setattr(practice_upgrade, "allowed_for_practice", guard)
    with store.session(write=True) as db:
        branch = Branch(db)
        bad, vid = _legacy(branch)
        good, valid = _legacy(branch, RIGHT, scope=branch.other)
        devices.patch_scope(db, branch.sid, ScopePatch(enabled=False), NOW + 1)
        practice_upgrade.stage(db)
        practice_upgrade.stage(db)
        assert _pending(db) == 2 and not _eligible(db, valid)
        with pytest.raises(Problem, match="review_unavailable"):
            learning.practice(db, good, NOW + 2)
        library.edit(db, good, valid, {"status": "confirmed"}, NOW + 3)
        assert _eligible(db, valid)
        assert practice_upgrade.step(db, NOW + 4)
        assert not practice_upgrade.step(db, NOW + 5)
        assert _pending(db) == 1 and not seen
        devices.patch_scope(db, branch.sid, ScopePatch(enabled=True), NOW + 6)
        assert seen == [WRONG] and _pending(db) == 0
        assert not _eligible(db, vid) and _eligible(db, valid)
        library.edit(db, bad, vid, {"status": "confirmed"}, NOW + 7)
        practice_upgrade.stage(db)
        assert not _pending(db) and _eligible(db, vid)
        assert not val(db, "SELECT count(*) FROM jobs WHERE kind='model'")


def test_hidden_until_exclusion_lifted_and_transaction_retries(store, monkeypatch):
    with store.session(write=True) as db:
        branch = Branch(db)
        _, vid = _legacy(branch)
        practice_upgrade.stage(db)
        insert(
            db,
            "exclusions",
            id="hidden",
            scope_id=branch.sid,
            knowledge_key=f"mirror-version:{vid}:mask",
        )
        assert practice_upgrade.step(db, NOW + 1)
        assert not practice_upgrade.step(db, NOW + 1)
        assert _pending(db) == 1 and not practice_upgrade.count(db)
        knowledge_exclusion.release(db, branch.sid, "mask")
        assert practice_upgrade.count(db) == 1 and not _eligible(db, vid)

    def fail(*args):
        raise RuntimeError("index unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(practice_upgrade.projection, "index_version", fail)
        with pytest.raises(RuntimeError, match="index unavailable"), store.session(write=True) as db:
            practice_upgrade.step(db, NOW + 2)
    with store.session(write=True) as db:
        assert _pending(db) == 1 and not _eligible(db, vid)
        assert val(db, "SELECT status FROM versions WHERE id=?", (vid,)) == "pending"
        assert practice_upgrade.step(db, NOW + 3)
        assert not _pending(db) and not _eligible(db, vid)


def test_restart_resumes_bounded_pages_without_repeating_model_jobs(store, monkeypatch):
    with store.session(write=True) as db:
        branch = Branch(db)
        _, good = _legacy(branch, RIGHT)
        _, bad = _legacy(branch, scope=branch.other)
        db.execute("DELETE FROM jobs")
        db.execute("ALTER TABLE messages DROP COLUMN split_version")
        db.execute("PRAGMA user_version=14")
    monkeypatch.setattr(practice_upgrade, "_PAGE", 1)
    store.initialize(create=False)
    with store.session() as db:
        assert _pending(db) == 1
        assert (
            val(db, "SELECT eligible FROM visible_versions JOIN practice_checks USING(version_id)") == 0
        )
    store.initialize(create=False)
    pipeline = _worker(store)
    assert pipeline.run_one()
    pipeline.drain()
    assert not pipeline.run_one()
    with store.session() as db:
        assert not _pending(db) and _eligible(db, good) and not _eligible(db, bad)
        assert not val(db, "SELECT count(*) FROM jobs")


def test_backup_in_the_middle_rechecks_only_after_explicit_reopening(store, tmp_path):
    with store.session(write=True) as db:
        branch = Branch(db)
        bad, vid = _legacy(branch)
        _, valid = _legacy(branch, RIGHT, scope=branch.other)
        saved = _score(db, bad)
        practice_upgrade.stage(db)
        assert practice_upgrade.step(db, NOW + 2, branch.other)
        assert _pending(db) == 1
    archive = tmp_path / "sample.swb"
    phrase = "an isolated test archive"
    with closing(store.connect()) as db:
        backup.create_backup(db, archive, phrase, now=NOW + 3)
    restored = Database(tmp_path / "restored.db")
    restored.initialize()
    with closing(restored.connect()) as db:
        backup.restore_backup(db, archive, phrase, now=NOW + 4)
    with restored.session(write=True) as db:
        assert not val(db, "SELECT count(*) FROM scopes WHERE enabled")
        assert _pending(db) == 2 and not practice_upgrade.step(db, NOW + 5)
        devices.patch_scope(db, branch.sid, ScopePatch(enabled=True), NOW + 6)
        assert not _eligible(db, vid) and _pending(db) == 1
        assert val(db, "SELECT grade FROM review_attempts WHERE id=?", (saved,)) == "independent"
        devices.patch_scope(db, branch.other, ScopePatch(enabled=True), NOW + 7)
        assert _eligible(db, valid) and not _pending(db)
        assert not val(db, "SELECT count(*) FROM jobs WHERE kind='model'")


@pytest.mark.parametrize(
    "hold", [None, "pinned", "manual", "model", "uncertain", "review", "conflict", "annotation"]
)
def test_rule_replay_rechecks_exact_unpinned_reference_only(store, hold):
    with store.session(write=True) as db:
        branch = Branch(db)
        mid = branch.add("q", "为什么要套护套？", 1)
        branch.add("a", "减少磨损。", 2, parent="q")
        result, _ = branch.process(mid)
        [ready] = result.parts
        assert ready.status == "ready" and ready.reviewable
        kid, vid = db.execute(
            "SELECT knowledge_id,version_id FROM parts WHERE message_id=?", (mid,)
        ).fetchone()
        legacy = ready.model_copy(
            update={
                "reviewable": False,
                "status": "uncertain" if hold == "uncertain" else "reference",
                "hint": "",
                "origin": "model" if hold == "model" else "rules",
                "reason": "Earlier annotation." if hold == "annotation" else ready.reason,
            }
        )
        update(
            db,
            "versions",
            vid,
            reviewable=0,
            manual=int(hold == "manual"),
            status=hold if hold in {"review", "conflict"} else "pending",
            hint="",
            candidate=legacy.model_dump_json(),
        )
        if hold == "pinned":
            update(db, "knowledge", kid, pinned=1)
        practice_upgrade.stage(db)
        assert not _pending(db) and not _eligible(db, vid)
        for _ in range(2):
            branch.process(mid)
            assert not _pending(db) and bool(_eligible(db, vid)) is (hold is None)
            assert val(db, "SELECT count(*) FROM versions") == 1
            assert val(db, "SELECT count(*) FROM review_changes") == 0
        if hold is None:
            assert (
                val(db, "SELECT candidate FROM versions WHERE id=?", (vid,)) == ready.model_dump_json()
            )
            attempt = learning.practice(db, kid, NOW + 1)
            assert learning.act(db, attempt["id"], "reveal", NOW + 2)["answer"] == ready.answer


def test_visible_queue_progress_on_read_routes_and_no_early_exercise(tmp_path):
    import test_end_to_end as demo

    with demo.run(tmp_path / "work.db") as s:
        device = s.device("Desk", "sync")
        turns = demo.messages("class")
        turns[0]["text"], turns[1]["text"] = QUESTION, RIGHT
        demo.ok(s.post(device, "ingest", **s.batch("a", turns)))
        s.drain()
        book = s.client.app.state.service.database
        with book.session(write=True) as db:
            practice_upgrade.stage(db)
        for path in ("settings", "today"):
            view = demo.ok(s.client.get(f"/api/{path}"))
            assert view["practice_checks"] == 1 and not view.get("reviews")
        s.drain()
        for path in ("settings", "today"):
            view = demo.ok(s.client.get(f"/api/{path}"))
            assert view["practice_checks"] == 0
            if path == "today":
                assert len(view["reviews"]) == 1
        with book.session(write=True) as db:
            practice_upgrade.stage(db)
            devices.patch_scope(db, s.sid, ScopePatch(enabled=False), s.clock[0])
            assert _pending(db) == 1
        for path in ("settings", "today"):
            assert not demo.ok(s.client.get(f"/api/{path}"))["practice_checks"]


def test_upgrade_preserves_inflight_identifiers_from_earlier_queue(store):
    with store.session(write=True) as db:
        branch = Branch(db)
        _, vid = _legacy(branch, RIGHT)
        practice_upgrade.stage(db)
        db.execute("DROP INDEX practice_by_scope")
        db.execute("ALTER TABLE practice_checks DROP COLUMN waiting")
        db.execute("CREATE INDEX practice_by_scope ON practice_checks(scope_id,version_id)")
    store.initialize(create=False)
    with store.session(write=True) as db:
        assert practice_upgrade.count(db) == 1 and not _eligible(db, vid)
        assert practice_upgrade.step(db, NOW)
        assert _eligible(db, vid) and not _pending(db)


@pytest.mark.parametrize(
    "mode", ["manual", "confirmed", "conflict", "historical", "pending_update", "incomplete"]
)
def test_caution_is_current_read_only_advice_and_never_changes_evidence(store, mode):
    from shiwen import catalog

    with store.session(write=True) as db:
        s = Branch(db)
        mid = s.add("q", QUESTION, 1)
        aid = s.add("a", WRONG, 2, parent="q")
        s.process(mid)
        kid, vid = db.execute(
            "SELECT knowledge_id,version_id FROM parts WHERE message_id=?", (mid,)
        ).fetchone()
        prior = one(db, "SELECT candidate,answer,reason FROM versions WHERE id=?", (vid,))
        before = catalog.knowledge(db, kid, NOW)
        assert before["answer_caution"] in ("unlinked", "object")
        assert before["answer"] == WRONG and not before["eligible"]
        assert "answer_caution" not in catalog.knowledge(db, kid, NOW, detail=False)
        assert all("answer_caution" not in v for v in before["versions"])
        assert one(db, "SELECT candidate,answer,reason FROM versions WHERE id=?", (vid,)) == prior
        if mode == "manual":
            library.edit(db, kid, vid, {"answer": WRONG + " Check notes.", "status": "review"}, NOW)
        elif mode == "historical":
            s.add("a", RIGHT, 2, parent="q", revision=2)
            update(db, "messages", mid, dirty=0, status="ok")
        elif mode == "pending_update":
            update(db, "messages", mid, dirty=1)
        elif mode == "incomplete":
            db.execute("UPDATE revisions SET complete=0 WHERE message_id=?", (aid,))
        else:
            update(db, "versions", vid, status=mode)
        after = catalog.knowledge(db, kid, NOW + 1)
        assert after["answer_caution"] is None
        assert val(db, "SELECT count(*) FROM review_attempts") == 0


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("already_processed", [True, False])
def test_short_legacy_prompts_require_rewording_before_practice(store, version, already_processed):
    question = "When offline, how do I save my class notes?"
    answer = "Click the Save button on the notes page. Only when online."
    with store.session(write=True) as db:
        branch = Branch(db)
        mid = branch.add("q", question, 1)
        branch.add("a", answer, 2, parent="q")
        db.execute("UPDATE messages SET split_version=? WHERE id=?", (version, mid))
        branch.process(mid)
        ids = dict(db.execute("SELECT question,version_id FROM parts WHERE message_id=?", (mid,)))
        assert set(ids) == {"When offline", "how do I save my class notes?"}
        vid = ids["how do I save my class notes?"]
        kid = val(db, "SELECT knowledge_id FROM versions WHERE id=?", (vid,))
        if already_processed:
            # Recreate a library which accepted and graded the truncated prompt.
            db.execute("DELETE FROM practice_checks")
            db.execute("DROP VIEW practice_holds")
            db.execute("""CREATE VIEW practice_holds AS
                SELECT c.version_id FROM practice_checks c JOIN versions v ON v.id=c.version_id
                WHERE v.status='pending' OR EXISTS (
                    SELECT 1 FROM evidence e WHERE e.version_id=v.id
                    AND e.revision_id=v.anchor_id AND e.usage='question' AND e.start>0
                )""")
            db.execute("ALTER TABLE practice_checks DROP COLUMN check_prompt")
            db.execute("PRAGMA user_version=16")
            library.edit(db, kid, vid, {"status": "confirmed"}, NOW)
            saved = _score(db, kid)
            open_id = learning.practice(db, kid, NOW + 1)["id"]
    for _ in range(2):
        store.initialize(create=False)
        with store.session(write=True) as db:
            branch.db = db
            branch.process(mid)
            while practice_upgrade.step(db, NOW + 2):
                pass
            assert (
                dict(db.execute("SELECT question,version_id FROM parts WHERE message_id=?", (mid,)))
                == ids
            )
            for part in ids.values():
                assert prompt_context.missing(db, part)
                assert not _eligible(db, part)
                assert val(db, "SELECT check_prompt FROM practice_checks WHERE version_id=?", (part,))
            if already_processed:
                assert (
                    val(db, "SELECT grade FROM review_attempts WHERE id=?", (saved,)) == "independent"
                )
                assert val(db, "SELECT invalidated_at FROM review_attempts WHERE id=?", (open_id,))
                assert val(db, "SELECT status FROM versions WHERE id=?", (vid,)) == "confirmed"
            else:
                assert not val(db, "SELECT 1 FROM review_attempts")
    with store.session(write=True) as db:
        library.edit(db, kid, vid, {"answer": "Click Save on the notes page while online."}, NOW + 3)
        edited = val(db, "SELECT active_id FROM knowledge WHERE id=?", (kid,))
        assert edited != vid and prompt_context.missing(db, edited) and not _eligible(db, edited)
        library.edit(db, kid, edited, {"question": "When online, how do I save my notes?"}, NOW + 4)
        current = val(db, "SELECT active_id FROM knowledge WHERE id=?", (kid,))
        assert current != edited and not prompt_context.missing(db, current)
        assert _eligible(db, current)
        assert not val(db, "SELECT 1 FROM review_attempts WHERE version_id=?", (current,))


@pytest.mark.parametrize("valid", [False, True])
def test_short_condition_is_part_of_the_actual_exercise(store, valid):
    with store.session(write=True) as db:
        s = Branch(db)
        question = "When offline, how do I save my class notes?"
        reply = (
            "When offline, click the Save button on the notes page."
            if valid
            else "Click the Save button on the notes page. Only when online."
        )
        mid = s.add("q", question, 1)
        s.add("a", reply, 2, parent="q")
        s.process(mid)
        [(kid, vid, stored)] = db.execute(
            "SELECT knowledge_id,version_id,question FROM parts WHERE message_id=?", (mid,)
        ).fetchall()
        assert stored == question
        assert bool(_eligible(db, vid)) is valid
        if valid:
            item = learning.practice(db, kid, NOW)
            assert question in str(item)
        else:
            with pytest.raises(Problem, match="review_unavailable"):
                learning.practice(db, kid, NOW)
