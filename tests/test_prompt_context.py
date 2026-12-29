"""The setup of a question belongs to its own evidence, practice and removal history."""

from contextlib import closing

import pytest
from test_context_control import NOW, Branch
from test_governance import Workspace
from test_library_mirror_exclusion import _rebuild, _remove

from shiwen import answer_check, catalog, knowledge, learning, practice_upgrade, prompt_context
from shiwen.db import Database, Problem, digest, rows, update, val
from shiwen.knowledge.compare import scenario_key, setup_quotes
from shiwen.knowledge.policy import identity


def _tassels(edge):
    return (
        f"Gold tassels belong on the {edge} edge. Which edge takes gold tassels?",
        f"The gold tassels go on the {edge} edge.",
    )


def _cards(replace):
    before, after = (
        ("放回", "仍有五张卡，下一次抽中蓝卡的概率是五分之三。")
        if replace
        else ("放在一旁", "还剩四张卡，下一次抽中蓝卡的概率是二分之一。")
    )
    return (
        f"袋里有三张蓝卡和两张白卡，抽出蓝卡后{before}。抽到蓝卡后，下一次抽中蓝卡的概率是多少？",
        "抽卡后" + after,
    )


@pytest.fixture
def branch(tmp_path):
    store = Database(tmp_path / "local.db")
    store.initialize()
    with store.session(write=True) as db:
        yield Branch(db)


def _process(branch, thread, question, answer=None):
    mid = branch.add("q", question, 1, thread=thread)
    if answer:
        branch.add("a", answer, 2, thread=thread, parent="q")
    [part] = branch.process(mid)[0].parts
    kid, vid = branch.db.execute(
        "SELECT knowledge_id,version_id FROM parts WHERE message_id=?", (mid,)
    ).fetchone()
    return mid, kid, vid, part


