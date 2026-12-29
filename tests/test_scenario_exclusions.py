"""An excluded occurrence must not migrate back to the knowledge it was split from."""

from __future__ import annotations

import re
import secrets
from contextlib import closing

import pytest
from test_governance import (
    _CORRECTED,
    _INITIAL,
    _PRIOR,
    ANSWER,
    QUESTION,
    Workspace,
    _correction,
    _split_pair,
)

from shiwen import backup, devices, exclusions, library, worker
from shiwen.contracts import Batch, Incoming, ScopePatch
from shiwen.db import Database, one, rows, uid, val
from shiwen.ingest import ingest


@pytest.fixture
def ws(tmp_path):
    sample = Workspace(tmp_path / "library.db")
    try:
        yield sample
    finally:
        sample.client.close()


def remove_split(ws, *, exclude=True):
    retained, split, grade, _ = _split_pair(ws)
    plan = ws.preview(split, "knowledge")
    assert ws.remove(split, plan, kind="knowledge", exclude=exclude).is_success
    return retained, grade


def rebuild(ws):
    assert ws.client.post("/api/rebuild", json={"kind": "knowledge"}).is_success
    ws.service.pipeline.drain()


def _source_rule(db):
    """One reversible rule and one opaque revision binding, never two user-facing receipts."""
    (receipt,) = exclusions.list_visible(db)
    rule = one(db, "SELECT * FROM exclusions WHERE id=?", (receipt["id"],))
    (source,) = rows(db, "SELECT * FROM exclusions WHERE id<>?", (receipt["id"],))
    assert source["scope_id"] == rule["scope_id"] == receipt["scope_id"]
    assert source["thread_id"] == rule["thread_id"] == ""
    assert re.fullmatch("mirror-origin:[0-9a-f]{64}:" + receipt["id"], source["knowledge_key"])
    return rule


@pytest.mark.parametrize("exclude", [True, False])
def test_later_revision_does_not_override_the_removal_choice(ws, exclude):
    kept, grade = remove_split(ws, exclude=exclude)
    rebuild(ws)
    for revision in (2, 3):
        ws.collect("b", revision=revision, now=ws.clock)
        for step in ("before", "after"):
            if step == "after":
                rebuild(ws)
            assert ws.entry() == kept
            assert ws.entry("b") == (None if exclude else kept)
            assert [r["id"] for r in ws.export()["reviews"]] == [grade]
            with ws.database.session() as db:
                assert val(db, "SELECT ask_count FROM active_versions") == (1 if exclude else 2)
                if exclude:
                    assert _source_rule(db)["scope_id"] == ws.sid
                else:
                    assert not val(db, "SELECT 1 FROM exclusions")
    if exclude:
        with ws.database.session() as db:
            marker = _source_rule(db)["id"]
        assert ws.client.delete("/api/exclusions/" + marker).is_success
        rebuild(ws)
        assert ws.entry("b") == kept
        with ws.database.session() as db:
            assert not val(db, "SELECT 1 FROM exclusions")


def test_shifted_question_does_not_exclude_its_neighbours_or_other_threads(ws):
    kept, _ = remove_split(ws)
    other = "What causes the tides on Earth?"
    ws.collect("b", revision=2, question=other + " " + QUESTION, now=ws.clock)
    ws.collect("c", question=QUESTION, now=ws.clock)
    rebuild(ws)
    assert ws.entry() == ws.entry("c") == kept
    with ws.database.session() as db:
        links = dict(
            db.execute("SELECT question,knowledge_id FROM parts WHERE message_id=?", (ws.id("b"),))
        )
        assert links[QUESTION] is None
        assert links[other] and links[other] != kept
    ws.collect("b", revision=3, question=QUESTION + " " + QUESTION, now=ws.clock)
    with ws.database.session() as db:
        # Only the first occurrence has an answer. The second is still a
        # distinct unanswered question and must not inherit that answer.
        first, second = rows(
            db,
            """SELECT p.knowledge_id,v.status,v.answer FROM parts p
                LEFT JOIN versions v ON v.id=p.version_id WHERE message_id=? ORDER BY p.rowid""",
            (ws.id("b"),),
        )
        assert first["knowledge_id"] is None
        assert second["knowledge_id"] and second["knowledge_id"] != kept
        assert second["status"] == "missing" and not second["answer"]


@pytest.mark.parametrize(
    ("text", "quote", "ordinal", "start"),
    [
        ("What? Why? What?", "What?", 1, 11),
        ("问？答。问？", "问？", 1, 4),
        ("abcabca", "abca", 1, -1),
        ("x?" * 250_000, "x?", 249_999, 499_998),
    ],
    ids=["separated", "unicode", "overlapping", "long"],
)
def test_shifted_occurrence_uses_code_points_and_non_overlapping_matches(text, quote, ordinal, start):
    assert exclusions._position(text, quote, ordinal) == start


