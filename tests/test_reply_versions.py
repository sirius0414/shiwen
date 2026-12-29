"""A reply belongs to the observed revision on the same conversation path."""

import itertools

import pytest
from test_context_control import NOW, Branch
from test_end_to_end import messages, ok, run
from test_lookup import ANSWER, QUESTION

from shiwen import catalog, learning, library, replies, wiki, worker
from shiwen.contracts import Batch, Incoming, ParentVersion
from shiwen.db import PRACTICE_VIEW_MARKER, Database, Problem, one, rows, val
from shiwen.ingest import ingest

FIRST = "Which ink should I use for a paper label?"
NEXT = "Which ink should I use for a glass label?"
REPLY = "Use a fine black pen."
EARLY = ParentVersion(revision=1, complete=True)
LATE = ParentVersion(revision=2, complete=True)


@pytest.fixture
def snapshot(tmp_path):
    storage = Database(tmp_path / "notes.sqlite")
    storage.initialize()
    with storage.session(write=True) as db:
        yield Branch(db, "snapshot")


def _claim(s):
    mid = s.add("q", FIRST, 1)
    s.add("a", REPLY, 2, parent="q", parent_version=EARLY)
    s.process(mid)
    current = one(s.db, "SELECT * FROM active_versions", required=True)
    assert current["eligible"]
    return mid, current["knowledge_id"], current["version_id"]


@pytest.mark.parametrize("order", list(itertools.permutations("12ab")))
def test_independent_revision_numbers_in_all_page_orders(snapshot, order):
    s = snapshot
    sends = {
        "1": lambda: s.add("q", FIRST, 1),
        "2": lambda: s.add("q", NEXT, 1, revision=2),
        "a": lambda: s.add("a", REPLY, 2, parent="q", revision=7, parent_version=EARLY),
        "b": lambda: s.add("b", "Choose a paint marker.", 2, parent="q", parent_version=LATE),
    }
    seen = set()
    for item in order:
        sends[item]()
        seen.add(item)
        mid = val(s.db, "SELECT id FROM messages WHERE role='user'")
        if not mid:
            continue
        expected = "b" if "2" in seen else "a"
        current = [expected] if expected in seen else []
        packet = worker.prepare(s.db, mid)
        detail = catalog.question(s.db, mid)
        assert [entry["message_id"] for entry in detail["answers"]] == current
        assert [entry["text"] for entry in detail["answers"]] == [
            reply.text for reply in packet.answers
        ]
        assert {entry["message_id"] for entry in detail["other_answers"]} == (
            seen.intersection("ab") - set(current)
        )
        s.process(mid)
    assert not val(s.db, "SELECT 1 FROM active_versions WHERE eligible AND answer=?", (REPLY,))
    generation = val(s.db, "SELECT generation FROM messages WHERE id=?", (mid,))
    for send in sends.values():
        send()
    assert generation == val(s.db, "SELECT generation FROM messages WHERE id=?", (mid,))


@pytest.mark.parametrize("legacy", [False, True])
def test_unproven_cross_page_or_truncated_parent_is_not_a_complete_reply(snapshot, legacy):
    s = snapshot
    mid = s.add("q", FIRST, 1, complete=legacy)
    proof = None if legacy else ParentVersion(revision=1, complete=False)
    s.add("a", REPLY, 2, parent="q", parent_version=proof)
    if not legacy:
        s.add("q", NEXT, 1)
    assert not worker.prepare(s.db, mid).answers
    s.process(mid)
    assert val(s.db, "SELECT status FROM active_versions") == "missing"
    assert not learning.daily(s.db, NOW)
    assert val(s.db, "SELECT count(*) FROM observations") == (2 if legacy else 3)


