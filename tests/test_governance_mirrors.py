"""Reconcile strong copies without joining evidence or moving review history."""

from __future__ import annotations

from contextlib import closing
from itertools import permutations

import pytest
from test_governance import ANSWER, NOW, QUESTION, Workspace
from test_governance_restore import _gateway, _patch

from shiwen import backup
from shiwen.contracts import Batch, Incoming
from shiwen.db import SCHEMA_VERSION, Database, uid, val
from shiwen.ingest import ingest
from shiwen.worker import prepare


@pytest.fixture
def ws(tmp_path):
    library = Workspace(tmp_path / "sources.db")
    with closing(library.client):
        yield library


def _send(ws, sid, thread, roles, *, drain=True, **overrides):
    messages = []
    for role in roles:
        q = role == "q"
        item = Incoming(
            thread_id=thread,
            message_id=role,
            parent_id=None if q else "q",
            role="user" if q else "assistant",
            sent_at=NOW - (50 if q else 49),
            text=QUESTION if q else ANSWER,
            personal=True,
            mirror_id=role,
        )
        messages.append(item.model_copy(update=overrides))
    with ws.database.session(write=True) as db:
        batch = Batch(
            batch_id=uid(),
            scope_id=sid,
            revision=val(db, "SELECT revision FROM scopes WHERE id=?", (sid,)),
            start=NOW - 1000,
            stop=NOW,
            status="success",
            messages=messages,
        )
        result = ingest(db, ws.devices[sid], batch, NOW)
    if drain:
        ws.service.pipeline.drain()
    return result


def _assert_turn(ws, sid, thread):
    with ws.database.session() as db:
        assert [
            tuple(r)
            for r in db.execute(
                "SELECT thread_id,scope_id,role FROM visible_messages ORDER BY role DESC"
            )
        ] == [(thread, sid, "user"), (thread, sid, "assistant")]
        mid = val(db, "SELECT id FROM visible_messages WHERE role='user'")
        packet = prepare(db, mid)
        assert [part.text for part in packet.answers] == [ANSWER]
        assert [
            tuple(r)
            for r in db.execute("SELECT scope_id,thread_id,eligible,ask_count FROM active_versions")
        ] == [(sid, thread, 1, 1)]
        assert not val(
            db,
            """SELECT 1 FROM search_documents d WHERE d.doc_type='message'
                 AND NOT EXISTS(SELECT 1 FROM visible_messages m WHERE m.id=d.doc_id)""",
        )
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("order", list(permutations(["bq", "ba", "aa"])))
@pytest.mark.parametrize("same_scope", [False, True])
def test_same_question_and_answer_choose_one_complete_local_turn(ws, same_scope, order):
    peer = ws.sid if same_scope else ws.scope("work")
    _send(ws, ws.sid, "a", "q")
    for thread, role in order:
        _send(ws, ws.sid if thread == "a" else peer, thread, role)
    _assert_turn(ws, ws.sid, "a")


def test_reordering_does_not_borrow_or_repeat_a_model_grant(ws):
    peer = ws.scope("work")
    _send(ws, ws.sid, "a", "q")
    calls = _gateway(ws, peer)
    _patch(ws, ws.sid, allow_model=True)
    _send(ws, peer, "b", "a")
    with ws.database.session() as db:
        assert not prepare(db, ws.id()).answers
        assert not val(db, "SELECT eligible FROM active_versions")
    _send(ws, peer, "b", "q")
    _assert_turn(ws, peer, "b")
    _send(ws, ws.sid, "a", "a")
    _assert_turn(ws, ws.sid, "a")
    _patch(ws, ws.sid, enabled=False)
    ws.service.pipeline.drain()
    _assert_turn(ws, peer, "b")
    _patch(ws, ws.sid, enabled=True)
    ws.service.pipeline.drain()
    _assert_turn(ws, ws.sid, "a")
    assert calls == []


