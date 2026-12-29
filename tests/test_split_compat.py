"""Question boundaries, owner choices and exclusions across supported source formats."""

from contextlib import closing

import pytest
from test_governance import Workspace
from test_library_mirror_exclusion import _enable, _rebuild, _remove

from shiwen import worker
from shiwen.db import rows, val
from shiwen.knowledge.split_compat import changes, counterparts

ASK = "When the light turns green, how do I start the timer?"
REPLY = "When the light turns green, press the start switch on the timer."
MEMBERS = ("When the light turns green", "how do I start the timer?")


@pytest.fixture
def ws(tmp_path):
    service = Workspace(tmp_path / "scratch.db")
    with closing(service.client):
        yield service


def collect(ws, **options):
    ws.collect(question=ASK, answer=REPLY, **options)


def old(ws, mirror=False):
    collect(ws, drain=False, mirror=mirror)
    with ws.database.session(write=True) as db:
        db.execute("ALTER TABLE messages DROP COLUMN split_version")
        db.execute("PRAGMA user_version=14")
    ws.database.initialize()
    ws.service.pipeline.drain()
    with ws.database.session() as db:
        return dict(db.execute("SELECT question,knowledge_id FROM parts"))


def visible(ws):
    with ws.database.session() as db:
        return {
            row[0]
            for row in db.execute(
                "SELECT question FROM active_versions WHERE status NOT IN ('invalid','updated','stale')"
            )
        }


def test_only_exact_occurrences_have_alternative_boundaries():
    text = "Where is the clock? " + ASK + " What time is it? " + ASK
    groups = list(changes(text))
    assert len(groups) == 2
    for whole, parts in groups:
        assert whole.quote == ASK
        assert tuple(p.quote for p in parts) == MEMBERS
        assert tuple(counterparts(text, whole.start, whole.end)) == parts
        for member in parts:
            assert tuple(counterparts(text, member.start, member.end)) == (whole,)
            assert not list(counterparts(text, member.start + 1, member.end))
    assert not list(changes("When does the alarm start, how do I stop it?"))


def test_new_prompts_keep_the_premise_and_upgraded_prompts_keep_their_original_ids(ws):
    entries = old(ws)
    assert set(entries) == set(MEMBERS)
    collect(ws, thread="second", seq=2)
    _rebuild(ws)
    with ws.database.session() as db:
        for thread, legacy, count in (("a", True, 2), ("second", False, 1)):
            mid = ws.id(thread)
            packet = worker.prepare(db, mid)
            assert packet.question.split_version == (1 if legacy else 3)
            assert "split_version" not in packet.question.model_dump()
            pages = worker.generation_pages(packet)
            assert sum(len(p.parts) for p in pages) == count
            assert all("split_version" not in str(p.payload) for p in pages)
            parts = dict(
                db.execute("SELECT question,knowledge_id FROM parts WHERE message_id=?", (mid,))
            )
            assert parts == entries if legacy else set(parts) == {ASK}
    collect(ws, revision=2)
    with ws.database.session() as db:
        assert val(db, "SELECT split_version FROM messages WHERE id=?", (ws.id(),)) == 1


@pytest.mark.parametrize("omitted", [0, 1])
def test_old_topic_exclusion_prevents_a_new_join_but_preserves_the_other_question(ws, omitted):
    entries = old(ws)
    receipt = _remove(ws, entries[MEMBERS[omitted]])
    collect(ws, thread="second", seq=2)
    _rebuild(ws)
    assert visible(ws) == {MEMBERS[1 - omitted]}
    with ws.database.session() as db:
        assert val(db, "SELECT split_version FROM messages WHERE id=?", (ws.id("second"),)) == 1
    collect(ws, thread="other", sid=ws.scope("work"), seq=3)
    assert visible(ws) == {MEMBERS[1 - omitted], ASK}
    assert ws.client.delete("/api/exclusions/" + receipt).is_success
    _rebuild(ws)
    assert visible(ws) == {*MEMBERS, ASK}