def test_single_selected_path_can_supply_missing_links_without_another_copy(snapshot):
    s = snapshot
    mid = s.add("q", FIRST, 1, revision=8)
    s.add("a", REPLY, 2, parent="q")
    s.process(mid)
    assert not catalog.question(s.db, mid)["answers"]
    before = val(s.db, "SELECT generation FROM messages WHERE id=?", (mid,))
    for seq in range(2):
        common = {"thread_id": "t", "personal": True}
        receipt = ingest(
            s.db,
            s.device,
            Batch(
                batch_id=f"selected-{seq}",
                scope_id=s.sid,
                revision=1,
                start=NOW - 800,
                stop=NOW,
                status="success",
                messages=[
                    Incoming(
                        **common,
                        message_id="a",
                        role="assistant",
                        text=REPLY,
                        sent_at=NOW - 498,
                        parent_id="q",
                    ),
                    Incoming(
                        **common, message_id="q", role="user", text=FIRST, sent_at=NOW - 499, revision=8
                    ),
                ],
            ),
            NOW,
        )
        assert receipt["duplicates"] == 2 and receipt["accepted"] == 0
        assert val(s.db, "SELECT generation FROM messages WHERE id=?", (mid,)) == before + 1
        assert val(s.db, "SELECT count(*) FROM revisions") == 2
        assert val(s.db, "SELECT count(*) FROM revision_parents") == 1
    s.process(mid)
    assert worker.prepare(s.db, mid).answers[0].text == REPLY
    assert val(s.db, "SELECT count(*) FROM active_versions WHERE eligible") == 1


@pytest.mark.parametrize("rebuild", [False, True])
def test_reestablishing_the_exact_source_preserves_the_original_grade(snapshot, rebuild):
    s, db = snapshot, snapshot.db
    mid, kid, vid = _claim(s)
    library.edit(db, kid, vid, {"status": "confirmed"}, NOW)
    practice = learning.practice(db, kid, NOW)
    learning.act(db, practice["id"], "independent", NOW)
    grades = rows(db, "SELECT * FROM review_attempts")
    assert grades[0]["version_id"] == vid
    # A book predating parent revisions has no proof with which to join
    # independent pages. The original approval remains part of its history.
    db.execute("DELETE FROM revision_parents")
    replies.reconcile(db, NOW)
    assert val(db, "SELECT status FROM active_versions") == "stale"
    assert val(db, "SELECT status FROM versions WHERE id=?", (vid,)) == "confirmed"
    assert not val(db, "SELECT 1 FROM delivery_versions")
    with pytest.raises(Problem, match="stale_evidence"):
        library.edit(db, kid, vid, {"status": "confirmed"}, NOW)
    if rebuild:
        s.process(mid)
        assert val(db, "SELECT status FROM active_versions") == "missing"
    s.add("a", REPLY, 2, parent="q", parent_version=EARLY)
    s.process(mid)
    assert rows(db, "SELECT knowledge_id,version_id,status FROM active_versions WHERE eligible") == [
        {"knowledge_id": kid, "version_id": vid, "status": "confirmed"}
    ]
    assert rows(db, "SELECT * FROM review_attempts") == grades
    assert not val(db, "SELECT 1 FROM gateway_attempts")


@pytest.mark.parametrize("intermediate", [False, True])
@pytest.mark.parametrize("change", ["id", "body", "number"])
def test_an_equal_sentence_alone_cannot_carry_a_decision(snapshot, intermediate, change):
    s, db = snapshot, snapshot.db
    mid, kid, vid = _claim(s)
    library.edit(db, kid, vid, {"status": "confirmed"}, NOW)
    s.add("a", "A different method.", 2, parent="q", revision=2, parent_version=LATE)
    assert not worker.prepare(db, mid).answers
    if intermediate:
        s.process(mid)
    body = REPLY + (" See the drawing." if change == "body" else "")
    s.add("a" if change != "id" else "b", body, 2, parent="q", revision=3, parent_version=EARLY)
    s.process(mid)
    item = one(db, "SELECT * FROM active_versions WHERE knowledge_id=?", (kid,), required=True)
    assert item["answer"] == REPLY and item["version_id"] != vid
    assert item["status"] == ("confirmed" if change == "number" else "review")
    assert bool(item["eligible"]) == bool(item["verified"]) == (change == "number")


