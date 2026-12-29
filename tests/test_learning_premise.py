"""Exercise literal task inputs without treating them as claims to be recalled."""

from __future__ import annotations

import pytest
import test_end_to_end as demo
import test_lookup
from test_backup import PHRASE, memory_db
from test_lookup import AT, MISS, capture, request

from shiwen import backup, devices, learning, library
from shiwen.contracts import ScopePatch
from shiwen.db import Problem, val
from shiwen.learning import coaching
from shiwen.learning.exercise import usable_setup
from shiwen.learning.premise import read_setup
from shiwen.lookup import lookup

db = test_lookup.db
GIVEN = "The primary cache contains read-only data."
QUESTION = "Why can the primary cache use shared storage?"
ANSWER = "Shared storage avoids duplicate local copies."
SOURCE = GIVEN + " " + QUESTION
PROMPT = GIVEN + "\n\n" + QUESTION
RIBBON = "The blue ribbon is tied on the left."
TARGET = "Where is the blue ribbon tied?"
SIDE = "On the left."
DRAW = "下次抽到紫卡的概率是多少？"
CARDS = (
    ("袋里有四张紫卡和六张绿卡，取出紫卡后放回。", "剩余十张，下次抽到紫卡的概率是五分之二。"),
    ("袋里有四张紫卡和六张绿卡，取出紫卡后不放回。", "还剩九张，下次抽到紫卡的概率是三分之一。"),
)


def active(db):
    (row,) = db.execute("SELECT * FROM active_versions")
    return row


def test_identical_questions_recover_their_own_distinct_inputs(db):
    for index, (given, answer) in enumerate(CARDS):
        capture(db, q=given + DRAW, a=answer, thread=f"draw-{index}")
    rows = list(db.execute("SELECT * FROM active_versions"))
    assert len(rows) == 2
    assert {item["question"] for item in rows} == {DRAW}
    for row in rows:
        given = row["conditions"]
        assert (given, row["answer"]) in CARDS
        item = learning.practice(db, row["knowledge_id"], AT, kind="apply", locale="zh-CN")
        # A given does not supply an extra condition to test.
        assert item["kind"] == "recall"
        assert item["prompt"] == given + "\n\n" + DRAW
        for action in ("hint", "hint2"):
            reply = learning.act(db, item["id"], action, AT)
            assert reply[action] and reply["answer"] is reply["conditions"] is None
            assert all(answer not in str(reply) for _, answer in CARDS)
        assert learning.act(db, item["id"], "reveal", AT)["answer"] == row["answer"]
    assert not val(db, "SELECT 1 FROM review_cards")


def test_device_receives_the_same_safe_setup_for_both_hints(tmp_path):
    with demo.run(tmp_path / "beads.db") as s:
        s.settings(locale="en", reminders=True, remind_time="00:00")
        device = s.device("Desk", "sync", "review")
        text = "There are 5 ivory beads and 7 copper beads."
        question = "What is the probability of drawing an ivory bead?"
        answer = "The probability of drawing an ivory bead is 5/12."
        turns = demo.messages("beads")
        turns[0]["text"], turns[1]["text"] = f"{text} {question}", answer
        demo.ok(s.post(device, "ingest", **s.batch("lesson", turns)))
        s.drain()
        [initial] = demo.ok(s.client.get("/api/today"))["reviews"]
        context = {"scope_id": s.sid, "session_id": "class", "revision": 1}
        [sent] = demo.ok(s.post(device, "today", claim=True, **context))["reviews"]
        assert sent == initial
        assert sent["prompt"] == text + "\n\n" + question
        for action in ("hint", "hint2"):
            reply = demo.ok(
                s.post(device, "review", action=action, id=sent["id"], version=0, **context)
            )
            assert reply["prompt"] == sent["prompt"] and reply[action]
            assert "5/12" not in str(reply)
            assert reply["answer"] is reply["conditions"] is reply["grade"] is None
        assert "only when" not in reply["hint2"]


