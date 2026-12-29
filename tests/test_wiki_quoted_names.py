"""Check literal name boundaries when matching definitions across conversations."""

import pytest
import test_wiki
from test_wiki import _add, _read

from shiwen import wiki
from shiwen.db import rows, val
from shiwen.knowledge.definitions import quoted_fragment

db = test_wiki.db

LESSON = ("在翻译中，如何减少误读？", "先理解分类。")
GRAMMAR = ("在翻译中，“名词分类”是什么？", "分类是指将不同的事物分成若干组。")
MEANING = ("在翻译中，如何理解分类？", "分类是给一组对象按属性分组的过程。")


@pytest.mark.parametrize(
    ("question", "name", "fragment"),
    [
        ("What is a “word length”?", "length", "length"),
        ('In music, what does "term Duration" mean?', "Duration", "Duration"),
        ('What does "term Paper Size" mean?', "Paper Size", "paper size"),
        ("什么是「词语搭配」？", "搭配", "搭配"),
        ("『术语规范』是什么意思？", "规范", "规范"),
        ("在翻译中，“名词分类”是什么？", "名词分类", ""),
        ("什么是术语“规范”？", "规范", ""),
        ("What does the word “length” mean?", "length", ""),
        ("What does the word length mean?", "length", ""),
        ("What does “wording” mean?", "ing", ""),
        ("What does “word length」 mean?", "length", ""),
        ("What does “word length” mean?", "ength", ""),
    ],
)
def test_only_a_full_quoted_name_can_restrict_an_exact_recorded_part(question, name, fragment):
    assert quoted_fragment(question, (name,)) == fragment


@pytest.mark.parametrize("other_first", [True, False])
@pytest.mark.parametrize("specific", [True, False])
def test_rejecting_a_fragment_does_not_promote_a_competing_answer(db, other_first, specific):
    question, answer = LESSON
    _add(db, "source", question if specific else "如何安排复习？", answer)
    [initial] = _read(db)["gaps"]
    definitions = (("other", MEANING), ("grammar", GRAMMAR))
    for i, (kid, pair) in enumerate(definitions if other_first else reversed(definitions)):
        _add(db, kid, *pair, at=20 + i)
        wiki.refresh(db)
    for locale in ("en", "zh-CN"):
        page = _read(db, locale=locale)
        assert not page["relations"]
        [gap] = page["gaps"]
        assert gap["id"] == initial["id"] and gap["possible_explanations"] == ["other"]
    db.execute("DELETE FROM knowledge WHERE id='other'")
    wiki.refresh(db)
    assert _read(db)["gaps"] == [initial]
    assert not _read(db)["relations"]


@pytest.mark.parametrize(
    ("lesson", "definition"),
    [
        (
            ("In typography, how can I balance headlines?", "First understand length."),
            (
                "In typography, what does the word “length” mean?",
                "The word length means the extent from end to end.",
            ),
        ),
        (
            ("In typography, how can I balance headlines?", "First understand word length."),
            (
                "In typography, what is “word length”?",
                "Word length is the number of letters in a word.",
            ),
        ),
        (
            ("在翻译中，如何减少误读？", "先理解名词分类。"),
            ("在翻译中，“名词分类”是什么？", "名词分类是指将名词分入不同的组。"),
        ),
    ],
)
def test_a_complete_quoted_subject_still_supports_a_link(db, lesson, definition):
    _add(db, "lesson", *lesson)
    _add(db, "definition", *definition)
    wiki.refresh(db)
    page = _read(db)
    [link] = page["relations"]
    assert (link["from_id"], link["to_id"]) == ("lesson", "definition")
    assert not page["gaps"]


def test_cached_link_from_a_name_fragment_expires_on_read_and_refresh(db):
    _add(db, "source", *LESSON)
    [initial] = _read(db)["gaps"]
    _add(db, "grammar", *GRAMMAR, at=40)
    wiki.refresh(db)
    # Render the previous fact layout to obtain an actual cached link.
    db.execute("UPDATE wiki_facts SET note=json_remove(note,'$.quoted_fragment')")
    db.execute("DELETE FROM wiki_state WHERE scope_id='east'")
    wiki.refresh(db)
    [obsolete] = _read(db)["relations"]
    db.execute("UPDATE wiki_state SET generation=14")
    db.execute("UPDATE wiki_facts SET generation=14")

    def originals():
        tables = ("knowledge", "versions", "evidence", "jobs", "gap_decisions", "review_attempts")
        return [rows(db, f"SELECT * FROM {table}") for table in tables]

    before = originals()
    for mode in ("read", "refresh", "rebuild"):
        if mode != "read":
            wiki.refresh(db, force=mode == "rebuild")
            assert val(db, "SELECT generation FROM wiki_state WHERE scope_id='east'") >= 15
        db.execute("PRAGMA query_only=ON")
        writes = db.total_changes
        assert wiki.suggestion(db, obsolete["id"], 800, "en") is None
        assert wiki.relations(db, 800, "en", scope_id="east", knowledge_id="source") == []
        assert wiki.gaps(db, 800, "en") == _read(db)["gaps"] == [initial]
        assert db.total_changes == writes
        db.execute("PRAGMA query_only=OFF")
        assert originals() == before
