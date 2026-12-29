"""Check what a name describes before accepting a prerequisite explanation."""

import pytest
import test_wiki
from test_advice import note
from test_wiki import _add, _read

from shiwen import wiki
from shiwen.db import insert, val
from shiwen.knowledge import build_wiki

db = test_wiki.db

CASES = [
    (
        ("在航海中，如何调整船帆？", "先理解帆桁。"),
        "在航海中，什么是帆桁？",
        "帆桁是今天画展的主题。",
        "帆桁是支撑船帆的横杆。",
    ),
    (
        ("在词典编纂中，如何表示词形变化？", "先理解词头。"),
        "在词典编纂中，什么是词头？",
        "词头是我昨天给仓鼠起的名字。",
        "词头是词条开头标明检索对象的词。",
    ),
    (
        ("In editing, how can I format a news story?", "First understand a dateline."),
        "In editing, what is a dateline?",
        "Dateline is the name of our meeting last week.",
        "A dateline is a line giving the place and date of a report.",
    ),
]


@pytest.mark.parametrize("lesson,question,report,definition", CASES)
@pytest.mark.parametrize("specific", [True, False])
def test_excluding_a_name_report_never_promotes_the_runner_up(
    lesson, question, report, definition, specific
):
    prompt, instruction = lesson
    if not specific:
        prompt = "How should I prepare?" if prompt.isascii() else "如何提前准备？"
    source = note(prompt, instruction, "source")
    event = note(question, report, "event")
    meaning = note(question, definition, "meaning")
    [initial] = build_wiki([source]).gaps
    for locale in ("zh-CN", "en"):
        for pair in ([meaning, event], [event, meaning]):
            mixed = build_wiki([source, *pair], locale=locale)
            assert not mixed.relations
            [gap] = mixed.gaps
            assert gap.id == initial.id and gap.possible_explanations == ("meaning",)
        remaining = build_wiki([source, event], locale=locale)
        assert not remaining.relations
        [gap] = remaining.gaps
        assert gap.id == initial.id and not gap.possible_explanations
        assert any("event" in topic.knowledge_ids for topic in remaining.topics)
        actual = build_wiki([source, meaning], locale=locale)
        if specific:
            [link] = actual.relations
            assert link.kind == "prerequisite" and link.to_id == "meaning"
            assert not actual.gaps
        else:
            assert not actual.relations
            assert actual.gaps[0].possible_explanations == ("meaning",)


@pytest.mark.parametrize("lesson,question,report,definition", CASES)
def test_confirming_a_report_keeps_the_gap_until_the_answer_explains_it(
    lesson, question, report, definition
):
    source = note(*lesson, "source")
    event = note(question, report, "event")
    for text in (report, definition, report):
        entry = event.model_copy(
            update={
                "manual": True,
                "status": "confirmed",
                "candidate": event.candidate.model_copy(update={"answer": text}),
            }
        )
        page = build_wiki([source, entry])
        if text == report:
            [gap] = page.gaps
            assert not page.relations and not gap.possible_explanations
        else:
            [link] = page.relations
            assert link.to_id == "event" and not page.gaps


def test_previously_cached_title_expires_but_the_same_snooze_stays_in_effect(db):
    lesson, question, report, _ = CASES[-1]
    _add(db, "lesson", *lesson)
    [gap] = _read(db)["gaps"]
    insert(db, "gap_decisions", id=gap["id"], knowledge_id="lesson", decision="later", decided_at=70)
    _add(db, "event", question, report, at=80)
    wiki.refresh(db)
    # Recreate the earlier note shape, including the link it would have cached.
    db.execute("UPDATE wiki_facts SET note=json_remove(note,'$.name_report')")
    db.execute("DELETE FROM wiki_state WHERE scope_id='east'")
    wiki.refresh(db)
    [old] = _read(db)["relations"]
    db.execute("UPDATE wiki_state SET generation=15")
    db.execute("UPDATE wiki_facts SET generation=15")
    deadline = 70 + 7 * 86400
    for mode in ("read", "refresh", "rebuild"):
        if mode != "read":
            wiki.refresh(db, force=mode == "rebuild")
            assert val(db, "SELECT generation FROM wiki_state WHERE scope_id='east'") >= 16
        db.execute("PRAGMA query_only=ON")
        writes = db.total_changes
        assert wiki.suggestion(db, old["id"], deadline, "en") is None
        assert not _read(db, at=deadline - 1)["gaps"]
        current = _read(db, at=deadline)
        assert not current["relations"]
        assert current["gaps"] == [gap]
        assert db.total_changes == writes
        db.execute("PRAGMA query_only=OFF")