def test_coaching_uses_the_given_as_input_and_only_grades_answer_evidence(db):
    capture(db, q=SOURCE, a=ANSWER)
    devices.patch_scope(db, "lab", ScopePatch(allow_model=True), AT)
    [item] = learning.daily(db, AT)
    assert item["prompt"] == PROMPT
    body = learning.reflect(db, item["id"], GIVEN, AT)
    assert not body["matched"] and not body["check"]
    exact = learning.reflect(db, item["id"], ANSWER, AT)
    assert exact["state"] == "literal" and not exact["check"]
    payload = coaching.material(
        db,
        item["id"],
        version_id=item["version_id"],
        version=item["version"],
        text="Avoid replicating the same bytes.",
        locale="en",
        at=AT,
    ).payload
    assert payload["question"] == PROMPT
    assert payload["evidence"] == [{"id": 1, "type": "support", "text": ANSWER}]
    assert not val(db, "SELECT 1 FROM review_cards")
    assert not val(db, "SELECT 1 FROM gateway_attempts")


@pytest.mark.parametrize(
    ("given", "question", "answer", "locale", "secret"),
    [
        (RIBBON, TARGET, SIDE, "en", "left"),
        ("蓝色丝带系在左边。", "蓝色丝带系在哪里？", "蓝色丝带系在左边。", "zh-CN", "左边"),
    ],
)
def test_an_answer_inside_a_given_never_reaches_automatic_review_or_lookup(
    db, given, question, answer, locale, secret
):
    source = given + (" " if locale == "en" else "") + question
    capture(db, q=source, a=answer)
    kid = active(db)["knowledge_id"]
    assert not learning.daily(db, AT)
    assert lookup(db, request(query=source, locale=locale), AT) == MISS
    devices.patch_scope(db, "lab", ScopePatch(allow_model=True), AT)
    item = learning.practice(db, kid, AT, locale=locale)
    assert item["prompt"].startswith("#") and item["prompt"].endswith(question)
    assert ("hidden" if locale == "en" else "隐藏") in item["prompt"]
    for action in ("hint", "hint2"):
        reply = learning.act(db, item["id"], action, AT)
        assert secret not in str(reply).casefold()
        assert reply["grade"] is reply["answer"] is None
    result = learning.reflect(db, item["id"], "?", AT, locale=locale)
    assert not result["check"] and secret not in str(result).casefold()
    with pytest.raises(Problem, match="insufficient_evidence"):
        coaching.material(
            db,
            item["id"],
            version_id=item["version_id"],
            version=item["version"],
            text="?",
            locale=locale,
            at=AT,
        )
    assert learning.act(db, item["id"], "reveal", AT)["answer"] == answer
    assert not learning.daily(db, AT + demo.DAY)
    manual = learning.practice(db, kid, AT + demo.DAY, locale=locale)
    assert manual["prompt"] == item["prompt"]


def test_hidden_solutions_are_ineligible_without_confirmation_and_labels_distinguish_items(db):
    for side in ("left", "right"):
        capture(
            db,
            q=f"{RIBBON.replace('left', side)} {TARGET}",
            a=SIDE.replace("left", side),
            thread=side,
            confirmed=False,
        )
    kids = list(db.execute("SELECT knowledge_id FROM active_versions"))
    assert len(kids) == 2
    for (kid,) in kids:
        with pytest.raises(Problem, match="review_unavailable"):
            learning.practice(db, kid, AT)
    assert not learning.daily(db, AT)
    assert not val(db, "SELECT 1 FROM review_attempts")
    for kid, vid in list(db.execute("SELECT knowledge_id,version_id FROM active_versions")):
        library.edit(db, kid, vid, {"status": "confirmed"}, AT)
    assert not learning.daily(db, AT)
    labels = {learning.practice(db, kid, AT)["prompt"].split()[0] for (kid,) in kids}
    assert len(labels) == 2