def restored_copy(ws, tmp_path):
    archive = tmp_path / "portable.sw"
    phrase = secrets.token_urlsafe(32)
    with closing(ws.database.connect()) as db:
        saved = backup.create_backup(db, archive, phrase, now=ws.clock)
        assert saved["counts"]["exclusions"] == 2
        assert saved["counts"]["exclusion_receipts"] == 1
    destination = Database(tmp_path / "new.db")
    destination.initialize()
    with closing(destination.connect()) as db:
        backup.restore_backup(db, archive, phrase, now=ws.clock)
    with destination.session(write=True) as db:
        assert _source_rule(db)["scope_id"] == ws.sid
        devices.patch_scope(db, ws.sid, ScopePatch(enabled=True, paused=False), ws.clock)
    return destination


def test_older_span_marker_remains_effective_after_backup(ws, tmp_path):
    kept, grade = remove_split(ws)
    ws.collect("b", revision=2, now=ws.clock)
    with restored_copy(ws, tmp_path).session(write=True) as db:
        for thread in ("a", "b"):
            mid = ws.id(thread)
            packet = worker.prepare(db, mid)
            result, context = worker.reconcile(db, mid, packet)
            library.apply(db, mid, result, ws.clock, local=context)
            assert val(db, "SELECT knowledge_id FROM parts WHERE message_id=?", (mid,)) == (
                kept if thread == "a" else None
            )
        assert val(db, "SELECT ask_count FROM active_versions") == 1
        assert val(db, "SELECT id FROM review_attempts WHERE grade IS NOT NULL") == grade


def test_answer_marker_is_specific_to_one_source_and_question(ws):
    ws.collect()
    mid = ws.id()

    def marker():
        with ws.database.session() as db:
            message = one(db, "SELECT * FROM messages WHERE id=?", (mid,))
            packet = worker.prepare(db, mid)
            [candidate] = worker.reconcile(db, mid, packet)[0].parts
            key = exclusions.claim_marker(db, mid, candidate)
            assert key and key.startswith("claim:") and ANSWER not in key
            assert not exclusions.claim_marker(db, other_mid, candidate)
            return key, exclusions.excluded(db, message, candidate)

    ws.collect("other")
    other_mid = ws.id("other")
    key, blocked = marker()
    assert not blocked
    with ws.database.session(write=True) as db:
        db.execute("INSERT INTO exclusions VALUES('removed',?,'',?)", (ws.sid, key))
    ws.collect(revision=2)
    assert marker() == (key, True)
    assert ws.entry("other")
    ws.collect(revision=3, question="What causes a solar eclipse?")
    new_key, blocked = marker()
    assert key != new_key and not blocked


def collect_conflict(ws, same_turn: bool, revision: int) -> None:
    question = "How long should the cache entry stay valid?"
    first = "The cache expires after ten minutes."
    second = "Correction: the cache expires after one minute."
    ws.collect(question=question, answer=first, revision=revision, drain=not same_turn)
    if not same_turn:
        ws.collect("b", question=question, answer=second, revision=revision)
        return
    second_reply = Incoming(
        thread_id="a",
        personal=True,
        revision=revision,
        role="assistant",
        text=second,
        message_id="r2",
        sent_at=ws.clock - 30,
        parent_id="q1",
    )
    with ws.database.session(write=True) as db:
        packet = Batch(
            batch_id=uid(),
            scope_id=ws.sid,
            revision=val(db, "SELECT revision FROM scopes WHERE id=?", (ws.sid,)),
            start=ws.clock - 1000,
            stop=ws.clock,
            status="success",
            messages=[second_reply],
        )
        ingest(db, ws.devices[ws.sid], packet, ws.clock)
    ws.service.pipeline.drain()


def remove_conflict(ws, same_turn, remove_detached, choose_current):
    collect_conflict(ws, same_turn, 1)
    with ws.database.session(write=True) as db:
        ((original, active),) = db.execute(
            "SELECT knowledge_id,version_id FROM active_versions WHERE status='conflict'"
        )
        choice = (
            active
            if choose_current
            else val(db, "SELECT id FROM versions WHERE id<>? AND status='conflict'", (active,))
        )
        detached = library.resolve(db, original, active, choice, "split", "Offline", ws.clock)
    grade = ws.grade(detached)
    target = detached if remove_detached else original
    assert ws.remove(target, ws.preview(target, "knowledge"), kind="knowledge").is_success
    return (original, None) if remove_detached else (detached, grade)


@pytest.mark.parametrize("same_turn", [True, False])
@pytest.mark.parametrize("remove_detached", [True, False])
@pytest.mark.parametrize("choose_current", [True, False])
def test_only_the_surviving_answer_is_rebuilt(ws, same_turn, remove_detached, choose_current):
    kept, grade = remove_conflict(ws, same_turn, remove_detached, choose_current)

    def snapshot():
        with ws.database.session() as db:
            (entry,) = rows(
                db, "SELECT knowledge_id,answer,status,eligible,ask_count,scope FROM active_versions"
            )
            assert entry["knowledge_id"] == kept
            assert entry["ask_count"] == 1
            assert val(db, "SELECT count(*) FROM parts WHERE knowledge_id IS NOT NULL") == 1
            marker = _source_rule(db)
            assert marker["knowledge_key"].startswith("claim:") == (same_turn and remove_detached)
            assert val(db, "SELECT id FROM review_attempts WHERE grade IS NOT NULL") == grade
            return entry

    before = snapshot()
    assert before["status"] == ("pending" if remove_detached else "confirmed")
    rebuild(ws)
    assert snapshot() == before
    collect_conflict(ws, same_turn, 2)
    assert snapshot() == before
    rebuild(ws)
    assert snapshot() == before