@pytest.mark.parametrize("decision", ["grade", "manual", "note", "important"])
def test_switch_keeps_the_copy_with_an_explicit_decision(ws, decision):
    peer = ws.scope("work")
    _send(ws, ws.sid, "a", "q")
    _send(ws, peer, "b", "qa")
    _assert_turn(ws, peer, "b")
    with ws.database.session() as db:
        kid = val(db, "SELECT knowledge_id FROM active_versions")
    if decision == "grade":
        ws.grade(kid)
    else:
        with ws.database.session(write=True) as db:
            if decision == "manual":
                db.execute(
                    """UPDATE messages SET manual='{"domain":"astronomy"}'
                           WHERE scope_id=? AND role='user'""",
                    (peer,),
                )
            elif decision == "note":
                db.execute("UPDATE knowledge SET note='check in June' WHERE id=?", (kid,))
            else:
                db.execute("UPDATE knowledge SET preference='important' WHERE id=?", (kid,))
    _send(ws, ws.sid, "a", "a")
    _assert_turn(ws, peer, "b")
    _patch(ws, peer, enabled=False)
    ws.service.pipeline.drain()
    _assert_turn(ws, ws.sid, "a")
    _patch(ws, peer, enabled=True)
    ws.service.pipeline.drain()
    _assert_turn(ws, peer, "b")
    with ws.database.session() as db:
        assert val(db, "SELECT knowledge_id FROM active_versions") == kid
        if decision == "grade":
            assert [
                tuple(r) for r in db.execute("SELECT scope_id,knowledge_id,grade FROM review_attempts")
            ] == [(peer, kid, "independent")]


def test_scope_date_changes_keep_delivery_inside_grants(ws):
    peer = ws.scope("work")
    _send(ws, ws.sid, "a", "qa")
    _send(ws, peer, "b", "qa")
    _patch(ws, ws.sid, first_at=NOW - 49)
    ws.service.pipeline.drain()
    _assert_turn(ws, peer, "b")
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM delivery_messages WHERE scope_id=?", (ws.sid,))
        assert not val(db, "SELECT 1 FROM delivery_versions WHERE scope_id=?", (ws.sid,))
    _patch(ws, ws.sid, first_at=NOW - 1000)
    ws.service.pipeline.drain()
    _assert_turn(ws, ws.sid, "a")


def test_old_library_reprojects_split_copies_and_backup_rebuilds_only_when_enabled(ws, tmp_path):
    peer = ws.scope("work")
    _send(ws, ws.sid, "a", "q")
    _send(ws, peer, "b", "qa")
    _send(ws, ws.sid, "a", "a")
    with closing(ws.database.connect()) as db:
        db.executescript("""
            DROP VIEW visible_messages;
            DROP TABLE mirror_owners;
            CREATE VIEW visible_messages AS
              SELECT m.* FROM permitted_messages m
                WHERE m.mirror_key IS NULL OR m.id=(
                    SELECT other.id FROM messages other WHERE other.mirror_key=m.mirror_key
                    ORDER BY other.rowid LIMIT 1);
            ALTER TABLE messages DROP COLUMN split_version;
            PRAGMA user_version=9;
        """)
        assert val(db, "SELECT count(DISTINCT scope_id) FROM visible_messages") == 2
    ws.database.initialize()
    ws.service.pipeline.drain()
    _assert_turn(ws, ws.sid, "a")
    output, phrase = tmp_path / "library.swb", uid()
    with closing(ws.database.connect()) as db:
        assert val(db, "PRAGMA user_version") == SCHEMA_VERSION
        assert val(db, "SELECT count(*) FROM mirror_owners") == 1
        metadata = backup.create_backup(db, output, phrase)
    restored = Database(tmp_path / "restored.db")
    restored.initialize()
    with closing(restored.connect()) as db:
        assert backup.restore_backup(db, output, phrase) == metadata
        assert not val(db, "SELECT 1 FROM mirror_owners")
        assert not val(db, "SELECT 1 FROM visible_messages")
        assert not val(db, "SELECT 1 FROM jobs")
    ws.database = restored
    _patch(ws, peer, enabled=True)
    _patch(ws, ws.sid, enabled=True)
    _assert_turn(ws, ws.sid, "a")
    with restored.session() as db:
        assert not val(db, "SELECT 1 FROM jobs WHERE kind<>'rules'")


