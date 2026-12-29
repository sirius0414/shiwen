"""A parent node shared by edits is not a chronological transcript."""

import pytest
from test_context_control import NOW, Branch

from shiwen import context, devices, learning, library
from shiwen.backup.tables import validate_relations
from shiwen.contracts import Batch, Incoming, ScopePatch
from shiwen.db import PRACTICE_VIEW_MARKER, Database, Problem, rows, update, val
from shiwen.ingest import ingest

PROMPT = "What makes a sundial work?"
FIRST = "A fixed pointer casts a shadow on the marked surface."
SECOND = "The shadow rotates as the sun changes position."
FOLLOW = "Does it work indoors?"


class SnapshotBranch(Branch):
    def add(self, *args, **options):
        # The selected path explicitly identified the direct parent, even
        # if these test messages are delivered as separate batches.
        if options.get("parent"):
            options.setdefault("parent_version", {"revision": 1, "complete": True})
        return super().add(*args, **options)


@pytest.fixture
def snapshot(tmp_path):
    storage = Database(tmp_path / "tree.sqlite")
    storage.initialize()
    with storage.session(write=True) as db:
        yield SnapshotBranch(db, "snapshot")


def _follow(s, key, parent, at, **kw):
    return s.add(key, FOLLOW, at, role="user", branch=parent, parent=parent, **kw)


@pytest.mark.parametrize("reverse", [False, True])
def test_each_followup_observes_only_the_selected_parent_answer(snapshot, reverse):
    s = snapshot
    original = s.add("q", PROMPT, 1, branch="root")
    turns = [("a", FIRST, 2), ("b", SECOND, 3)]
    if reverse:
        turns.reverse()
    for aid, answer, time in turns:
        s.add(aid, answer, time, branch="root", parent="q")
    for i, (key, parent, answer) in enumerate(
        (("one", "a", FIRST), ("two", "b", SECOND), ("three", "a", FIRST))
    ):
        mid = _follow(s, key, parent, 5 + i)
        [prior] = s.read(mid).history
        assert prior.question.text == PROMPT
        assert [a.text for a in prior.answers] == [answer]
        assert rows(s.db, "SELECT prior_id FROM pending_checks WHERE message_id=?", (mid,)) == [
            {"prior_id": original}
        ]
    other = s.add("alternate", FOLLOW, 20, branch="root")
    assert not s.read(other).history
    assert not val(s.db, "SELECT 1 FROM pending_checks WHERE message_id=?", (other,))
    assert other not in context.successors(s.db, original)


def test_missing_legacy_edge_is_not_inferred_by_time_or_shared_branch(snapshot):
    s = snapshot
    first = s.add("q", PROMPT, 1, branch="root", title="Intro", archived=True)
    s.add("a", FIRST, 2, branch="root", parent="q", title="Intro", archived=True)
    second = s.add("replacement", FOLLOW, 10, branch="root", title="", thread_updated_at=NOW)
    assert not s.read(second).history
    assert rows(
        s.db, "SELECT title,archived FROM messages WHERE id IN (?,?) ORDER BY sent_at", (first, second)
    ) == [{"title": "Intro", "archived": 1}, {"title": "", "archived": 0}]
    assert not val(s.db, "SELECT 1 FROM pending_checks WHERE message_id=?", (second,))


def test_reimport_can_supply_missing_edge_without_creating_another_message(snapshot):
    s = snapshot
    s.add("q", PROMPT, 1, branch="root")
    s.add("a", FIRST, 2, branch="root", parent="q")
    child = s.add("follow", FOLLOW, 4, branch="a")
    assert not s.read(child).history
    assert _follow(s, "follow", "a", 4) == child
    for _ in range(2):
        assert s.add("follow", FOLLOW, 4, branch="a") == child
        assert _follow(s, "follow", "a", 4) == child
        [turn] = s.read(child).history
        assert turn.answers[0].text == FIRST
    assert val(s.db, "SELECT count(*) FROM revisions") == 3
    assert val(s.db, "SELECT count(*) FROM messages") == 3
    with pytest.raises(Problem, match="identity_conflict"):
        s.add("follow", FOLLOW, 4, branch="a", parent="different", role="user")