def test_removed_answer_stays_excluded_after_restore(ws, tmp_path):
    kept, _ = remove_conflict(ws, same_turn=True, remove_detached=True, choose_current=False)
    collect_conflict(ws, True, 2)
    with ws.database.session() as db:
        expected = val(db, "SELECT answer FROM active_versions")
    with restored_copy(ws, tmp_path).session(write=True) as db:
        mid = ws.id()
        result, context = worker.reconcile(db, mid, worker.prepare(db, mid))
        library.apply(db, mid, result, ws.clock, local=context)
        (entry,) = rows(db, "SELECT knowledge_id,answer,status FROM active_versions")
        assert entry == {"knowledge_id": kept, "answer": expected, "status": "pending"}
        assert not val(db, "SELECT 1 FROM review_attempts WHERE grade IS NOT NULL")


@pytest.mark.parametrize("choose_amendment", [True, False])
@pytest.mark.parametrize("remove_detached", [True, False])
def test_a_replayed_user_correction_cannot_reopen_a_removed_scenario(
    ws, choose_amendment, remove_detached
):
    ws.collect(question=_INITIAL, answer=_PRIOR)
    original = ws.entry()
    mid = _correction(ws, ws.sid, "a")
    with ws.database.session(write=True) as db:
        active = val(db, "SELECT version_id FROM active_versions WHERE status='conflict'")
        choice = (
            active
            if choose_amendment
            else val(db, "SELECT id FROM versions WHERE id<>? AND status='conflict'", (active,))
        )
        split = library.resolve(db, original, active, choice, "split", "Offline", ws.clock)
    target, kept = (split, original) if remove_detached else (original, split)
    assert ws.remove(target, ws.preview(target, "knowledge"), kind="knowledge").is_success
    rebuild(ws)
    with ws.database.session(write=True) as db:
        packet = Batch(
            batch_id=uid(),
            scope_id=ws.sid,
            revision=val(db, "SELECT revision FROM scopes WHERE id=?", (ws.sid,)),
            start=ws.clock - 1000,
            stop=ws.clock,
            status="success",
            messages=[
                Incoming(
                    thread_id="a",
                    message_id="fix",
                    role="user",
                    personal=True,
                    sent_at=ws.clock - 25,
                    mirror_id="same-fix",
                    text=_CORRECTED,
                    revision=2,
                )
            ],
        )
        ingest(db, ws.devices[ws.sid], packet, ws.clock)
    ws.service.pipeline.drain()
    rebuild(ws)
    corrected = choose_amendment != remove_detached
    with ws.database.session() as db:
        assert val(db, "SELECT knowledge_id FROM parts WHERE message_id=?", (mid,)) == (
            kept if corrected else None
        )
        (entry,) = rows(db, "SELECT knowledge_id,answer,status,ask_count,eligible FROM active_versions")
        assert entry == {
            "knowledge_id": kept,
            "answer": _CORRECTED if corrected else _PRIOR,
            "status": "pending" if remove_detached else "confirmed",
            "ask_count": 1,
            "eligible": int(not corrected),
        }


@pytest.mark.parametrize("choose_current", [True, False])
@pytest.mark.parametrize("remove_detached", [True, False])
def test_removing_one_revision_preserves_only_the_selected_source(ws, choose_current, remove_detached):
    question = "How long should the cache entry stay valid?"
    first = "The cache expires after ten minutes."
    current = "Correction: the cache expires after one minute."
    ws.collect(question=question, answer=first)
    original = ws.entry()
    with ws.database.session(write=True) as db:
        prior = val(db, "SELECT version_id FROM active_versions")
        library.edit(db, original, prior, {"status": "confirmed"}, ws.clock)
    grade = ws.grade(original)
    ws.collect(question=question, answer=current, revision=2)
    with ws.database.session(write=True) as db:
        active = val(db, "SELECT version_id FROM active_versions WHERE status='conflict'")
        choice = active if choose_current else prior
        detached = library.resolve(db, original, active, choice, "split", "Offline", ws.clock)
    target = detached if remove_detached else original
    assert ws.remove(target, ws.preview(target, "knowledge"), kind="knowledge").is_success
    historical = choose_current == remove_detached
    for revision in (2, 3):
        ws.collect(question=question, answer=current, revision=revision)
        rebuild(ws)
        with ws.database.session() as db:
            (entry,) = rows(db, "SELECT answer,ask_count,status,eligible FROM active_versions")
            assert entry["ask_count"] == 1
            assert entry["answer"] == (first if historical else current)
            if historical:
                assert entry["status"] == "stale" and not entry["eligible"]
            else:
                assert entry["status"] == ("pending" if remove_detached else "confirmed")
            assert val(db, "SELECT id FROM review_attempts WHERE grade IS NOT NULL") == (
                grade if remove_detached else None
            )