def test_same_reply_on_unrelated_questions_does_not_make_a_missing_pair_complete(ws):
    peer, third = ws.scope("work"), ws.scope("codex")
    _send(ws, third, "unrelated", "q", text="What is solar declination?")
    _send(ws, third, "unrelated", "a")
    _send(ws, ws.sid, "a", "qa")
    _send(ws, peer, "b", "q")
    _send(ws, peer, "b", "a", mirror_id="independent")

    def entries():
        with ws.database.session() as db:
            return {
                tuple(r) for r in db.execute("SELECT thread_id,eligible,ask_count FROM active_versions")
            }

    assert entries() == {("unrelated", 1, 1), ("b", 1, 1)}
    _patch(ws, third, enabled=False)
    ws.service.pipeline.drain()
    assert entries() == {("a", 1, 1)}
    _patch(ws, third, enabled=True)
    ws.service.pipeline.drain()
    assert entries() == {("unrelated", 1, 1), ("b", 1, 1)}


def test_incomplete_answer_does_not_override_an_available_turn(ws):
    peer = ws.scope("work")
    _send(ws, ws.sid, "a", "q")
    _send(ws, ws.sid, "a", "a", complete=False)
    _send(ws, peer, "b", "qa")
    with ws.database.session() as db:
        assert [
            tuple(r) for r in db.execute("SELECT thread_id,eligible,ask_count FROM active_versions")
        ] == [("b", 1, 1)]
    _send(ws, ws.sid, "a", "a", complete=True)
    _assert_turn(ws, ws.sid, "a")


def test_same_text_without_strong_question_identity_keeps_separate_questions(ws):
    peer = ws.scope("work")
    _send(ws, ws.sid, "a", "q", mirror_id=None)
    _send(ws, peer, "b", "qa")
    _send(ws, ws.sid, "a", "a")
    with ws.database.session() as db:
        assert {
            tuple(r) for r in db.execute("SELECT thread_id,eligible,ask_count FROM active_versions")
        } == {("a", 0, 1), ("b", 1, 1)}
        assert not prepare(db, ws.id("a")).answers
        assert len(prepare(db, ws.id("b", peer)).answers) == 1


def test_a_first_question_after_its_own_reply_is_a_fresh_arrival(ws):
    calls = _gateway(ws, ws.sid)
    _send(ws, ws.sid, "a", "a")
    assert calls == []
    _send(ws, ws.sid, "a", "q")
    _assert_turn(ws, ws.sid, "a")
    assert calls == [QUESTION]


def test_an_indirectly_shared_answer_keeps_the_original_question_owner(ws):
    peer, third = ws.scope("work"), ws.scope("codex")
    _send(ws, ws.sid, "a", "q")
    _send(ws, ws.sid, "b", "qa")
    _send(ws, ws.sid, "a", "a")
    _send(ws, peer, "another", "q", text="What is solar declination?")
    _send(ws, peer, "another", "a")
    _send(ws, third, "shadow", "q", text="What is solar declination?")
    for enabled in (False, True):
        _patch(ws, third, enabled=enabled)
        ws.service.pipeline.drain()
        with ws.database.session() as db:
            assert {tuple(r) for r in db.execute("SELECT thread_id,eligible FROM active_versions")} == {
                ("a", 1),
                ("another", 0),
            }
            assert val(db, "SELECT thread_id FROM visible_messages WHERE role='assistant'") == "a"


@pytest.mark.parametrize("delivery", ["before", "after", "question", "reply_first"])
def test_late_identity_removes_only_the_matching_turn(ws, delivery):
    alternate = ws.scope("work")
    _send(ws, ws.sid, "original", "qa")
    if delivery == "before":
        _send(ws, alternate, "copy", "qa", mirror_id=None)
    origin = ws.id("original")
    info = ws.remove(origin, ws.preview(origin)).json()
    (receipt,) = info["receipts"]
    assert receipt == {
        "id": receipt["id"],
        "kind": "thread",
        "created_at": NOW,
        "scope_label": "Workshop",
    }
    if delivery != "before":
        _send(ws, alternate, "copy", "a" if delivery == "reply_first" else "qa", mirror_id=None)
    # Independent turn in the same remote conversation, with a distinct identity.
    ws.collect(
        "copy", sid=alternate, seq=2, question="How does fog form?", answer="Water vapour condenses."
    )
    batch = "q" if delivery in {"question", "reply_first"} else "aq"
    assert _send(ws, alternate, "copy", batch)["skipped"] == len(batch)
    assert _send(ws, alternate, "copy", "qa", revision=2, mirror_id=None)["skipped"] == 2
    with ws.database.session() as db:
        assert {r[0] for r in db.execute("SELECT external_id FROM messages")} == {"q2", "r2"}
        assert not val(db, "SELECT 1 FROM revisions WHERE text IN (?,?)", (QUESTION, ANSWER))
        assert val(db, "SELECT count(*) FROM exclusion_receipts") == 1
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert ws.client.delete("/api/exclusions/" + receipt["id"]).is_success
    assert _send(ws, alternate, "copy", "qa")["accepted"] == 2
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM exclusion_receipts")
        assert not val(db, "SELECT 1 FROM exclusions")


