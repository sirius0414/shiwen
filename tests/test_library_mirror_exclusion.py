"""A removed knowledge occurrence follows an exact mirrored source, including after recovery."""

from __future__ import annotations

import secrets
from contextlib import closing

import pytest
from test_governance import NOW, Workspace
from test_governance_restore import _patch

from shiwen import backup, devices, exclusions, learning, library, wiki, worker
from shiwen.contracts import Batch, Incoming, ScopePatch
from shiwen.db import Database, rows, uid, val
from shiwen.ingest import ingest

_PROMPT = "Why do fins help cool the lamp?"
_RESPONSE = "Fins increase the surface area exposed to the moving air."
_EDIT = "A finned brass casing puts more metal in contact with the airflow."


@pytest.fixture
def ws(tmp_path):
    service = Workspace(tmp_path / "scratch.db")
    with closing(service.client):
        yield service


def _deliver(ws, sid, **options):
    return ws.collect(
        sid=sid,
        question=options.pop("question", _PROMPT),
        answer=options.pop("answer", _RESPONSE),
        mirror=True,
        **options,
    )


def _remove(ws, kid):
    result = ws.remove(kid, ws.preview(kid, "knowledge"), kind="knowledge")
    assert result.is_success, result.text
    (receipt,) = result.json()["receipts"]
    return receipt["id"]


def _enable(ws, sid, enabled):
    _patch(ws, sid, enabled=enabled)
    ws.service.pipeline.drain()


def _rebuild(ws):
    assert ws.client.post("/api/rebuild", json={"kind": "knowledge"}).is_success
    ws.service.pipeline.drain()


@pytest.mark.parametrize("late", [False, True])
def test_new_and_resident_copies_respect_the_owner_but_other_messages_are_independent(ws, late):
    peer = ws.scope("work")
    _deliver(ws, ws.sid)
    if not late:
        _deliver(ws, peer)
    handle = _remove(ws, ws.entry())
    _enable(ws, ws.sid, False)
    if late:
        _deliver(ws, peer)
    _rebuild(ws)
    with ws.database.session() as db:
        assert val(db, "SELECT count(*) FROM visible_messages") == 2
        assert not val(db, "SELECT 1 FROM active_versions")
        assert [x["id"] for x in exclusions.list_visible(db)] == [handle]
    assert ws.client.delete("/api/exclusions/" + handle).status_code == 404
    _deliver(ws, peer, revision=2)
    _deliver(ws, peer, thread="independent", seq=2)
    _rebuild(ws)
    with ws.database.session() as db:
        (item,) = rows(db, "SELECT thread_id,answer,ask_count FROM active_versions")
        assert item == {"thread_id": "independent", "answer": _RESPONSE, "ask_count": 1}
        assert not val(
            db,
            "SELECT 1 FROM parts WHERE message_id=? AND knowledge_id IS NOT NULL",
            (ws.id(sid=peer),),
        )
    _enable(ws, ws.sid, True)
    assert ws.client.delete("/api/exclusions/" + handle).is_success
    _rebuild(ws)
    with ws.database.session() as db:
        assert {r[0] for r in db.execute("SELECT scope_id FROM active_versions")} == {peer, ws.sid}
        assert not val(db, "SELECT 1 FROM exclusions")