def test_daily_source_exception_requires_both_exact_text_and_its_owner(db):
    mid = capture(db, q=SOURCE, a=ANSWER)
    assert learning.brief.safe_to_show(db, AT)(SOURCE)
    [item] = learning.daily(db, AT)
    assert item["prompt"] == PROMPT
    show = learning.brief.safe_to_show(db, AT)
    assert show(SOURCE, "Lesson", source_ids=(mid, None))
    assert show("Earlier", SOURCE, source_ids=("first", mid))
    assert not show(SOURCE)
    assert not show(SOURCE, source_ids=("copy",))
    assert not show(SOURCE + " ", source_ids=(mid,))
    assert not show(SOURCE, GIVEN, source_ids=(mid, None))
    assert not show(SOURCE, SOURCE, source_ids=(mid, "other"))
    assert not show(SOURCE, ANSWER, source_ids=(mid, None))
    # A pending exercise issued without visible givens keeps the old mask.
    db.execute("UPDATE review_attempts SET prompt=? WHERE id=?", (QUESTION, item["id"]))
    assert not learning.brief.safe_to_show(db, AT)(SOURCE, source_ids=(mid,))
    learning.act(db, item["id"], "reveal", AT)
    assert learning.brief.safe_to_show(db, AT)(SOURCE)


def test_a_second_cards_solution_wins_over_a_visible_setup(db):
    mid = capture(db, q=SOURCE, a=ANSWER)
    capture(db, thread="data", q="What does the primary cache contain?", a=GIVEN)
    assert len(learning.daily(db, AT)) == 2
    assert not learning.brief.safe_to_show(db, AT)(SOURCE, source_ids=(mid,))


@pytest.mark.parametrize("damage", ["citation", "span", "question", "gap", "text", "candidate"])
def test_incomplete_proof_cannot_supply_a_prompt_or_daily_exemption(db, damage):
    mid = capture(db, q=SOURCE, a=ANSWER, confirmed=False)
    item = active(db)
    assert read_setup(db, item).source == (mid, SOURCE)
    if damage == "citation":
        db.execute("DELETE FROM evidence WHERE usage='condition'")
    elif damage == "span":
        db.execute("UPDATE evidence SET start=start+1 WHERE usage='condition'")
    elif damage == "question":
        db.execute("UPDATE evidence SET end=end-1 WHERE usage='question'")
    elif damage == "candidate":
        db.execute("UPDATE versions SET candidate='{}'")
    else:
        changed = GIVEN + "!" + QUESTION if damage == "gap" else SOURCE.replace("cache", "table")
        db.execute("UPDATE revisions SET text=? WHERE message_id=?", (changed, mid))
    setup = read_setup(db, item)
    assert setup.withheld and setup.source is None and not setup.quoted
    assert not learning.daily(db, AT)
    with pytest.raises(Problem, match="review_unavailable"):
        learning.practice(db, item["knowledge_id"], AT)


def test_restoring_a_book_reuses_exact_givens_without_rewriting_graded_history(db, tmp_path):
    capture(db, q=SOURCE, a=ANSWER)
    kid = active(db)["knowledge_id"]
    item = learning.practice(db, kid, AT)
    learning.act(db, item["id"], "independent", AT)
    # A graded exercise predating display of the original setup.
    db.execute("UPDATE review_attempts SET prompt=? WHERE id=?", (QUESTION, item["id"]))
    due = val(db, "SELECT due FROM review_cards")
    archive = tmp_path / "practice.swb"
    db.commit()
    backup.create_backup(db, archive, PHRASE, now=AT + 1)
    with memory_db() as restored:
        later = AT + demo.DAY
        backup.restore_backup(restored, archive, PHRASE, now=later)
        with pytest.raises(Problem, match="review_unavailable"):
            learning.practice(restored, kid, later)
        with restored:
            restored.execute("BEGIN IMMEDIATE")
            devices.patch_scope(restored, "lab", ScopePatch(enabled=True, paused=False), later)
            current = learning.practice(restored, kid, later)
        assert current["prompt"] == PROMPT
        old, new = learning.timeline(restored, kid, later)["reviews"]
        assert old["prompt"] == QUESTION and old["grade"] == "independent"
        assert new["id"] == current["id"] and new["grade"] is None
        assert val(restored, "SELECT due FROM review_cards") == due