def test_late_parent_rechecks_descendants_not_neighbouring_edits(snapshot):
    s = snapshot
    one = _follow(s, "one", "a", 5)
    s.add("next", "It needs a suitable light source.", 7, branch="a", parent="one")
    two = _follow(s, "two", "next", 10)
    other = s.add("other", FOLLOW, 11, branch="a")
    assert not s.read(one).history
    s.add("a", FIRST, 2, branch="root", parent="q")
    assert not s.read(one).history
    original = s.add("q", PROMPT, 1, branch="root")
    assert context.successors(s.db, original) == {one, two}
    assert [t.question.text for t in s.read(two).history] == [FOLLOW, PROMPT]
    assert not s.read(other).history
    assert all(
        val(s.db, "SELECT manual FROM jobs WHERE message_id=? AND state='queued'", (mid,))
        for mid in (one, two)
    )


@pytest.mark.parametrize(
    "barrier", ["duplicate", "thread", "scope", "incomplete", "future", "boundary", "narrow"]
)
def test_missing_or_ambiguous_parent_never_contributes_text(snapshot, barrier):
    s = snapshot
    attrs = {
        "thread": {"thread": "another"},
        "scope": {"scope": s.other},
        "incomplete": {"complete": False},
        "boundary": {"precision": "boundary"},
    }.get(barrier, {})
    s.add("q", PROMPT, 1, branch="root")
    s.add("a", FIRST, 9 if barrier == "future" else 2, branch="root", parent="q", **attrs)
    if barrier == "duplicate":
        s.add("another", PROMPT, 1, branch="alternate")
        s.add("a", SECOND, 3, branch="alternate", parent="another")
    mid = _follow(s, "follow", "a", 6)
    if barrier == "narrow":
        devices.patch_scope(s.db, s.sid, ScopePatch(first_at=NOW - 496), NOW)
    result = s.read(mid)
    assert not result.history and result.total_bytes == 0


def _angles(s, *, linked):
    s.add("intro", "怎样记录角度？", 1, branch="base")
    s.add("methods", "1. 画出方向线。\n2. 使用固定支架。", 2, branch="base", parent="intro")
    s.process(val(s.db, "SELECT id FROM messages WHERE external_id='intro'"))
    question = "上面第二种方法有什么限制？"
    source = "methods" if linked else "base"
    mid = s.add("f", question, 5, branch=source, parent="methods" if linked else None, role="user")
    s.add("b", "仅当支架稳定时，才可保持两次测量的位置一致。", 6, parent="f", branch=source)
    result, local = s.process(mid)
    assert local.outcome == "used" and any(e.usage == "context" for e in result.parts[0].evidence)
    kid, vid = s.db.execute(
        "SELECT knowledge_id,version_id FROM active_versions WHERE question=?", (question,)
    ).fetchone()
    library.edit(s.db, kid, vid, {"status": "confirmed"}, NOW)
    attempt = learning.practice(s.db, kid, NOW)
    learning.act(s.db, attempt["id"], "independent", NOW)
    return mid, kid, vid, question


def test_revised_snapshot_requires_fresh_parent_evidence_and_does_not_transfer_grades(snapshot):
    s = snapshot
    db = s.db
    mid, kid, first, text = _angles(s, linked=True)
    open_card = learning.practice(db, kid, NOW)

    def submit(revision, linked):
        assert (
            s.add(
                "f",
                text,
                5,
                branch="methods",
                role="user",
                parent="methods" if linked else None,
                revision=revision,
            )
            == mid
        )
        s.process(mid)
        validate_relations(db)
        [now] = rows(db, "SELECT * FROM active_versions WHERE question=?", (text,))
        assert now["knowledge_id"] == kid and now["status"] == "review" and not now["eligible"]
        assert rows(db, "SELECT version_id,grade FROM review_attempts WHERE grade IS NOT NULL") == [
            {"version_id": first, "grade": "independent"}
        ]
        return now["version_id"]

    second = submit(2, False)
    assert not s.read(mid).history
    assert val(db, "SELECT invalidated_at FROM review_attempts WHERE id=?", (open_card["id"],)) == NOW
    assert submit(1, True) == second and not s.read(mid).history
    assert submit(2, False) == second
    third = submit(2, True)
    assert s.read(mid).outcome == "used"
    assert submit(2, True) == third
    assert len({first, second, third}) == 3
    assert val(db, "SELECT count(*) FROM versions WHERE knowledge_id=?", (kid,)) == 3
    for version, expected in ((first, 2), (second, 0), (third, 2)):
        assert (
            val(db, "SELECT count(*) FROM evidence WHERE version_id=? AND usage='context'", (version,))
            == expected
        )