@pytest.mark.parametrize("revision", [1, 2])
def test_dormant_copy_keeps_manual_decisions_without_disclosing_them(ws, tmp_path, revision):
    peer = ws.scope("work")
    _deliver(ws, ws.sid)
    first = ws.entry()
    _enable(ws, ws.sid, False)
    _deliver(ws, peer)
    with ws.database.session(write=True) as db:
        ((kid, vid),) = db.execute("SELECT knowledge_id,version_id FROM active_versions")
        library.edit(db, kid, vid, {"answer": _EDIT, "note": "Check airflow"}, NOW)
        wiki.refresh(db, peer)
        assert _EDIT in str(wiki.project(db, NOW, "en"))
    attempt = ws.grade(kid)
    _enable(ws, peer, False)
    _enable(ws, ws.sid, True)
    handle = _remove(ws, first)
    with ws.database.session() as db:
        assert (
            val(db, "SELECT count(*) FROM exclusions WHERE knowledge_key GLOB 'mirror-version:*'") == 2
        )
        (rule,) = exclusions.list_visible(db)
        assert rule["id"] == handle
        hidden = val(db, "SELECT id FROM exclusions WHERE knowledge_key GLOB 'mirror-version:*'")
    assert ws.client.delete("/api/exclusions/" + hidden).status_code == 404
    _enable(ws, ws.sid, False)
    _enable(ws, peer, True)
    if revision > 1:
        _deliver(ws, peer, revision=revision)
    _rebuild(ws)
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM visible_versions")
        assert not val(db, "SELECT 1 FROM search_documents WHERE doc_type='version'")
        assert _EDIT not in str(wiki.project(db, NOW, "en"))
        assert val(db, "SELECT status FROM versions WHERE answer=?", (_EDIT,)) == "confirmed"
        assert val(db, "SELECT id FROM review_attempts WHERE grade='independent'") == attempt
    exported = ws.export()
    assert _EDIT not in str(exported) and "Check airflow" not in str(exported)
    assert not exported["reviews"]

    archive, password = tmp_path / "scratch.sw", secrets.token_urlsafe(32)
    with closing(ws.database.connect()) as db:
        backup.create_backup(db, archive, password, now=NOW)
    portable = Database(tmp_path / "destination.db")
    portable.initialize()
    with closing(portable.connect()) as db:
        backup.restore_backup(db, archive, password, now=NOW)
    with portable.session(write=True) as db:
        devices.patch_scope(db, peer, ScopePatch(enabled=True, paused=False), NOW)
        mid = ws.id(sid=peer)
        analysis, local = worker.reconcile(db, mid, worker.prepare(db, mid))
        library.apply(db, mid, analysis, NOW, local=local)
        assert not val(db, "SELECT 1 FROM visible_versions")
        assert [x["id"] for x in exclusions.list_visible(db)] == [handle]

    _enable(ws, ws.sid, True)
    assert ws.client.delete("/api/exclusions/" + handle).is_success
    _enable(ws, ws.sid, False)
    _rebuild(ws)
    with ws.database.session() as db:
        (item,) = rows(db, "SELECT knowledge_id,status,answer,ask_count FROM active_versions")
        assert item == {"knowledge_id": kid, "status": "confirmed", "answer": _EDIT, "ask_count": 1}
        assert val(db, "SELECT id FROM review_attempts WHERE grade='independent'") == attempt
        assert not val(db, "SELECT 1 FROM exclusions")
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert [review["id"] for review in ws.export()["reviews"]] == [attempt]


def test_distinct_receipts_in_a_shared_prompt_are_released_individually(ws):
    peer = ws.scope("work")
    q = "1. 为什么餐盘会变热？\n2. 为什么背面要垫软木？"
    a = "1. 热量从食物传导到餐盘。\n2. 软木可以隔热，保护桌面。"
    _deliver(ws, ws.sid, question=q, answer=a)
    _deliver(ws, peer, question=q, answer=a)
    with ws.database.session() as db:
        items = rows(db, "SELECT knowledge_id,answer FROM active_versions ORDER BY answer")
        assert len(items) == 2
    left, right = [_remove(ws, item["knowledge_id"]) for item in items]
    assert ws.client.delete("/api/exclusions/" + left).is_success
    _enable(ws, ws.sid, False)
    _rebuild(ws)
    with ws.database.session() as db:
        assert [x["id"] for x in exclusions.list_visible(db)] == [right]
        assert [r[0] for r in db.execute("SELECT answer FROM active_versions")] == [items[0]["answer"]]


def _deliver_pair(ws, sid, *, identify_correction=True, correction_revision=1):
    _deliver(
        ws,
        sid,
        question="How long does the fan run after shutdown?",
        answer="The fan runs for 50 seconds after shutdown.",
        drain=False,
    )
    with ws.database.session(write=True) as db:
        packet = Batch(
            batch_id=uid(),
            scope_id=sid,
            revision=val(db, "SELECT revision FROM scopes WHERE id=?", (sid,)),
            start=NOW - 1000,
            stop=NOW,
            status="success",
            messages=[
                Incoming(
                    thread_id="a",
                    role="assistant",
                    personal=True,
                    text="Correction: the fan runs for 80 seconds after shutdown.",
                    message_id="r2",
                    mirror_id="v2" if identify_correction else None,
                    revision=correction_revision,
                    sent_at=NOW - 32,
                    parent_id="q1",
                )
            ],
        )
        ingest(db, ws.devices[sid], packet, NOW)
    ws.service.pipeline.drain()


