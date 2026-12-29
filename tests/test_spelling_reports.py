"""Check how a report of a misprint affects the original claim and study links."""

import pytest
import test_lookup
from test_advice import note
from test_lookup import AT, capture

from shiwen import wiki
from shiwen.db import val
from shiwen.knowledge import build_wiki, compare
from shiwen.knowledge.study_evidence import mention_only

db = test_lookup.db
CYLINDER = (
    "量筒是什么？",
    "量筒是练习纸上拼写错误的一个术语。",
    "量筒是用来测量液体体积的容器。",
)


@pytest.mark.parametrize(
    "question,report,definition",
    [
        CYLINDER,
        ("什么是磁针？", "磁针是目录中抄写错误的名词。", "磁针是一根可以自由转动的小磁铁。"),
        (
            "What is a compass?",
            "A compass is a misspelled word on the sign.",
            "A compass is an instrument that indicates direction.",
        ),
        (
            "What does pollen mean?",
            "Pollen is a misspelt term in the visitor log.",
            "Pollen is a powder produced by flowers.",
        ),
    ],
)
def test_a_spelling_report_neither_corrects_nor_displaces_a_definition(question, report, definition):
    notice = note(question, report).candidate
    meaning = note(question, definition, "b").candidate
    assert notice.answer == report and not notice.reviewable and not notice.correction
    assert not any(ref.usage == "correction" for ref in notice.evidence)
    assert mention_only(report) and not mention_only(definition)
    for first, second in ((notice, meaning), (meaning, notice)):
        relation = compare(first, second)
        assert not relation.reuse and not relation.freeze
        combined = note(question, f"{first.answer} {second.answer}").candidate
        assert combined.answer == definition and combined.reviewable and not combined.correction


@pytest.mark.parametrize(
    "text",
    [
        "校对是在书稿中检查拼写错误的工作。",
        "讹字是在书籍中抄写错误的字。",
        "A typo is a misspelled word in a document.",
        "A misspelling is a word written with the wrong letters.",
    ],
)
def test_definitions_about_writing_are_not_occurrences(text):
    assert not mention_only(text)


@pytest.mark.parametrize(
    "correction",
    [
        "刚才写错了，材料上的名称应重新核实。",
        "上一条回复有一个拼写错误。",
        "我先前的回答中有抄写错误。",
        "拼写错误，正确拼法需核对。",
        "更正，原来的名称有误。",
        "Correction: I misspelled the source label.",
    ],
)
def test_genuine_corrections_still_require_review(correction):
    question = "Why do the labels differ?" if correction.isascii() else "为什么材料上的名称有差异？"
    item = note(question, correction).candidate
    assert item.correction and not item.reviewable
    assert any(ref.usage == "correction" and ref.quote == correction for ref in item.evidence)


def test_a_causal_statement_about_a_typo_stays_a_reference():
    question = "为什么名称有差异？"
    item = note(question, "因为抄写错误导致材料上的名称不统一。").candidate
    assert not item.correction and not item.reviewable


def test_even_an_approved_report_leaves_the_lesson_open():
    lesson = note("How can I navigate at sea?", "First understand a compass.", "lesson")
    report = note("What is a compass?", "A compass is a misspelled word on the sign.", "label")
    result = build_wiki([lesson, report.model_copy(update={"status": "confirmed"})])
    [gap] = result.gaps
    assert gap.target == "compass" and not gap.possible_explanations
    assert not result.relations


@pytest.mark.parametrize("report_first", [True, False])
@pytest.mark.parametrize("confirmed", [True, False])
def test_independent_reports_keep_the_definition_and_its_original_scope(db, report_first, confirmed):
    question, report, definition = CYLINDER

    def add(thread, prompt, reply, *, approve=False, scope="lab"):
        mid = capture(db, thread=thread, scope=scope, q=prompt, a=reply, confirmed=approve)
        return val(db, "SELECT knowledge_id FROM parts WHERE message_id=?", (mid,))

    lesson = add("lesson", "怎样测量液体体积？", "先理解量筒。")
    other = add("elsewhere", question, definition, scope="main", approve=True)
    wiki.refresh(db, at=AT)
    assert len(wiki.project(db, AT, "zh-CN")["gaps"]) == 1
    if report_first:
        label = add("label", question, report)
    meaning = add("meaning", question, definition, approve=confirmed)
    if not report_first:
        label = add("label", question, report)
    assert len({lesson, other, meaning, label}) == 4
    assert add("duplicate", question, definition) == meaning
    active = {
        row["knowledge_id"]: (row["status"], row["eligible"])
        for row in db.execute("SELECT knowledge_id,status,eligible FROM active_versions")
    }
    assert active[meaning] == ("confirmed" if confirmed else "pending", 1)
    assert active[label] == ("pending", 0)
    for force in (False, True):
        wiki.refresh(db, at=AT, force=force)
        view = wiki.project(db, AT, "zh-CN")
        assert not view["gaps"]
        assert {
            (link["from_id"], link["to_id"])
            for link in view["relations"]
            if link["kind"] == "prerequisite"
        } == {(lesson, meaning)}
    assert not val(db, "SELECT count(*) FROM review_attempts")


def test_explicit_retraction_of_a_confirmed_answer_still_freezes_practice(db):
    question, _, definition = CYLINDER
    first = capture(db, thread="first", q=question, a=definition)
    update = capture(
        db,
        thread="amendment",
        q=question,
        a="上一条回答中有拼写错误，器皿的名称需要重新核对。",
        confirmed=False,
    )
    keys = {
        row[0]
        for row in db.execute(
            "SELECT knowledge_id FROM parts WHERE message_id IN (?,?)", (first, update)
        )
    }
    assert len(keys) == 1
    [(status, eligible)] = db.execute("SELECT status,eligible FROM active_versions")
    assert status == "conflict" and not eligible