@pytest.mark.parametrize("disabled", [False, True])
def test_legacy_sibling_quotes_are_held_at_upgrade_or_first_authorization(tmp_path, disabled):
    storage = Database(tmp_path / "earlier.sqlite")
    storage.initialize()
    with storage.session(write=True) as db:
        # The pre-link reader used chronological neighbours for all sources.
        # Direct support is proven. Only the link to the prior turn is absent.
        s = SnapshotBranch(db)
        mid, kid, vid, text = _angles(s, linked=False)
        update(db, "scopes", s.sid, kind="snapshot")
        if disabled:
            devices.patch_scope(db, s.sid, ScopePatch(enabled=False), NOW)
        db.execute("ALTER TABLE messages DROP COLUMN split_version")
        db.execute("PRAGMA user_version=14")
    storage.initialize()
    with storage.session(write=True) as db:
        if disabled:
            assert val(db, "SELECT status FROM versions WHERE id=?", (vid,)) == "confirmed"
            devices.patch_scope(db, s.sid, ScopePatch(enabled=True), NOW)
        [active] = rows(db, "SELECT * FROM active_versions WHERE knowledge_id=?", (kid,))
        assert active["status"] == "stale" and not active["eligible"]
        assert (
            val(db, "SELECT count(*) FROM evidence WHERE version_id=? AND usage='context'", (vid,)) == 2
        )
        assert val(db, "SELECT version_id FROM review_attempts WHERE grade='independent'") == vid
        with pytest.raises(Problem, match="stale_evidence"):
            library.edit(db, kid, vid, {"status": "confirmed"}, NOW)
        s.db = db
        assert not s.read(mid).history
        s.process(mid)
        [now] = rows(db, "SELECT * FROM active_versions WHERE question=?", (text,))
        assert now["knowledge_id"] == kid and now["version_id"] != vid
        assert now["status"] == "review" and not now["eligible"]
        validate_relations(db)


def test_late_duplicate_answer_id_holds_past_exercises_before_its_question_arrives(snapshot):
    s = snapshot
    db = s.db
    mid, kid, vid, _ = _angles(s, linked=True)
    opened = learning.practice(db, kid, NOW)
    s.add("methods", "Unrelated answer.", 2, thread="elsewhere", branch="other", parent="absent")
    assert val(db, "SELECT eligible FROM active_versions WHERE knowledge_id=?", (kid,))
    s.add("methods", "Unrelated answer.", 2, branch="other", parent="absent")
    assert not s.read(mid).history
    assert val(db, "SELECT dirty FROM messages WHERE id=?", (mid,))
    assert not val(db, "SELECT eligible FROM active_versions WHERE knowledge_id=?", (kid,))
    assert val(db, "SELECT manual FROM jobs WHERE message_id=? AND state='queued'", (mid,))
    with pytest.raises(Problem):
        learning.act(db, opened["id"], "independent", NOW + 1)
    s.process(mid)
    assert val(db, "SELECT status FROM versions WHERE id=?", (vid,)) == "stale"
    assert val(db, "SELECT count(*) FROM review_changes") == 1
    validate_relations(db)


@pytest.mark.parametrize("separate_correction", [False, True])
def test_user_amendment_preserves_exact_question_after_splitting_snapshot_scopes(
    snapshot, separate_correction
):
    s = snapshot
    db = s.db
    original = s.add("q", "How does retry jitter work?", 1, branch="root")
    s.add(
        "a", "Use a random delay of 30 seconds to spread retry traffic.", 2, branch="root", parent="q"
    )
    s.process(original)
    amendment = s.add(
        "c", "Correction: random delay should be 50 seconds.", 5, branch="a", parent="a", role="user"
    )
    result, local = s.process(amendment)
    assert result.kind == "context" and local.outcome == "used"
    kid, current = db.execute("SELECT id,active_id FROM knowledge").fetchone()
    choice = val(
        db, "SELECT id FROM versions WHERE answer LIKE ?", ("%50%" if separate_correction else "%30%",)
    )
    separate = library.resolve(db, kid, current, choice, "split", "Longer retries", NOW + 1)
    corrected = separate if separate_correction else kid
    for message in (None, amendment, original, amendment):
        if message:
            s.process(message)
        assert val(db, "SELECT count(*) FROM active_versions WHERE ask_count=1") == 2
        assert val(db, "SELECT count(*) FROM messages WHERE kind='question' AND role='user'") == 1
        assert (
            val(
                db,
                "SELECT message_id FROM parts WHERE id GLOB 'basis_*' AND knowledge_id=?",
                (corrected,),
            )
            == original
        )
        assert not val(db, "SELECT eligible FROM active_versions WHERE knowledge_id=?", (corrected,))
        validate_relations(db)