@pytest.mark.parametrize("remove_split", [True, False])
@pytest.mark.parametrize("dormant", [True, False])
def test_a_second_answer_to_the_same_prompt_can_be_excluded_alone(ws, remove_split, dormant):
    peer = ws.scope("work")
    _deliver_pair(ws, ws.sid)
    if dormant:
        _enable(ws, ws.sid, False)
    _deliver_pair(ws, peer)
    if dormant:
        _enable(ws, peer, False)
        _enable(ws, ws.sid, True)
    with ws.database.session(write=True) as db:
        ((original, active),) = db.execute(
            "SELECT knowledge_id,version_id FROM active_versions WHERE status='conflict'"
        )
        split = library.resolve(db, original, active, active, "split", "Bench", NOW)
        dropped, kept = (split, original) if remove_split else (original, split)
        expected = val(db, "SELECT answer FROM active_versions WHERE knowledge_id=?", (kept,))
    assert expected
    handle = _remove(ws, dropped)
    _rebuild(ws)
    with ws.database.session() as db:
        assert [r[0] for r in db.execute("SELECT knowledge_id FROM active_versions")] == [kept]
    _enable(ws, ws.sid, False)
    if dormant:
        _enable(ws, peer, True)
    _rebuild(ws)
    with ws.database.session() as db:
        assert {r[0] for r in db.execute("SELECT answer FROM visible_versions")} == {expected}
        assert [r[0] for r in db.execute("SELECT answer FROM active_versions")] == [expected]
        assert val(db, "SELECT status FROM active_versions") == "review"
        assert not val(db, "SELECT eligible FROM active_versions")
    _enable(ws, ws.sid, True)
    assert ws.client.delete("/api/exclusions/" + handle).is_success
    _enable(ws, ws.sid, False)
    _rebuild(ws)
    with ws.database.session() as db:
        assert val(db, "SELECT count(*) FROM active_versions") == 1
        assert (
            val(db, "SELECT count(DISTINCT answer) FROM visible_versions WHERE status='conflict'") == 2
        )


@pytest.mark.parametrize("after,older", [(False, False), (True, False), (True, True)])
def test_a_late_match_hides_index_and_open_attempt_in_the_same_transaction(ws, after, older):
    peer = ws.scope("work")
    _deliver(ws, ws.sid)
    first = ws.entry()
    if after:
        handle = _remove(ws, first)
    ws.collect(sid=peer, question=_PROMPT, answer=_RESPONSE, revision=2 if older else 1)
    if not after:
        handle = _remove(ws, first)
    _enable(ws, ws.sid, False)
    with ws.database.session(write=True) as db:
        kid = val(db, "SELECT knowledge_id FROM active_versions")
        assert kid
        attempt = learning.practice(db, kid, NOW)
        assert val(db, "SELECT count(*) FROM search_documents WHERE doc_type='version'") == 1
    _deliver(ws, peer, drain=False)
    with ws.database.session() as db:
        assert val(db, "SELECT count(*) FROM visible_messages") == 2
        assert not val(db, "SELECT 1 FROM visible_versions")
        assert not val(db, "SELECT 1 FROM search_documents WHERE doc_type='version'")
        assert val(db, "SELECT invalidated_at FROM review_attempts WHERE id=?", (attempt["id"],)) == NOW
    _deliver(ws, peer)
    _rebuild(ws)
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM active_versions")
        assert (
            val(db, "SELECT count(*) FROM exclusions WHERE knowledge_key GLOB 'mirror-version:*'") == 1
        )
    _enable(ws, ws.sid, True)
    assert ws.client.delete("/api/exclusions/" + handle).is_success
    _rebuild(ws)
    with ws.database.session() as db:
        assert val(db, "SELECT count(*) FROM active_versions") == 1
        assert not val(db, "SELECT 1 FROM exclusions")