def test_detail_edit_is_bound_to_the_prompt_and_other_owner_edits(tmp_path):
    with run(tmp_path / "book.sqlite") as s:
        left, right = s.device("Studio", "sync"), s.device("Workshop", "sync")
        first, answer = messages("chalk")
        ok(s.post(left, "ingest", **s.batch("initial", [first, answer])))
        s.drain()
        [row] = ok(s.client.post("/api/questions", json={}))["items"]
        path = "/api/questions/" + row["id"]
        initial = ok(s.client.get(path))
        for expected in ({}, {"expected_revision": "0" * 64}):
            failure = s.client.patch(path, json=expected | {"domain": "Art"})
            assert failure.status_code == 409 and failure.json()["code"] == "stale_version"
        original = {"expected_revision": initial["edit_revision"]}
        ok(s.post(right, "ingest", **s.batch("new", [first | {"revision": 2, "text": NEXT}])))
        assert s.client.patch(path, json=original | {"kind": "request"}).status_code == 409
        s.drain()
        revised = ok(s.client.get(path))
        assert revised["kind"] == "question" and revised["answers"] == []
        assert [a["text"] for a in revised["other_answers"]] == [answer["text"]]
        valid = {"expected_revision": revised["edit_revision"]}
        saved = ok(s.client.patch(path, json=valid | {"domain": "Art"}))
        assert saved["domain"] == "Art" and saved["edit_revision"] != valid["expected_revision"]
        assert s.client.patch(path, json=valid | {"domain": "Music"}).status_code == 409
        assert ok(s.client.get(path))["domain"] == "Art"


def _study(db, explicit, graded):
    s = Branch(db)
    mid = s.add("q", QUESTION, 1)
    s.add("a", ANSWER, 3, parent="q", parent_version=EARLY if explicit else None)
    s.process(mid)
    kid, vid = db.execute("SELECT knowledge_id,version_id FROM active_versions").fetchone()
    if graded:
        attempt = learning.practice(db, kid, NOW)
        learning.act(db, attempt["id"], "independent", NOW)
    return s, mid, kid, vid


def _break_path(s, explicit, rebuild, mid):
    s.add(
        "a",
        "Check the focus." if explicit else ANSWER,
        3,
        revision=2 if explicit else 1,
        parent="q",
        parent_version=LATE,
    )
    assert not worker.prepare(s.db, mid).answers
    assert not val(s.db, "SELECT 1 FROM active_versions WHERE eligible")
    if rebuild:
        s.process(mid)


OPPOSITE = "光圈缩小时离焦模糊不会减少，因此清晰成像的范围会缩小。"


@pytest.mark.parametrize(
    ("explicit", "graded", "rebuild"), list(itertools.product([False, True], repeat=3))
)
def test_replaced_reply_keeps_the_conflict_even_across_a_gap(snapshot, explicit, graded, rebuild):
    db = snapshot.db
    s, mid, kid, vid = _study(db, explicit, graded)
    _break_path(s, explicit, rebuild, mid)
    s.add("a", OPPOSITE, 3, revision=3 if explicit else 2, parent="q", parent_version=EARLY)
    s.process(mid)
    state = one(db, "SELECT * FROM active_versions WHERE knowledge_id=?", (kid,), required=True)
    assert not state["eligible"] and state["version_id"] != vid
    assert val(db, "SELECT count(*) FROM review_attempts WHERE grade IS NOT NULL") == int(graded)


@pytest.mark.parametrize(
    ("earlier", "confirmed", "rebuild"), list(itertools.product([False, True], repeat=3))
)
def test_restored_source_is_a_valid_choice_again(snapshot, earlier, confirmed, rebuild):
    db = snapshot.db
    s, mid, kid, vid = _study(db, False, False)
    if confirmed:
        library.edit(db, kid, vid, {"status": "confirmed"}, NOW)
    _break_path(s, False, rebuild, mid)
    s.add("a", ANSWER, 3, parent="q", parent_version=EARLY)
    s.add("b", OPPOSITE, 2 if earlier else 4, parent="q", parent_version=EARLY)
    s.process(mid)
    current = one(db, "SELECT * FROM active_versions WHERE knowledge_id=?", (kid,), required=True)
    assert current["status"] == "conflict" and not current["eligible"]
    library.resolve(db, kid, current["version_id"], vid, "accept", "", NOW)
    assert val(db, "SELECT answer FROM active_versions WHERE eligible") == ANSWER