@pytest.mark.parametrize("changes", [{"text": "What is an equinox?"}, {"sent_at": NOW - 20}])
def test_late_identity_conflict_cannot_block_an_independent_question(ws, changes):
    from shiwen.db import Problem

    other = ws.scope("work")
    _send(ws, ws.sid, "original", "q")
    mid = ws.id("original")
    assert ws.remove(mid, ws.preview(mid)).is_success
    _send(ws, other, "other", "q", mirror_id=None, **changes)
    with pytest.raises(Problem, match="revision_conflict|identity_conflict"):
        _send(ws, other, "other", "q")
    assert _send(ws, other, "other", "q", mirror_id=None, revision=2, **changes)["accepted"] == 1


@pytest.mark.parametrize("strong_first", [True, False])
def test_exclusion_tracks_a_prior_revision_in_either_arrival_order(ws, strong_first):
    other = ws.scope("work")
    for revision in (1, 2) if strong_first else (2, 1):
        if revision == 1:
            _send(ws, ws.sid, "original", "qa")
        else:
            _send(ws, ws.sid, "original", "qa", revision=2, mirror_id=None)
    mid = ws.id("original")
    assert ws.remove(mid, ws.preview(mid)).is_success
    assert _send(ws, other, "copy", "qa")["skipped"] == 2


def test_metadata_refresh_does_not_relearn_a_duplicate_or_prefer_an_older_title(ws):
    _send(ws, ws.sid, "original", "qa", revision=2, title="First notation")
    kid = ws.entry("original")
    for archived, title in [(True, "Autumn notation"), (False, "Winter notation")]:
        assert (
            _send(ws, ws.sid, "original", "qa", revision=2, title=title, archived=archived)[
                "duplicates"
            ]
            == 2
        )
        _send(ws, ws.sid, "original", "q", revision=1, title="Old title", archived=not archived)
        exported = ws.export()
        (row,) = exported["questions"]
        assert row["title"] == title and row["archived"] is archived
        assert ws.entry("original") == kid and len(exported["versions"]) == 1
        with ws.database.session() as db:
            assert title in val(db, "SELECT aliases FROM search_documents WHERE doc_type='message'")


@pytest.mark.parametrize("after_rules", [True, False])
def test_delayed_older_identity_cannot_schedule_model_replay(ws, after_rules):
    from shiwen import maintenance

    other = ws.scope("work")
    _send(ws, ws.sid, "restored", "a")
    with ws.database.session(write=True) as db:
        db.execute("INSERT INTO restored_messages SELECT id FROM messages")
        db.execute("INSERT INTO restored_mirrors SELECT mirror_key,id FROM messages")
    _patch(ws, ws.sid, enabled=False)
    calls = _gateway(ws, other)
    _send(ws, other, "live", "qa", revision=2, mirror_id=None, drain=False)
    if after_rules:
        assert ws.service.pipeline.run_one()
        with ws.database.session() as db:
            assert val(db, "SELECT 1 FROM jobs WHERE kind='embed' AND state='queued'")
    _send(ws, other, "live", "a")
    mid = ws.id("live", other)
    with ws.database.session() as db:
        assert maintenance.restored_question(db, mid)
        assert not val(db, "SELECT 1 FROM restored_messages WHERE message_id=?", (mid,))
        assert val(db, "SELECT count(*) FROM restored_messages") == 2
        assert val(db, "SELECT count(*) FROM restored_mirrors") == 2
        assert not val(db, "SELECT 1 FROM prior_mirrors")
    assert calls == []