@pytest.mark.parametrize("independent_first", [True, False])
def test_late_match_does_not_suppress_a_previously_merged_independent_question(ws, independent_first):
    peer = ws.scope("work")
    _deliver(ws, ws.sid)
    handle = _remove(ws, ws.entry())
    _enable(ws, ws.sid, False)
    if independent_first:
        _deliver(ws, peer, thread="unrelated", seq=2)
    ws.collect(sid=peer, question=_PROMPT, answer=_RESPONSE)
    if not independent_first:
        _deliver(ws, peer, thread="unrelated", seq=2)
    with ws.database.session() as db:
        assert [r[0] for r in db.execute("SELECT ask_count FROM active_versions")] == [2]
        initial = val(db, "SELECT version_id FROM active_versions")
    _deliver(ws, peer)
    for rebuilt in (False, True):
        if rebuilt:
            _rebuild(ws)
        with ws.database.session() as db:
            assert val(db, "SELECT status FROM versions WHERE id=?", (initial,)) == "pending"
            assert [
                (r[0], r[1]) for r in db.execute("SELECT thread_id,ask_count FROM active_versions")
            ] == [("unrelated", 1)]
            assert [
                r[0]
                for r in db.execute("""SELECT m.thread_id FROM visible_messages m JOIN parts p ON p.message_id=m.id
                    JOIN active_versions a ON a.knowledge_id=p.knowledge_id""")
            ] == ["unrelated"]
    _enable(ws, ws.sid, True)
    assert ws.client.delete("/api/exclusions/" + handle).is_success
    _rebuild(ws)
    with ws.database.session() as db:
        assert {r[0] for r in db.execute("SELECT scope_id FROM active_versions")} == {ws.sid, peer}


@pytest.mark.parametrize("late_owner", [False, True])
def test_legacy_records_and_late_owner_match_only_a_proven_two_message_source(ws, late_owner):
    peer = ws.scope("work")
    if late_owner:
        ws.collect(question=_PROMPT, answer=_RESPONSE)
    else:
        _deliver(ws, ws.sid)
    _deliver(ws, peer)
    handle = _remove(ws, ws.entry())
    _rebuild(ws)
    if late_owner:
        with ws.database.session() as db:
            assert val(db, "SELECT scope_id FROM active_versions") == peer
        _deliver(ws, ws.sid)
    else:
        with closing(ws.database.connect()) as db:
            db.execute("DELETE FROM exclusions WHERE knowledge_key GLOB 'mirror-*'")
            db.execute("ALTER TABLE messages DROP COLUMN split_version")
            db.execute("PRAGMA user_version=12")
        ws.database.initialize()
    _enable(ws, ws.sid, False)
    _rebuild(ws)
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM active_versions")
        assert val(db, "SELECT count(*) FROM visible_messages") == 2
        assert val(db, "SELECT count(*) FROM exclusions WHERE knowledge_key GLOB 'mirror-entry:*'") == 1
    ws.collect("other", sid=peer, question=_PROMPT, answer=_RESPONSE)
    _rebuild(ws)
    with ws.database.session() as db:
        assert [tuple(r) for r in db.execute("SELECT thread_id,ask_count FROM active_versions")] == [
            ("other", 1)
        ]
    _enable(ws, ws.sid, True)
    assert ws.client.delete("/api/exclusions/" + handle).is_success
    _rebuild(ws)
    with ws.database.session() as db:
        assert {row[0] for row in db.execute("SELECT scope_id FROM active_versions")} == {ws.sid, peer}
        assert not val(db, "SELECT 1 FROM exclusions")


def test_restored_legacy_receipt_uses_authorized_evidence_without_reenabling_the_owner(ws, tmp_path):
    peer = ws.scope("work")
    _deliver(ws, ws.sid)
    _deliver(ws, peer)
    handle = _remove(ws, ws.entry())
    archive, password = tmp_path / "old.sw", secrets.token_urlsafe(32)
    with closing(ws.database.connect()) as db:
        db.execute("DELETE FROM exclusions WHERE knowledge_key GLOB 'mirror-*'")
        backup.create_backup(db, archive, password, now=NOW)
    restored = Database(tmp_path / "old.db")
    restored.initialize()
    with closing(restored.connect()) as db:
        backup.restore_backup(db, archive, password, now=NOW)
    with restored.session(write=True) as db:
        assert not val(db, "SELECT 1 FROM scopes WHERE enabled")
        assert not val(db, "SELECT 1 FROM exclusions WHERE knowledge_key GLOB 'mirror-entry:*'")
        devices.patch_scope(db, peer, ScopePatch(enabled=True, paused=False), NOW)
        assert not val(db, "SELECT enabled FROM scopes WHERE id=?", (ws.sid,))
        mid = ws.id(sid=peer)
        analysis, local = worker.reconcile(db, mid, worker.prepare(db, mid))
        library.apply(db, mid, analysis, NOW, local=local)
        assert not val(db, "SELECT 1 FROM active_versions")
        assert [x["id"] for x in exclusions.list_visible(db)] == [handle]