def test_link_changes_refresh_search_and_wiki_before_the_next_worker_pass(snapshot):
    db = snapshot.db
    s = Branch(db)
    mid = s.add("q", FIRST, 1)
    s.add("a", REPLY, 2, parent="q")
    s.process(mid)
    wiki.refresh(db)
    needle = catalog.Filter(query="fine black pen")
    assert catalog.browse(db, needle, "message")["total"] == 1
    assert val(db, "SELECT 1 FROM wiki_facts")
    s.add("a", REPLY, 2, parent="q", parent_version=LATE)
    assert not catalog.question(db, mid)["answers"]
    assert not catalog.browse(db, needle, "message")["total"]
    assert not val(db, "SELECT 1 FROM wiki_facts")
    held = wiki.project(db, NOW, "en", scope_id=s.sid)["topics"]
    assert held[0]["pending_update"] and REPLY not in str(held)
    assert held[0]["entries"][0]["status"] == "stale" and not held[0]["entries"][0]["verified"]
    assert not held[0]["practice_ids"]
    wiki.refresh(db)
    s.add("a", REPLY, 2, parent="q", parent_version=EARLY)
    assert catalog.browse(db, needle, "message")["total"] == 1
    assert not val(db, "SELECT 1 FROM wiki_facts")
    assert (
        db.execute("SELECT count(*) FROM search_documents WHERE doc_type='message'").fetchone()[0] == 1
    )


def test_previous_view_cannot_reinstate_an_unbound_snapshot(tmp_path):
    store = Database(tmp_path / "prior.sqlite")
    store.initialize()
    with store.session(write=True) as db:
        s = Branch(db, "snapshot")
        mid, _, vid = _claim(s)
        db.execute("DELETE FROM revision_parents")
        definition = val(db, "SELECT sql FROM sqlite_schema WHERE name='visible_versions'")
        db.execute("DROP VIEW visible_versions")
        db.execute(definition.replace(PRACTICE_VIEW_MARKER, ""))
        db.execute("DROP VIEW current_parent_edges")
        db.execute("""CREATE VIEW current_parent_edges AS
            SELECT c.id AS child_id,p.id AS parent_id FROM messages c JOIN messages p
            ON c.parent_id=p.external_id""")
        db.execute("UPDATE messages SET dirty=0")
        assert val(db, "SELECT eligible FROM active_versions WHERE version_id=?", (vid,))
        before = val(db, "SELECT generation FROM messages WHERE id=?", (mid,))
    for _ in range(2):
        store.initialize(create=False)
        with store.session() as db:
            assert not catalog.question(db, mid)["answers"]
            assert val(db, "SELECT status FROM active_versions WHERE version_id=?", (vid,)) == "stale"
            assert val(db, "SELECT generation FROM messages WHERE id=?", (mid,)) == before + 1
            assert not val(db, "SELECT 1 FROM delivery_versions")
            assert val(db, "PRAGMA integrity_check") == "ok"


@pytest.mark.parametrize("approved", [True, False])
@pytest.mark.parametrize("migrated", [True, False])
def test_a_second_unanswered_occurrence_cannot_keep_a_displaced_answer_current(
    tmp_path, approved, migrated
):
    store = Database(tmp_path / "repeated.sqlite")
    store.initialize()
    with store.session(write=True) as db:
        s = Branch(db)
        mid = s.add("q", QUESTION, 1)
        s.add("a", ANSWER, 2, parent="q", parent_version=EARLY)
        s.process(mid)
        kid, vid = db.execute("SELECT knowledge_id,version_id FROM active_versions").fetchone()
        if approved:
            library.edit(db, kid, vid, {"status": "confirmed"}, NOW)
        other = s.add("q", QUESTION, 3, thread="other")
        s.process(other)
        assert val(db, "SELECT ask_count FROM active_versions WHERE knowledge_id=?", (kid,)) == 2
        wiki.refresh(db)
        if migrated:
            # An earlier view only checked relationships on the present prompt.
            definition = val(db, "SELECT sql FROM sqlite_schema WHERE name='visible_versions'")
            db.execute("DROP VIEW visible_versions")
            db.execute(definition.replace(PRACTICE_VIEW_MARKER, ""))
            db.execute("DROP VIEW detached_support")
            db.execute("CREATE VIEW detached_support AS SELECT id AS version_id FROM versions WHERE 0")
        s.add("q", NEXT, 1, revision=2)
        if migrated:
            wiki.refresh(db)
            assert val(db, "SELECT 1 FROM wiki_facts WHERE version_id=?", (vid,))
        else:
            _assert_withdrawn(db, kid, vid)
    for i in range(2):
        store.initialize(create=False)
        with store.session(write=True) as db:
            s.db = db
            _assert_withdrawn(db, kid, vid)
            if i == 0:
                s.process(mid)
                s.process(other)
                assert (
                    val(db, "SELECT ask_count FROM active_versions WHERE knowledge_id=?", (kid,)) == 1
                )
                wiki.refresh(db, force=True)
            _assert_withdrawn(db, kid, vid)
            assert val(db, "SELECT status FROM versions WHERE id=?", (vid,)) == (
                "confirmed" if approved else "pending"
            )
            assert val(db, "SELECT count(*) FROM revisions WHERE text=?", (ANSWER,)) == 1