@pytest.mark.parametrize(
    "left,right",
    [
        (_tassels("top"), _tassels("lower")),
        (_cards(True), _cards(False)),
        (
            ("排版程序已开启标点挤压。段尾的标点会占整格吗？", "段尾的标点只占半格。"),
            ("排版程序已关闭标点挤压。段尾的标点会占整格吗？", "段尾的标点占整格。"),
        ),
        (
            (
                "The gallery has image previews enabled. What happens when I select an image in the gallery?",
                "The gallery opens a preview on the display.",
            ),
            (
                "The gallery has image previews disabled. What happens when I select an image in the gallery?",
                "The gallery keeps the selected image in the list.",
            ),
        ),
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_independent_setups_do_not_conflict_or_create_duplicate_knowledge(branch, left, right, reverse):
    if reverse:
        left, right = right, left
    one, a, first, prior = _process(branch, "first", *left)
    two, b, second, other = _process(branch, "second", *right)
    assert a != b and first != second and prior.question == other.question
    assert setup_quotes(prior) and setup_quotes(other)
    assert scenario_key(prior) != scenario_key(other)
    assert knowledge.compare(prior, other).kind == "scenario"
    assert not knowledge.compare(prior, other).reuse
    assert _process(branch, "third", *left)[1] == a
    for mid in (two, one, two):
        branch.process(mid)
    assert val(branch.db, "SELECT count(*) FROM knowledge") == 2
    assert dict(branch.db.execute("SELECT knowledge_id,ask_count FROM active_versions")) == {a: 2, b: 1}
    assert not val(branch.db, "SELECT count(*) FROM versions WHERE status='conflict'")


def test_missing_answer_to_another_scenario_cannot_take_over_a_complete_answer(branch):
    _, a, _, _ = _process(branch, "one", _tassels("lower")[0])
    _, b, _, _ = _process(branch, "two", *_tassels("top"))
    assert a != b
    assert val(branch.db, "SELECT status FROM active_versions WHERE knowledge_id=?", (a,)) == "missing"
    assert (
        val(branch.db, "SELECT answer FROM active_versions WHERE knowledge_id=?", (b,))
        == _tassels("top")[1]
    )


@pytest.mark.parametrize("edge", ["lower", "top"])
def test_user_amendment_only_freezes_the_original_setup(branch, edge):
    cards = {}
    for name in ("top", "lower"):
        cards[name] = _process(branch, name, *_tassels(name))
    _, kid, _, original = cards[edge]
    change = branch.add(
        "update",
        "Correction: the gold tassels go on the far edge.",
        4,
        parent="a",
        thread=edge,
        role="user",
    )
    for _ in range(2):
        [fixed] = branch.process(change)[0].parts
        assert fixed.correction and setup_quotes(fixed) == setup_quotes(original)
        assert not any(e.usage == "support" for e in fixed.evidence)
        assert val(branch.db, "SELECT knowledge_id FROM parts WHERE message_id=?", (change,)) == kid
    active = rows(branch.db, "SELECT knowledge_id,status,ask_count FROM active_versions")
    assert len(active) == 2 and all(row["ask_count"] == 1 for row in active)
    assert {row["knowledge_id"] for row in active if row["status"] == "conflict"} == {kid}


def test_exclusion_is_scoped_to_one_setup_and_reversible(tmp_path):
    ws = Workspace(tmp_path / "collection.db")
    with closing(ws.client):

        def collect(thread, edge):
            q, a = _tassels(edge)
            ws.collect(thread, question=q, answer=a)

        collect("one", "lower")
        collect("two", "top")
        other = ws.entry("two")
        receipt = _remove(ws, ws.entry("one"))
        collect("three", "lower")
        collect("four", "top")
        _rebuild(ws)
        assert ws.entry("one") is None and ws.entry("three") is None
        assert ws.entry("two") == ws.entry("four") == other
        assert ws.client.delete("/api/exclusions/" + receipt).is_success
        _rebuild(ws)
        assert ws.entry("one") == ws.entry("three") not in (None, other)
        assert ws.entry("four") == other


def test_earlier_unqualified_exclusion_cannot_be_overridden_by_a_setup(branch):
    q, a = _tassels("top")
    subject = "Which edge takes gold tassels"
    from shiwen.db import insert, uid

    insert(
        branch.db,
        "exclusions",
        id=uid(),
        scope_id=branch.sid,
        thread_id="",
        knowledge_key=digest("exclude", identity(subject, "unspecified")),
    )
    assert _process(branch, "one", q, a)[1] is None


@pytest.mark.parametrize("confirmed", [False, True])
def test_old_missing_premise_is_held_until_exact_local_reprocessing(branch, confirmed):
    mid, kid, vid, part = _process(branch, "one", *_tassels("top"))
    db = branch.db
    assert not val(db, "SELECT eligible FROM active_versions")
    assert catalog.knowledge(db, kid, NOW)["answer_caution"] == "hidden_setup"
    assert prompt_context.hidden(db, vid)
    with pytest.raises(Problem, match="review_unavailable"):
        learning.practice(db, kid, NOW)
    # Reconstruct an earlier extraction with only the final sentence retained.
    legacy = part.model_copy(
        update={
            "conditions": (),
            "evidence": tuple(e for e in part.evidence if e.usage != "condition"),
            "reviewable": True,
            "status": "ready",
        }
    )
    update(
        db, "knowledge", kid, knowledge_key=identity(part.subject, part.scope), pinned=int(confirmed)
    )
    update(
        db,
        "versions",
        vid,
        conditions="",
        candidate=legacy.model_dump_json(),
        status="confirmed" if confirmed else "pending",
        reviewable=1,
    )
    db.execute("DELETE FROM evidence WHERE version_id=? AND usage='condition'", (vid,))
    db.execute("UPDATE scopes SET allow_model=1 WHERE id=?", (branch.sid,))
    assert prompt_context.missing(db, vid)
    practice_upgrade.stage(db)
    assert practice_upgrade.step(db, NOW + 5)
    detail = catalog.knowledge(db, kid, NOW + 6)
    assert not detail["eligible"] and detail["answer_caution"] == "missing_setup"
    with pytest.raises(Problem, match="stale_version" if confirmed else "stale_evidence"):
        answer_check.material(db, kid, vid)
    for _ in range(2):
        branch.process(mid)
    current = catalog.knowledge(db, kid, NOW + 7)
    assert current["answer_caution"] == "hidden_setup" and not current["eligible"]
    assert current["conditions"] == setup_quotes(part)[0]
    assert len(current["versions"]) == 2
    assert current["version_id"] != vid
    assert current["status"] == ("review" if confirmed else "pending")
    assert val(db, "SELECT status FROM versions WHERE id=?", (vid,)) == (
        "confirmed" if confirmed else "updated"
    )
    assert not val(db, "SELECT 1 FROM practice_checks WHERE version_id=? AND NOT waiting", (vid,))
    assert not val(db, "SELECT 1 FROM versions WHERE status='conflict'")
    assert val(db, "SELECT knowledge_key FROM knowledge WHERE id=?", (kid,)) == scenario_key(part)
    assert not val(db, "SELECT count(*) FROM gateway_attempts")
    payload = answer_check.material(db, kid, current["version_id"]).payload
    assert payload == {
        "question": part.question,
        "reply": part.answer,
        "conditions": setup_quotes(part)[0],
    }