@pytest.mark.parametrize("owner_first", [False, True])
@pytest.mark.parametrize("age", [0, 300])
def test_old_receipt_without_origin_cannot_bind_an_independent_same_second_turn(ws, owner_first, age):
    peer = ws.scope("work")
    ws.collect(question=_PROMPT, answer=_RESPONSE)
    ws.clock += age
    handle = _remove(ws, ws.entry())
    with closing(ws.database.connect()) as db:
        db.execute("DELETE FROM exclusions WHERE knowledge_key GLOB 'mirror-*'")
        db.execute("ALTER TABLE messages DROP COLUMN split_version")
        db.execute("PRAGMA user_version=12")
    ws.database.initialize()
    if not owner_first:
        _deliver(ws, peer)
    _deliver(ws, ws.sid, thread="other")
    if owner_first:
        _deliver(ws, peer)
    _enable(ws, ws.sid, False)
    _rebuild(ws)
    with ws.database.session() as db:
        assert [tuple(r) for r in db.execute("SELECT scope_id,answer FROM visible_versions")] == [
            (peer, _RESPONSE)
        ]
        assert [r[0] for r in db.execute("SELECT id FROM exclusions")] == [handle]


@pytest.mark.parametrize("changed", ["question", "answer", "later", "other_same_second", "revision"])
def test_late_owner_requires_current_pair_and_receipt_chronology(ws, changed):
    peer = ws.scope("work")
    ws.collect(question=_PROMPT, answer=_RESPONSE)
    _remove(ws, ws.entry())
    _deliver(ws, peer)
    if changed in {"later", "other_same_second"}:
        if changed == "later":
            ws.clock += 10
        _deliver(ws, ws.sid, thread="new", now=NOW)
    else:
        _deliver(
            ws,
            ws.sid,
            question=_PROMPT if changed != "question" else "Why does a switch use a spring?",
            answer=_RESPONSE if changed != "answer" else "The sample has no cooling fins.",
            revision=2,
        )
    _enable(ws, ws.sid, False)
    _rebuild(ws)
    with ws.database.session() as db:
        assert [tuple(r) for r in db.execute("SELECT scope_id,answer FROM active_versions")] == [
            (peer, _RESPONSE)
        ]
        assert not val(db, "SELECT 1 FROM exclusions WHERE knowledge_key GLOB 'mirror-entry:*'")


@pytest.mark.parametrize("remove_split", [True, False])
@pytest.mark.parametrize("revision", [1, 2])
def test_owner_can_later_identify_a_single_split_reply(ws, remove_split, revision):
    peer = ws.scope("work")
    _deliver_pair(ws, ws.sid, identify_correction=False)
    _deliver_pair(ws, peer)
    with ws.database.session(write=True) as db:
        ((original, active),) = db.execute(
            "SELECT knowledge_id,version_id FROM active_versions WHERE status='conflict'"
        )
        chosen = val(
            db,
            "SELECT id FROM versions WHERE answer LIKE ?",
            ("%80 seconds%" if remove_split else "%50 seconds%",),
        )
        split = library.resolve(db, original, active, chosen, "split", "Second run", NOW)
        removed, kept = (split, original) if remove_split else (original, split)
        expected = val(db, "SELECT answer FROM active_versions WHERE knowledge_id=?", (kept,))
    handle = _remove(ws, removed)
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM exclusions WHERE knowledge_key GLOB 'mirror-entry:*'")
    _deliver_pair(ws, ws.sid, correction_revision=revision)
    _enable(ws, ws.sid, False)
    _rebuild(ws)
    with ws.database.session() as db:
        if revision == 1:
            assert [r[0] for r in db.execute("SELECT answer FROM active_versions")] == [expected]
            assert [r[0] for r in db.execute("SELECT answer FROM visible_versions")] == [expected]
            assert val(db, "SELECT 1 FROM exclusions WHERE knowledge_key GLOB 'mirror-entry:*'")
        else:
            assert not val(db, "SELECT 1 FROM exclusions WHERE knowledge_key GLOB 'mirror-entry:*'")
            assert val(db, "SELECT count(*) FROM visible_versions") == 2
        assert [x["id"] for x in exclusions.list_visible(db)] == [handle]
    _enable(ws, ws.sid, True)
    assert ws.client.delete("/api/exclusions/" + handle).is_success
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM exclusions")