def test_prior_view_with_direct_replies_still_requires_the_followup_link(tmp_path):
    storage = Database(tmp_path / "prior.sqlite")
    storage.initialize()
    with storage.session(write=True) as db:
        s = SnapshotBranch(db, "snapshot")
        mid, kid, vid, _ = _angles(s, linked=True)
        db.execute(
            "DELETE FROM revision_parents WHERE revision_id=(SELECT head FROM messages WHERE id=?)",
            (mid,),
        )
        assert val(db, "SELECT count(*) FROM revision_parents") == 2
        sql = val(db, "SELECT sql FROM sqlite_schema WHERE name='visible_versions'")
        db.execute("DROP VIEW visible_versions")
        db.execute(sql.replace(PRACTICE_VIEW_MARKER, ""))
        assert val(db, "SELECT eligible FROM active_versions WHERE knowledge_id=?", (kid,))
    for _ in range(2):
        storage.initialize(create=False)
        with storage.session(write=True) as db:
            assert val(db, "SELECT status FROM active_versions WHERE knowledge_id=?", (kid,)) == "stale"
            assert not val(db, "SELECT eligible FROM active_versions WHERE knowledge_id=?", (kid,))
            with pytest.raises(Problem):
                learning.practice(db, kid, NOW, scope_ids=[s.sid])
            assert (
                val(
                    db,
                    "SELECT count(*) FROM review_attempts WHERE version_id=? AND grade='independent'",
                    (vid,),
                )
                == 1
            )


@pytest.mark.parametrize("regrant", [True, False])
@pytest.mark.parametrize("rebuilt", [True, False])
@pytest.mark.parametrize("renewed", [True, False])
def test_a_gap_in_a_direct_reply_is_not_a_gap_in_its_earlier_context(
    snapshot, regrant, rebuilt, renewed
):
    s = snapshot
    db = s.db
    mid, kid, vid, text = _angles(s, linked=True)
    answer = val(db, "SELECT answer FROM active_versions WHERE knowledge_id=?", (kid,))
    s.add(
        "b",
        answer,
        6,
        parent="f",
        branch="methods",
        revision=2,
        parent_version={"revision": 2, "complete": True},
    )
    if regrant:
        devices.patch_scope(db, s.sid, ScopePatch(enabled=False), NOW)
        devices.patch_scope(db, s.sid, ScopePatch(enabled=True), NOW)
    assert val(db, "SELECT status FROM active_versions WHERE knowledge_id=?", (kid,)) == "stale"
    assert val(db, "SELECT status FROM versions WHERE id=?", (vid,)) == "confirmed"
    if rebuilt:
        s.process(mid)
        assert val(db, "SELECT status FROM active_versions WHERE knowledge_id=?", (kid,)) == "missing"
    row = Incoming(
        thread_id="t",
        branch="methods",
        parent_id="f",
        role="assistant",
        message_id="b" if renewed else "c",
        text=answer,
        sent_at=NOW - 494,
        personal=True,
        revision=2,
        parent_version={"revision": 1, "complete": True},
    )
    batch = Batch(
        batch_id="renew",
        scope_id=s.sid,
        revision=val(db, "SELECT revision FROM scopes WHERE id=?", (s.sid,)),
        start=NOW - 600,
        stop=NOW,
        status="success",
        messages=[row],
    )
    ingest(db, s.device, batch, NOW)
    s.process(mid)
    [current] = rows(db, "SELECT * FROM active_versions WHERE question=?", (text,))
    assert current["knowledge_id"] == kid
    assert current["status"] == ("confirmed" if renewed else "review")
    assert bool(current["eligible"]) == renewed
    assert rows(db, "SELECT version_id,grade FROM review_attempts WHERE grade IS NOT NULL") == [
        {"version_id": vid, "grade": "independent"}
    ]
    validate_relations(db)