@pytest.mark.parametrize("delayed", [False, True])
@pytest.mark.parametrize("omitted", [0, 1])
def test_late_strong_identity_never_resurrects_an_excluded_member_in_a_join(ws, omitted, delayed):
    entries = old(ws, mirror=True)
    peer = ws.scope("work")
    _remove(ws, entries[MEMBERS[omitted]])
    _enable(ws, ws.sid, False)
    if delayed:
        collect(ws, sid=peer)
        assert visible(ws) == {ASK}
    collect(ws, sid=peer, mirror=True)
    _rebuild(ws)
    assert ASK not in visible(ws)
    assert MEMBERS[omitted] not in visible(ws)
    if not delayed:
        assert visible(ws) == {MEMBERS[1 - omitted]}
    with ws.database.session() as db:
        assert not rows(db, "SELECT * FROM jobs WHERE state='failed'")
        assert val(db, "SELECT split_version FROM messages WHERE id=?", (ws.id(sid=peer),)) == (
            3 if delayed else 1
        )


def test_excluding_a_joined_topic_applies_to_each_exact_old_member_on_replay(ws):
    old(ws)
    collect(ws, thread="other", seq=2)
    _remove(ws, ws.entry("other"))
    _rebuild(ws)
    assert not visible(ws)


SHORT = "When offline, how do I save my class notes?"
SEPARATE = ("When offline", "how do I save my class notes?")
LIMITED = "Click the Save button on the notes page. Only when online."


def old_brief(ws, *, mirror=False):
    ws.collect(question=SHORT, answer=LIMITED, drain=False, mirror=mirror)
    with ws.database.session(write=True) as db:
        db.execute("UPDATE messages SET split_version=2 WHERE role='user'")
    ws.service.pipeline.drain()
    with ws.database.session() as db:
        return dict(db.execute("SELECT question,knowledge_id FROM parts"))


def test_occurrences_track_only_the_boundaries_that_actually_changed():
    text = f"{ASK} {SHORT} {ASK} {SHORT}"
    assert [entry.quote for entry, _ in changes(text, earlier=2)] == [SHORT, SHORT]
    assert [entry.quote for entry, _ in changes(text, earlier=1, later=2)] == [ASK, ASK]
    groups = list(changes(text))
    assert len(groups) == 4
    for whole, members in groups:
        assert tuple(counterparts(text, whole.start, whole.end)) == members
        for part in members:
            assert tuple(counterparts(text, part.start, part.end)) == (whole,)


@pytest.mark.parametrize("omitted", [0, 1])
def test_removal_of_one_short_member_is_honored_on_both_sides_of_an_upgrade(ws, omitted):
    mapping = old_brief(ws)
    assert set(mapping) == set(SEPARATE)
    _remove(ws, mapping[SEPARATE[omitted]])
    ws.collect(thread="later", seq=2, question=SHORT, answer=LIMITED)
    _rebuild(ws)
    assert visible(ws) == {SEPARATE[1 - omitted]}
    with ws.database.session() as db:
        assert val(db, "SELECT split_version FROM messages WHERE id=?", (ws.id("later"),)) == 2
    ws.collect(thread="other", sid=ws.scope("work"), seq=3, question=SHORT, answer=LIMITED)
    assert visible(ws) == {SEPARATE[1 - omitted], SHORT}


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("omitted", [0, 1])
def test_strong_copy_of_a_short_legacy_prompt_respects_removed_members(ws, late, omitted):
    mapping = old_brief(ws, mirror=True)
    _remove(ws, mapping[SEPARATE[omitted]])
    peer = ws.scope("work")
    _enable(ws, ws.sid, False)
    if late:
        ws.collect(question=SHORT, answer=LIMITED, sid=peer)
        assert visible(ws) == {SHORT}
    ws.collect(question=SHORT, answer=LIMITED, sid=peer, mirror=True)
    _rebuild(ws)
    assert SHORT not in visible(ws) and SEPARATE[omitted] not in visible(ws)
    if not late:
        assert visible(ws) == {SEPARATE[1 - omitted]}
    with ws.database.session() as db:
        assert val(db, "SELECT split_version FROM messages WHERE id=?", (ws.id(sid=peer),)) == (
            3 if late else 2
        )
        assert not val(db, "SELECT 1 FROM jobs WHERE state='failed'")


def test_removing_the_new_short_prompt_suppresses_both_old_questions(ws):
    old_brief(ws)
    ws.collect(question=SHORT, answer=LIMITED, thread="second", seq=2)
    _remove(ws, ws.entry("second"))
    _rebuild(ws)
    assert not visible(ws)