def test_previous_identity_does_not_hide_a_replacement_question_with_equal_offsets(ws):
    peer = ws.scope("work")
    old_title = "Why does a lamp glow?"
    new_title = "Why does a pump fail?"
    assert len(old_title) == len(new_title)
    _deliver(ws, ws.sid, question=old_title, answer="Electric current heats the bulb filament.")
    original = ws.entry()
    _deliver(ws, peer, question=old_title, answer="Electric current heats the bulb filament.")
    _deliver(ws, peer, question=new_title, answer="Air in the intake can stop the pump.", revision=2)
    with ws.database.session() as db:
        assert {r[0] for r in db.execute("SELECT question FROM active_versions")} == {
            old_title,
            new_title,
        }
    _remove(ws, original)
    with ws.database.session() as db:
        assert [r[0] for r in db.execute("SELECT question FROM active_versions")] == [new_title]
    _rebuild(ws)
    with ws.database.session() as db:
        assert [r[0] for r in db.execute("SELECT question FROM active_versions")] == [new_title]


def test_old_owner_key_is_not_proof_of_a_new_question_while_the_copy_is_disabled(ws):
    peer = ws.scope("work")
    _deliver(
        ws, peer, question="Why does a lamp glow?", answer="Electric current heats the bulb filament."
    )
    _enable(ws, peer, False)
    _deliver(
        ws, ws.sid, question="Why does a lamp glow?", answer="Electric current heats the bulb filament."
    )
    _deliver(
        ws,
        ws.sid,
        question="Why does a pump fail?",
        answer="Air in the intake can stop the pump.",
        revision=2,
    )
    _remove(ws, ws.entry())
    _enable(ws, ws.sid, False)
    _enable(ws, peer, True)
    with ws.database.session() as db:
        assert [r[0] for r in db.execute("SELECT question FROM active_versions")] == [
            "Why does a lamp glow?"
        ]
    _rebuild(ws)
    with ws.database.session() as db:
        assert [r[0] for r in db.execute("SELECT question FROM active_versions")] == [
            "Why does a lamp glow?"
        ]


def test_undo_cannot_override_a_new_local_ruling_on_the_surviving_answer(ws):
    peer = ws.scope("work")
    _deliver_pair(ws, ws.sid)
    _enable(ws, ws.sid, False)
    _deliver_pair(ws, peer)
    _enable(ws, peer, False)
    _enable(ws, ws.sid, True)
    with ws.database.session(write=True) as db:
        ((original, active),) = db.execute("SELECT knowledge_id,version_id FROM active_versions")
        removed = library.resolve(db, original, active, active, "split", "Second run", NOW)
    handle = _remove(ws, removed)
    _enable(ws, ws.sid, False)
    _enable(ws, peer, True)
    _rebuild(ws)
    answer = "In this test enclosure the fan ran for fifty seconds."
    with ws.database.session(write=True) as db:
        ((kid, vid),) = db.execute(
            "SELECT knowledge_id,version_id FROM active_versions WHERE status='review'"
        )
        library.edit(db, kid, vid, {"answer": answer, "status": "confirmed"}, NOW)
        revision = val(db, "SELECT version_id FROM active_versions")
        assert val(db, "SELECT 1 FROM exclusions WHERE knowledge_key GLOB 'mirror-review:*'")
    attempt = ws.grade(kid)
    _enable(ws, ws.sid, True)
    assert ws.client.delete("/api/exclusions/" + handle).is_success
    _enable(ws, ws.sid, False)
    _rebuild(ws)
    with ws.database.session() as db:
        assert [
            tuple(r)
            for r in db.execute("SELECT knowledge_id,version_id,status,answer FROM active_versions")
        ] == [(kid, revision, "confirmed", answer)]
        assert val(db, "SELECT id FROM review_attempts WHERE grade='independent'") == attempt
        assert not val(db, "SELECT 1 FROM exclusions")