def test_plain_exercises_and_long_histories_need_no_setup_reads(db):
    capture(db)
    row = active(db)
    assert not row["conditions"]
    for n in range(20):
        at = AT + n * demo.DAY
        item = learning.practice(db, row["knowledge_id"], at)
        learning.act(db, item["id"], "independent", at)
    queries = []
    db.set_trace_callback(queries.append)
    try:
        assert not read_setup(db, row).quoted
        assert not queries
        report = learning.timeline(db, row["knowledge_id"], at)
        assert len(report["reviews"]) == 20
        assert not any("v.candidate" in query for query in queries)
    finally:
        db.set_trace_callback(None)


def test_givens_are_optional_bounded_and_must_be_cited_not_a_hint_or_solution():
    assert usable_setup(QUESTION, ANSWER, (), (), ())
    assert usable_setup(QUESTION, ANSWER, (GIVEN,), (), (GIVEN,))
    assert not usable_setup(QUESTION, ANSWER, (), (), (GIVEN,))
    assert not usable_setup(QUESTION, ANSWER, (GIVEN,), (GIVEN,), (GIVEN,))
    for text in (
        GIVEN * 10,
        "A different model is available in the lobby.",
        "The primary cache solution is shared storage.",
        "The primary cache avoids duplicate local copies.",
    ):
        assert not usable_setup(QUESTION, ANSWER, (text,), (), (text,))
    question = "What is the probability of drawing an ivory bead?"
    answer = "The probability of drawing an ivory bead is 5/12."
    for text in ("5/12 of the beads are ivory.", "The chance of drawing ivory is 41.7%."):
        assert not usable_setup(question, answer, (text,), (), (text,))


@pytest.mark.parametrize(
    "given,question,answer,secret",
    [
        ("整理票根不得使用胶水。", "怎样整理票根？", "不用胶水，换用透明套收纳。", "透明套"),
        (
            "I have ruled out arranging by shape.",
            "How should I arrange the tiles?",
            "Arrange the tiles by finish.",
            "finish",
        ),
        (
            "The workshop kettle is unavailable.",
            "How should I boil water in the workshop with no working kettle?",
            "Avoid the unavailable kettle and use a pot.",
            "pot",
        ),
    ],
)
def test_repeating_only_an_excluded_method_does_not_reveal_the_alternative(
    db, given, question, answer, secret
):
    source = given + (" " if question.isascii() else "") + question
    capture(db, q=source, a=answer, confirmed=False)
    row = active(db)
    assert row["eligible"] and row["conditions"] == given
    item = learning.practice(db, row["knowledge_id"], AT)
    assert item["prompt"] == given + "\n\n" + question
    for action in ("hint", "hint2"):
        response = learning.act(db, item["id"], action, AT)
        assert response["answer"] is None and secret not in str(response).casefold()
    assert learning.act(db, item["id"], "reveal", AT)["answer"] == answer


@pytest.mark.parametrize(
    "given,question,answer",
    [
        ("厨师把菜单交给店长。", "如何从厨师手中收到菜单？", "店长从厨师手中接收菜单。"),
        ("整理票根不得使用胶水。", "怎样整理票根？", "不用胶水，换用胶水粘好。"),
        (
            "I have ruled out arranging by shape.",
            "How should I arrange the tiles?",
            "Arrange the tiles by shape.",
        ),
        (
            "The workshop kettle is unavailable.",
            "How should I boil water in the workshop with no working kettle?",
            "Use the unavailable kettle.",
        ),
        (
            "The workshop kettle is unavailable.",
            "How should I boil water in the workshop with no working kettle?",
            "Avoid the unavailable kettle and use the workshop kettle.",
        ),
    ],
)
def test_known_recipient_or_repeated_limit_is_not_a_hidden_alternative(given, question, answer):
    assert not usable_setup(question, answer, (given,), (), (given,))