def _assert_withdrawn(db, kid, vid):
    assert rows(
        db, "SELECT status,eligible,verified FROM active_versions WHERE knowledge_id=?", (kid,)
    ) == [{"status": "stale", "eligible": 0, "verified": 0}]
    assert not val(db, "SELECT 1 FROM delivery_versions WHERE version_id=?", (vid,))
    view = wiki.project(db, NOW, "en")
    [entry] = [e for page in view["topics"] for e in page["entries"] if e["id"] == kid]
    assert entry["status"] == "stale" and not entry["verified"] and not entry["answer"]
    assert all(kid not in page["practice_ids"] for page in view["topics"])


@pytest.mark.parametrize("change", ["body", "number"])
def test_only_the_completion_flag_may_change_on_a_confirmed_preview(snapshot, change):
    s = Branch(snapshot.db)
    db = s.db
    mid = s.add("q", FIRST, 1)
    s.add("a", REPLY, 2, parent="q", complete=False)
    s.process(mid)
    kid, vid = db.execute("SELECT knowledge_id,version_id FROM active_versions").fetchone()
    library.edit(db, kid, vid, {"status": "confirmed"}, NOW)
    assert not val(db, "SELECT eligible FROM active_versions")
    s.add(
        "a",
        REPLY + (" Check the drawing." if change == "body" else ""),
        2,
        parent="q",
        complete=True,
        revision=2 if change == "number" else 1,
    )
    s.process(mid)
    item = one(db, "SELECT * FROM active_versions WHERE knowledge_id=?", (kid,), required=True)
    assert item["answer"] == REPLY and item["version_id"] != vid
    assert item["status"] == "review" and not item["eligible"] and not item["verified"]
    assert val(db, "SELECT status FROM versions WHERE id=?", (vid,)) == "confirmed"


def test_link_to_both_prompts_cannot_keep_the_previous_gap_closed(snapshot):
    db = snapshot.db
    s = Branch(db)
    primer = s.add("primer", "怎样测量液体体积？", 1, thread="basis")
    s.add("method", "先理解量筒。", 2, thread="basis", parent="primer")
    s.process(primer)
    question = "量筒是什么？"
    answer = "量筒是用来测量液体体积的容器。"
    mid = s.add("q", question, 3)
    s.add("a", answer, 4, parent="q", parent_version=EARLY)
    s.process(mid)
    other = s.add("other", question, 5, thread="second")
    s.process(other)
    wiki.refresh(db)
    assert not wiki.gaps(db, NOW, "zh-CN", scope_id=s.sid)
    shared = {"thread_id": "t", "personal": True}
    batch = Batch(
        scope_id=s.sid,
        batch_id="both",
        revision=1,
        start=NOW - 600,
        stop=NOW,
        status="success",
        messages=[
            Incoming(
                **shared,
                message_id="q",
                role="user",
                text="磁针是什么？",
                revision=2,
                sent_at=NOW - 497,
            ),
            Incoming(
                **shared,
                message_id="a",
                role="assistant",
                text=answer,
                sent_at=NOW - 496,
                parent_id="q",
                parent_version=LATE,
            ),
        ],
    )
    receipt = ingest(db, s.device, batch, NOW)
    assert receipt["accepted"] == receipt["duplicates"] == 1
    for rebuild in (False, True):
        if rebuild:
            s.process(mid)
            s.process(other)
            wiki.refresh(db)
        gaps = wiki.gaps(db, NOW, "zh-CN", scope_id=s.sid)
        assert any("量筒" in g["title"] for g in gaps)
    wiki.refresh(db, force=True)
    assert wiki.gaps(db, NOW, "zh-CN", scope_id=s.sid) == gaps
