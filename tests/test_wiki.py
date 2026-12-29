"""Exercise real SQLite transactions with independent fictional notes."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from shiwen import wiki
from shiwen.db import initialize_connection, insert, rows, val
from shiwen.knowledge import Message, analyze_turn
from shiwen.library import new_version

Q = "Why does refraction occur?"
A = "A ray bends because its speed changes."
CACHE = ("Why stagger cache expiry?", "Staggering expiration spreads the workload.")
RETRY = ("How does retry jitter work?", "Random backoff spreads requests over time.")
EMPTY = {"topics": [], "gaps": [], "relations": []}


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        initialize_connection(db)
        db.execute("BEGIN")
        for sid in ("east", "west"):
            insert(
                db,
                "scopes",
                id=sid,
                kind="snapshot",
                label=sid,
                account="lab",
                workspace="local",
                project=sid,
                first_at=1,
                retention="body",
            )
        yield db


def _add(db, kid, question=Q, answer=A, *, sid="east", at=10, mirror=None):
    pair = []
    for role, text in (("user", question), ("assistant", answer)):
        mid = f"{kid}-{role}"
        ref = f"{mid}-v1"
        insert(
            db,
            "messages",
            id=mid,
            scope_id=sid,
            thread_id=kid,
            external_id=mid,
            branch="main",
            turn_id=kid,
            parent_id=f"{kid}-user" if role == "assistant" else None,
            role=role,
            title="Optics",
            received_at=at,
            sent_at=at,
            precision="message",
            head=ref,
            mirror_key=mirror if role == "user" else None,
        )
        insert(
            db, "revisions", id=ref, message_id=mid, revision=1, text=text, complete=1, received_at=at
        )
        pair.append(Message(ref=ref, role=role, text=text))
    db.execute("INSERT INTO revision_parents VALUES(?,1,1)", (pair[1].ref,))
    candidate = analyze_turn(pair[0], pair[1:], locale="en").parts[0]
    insert(
        db,
        "knowledge",
        id=kid,
        scope_id=sid,
        knowledge_key=candidate.knowledge_key,
        subject=candidate.subject,
        active_id="",
        created_at=at,
    )
    vid = new_version(db, kid, pair[0].ref, candidate, at)
    db.execute("UPDATE knowledge SET active_id=? WHERE id=?", (vid, kid))
    return vid


def _read(db, sid="east", locale="en", at=800):
    return wiki.project(db, at, locale, scope_id=sid)


def test_projection_round_trip_and_read_only_fallback(db, monkeypatch):
    _add(db, "optic")
    _add(db, "cache", *CACHE)
    _add(db, "retry", *RETRY)
    _add(db, "other", sid="west")
    db.execute("PRAGMA query_only=ON")
    expected = _read(db, None)
    zh = _read(db, None, "zh-CN")
    assert len(expected["topics"]) == 4 and len(expected["relations"]) == 1
    assert len({t["id"] for t in expected["topics"]}) == 4
    assert [t["id"] for t in expected["topics"]] == [t["id"] for t in zh["topics"]]
    assert [t["title"] for t in expected["topics"]] != [t["title"] for t in zh["topics"]]
    assert all(g["topic_id"] in {t["id"] for t in expected["topics"]} for g in expected["gaps"])
    assert not val(db, "SELECT count(*) FROM wiki_topics")
    db.execute("PRAGMA query_only=OFF")
    wiki.refresh(db, "west")
    assert val(db, "SELECT count(*) FROM wiki_topics") == 1
    assert _read(db, None) == expected
    wiki.refresh(db, ["east", "east"], 100)
    db.execute("PRAGMA query_only=ON")
    monkeypatch.setattr(wiki, "_load", lambda *_: pytest.fail("unexpected cold rebuild"))
    assert _read(db, None) == expected
    assert _read(db, None, "zh-CN") == zh
    assert not _read(db, "west")["relations"]
    assert _read(db, "absent") == EMPTY


def test_a_rule_change_reads_old_knowledge_without_reextracting_it(db):
    _add(
        db,
        "loom",
        "How should I choose a bobbin?",
        "You need to understand thread weight. Use the matching number on the spool.",
    )
    wiki.refresh(db)
    expected = _read(db)
    assert [item["target"] for item in expected["gaps"]] == ["thread weight"]
    generation = val(db, "SELECT generation FROM wiki_state WHERE scope_id='east'")
    db.execute("UPDATE wiki_state SET generation=generation-1")
    db.execute("UPDATE wiki_facts SET generation=generation-1,note=json_remove(note,'$.prerequisites')")
    db.execute("DELETE FROM wiki_suggestions")

    def originals():
        return tuple(
            rows(db, f"SELECT * FROM {table}")
            for table in ("jobs", "versions", "knowledge", "evidence", "review_attempts")
        )

    before = originals()
    changes = db.total_changes
    db.execute("PRAGMA query_only=ON")
    assert _read(db) == expected
    assert wiki.gaps(db, 800, "en") == expected["gaps"]
    assert db.total_changes == changes
    db.execute("PRAGMA query_only=OFF")
    wiki.refresh(db)
    assert val(db, "SELECT generation FROM wiki_facts WHERE knowledge_id='loom'") == generation
    assert val(db, "SELECT count(*) FROM wiki_suggestions") == 1
    assert originals() == before and _read(db) == expected
    changes = db.total_changes
    wiki.refresh(db)
    assert db.total_changes == changes


def test_previous_cache_rechecks_cross_conversation_definitions_on_read_and_refresh(db):
    _add(db, "typeset", "How do I arrange type?", "First understand line spacing.")
    wiki.refresh(db)
    [prompt] = _read(db)["gaps"]
    assert prompt["target"] == "line spacing"
    _add(db, "meaning", "What is Line Spacing?", "The distance between the baselines of two lines.")
    wiki.refresh(db)
    expected = _read(db)
    [link] = expected["relations"]
    assert (link["from_id"], link["to_id"]) == ("typeset", "meaning")
    assert not expected["gaps"]
    generation = val(db, "SELECT generation FROM wiki_state WHERE scope_id='east'")
    assert generation >= 9
    db.execute("UPDATE wiki_state SET generation=8")
    db.execute(
        "UPDATE wiki_facts SET generation=8, note=json_remove(note,'$.concept_terms','$.study_fields')"
    )
    db.execute("DELETE FROM wiki_suggestions")

    def source_rows():
        return [
            rows(db, f"SELECT * FROM {table}")
            for table in ("knowledge", "versions", "evidence", "jobs", "review_attempts")
        ]

    before = source_rows()
    db.execute("PRAGMA query_only=ON")
    changes = db.total_changes
    assert _read(db) == expected
    assert wiki.gaps(db, 800, "en") == []
    assert wiki.suggestion(db, link["id"], 800, "en") == link
    assert db.total_changes == changes
    db.execute("PRAGMA query_only=OFF")
    wiki.refresh(db)
    assert _read(db) == expected
    assert val(db, "SELECT count(*) FROM wiki_facts WHERE generation=?", (generation,)) == 2
    assert val(db, "SELECT count(*) FROM wiki_suggestions WHERE target_id IS NOT NULL") == 1
    changes = db.total_changes
    wiki.refresh(db)
    assert db.total_changes == changes and before == source_rows()


def test_projection_limits_entries_without_losing_membership(db):
    for i in range(106):
        _add(db, f"note-{i}", answer=f"The beam bends because its speed changes in sample {i}.", at=i)
    cold = _read(db)
    wiki.refresh(db)
    assert _read(db) == cold
    (page,) = cold["topics"]
    assert page["has_more"] is True
    assert len(page["knowledge_ids"]) == 106
    assert tuple(e["id"] for e in page["entries"]) == page["knowledge_ids"][:100]
    assert len(page["entries"]) == 100 and page["entries"][0]["id"] == "note-105"
    assert set(page["entries"][0]) == {
        "id",
        "question",
        "answer",
        "status",
        "scope",
        "conditions",
        "exceptions",
        "version_id",
        "kind",
        "origin",
        "reason",
        "updated_at",
        "verified",
        "source_count",
        "verbatim",
        "note",
        "changed_fields",
        "previous_version_id",
        "context_question",
        "pending_update",
    }


def test_multiline_conditions_and_exceptions_are_not_flattened(db):
    _add(db, "optic", answer=A + " Only if the media differ. Unless the angle is zero.")
    cold = _read(db)
    wiki.refresh(db)
    assert _read(db) == cold
    item = cold["topics"][0]["entries"][0]
    assert "Only if" in item["conditions"] and "Unless" in item["exceptions"]


def test_unchanged_scopes_do_no_writes_and_independent_page_keeps_time(db):
    vid = _add(db, "optic")
    _add(db, "task", *RETRY, at=14)
    wiki.refresh(db, at=40)
    table = "SELECT rowid,* FROM wiki_topics ORDER BY id"
    before = rows(db, table)
    writes = db.total_changes
    wiki.refresh(db, at=50)
    assert db.total_changes == writes
    db.execute("DELETE FROM wiki_state")
    wiki.refresh(db, at=60)
    assert rows(db, table) == before
    db.execute("UPDATE versions SET status='conflict' WHERE id=?", (vid,))
    assert A not in str([p["summary"] for p in _read(db)["topics"]])
    wiki.refresh(db, at=70)
    after = rows(db, table)
    (old,) = [r for r in before if r["updated_at"] == 14]
    assert old in after
    assert {r["updated_at"] for r in after} == {14, 70}
    assert len(_read(db)["gaps"]) == 1
    db.execute("UPDATE versions SET status='invalid' WHERE id=?", (vid,))
    wiki.refresh(db, at=71)
    assert rows(db, table) == [old]


def test_refresh_belongs_to_callers_transaction(db):
    _add(db, "first")
    wiki.refresh(db)
    db.commit()
    expected = _read(db)
    db.execute("BEGIN IMMEDIATE")
    _add(db, "new", *RETRY)
    wiki.refresh(db)
    assert db.in_transaction and len(_read(db)["topics"]) == 2
    db.rollback()
    assert _read(db) == expected
    assert val(db, "SELECT count(*) FROM wiki_members") == 1


@pytest.mark.parametrize(
    "operation",
    [
        "DELETE FROM knowledge WHERE id='optic'",
        "DELETE FROM versions",
        "DELETE FROM revisions WHERE id='optic-user-v1'",
        "DELETE FROM messages WHERE id='optic-assistant'",
        "DELETE FROM scopes WHERE id='east'",
        "UPDATE scopes SET enabled=0 WHERE id='east'",
        "INSERT INTO exclusions(id,scope_id,thread_id) VALUES('x','east','optic')",
    ],
)
def test_delete_and_revoke_have_immediate_effect_without_refresh(db, operation):
    _add(db, "optic")
    wiki.refresh(db)
    db.execute(operation)
    assert _read(db, None) == EMPTY
    wiki.refresh(db)
    assert _read(db, None) == EMPTY
    for table in ("wiki_members", "wiki_topics", "wiki_suggestions", "wiki_facts"):
        assert val(db, f"SELECT count(*) FROM {table}") == 0
    assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_mirror_activation_can_change_another_scope_without_writes(db):
    _add(db, "primary", mirror="lens")
    _add(db, "secondary", mirror="lens", sid="west")
    wiki.refresh(db)
    assert _read(db, "west") == EMPTY
    db.execute("UPDATE scopes SET enabled=0 WHERE id='east'")
    assert _read(db) == EMPTY
    assert _read(db, "west")["topics"][0]["knowledge_ids"] == ("secondary",)
    wiki.refresh(db)
    db.execute("UPDATE scopes SET enabled=1 WHERE id='east'")
    assert _read(db, "west") == EMPTY
    wiki.refresh(db)
    db.execute("DELETE FROM scopes WHERE id='east'")
    assert _read(db, "west")["topics"][0]["knowledge_ids"] == ("secondary",)


def test_manual_relations_override_suggestions_and_cannot_cross_scopes(db):
    _add(db, "a", *CACHE)
    _add(db, "b", *RETRY)
    _add(db, "c", sid="west")
    wiki.refresh(db)
    (link,) = _read(db)["relations"]
    insert(
        db,
        "relations",
        id="manual",
        from_id=link["from_id"],
        to_id=link["to_id"],
        kind=link["kind"],
        reason="Two scheduling strategies",
        confirmed=1,
    )
    insert(db, "relations", id="other", from_id="a", to_id="c", kind="contrast", reason="Private")
    (display,) = _read(db, None)["relations"]
    assert display["id"] == "manual" and display["confirmed"] is True
    db.execute("UPDATE relations SET hidden=1 WHERE id='manual'")
    assert not _read(db, None)["relations"]
    db.execute("DELETE FROM knowledge WHERE id='a'")
    assert not _read(db, None)["relations"]
    wiki.refresh(db)
    assert not _read(db, None)["relations"]
    assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_hiding_a_suggestion_rechecks_visibility_and_version_without_loading_articles(db, monkeypatch):
    from shiwen.db import Problem
    from shiwen.relationships import hide

    first = _add(db, "a", *CACHE)
    _add(db, "b", *RETRY)
    (link,) = _read(db)["relations"]
    key = link["id"]
    monkeypatch.setattr(wiki, "_assemble", lambda *a, **kw: pytest.fail("article assembled"))
    assert wiki.suggestion(db, key, 800, "en") == link
    wiki.refresh(db)
    with monkeypatch.context() as patch:
        patch.setattr(wiki, "_catalog", lambda *_: pytest.fail("all titles loaded"))
        assert wiki.suggestion(db, key, 800, "en") == link
        assert wiki.suggestion(db, "unknown", 800, "en") is None
    db.execute("UPDATE versions SET status='confirmed' WHERE id=?", (first,))
    with pytest.raises(Problem, match="link_changed"):
        hide(db, key, link["revision"], 810, "zh-CN")
    assert not val(db, "SELECT 1 FROM relations")
    wiki.refresh(db)
    current = wiki.suggestion(db, key, 820, "zh-CN")
    assert current["revision"] != link["revision"]
    hide(db, key, current["revision"], 820, "en")
    hide(db, key, current["revision"], 820, "en")
    assert wiki.suggestion(db, key, 830, "en") is None
    assert val(db, "SELECT count(*) FROM relations WHERE hidden AND reason='' AND boundary=''") == 1
    assert val(db, "SELECT count(*) FROM active_versions") == 2
    db.execute("UPDATE scopes SET enabled=0 WHERE id='east'")
    assert wiki.suggestion(db, key, 830, "en") is None
    with pytest.raises(Problem, match="not_found"):
        hide(db, key, current["revision"], 840, "en")


def test_snoozed_gap_returns_at_boundary_without_rebuilding_or_grading(db):
    _add(db, "a")
    wiki.refresh(db)
    (gap,) = _read(db)["gaps"]
    insert(db, "gap_decisions", id=gap["id"], knowledge_id="a", decision="later", decided_at=42)
    expiry = 42 + 7 * 86400
    assert not _read(db, at=expiry - 1)["gaps"]
    assert _read(db, at=expiry)["gaps"] == [gap]
    for action in ("known", "dismiss"):
        db.execute("UPDATE gap_decisions SET decision=?", (action,))
        assert not _read(db, at=expiry)["gaps"]


def test_read_shortcuts_agree_with_projection_and_skip_article_loads(db, monkeypatch):
    _add(db, "optic")
    _add(db, "cache", *CACHE)
    _add(db, "retry", *RETRY)
    _add(db, "west", sid="west")
    insert(
        db, "relations", id="manual", from_id="optic", to_id="retry", kind="contrast", reason="Practice"
    )
    insert(
        db, "relations", id="other", from_id="optic", to_id="west", kind="contrast", reason="Private"
    )
    expected = _read(db, None)
    primary = _read(db)
    _read_west = _read(db, "west")["gaps"]
    for _ in range(2):
        assert wiki.gaps(db, 800, "en", limit=2) == expected["gaps"][:2]
        assert wiki.gaps(db, 800, "en", scope_id="west") == _read_west
        assert wiki.gaps(db, 800, "en", limit=0) == []
        assert (
            wiki.relations(db, 800, "en", scope_id="east", knowledge_id="retry") == primary["relations"]
        )
        assert not wiki.relations(db, 800, "en", scope_id="west", knowledge_id="retry")
        wiki.refresh(db)
        monkeypatch.setattr(wiki, "_read", lambda *_: pytest.fail("unnecessary article load"))
    db.execute("UPDATE relations SET hidden=1")
    assert len(wiki.relations(db, 800, "en", scope_id="east", knowledge_id="retry")) == 1
    gap = expected["gaps"][0]
    insert(
        db,
        "gap_decisions",
        id=gap["id"],
        knowledge_id=gap["knowledge_id"],
        decision="later",
        decided_at=800,
    )
    assert wiki.gaps(db, 800, "en") == expected["gaps"][1:]
    assert wiki.gaps(db, 800 + 7 * 86400, "en") == expected["gaps"]
    db.execute("UPDATE scopes SET enabled=0")
    assert not wiki.relations(db, 800, "en", scope_id="east", knowledge_id="retry")
    assert not wiki.gaps(db, 800, "en")


def test_new_member_does_not_rewrite_prior_members(db):
    for i in range(40):
        _add(db, f"prior-{i}", at=i)
    wiki.refresh(db)
    _add(db, "new", at=400)
    before = db.total_changes
    wiki.refresh(db)
    assert db.total_changes - before < 8
    assert _read(db)["topics"][0]["entries"][0]["id"] == "new"


def _apply(db, kind, topic_id=None, *, at=55, **fields):
    from shiwen.topic_api import TopicEdit, change

    latest = _read(db)
    state = latest["topics"] or latest.get("undo", [])
    return change(
        db,
        TopicEdit(
            scope_id="east", revision=state[0]["revision"], kind=kind, topic_id=topic_id, **fields
        ),
        at,
    )


def _undo(db):
    from shiwen.topic_api import CatalogRevision, undo

    (event,) = _read(db)["undo"]
    return undo(db, event["id"], CatalogRevision(scope_id="east", revision=event["revision"]), 100)


def _topic(db, key):
    return next(page for page in _read(db)["topics"] if page["id"] == key)


def test_two_topics_share_one_editable_version_and_do_not_duplicate_practice(db):
    from shiwen import library

    first = _add(db, "optic")
    _add(db, "paint", "What is watercolor painting?", "Pigment is suspended in water.")
    wiki.refresh(db)
    original = next(t for t in _read(db)["topics"] if "optic" in t["knowledge_ids"])
    second = _apply(db, "create", title="Observation techniques", knowledge_ids=["optic"])["topic_id"]
    assert _topic(db, second)["entries"] == original["entries"]
    assert val(db, "SELECT count(*) FROM versions WHERE knowledge_id='optic'") == 1
    library.edit(db, "optic", first, {"answer": "The path changes at the boundary."}, 80)
    wiki.refresh(db)
    primary = _topic(db, original["id"])
    added = _topic(db, second)
    assert added["entries"] == primary["entries"]
    assert added["entries"][0]["answer"] == "The path changes at the boundary."
    assert added["changes"][0]["kind"] == "updated"
    assert added["changes"][0]["version_id"] == primary["changes"][0]["version_id"]
    _apply(db, "exclude", second, knowledge_ids=["optic"])
    assert second not in {p["id"] for p in _read(db)["topics"]}
    assert _topic(db, original["id"])["entries"] == primary["entries"]
    assert val(db, "SELECT count(*) FROM versions WHERE knowledge_id='optic'") == 2
    assert val(db, "SELECT count(*) FROM review_attempts") == 0
    _undo(db)
    assert _topic(db, second)["entries"] == primary["entries"]


def test_move_split_merge_confirm_and_lifo_undo(db):
    _add(db, "a")
    _add(db, "b")
    _add(db, "c", *RETRY)
    wiki.refresh(db)
    main = next(p["id"] for p in _read(db)["topics"] if "a" in p["knowledge_ids"])
    other = next(p["id"] for p in _read(db)["topics"] if "c" in p["knowledge_ids"])
    _apply(db, "rename", main, title="Light studies")
    _apply(db, "confirm", main)
    assert _topic(db, main)["confirmed"]
    split = _apply(db, "split", main, knowledge_ids=["a"], title="Ray paths")["topic_id"]
    assert _topic(db, split)["knowledge_ids"] == ("a",)
    assert _topic(db, main)["knowledge_ids"] == ("b",)
    _apply(db, "include", main, knowledge_ids=["a"])
    assert set(_topic(db, main)["knowledge_ids"]) == {"a", "b"}
    _apply(db, "move", main, target_id=other, knowledge_ids=["a"])
    assert set(_topic(db, other)["knowledge_ids"]) == {"a", "c"}
    _apply(db, "merge", split, target_id=other)
    latest = _read(db)
    assert len(latest["topics"]) == 2
    assert len(_topic(db, other)["entries"]) == 2
    assert all(g["topic_id"] in {p["id"] for p in latest["topics"]} for g in latest["gaps"])
    _undo(db)
    assert _topic(db, split)["title"] == "Ray paths"
    _undo(db)
    _undo(db)
    _undo(db)
    assert _topic(db, main)["confirmed"] and _topic(db, main)["title"] == "Light studies"
    _undo(db)
    _undo(db)
    assert _topic(db, main)["title"] != "Light studies" and not _topic(db, main)["manual"]
    assert "undo" not in _read(db)
    assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_manual_titles_cannot_leak_through_disabled_or_deleted_sources(db):
    _add(db, "a")
    _add(db, "unrelated", sid="west")
    wiki.refresh(db)
    _apply(db, "create", title="Private study label", knowledge_ids=["a"])
    assert "Private study label" in str(_read(db))
    assert "Private study label" not in str(_read(db, "west"))
    db.execute("UPDATE scopes SET enabled=0 WHERE id='east'")
    assert _read(db) == EMPTY
    assert "Private study label" not in str(_read(db, None))
    db.execute("UPDATE scopes SET enabled=1 WHERE id='east'")
    assert "Private study label" in str(_read(db))
    db.execute("DELETE FROM knowledge WHERE id='a'")
    assert not val(db, "SELECT count(*) FROM topic_items")
    assert not val(db, "SELECT count(*) FROM topic_changes")


def test_hidden_final_membership_can_be_restored_without_new_knowledge(db):
    _add(db, "a")
    (page,) = _read(db)["topics"]
    _apply(db, "exclude", page["id"], knowledge_ids=["a"])
    assert not _read(db)["topics"] and not _read(db)["gaps"]
    _undo(db)
    assert _topic(db, page["id"])["entries"] == page["entries"]


def test_old_tokens_cross_scope_references_and_ambiguous_edits_are_rejected(db):
    from shiwen.db import Problem
    from shiwen.topic_api import TopicEdit, change

    _add(db, "a")
    _add(db, "b", sid="west")
    wiki.refresh(db)
    (page,) = _read(db)["topics"]
    rename = TopicEdit(
        scope_id="east",
        revision=page["revision"],
        kind="rename",
        topic_id=page["id"],
        title="An earlier revision",
    )
    for fields in [
        {"knowledge_ids": ["a", "a"]},
        {"knowledge_ids": ["b"]},
        {"knowledge_ids": ["unknown"]},
        {"knowledge_ids": []},
        {"knowledge_ids": ["a"], "target_id": page["id"]},
    ]:
        with pytest.raises(Problem, match="invalid_topic"):
            _apply(db, "create", title="One more title", **fields)
    _apply(db, "rename", page["id"], title="Revised title")
    with pytest.raises(Problem, match="topic_changed"):
        change(db, rename, 33)
    assert _topic(db, page["id"])["title"] == "Revised title"
    assert _read(db)["topics"][0]["revision"] == _read(db, locale="zh-CN")["topics"][0]["revision"]
    db.execute("UPDATE scopes SET enabled=0 WHERE id='east'")
    with pytest.raises(Problem, match="not_found"):
        change(db, rename, 34)


def test_prerequisite_cycles_do_not_include_unrelated_tails(db):
    for name in "abcd":
        _add(db, name)
    for left, right in ("ab", "bc", "ca", "cd"):
        insert(
            db,
            "relations",
            id=left + right,
            from_id=left,
            to_id=right,
            kind="prerequisite",
            reason="A navigation example.",
            confirmed=1,
        )
    wiki.refresh(db)
    assert {edge["id"] for edge in _read(db)["relations"] if edge.get("cycle")} == {"ab", "bc", "ca"}
    assert all(
        edge["cycle"] for edge in wiki.relations(db, 20, "en", scope_id="east", knowledge_id="a")
    )
    db.execute("UPDATE relations SET hidden=1 WHERE id='ca'")
    assert not any(edge.get("cycle") for edge in _read(db)["relations"])


def test_local_cycle_search_respects_generated_edges_overrides_and_scope_boundaries(db, monkeypatch):
    _add(db, "a", "How do I check the marks?", "First understand contour lines.")
    _add(db, "b", "What are contour lines?", "They join points at an equal elevation.")
    for name in "cdef":
        _add(db, name)
    _add(db, "z", sid="west")
    wiki.refresh(db)
    for left, right in ("bc", "cd", "da", "de", "fc", "bz", "za"):
        insert(
            db,
            "relations",
            id=left + right,
            from_id=left,
            to_id=right,
            kind="prerequisite",
            reason="Sample",
        )

    def check(expected):
        for locale in ("zh-CN", "en"):
            whole = _read(db, locale=locale)["relations"]
            assert {r["from_id"] + r["to_id"] for r in whole if r.get("cycle")} == expected
            with monkeypatch.context() as patch:
                patch.setattr(wiki, "_catalog", lambda *_: pytest.fail("scanned the whole scope"))
                for kid in "abcdefz":
                    assert wiki.relations(db, 800, locale, scope_id="east", knowledge_id=kid) == [
                        r for r in whole if kid in (r["from_id"], r["to_id"])
                    ]

    check({"ab", "bc", "cd", "da"})
    insert(
        db,
        "relations",
        id="decision",
        from_id="a",
        to_id="b",
        kind="prerequisite",
        reason="Not needed",
        hidden=1,
    )
    check(set())
    db.execute("UPDATE relations SET hidden=0 WHERE id='decision'")
    check({"ab", "bc", "cd", "da"})
    db.execute("DELETE FROM relations WHERE id='decision'")
    db.execute("UPDATE relations SET hidden=1 WHERE id='cd'")
    check(set())
    db.execute("UPDATE relations SET hidden=0 WHERE id='cd'")
    db.execute("UPDATE versions SET status='conflict' WHERE knowledge_id='c'")
    wiki.refresh(db)
    check(set())
    db.execute("UPDATE versions SET status='confirmed' WHERE knowledge_id='c'")
    wiki.refresh(db)
    check({"ab", "bc", "cd", "da"})
    insert(db, "exclusions", id="hide", scope_id="east", thread_id="c")
    wiki.refresh(db)
    check(set())


def test_long_prerequisite_chains_do_not_use_recursion():
    from shiwen.knowledge.graph import cyclic_edges

    chain = [(str(i), str(i + 1)) for i in range(4000)]
    assert not cyclic_edges(chain)
    assert len(cyclic_edges([*chain, ("4000", "0")])) == 4001


def test_force_rebuild_repairs_derived_rows_and_preserves_real_edits_and_timestamps(db):
    _add(db, "alpha")
    _add(db, "beta", *RETRY)
    wiki.refresh(db)
    _apply(db, "create", title="Field index", knowledge_ids=["alpha", "beta"])
    expected = _read(db)
    db.execute("UPDATE wiki_facts SET note='invalid' WHERE knowledge_id='alpha'")
    db.execute("DELETE FROM wiki_members WHERE knowledge_id='beta'")
    wiki.refresh(db, at=1800, force=True)
    assert _read(db) == expected
    writes = db.total_changes
    wiki.refresh(db, at=1900, force=True)
    assert db.total_changes == writes
    assert _read(db) == expected


def test_metadata_only_reclassification_changes_automatic_page_without_copying_custom_members(db):
    from shiwen.knowledge import Candidate

    vid = _add(db, "sky")
    wiki.refresh(db)
    pinned = _apply(db, "create", title="Comparison", knowledge_ids=["sky"])["topic_id"]
    original = next(page for page in _read(db)["topics"] if not page["manual"])
    old = Candidate.model_validate_json(val(db, "SELECT candidate FROM versions WHERE id=?", (vid,)))
    changed = old.model_copy(update={"topic": "physics"})
    db.execute("UPDATE versions SET candidate=? WHERE id=?", (changed.model_dump_json(), vid))
    assert not val(db, "SELECT count(*) FROM wiki_facts WHERE knowledge_id='sky'")
    cold = _read(db)
    wiki.refresh(db)
    assert _read(db) == cold
    assert _topic(db, pinned)["entries"] == original["entries"]
    assert original["id"] not in {topic["id"] for topic in cold["topics"]}
    assert any(page["title"] == "Physics" for page in cold["topics"])


def test_precondition_content_is_invisible_in_other_scopes_even_after_rebuild(db):
    _add(db, "a", "How do I check the marks?", "First understand contour lines.")
    _add(db, "b", "What are contour lines?", "They join points at an equal elevation.", sid="west")
    wiki.refresh(db)
    assert len(_read(db)["gaps"]) == 1
    assert not _read(db, None)["relations"]
    _add(db, "local", "What are contour lines?", "They join points at an equal elevation.")
    assert not _read(db)["gaps"]
    wiki.refresh(db)
    assert _read(db)["relations"][0]["to_id"] == "local"
    db.execute("INSERT INTO exclusions(id,scope_id,thread_id) VALUES('hide','east','local')")
    assert not _read(db)["relations"]
    assert _read(db)["gaps"][0]["knowledge_id"] == "a"
    wiki.refresh(db)
    assert not _read(db)["relations"]


def test_replaying_changes_does_not_override_newer_content_dates(db):
    from shiwen.library import edit

    vid = _add(db, "a")
    page = _apply(db, "create", title="Manual folder", knowledge_ids=["a"])["topic_id"]
    edit(db, "a", vid, {"answer": "The ray turns at an oblique boundary."}, 220)
    wiki.refresh(db, at=300)
    assert _topic(db, page)["updated_at"] == 220
    assert _topic(db, page)["changes"][0]["kind"] == "updated"


def test_shared_practice_eligibility_tracks_live_preference_version_and_evidence(db):
    vid = _add(db, "optic")
    wiki.refresh(db)
    _apply(db, "create", title="Studio practice", knowledge_ids=["optic"])
    assert all(p["practice_ids"] == ["optic"] for p in _read(db)["topics"])
    db.execute("UPDATE knowledge SET preference='reference'")
    assert not any(p["practice_ids"] for p in _read(db)["topics"])
    db.execute("UPDATE knowledge SET preference='important'")
    assert all(p["practice_ids"] == ["optic"] for p in _read(db)["topics"])
    db.execute("UPDATE versions SET status='conflict' WHERE id=?", (vid,))
    assert not any(p["practice_ids"] for p in _read(db)["topics"])
    wiki.refresh(db)
    db.execute("UPDATE versions SET status='confirmed' WHERE id=?", (vid,))
    db.execute("UPDATE revisions SET complete=0 WHERE id='optic-assistant-v1'")
    assert not any(p["practice_ids"] for p in _read(db)["topics"])


def test_an_explicit_addition_can_outlive_a_topics_initial_source(db):
    _add(db, "first")
    _add(db, "second", *RETRY)
    wiki.refresh(db)
    topic = _apply(db, "create", title="Field observations", knowledge_ids=["first"])["topic_id"]
    _apply(db, "include", topic, knowledge_ids=["second"])
    db.execute("DELETE FROM knowledge WHERE id='first'")
    wiki.refresh(db)
    retained = _topic(db, topic)
    assert retained["title"] == "Field observations"
    assert retained["knowledge_ids"] == ("second",)
    assert "first" not in str(retained)
    _undo(db)
    assert topic not in {p["id"] for p in _read(db)["topics"]}
    assert val(db, "SELECT count(*) FROM knowledge") == 1


def test_lost_inferred_label_is_not_copied_to_later_assignments(db):
    _add(db, "first", "What is sgraffito?", "A surface is scratched to expose the layer below.")
    _add(db, "second", *RETRY)
    wiki.refresh(db)
    source = next(t for t in _read(db)["topics"] if "first" in t["knowledge_ids"])
    _apply(db, "include", source["id"], knowledge_ids=["second"])
    db.execute("DELETE FROM knowledge WHERE id='first'")
    assert "sgraffito" not in str(_read(db))
    assert _topic(db, source["id"])["title"] == "Curated topic"


def test_reminders_filter_source_before_limiting_and_follow_directory_changes(db):
    for n in range(40):
        _add(db, f"island-{n}", "How do I interpret this map?", f"First understand symbol {n}.", at=n)
    _add(db, "remote", sid="west")
    summaries = _read(db)["gaps"]
    assert len(summaries) > 32
    selected = summaries[-1]
    kid = selected["knowledge_id"]
    source_ids = [*(f"unknown-{i}" for i in range(1500)), kid, "remote"]

    def selected_gaps():
        return wiki.gaps(db, 800, "en", scope_id="east", knowledge_ids=source_ids, limit=1)

    assert selected_gaps() == [selected]
    assert not wiki.gaps(db, 800, "en", knowledge_ids=[])
    wiki.refresh(db)
    assert selected_gaps() == [selected]
    other = _apply(db, "split", selected["topic_id"], knowledge_ids=[kid], title="Map legends")[
        "topic_id"
    ]
    assert selected_gaps() == [{**selected, "topic_id": other}]
    _undo(db)
    assert selected_gaps() == [selected]
    insert(db, "gap_decisions", id=selected["id"], knowledge_id=kid, decision="later", decided_at=800)
    assert selected_gaps() == []
    db.execute("UPDATE scopes SET enabled=0 WHERE id='east'")
    assert not wiki.gaps(db, 800 + 86400 * 8, "en", knowledge_ids=[kid])


def test_visible_article_keeps_annotations_separate_and_differs_only_from_an_authorized_previous_version(
    db,
):
    from shiwen.library import edit

    original = _add(db, "ray")
    wiki.refresh(db)
    (page,) = _read(db)["topics"]
    (item,) = page["entries"]
    assert item["source_count"] == 2 and item["verbatim"] and item["origin"] == "rules"
    assert not item["changed_fields"] and item["previous_version_id"] is None
    assert item["version_id"] == original and not item["verified"]
    assert "ray" in page["sections"][0]["knowledge_ids"]
    assert item["answer"] not in page["summary"]
    choice = _apply(db, "create", title="Ray geometry", knowledge_ids=["ray"])["topic_id"]
    edit(
        db,
        "ray",
        original,
        {
            "answer": "The wave changes direction when it crosses at an angle.",
            "conditions": "An oblique incident ray.",
            "note": "Bring a rectangular block to the next session.",
        },
        80,
    )
    cold = _read(db)
    wiki.refresh(db)
    assert _read(db) == cold
    (item,) = _topic(db, choice)["entries"]
    assert item == _topic(db, page["id"])["entries"][0]
    assert item["origin"] == "manual" and not item["verbatim"] and item["verified"]
    assert item["changed_fields"] == ["answer", "conditions"]
    assert item["previous_version_id"] == original and item["version_id"] != original
    assert item["note"].startswith("Bring a rectangular block")
    assert item["note"] not in str(rows(db, "SELECT note FROM wiki_facts"))
    assert item["note"] not in str(rows(db, "SELECT * FROM wiki_topics"))
    assert _topic(db, choice)["sections"][0]["kind"] == "scenarios"
    edit(db, "ray", item["version_id"], {"note": "Bring a second sample."}, 85)
    assert _topic(db, choice)["entries"][0]["note"] == "Bring a second sample."
    assert _topic(db, choice)["updated_at"] == 80
    assert _read(db, locale="zh-CN")["topics"][0]["sections"][0]["title"] == "适用场景与限制"
    db.execute("UPDATE scopes SET enabled=0 WHERE id='east'")
    assert _read(db, None) == EMPTY


def test_revoking_only_an_older_version_removes_its_change_reference(db):
    from shiwen.knowledge import Candidate

    old = _add(db, "former")
    source = _add(db, "later", Q, "A prism bends the incoming ray.", at=40)
    candidate = Candidate.model_validate_json(
        val(db, "SELECT candidate FROM versions WHERE id=?", (source,))
    )
    version = new_version(db, "former", "later-user-v1", candidate, 100, previous=old)
    db.execute("UPDATE knowledge SET active_id=? WHERE id='former'", (version,))
    db.execute("DELETE FROM knowledge WHERE id='later'")
    db.execute("UPDATE versions SET status='updated' WHERE id=?", (old,))
    wiki.refresh(db)
    (before,) = _read(db)["topics"]
    assert before["entries"][0]["previous_version_id"] == old
    assert before["changes"][0]["kind"] == "updated"
    insert(db, "exclusions", id="hide", scope_id="east", thread_id="former")
    (after,) = _read(db)["topics"]
    assert old not in str(after) and after["entries"][0]["version_id"] == version
    assert after["entries"][0]["changed_fields"] == []
    assert after["changes"][0]["kind"] == "added"
    wiki.refresh(db)
    assert _read(db)["topics"] == [after]


def test_reviewed_link_and_current_version_metadata_agree_in_both_read_paths(db):
    from shiwen.library import edit

    first = _add(db, "a")
    second = _add(db, "b", "What is a focal length?", "A distance from the lens to its focus.")
    insert(
        db,
        "relations",
        id="link",
        from_id="a",
        to_id="b",
        kind="contrast",
        reason="Bending and focusing are different effects.",
        boundary="Check the medium.",
        confirmed=1,
    )
    insert(
        db,
        "relation_reviews",
        relation_id="link",
        from_version_id=first,
        to_version_id=second,
        origin="owner",
        reviewed_at=20,
    )

    def relation():
        whole = _read(db)["relations"]
        for kid in ("a", "b"):
            assert wiki.relations(db, 800, "en", scope_id="east", knowledge_id=kid) == whole
        return whole

    wiki.refresh(db)
    (current,) = relation()
    assert current["confirmed"] and not current["review"]["needs_review"]
    assert current["reason"] and current["boundary"]
    edit(db, "a", first, {"answer": "Light can bend at the boundary of two media."}, 90)
    (stale,) = relation()
    assert not stale["confirmed"] and stale["review"]["needs_review"]
    assert not stale["reason"] and not stale["boundary"]
    wiki.refresh(db)
    assert relation() == [stale]
    db.execute("UPDATE relations SET hidden=1 WHERE id='link'")
    assert not relation()
    db.execute("UPDATE relations SET hidden=0 WHERE id='link'")
    insert(db, "exclusions", id="hide", scope_id="east", thread_id="b")
    assert not relation()
    wiki.refresh(db)
    assert not relation()


def test_mirror_exclusions_switch_visible_ownership_in_both_directions(db):
    _add(db, "a", mirror="copy")
    _add(db, "b", mirror="copy", sid="west")
    wiki.refresh(db)

    def check(expected):
        for _ in range(2):
            visible = {r[0] for r in db.execute("SELECT knowledge_id FROM active_versions")}
            result = _read(db, None)
            assert (
                {kid for topic in result["topics"] for kid in topic["knowledge_ids"]}
                == visible
                == expected
            )
            assert {item["knowledge_id"] for item in result["gaps"]} == expected
            assert wiki.gaps(db, 800, "en") == result["gaps"]
            wiki.refresh(db)

    check({"a"})
    insert(db, "exclusions", id="block", scope_id="east", thread_id="a")
    check({"b"})
    db.execute("DELETE FROM exclusions WHERE id='block'")
    check({"a"})
    insert(
        db, "exclusions", id="global", scope_id="west", thread_id="other", knowledge_key="mirror:copy"
    )
    check(set())
    db.execute("UPDATE exclusions SET knowledge_key='mirror:other' WHERE id='global'")
    check({"a"})
    db.execute("UPDATE exclusions SET knowledge_key='mirror:copy' WHERE id='global'")
    check(set())
    db.execute("DELETE FROM exclusions WHERE id='global'")
    check({"a"})


def _labels(db, count):
    for n in range(count):
        _add(
            db,
            f"label-{n:04}",
            f"What is symbol {n:04}?",
            f"Symbol {n:04} stands for a trail curve.",
            at=n + 1,
        )


def test_browse_fetches_one_article_and_locates_off_page_links_without_losing_the_current_page(
    db, monkeypatch
):
    _labels(db, 55)
    everything = _read(db)
    pages = everything["topics"]
    assert len(pages) == 55
    last = pages[-1]
    service = wiki._assemble
    reads = []

    def tracked(page, *args, **kwargs):
        reads.append(page["id"])
        return service(page, *args, **kwargs)

    monkeypatch.setattr(wiki, "_assemble", tracked)
    for _ in range(2):
        before = db.total_changes
        db.execute("PRAGMA query_only=ON")
        first = wiki.browse(db, 800, "en", limit=12)
        assert reads == [pages[0]["id"]]
        reads.clear()
        assert first["topics"] == pages[:1]
        assert first["directory"]["total"] == 55
        assert [item["id"] for item in first["directory"]["items"]] == [p["id"] for p in pages[:12]]
        assert last["entries"][0]["answer"] not in str(first)
        direct = wiki.browse(db, 800, "en", topic_id=last["id"], limit=12)
        assert direct["topics"] == [last]
        assert direct["directory"]["offset"] == 48
        assert len(direct["directory"]["items"]) == 7
        assert direct["directory"]["items"][-1]["id"] == last["id"]
        assert reads == [last["id"]]
        reads.clear()
        next_page = wiki.browse(db, 800, "en", offset=12, topic_id=last["id"], limit=12)
        assert next_page["topics"] == [last] and next_page["directory"]["offset"] == 12
        assert next_page["directory"]["items"][0]["id"] == pages[12]["id"]
        assert reads == [last["id"]]
        reads.clear()
        untouched = wiki.browse(db, 800, "en", offset=120, limit=12, directory_only=True)
        assert untouched["directory"] == direct["directory"]
        assert not any(untouched[key] for key in ("topics", "gaps", "relations", "references"))
        assert not reads and db.total_changes == before
        db.execute("PRAGMA query_only=OFF")
        wiki.refresh(db)


def test_catalog_search_is_localized_and_keeps_titles_outside_scope_out_of_reach(db):
    _add(db, "left")
    _add(db, "other", "What is watercolor?", "Pigment is mixed with a water medium.", sid="west")
    wiki.refresh(db)
    private = _apply(db, "create", title="Étude de lumière", knowledge_ids=["left"])["topic_id"]
    find = wiki.browse(db, 800, "en", query=" E\u0301TUDE ")
    assert [p["id"] for p in find["topics"]] == [private]
    assert find["directory"]["total"] == 1
    assert not wiki.browse(db, 800, "en", query=A)["topics"]
    for locale, label in [("zh-CN", "光与成像"), ("en", "OPTICS")]:
        hit = wiki.browse(db, 800, locale, query=label)
        assert hit["directory"]["total"] == 1 and hit["topics"][0]["entries"][0]["id"] == "left"
    unrelated = wiki.browse(db, 800, "en", scope_id="west", topic_id=private)
    assert unrelated["directory"]["total"] == 1
    assert unrelated["topics"] == [] and "Étude" not in str(unrelated) and private not in str(unrelated)
    db.execute("UPDATE scopes SET enabled=0 WHERE id='east'")
    revoked = wiki.browse(db, 800, "en", topic_id=private)
    assert revoked == unrelated
    assert wiki.members(db, private) == []
    assert wiki.browse(db, 800, "en", scope_id="east")["directory"]["total"] == 0


def test_cross_page_references_remain_live_with_manual_moves_and_undo(db):
    _add(db, "light")
    _add(db, "trace", *RETRY)
    wiki.refresh(db)
    original = next(p for p in _read(db)["topics"] if "light" in p["knowledge_ids"])
    custom = _apply(db, "create", title="Line study", knowledge_ids=["light"])["topic_id"]
    page = wiki.browse(db, 800, "en", scope_id="east", topic_id=original["id"], limit=1)
    assert page["topics"] == [_topic(db, original["id"])]
    assert page["directory"]["items"][0]["id"] == original["id"]
    assert page["references"] == [
        {"id": custom, "scope_id": "east", "title": "Line study", "knowledge_ids": ["light"]}
    ]
    assert [r["knowledge_id"] for r in page["gaps"]] == ["light"]
    assert page["undo"] == _read(db)["undo"]
    _apply(db, "exclude", original["id"], knowledge_ids=["light"])
    hidden = wiki.browse(db, 800, "en", topic_id=original["id"])
    assert not hidden["topics"] and not hidden["references"]
    assert wiki.members(db, original["id"]) == []
    assert wiki.members(db, custom) == ["light"]
    assert not wiki.browse(db, 800, "en", topic_id=custom)["references"]
    _undo(db)
    assert wiki.browse(db, 800, "en", topic_id=custom)["references"][0]["id"] == original["id"]
    assert wiki.members(db, original["id"]) == ["light"]
    db.execute("DELETE FROM knowledge WHERE id='light'")
    lost = wiki.browse(db, 800, "en", topic_id=custom)
    assert not lost["topics"] and "Line study" not in str(lost)


def test_edit_state_destinations_and_filtering_do_not_materialize_full_articles(db, monkeypatch):
    from shiwen import catalog

    _labels(db, 24)
    _add(db, "restricted", sid="west")
    wiki.refresh(db)
    source = _read(db)["topics"][0]
    monkeypatch.setattr(wiki, "_assemble", lambda *a, **kw: pytest.fail("body was loaded"))
    monkeypatch.setattr(wiki, "_annotations", lambda *a, **kw: pytest.fail("links were loaded"))
    page = wiki.browse(db, 800, "en", scope_id="east", directory_only=True)
    assert page["directory"]["total"] == 24
    assert "trail curve" not in str(page)
    state = wiki.edit_state(db, "east", "en")
    assert all("entries" not in p for p in state["topics"])
    choices = wiki.destinations(
        db, "east", "en", exclude_id=source["id"], query="Symbol", offset=10, limit=10
    )
    assert choices["total"] == 23 and len(choices["items"]) == 10
    assert source["id"] not in str(choices)
    filters = catalog.Filter(scope_id="east", topic_id=source["id"])
    assert catalog._topic_ids(db, filters, 0) == list(source["knowledge_ids"])
    assert not wiki.members(db, source["id"], scope_id="west")


def test_browse_only_emits_annotations_for_the_selected_topic_and_visible_counterparts(db):
    _add(db, "a", *CACHE)
    _add(db, "b", *RETRY)
    _add(db, "c")
    wiki.refresh(db)
    whole = _read(db)
    for topic in whole["topics"]:
        focused = wiki.browse(db, 800, "en", topic_id=topic["id"], scope_id="east", limit=1)
        (key,) = topic["knowledge_ids"]
        assert focused["topics"] == [topic]
        assert focused["relations"] == [
            r for r in whole["relations"] if key in (r["from_id"], r["to_id"])
        ]
        assert focused["gaps"] == [g for g in whole["gaps"] if g["knowledge_id"] == key]
        assert focused["references"] == []
    insert(db, "exclusions", id="block", scope_id="east", thread_id="b")
    left = next(p for p in whole["topics"] if p["knowledge_ids"] == ("a",))
    assert not wiki.browse(db, 800, "en", topic_id=left["id"])["relations"]


def test_pinned_directory_rechecks_visibility_and_current_versions_including_partial_removal(db):
    from shiwen.library import edit

    original = _add(db, "rays")
    _add(db, "beams")
    wiki.refresh(db)
    (page,) = wiki.browse(db, 800, "en")["topics"]

    def marker():
        view = wiki.browse(
            db, 800, "zh-CN", topic_id=page["id"], query="elsewhere", directory_only=True
        )
        assert view["topics"] == [] and view["directory"]["total"] == 0
        assert "signature" not in str(view)
        assert view["topic_available"] is ("topic_revision" in view)
        return view.get("topic_revision")

    assert marker() == page["revision"]
    edit(db, "rays", original, {"answer": "A change of speed may alter direction."}, 20)
    revised = marker()
    assert revised and revised != page["revision"]
    wiki.refresh(db)
    assert marker() == revised
    insert(db, "exclusions", id="hide", scope_id="east", thread_id="beams")
    one_left = marker()
    assert one_left and one_left != revised
    wiki.refresh(db)
    assert marker() == one_left
    db.execute("UPDATE scopes SET enabled=0 WHERE id='east'")
    assert marker() is None


def test_unedited_directory_reads_only_localized_headings(db, monkeypatch):
    _labels(db, 24)
    wiki.refresh(db)
    (page,) = wiki.browse(db, 800, "en")["topics"]
    monkeypatch.setattr(wiki, "_read", lambda *_: pytest.fail("memberships were loaded"))
    found = wiki.browse(db, 800, "en", query="symbol", directory_only=True)
    assert found["directory"]["total"] == 24
    pinned = wiki.browse(db, 800, "en", topic_id=page["id"], offset=20, directory_only=True)
    assert pinned["topic_revision"] == page["revision"] and "signature" not in str(pinned)
    targets = wiki.destinations(
        db, "east", "en", exclude_id=page["id"], query="symbol", offset=0, limit=10
    )
    assert targets["total"] == 23


def test_link_and_gap_fallbacks_do_not_assemble_other_pages(db, monkeypatch):
    _add(db, "bends")
    _add(db, "prisms")
    _add(db, "clouds", *CACHE)
    insert(
        db,
        "relations",
        id="link",
        from_id="clouds",
        to_id="bends",
        kind="prerequisite",
        reason="Sample",
    )
    initial = _read(db)
    page = next(t for t in initial["topics"] if "bends" in t["knowledge_ids"])
    _apply(db, "split", page["id"], knowledge_ids=["bends"], title="Geometry")
    expected = _read(db)
    monkeypatch.setattr(wiki, "_assemble", lambda *a, **kw: pytest.fail("body was loaded"))
    for _ in range(2):
        assert wiki.gaps(db, 800, "en", scope_id="east") == expected["gaps"]
        assert wiki.relations(db, 800, "en", scope_id="east", knowledge_id="bends") == [
            r for r in expected["relations"] if "bends" in (r["from_id"], r["to_id"])
        ]
        wiki.refresh(db)


def test_homonym_candidates_follow_visibility_versions_and_earlier_cache_generations(db):
    source = _add(db, "lesson", "How do I prepare the next lesson?", "First understand a marker.")
    q = "What is a marker?"
    explanation = _add(db, "tool", q, "A marker is an instrument with a felt tip.", at=21)
    _add(db, "token", "What does marker mean?", "A marker is a colored token on a board.", at=32)
    _add(db, "hidden", q, "A marker is an object placed on a trail.", sid="west")

    def check(expected):
        for locale in ("en", "zh-CN"):
            [item] = _read(db, "east", locale)["gaps"]
            assert item.get("possible_explanations", []) == expected
            assert wiki.gaps(db, 800, locale, scope_id="east") == [item]
            assert not _read(db, "east", locale)["relations"]
            assert not wiki.relations(db, 800, locale, scope_id="east", knowledge_id="lesson")
        assert not val(db, "SELECT count(*) FROM review_attempts")
        assert not val(db, "SELECT count(*) FROM gap_decisions")
        assert not val(db, "SELECT count(*) FROM relations")
        assert not val(db, "SELECT count(*) FROM jobs")
        assert val(db, "SELECT active_id FROM knowledge WHERE id='lesson'") == source

    check(["token", "tool"])
    wiki.refresh(db)
    check(["token", "tool"])
    db.execute("UPDATE wiki_state SET generation=9")
    db.execute(
        "UPDATE wiki_facts SET generation=9,note=json_remove(note,'$.study_words','$.study_frame')"
    )
    db.execute("DELETE FROM wiki_suggestions")
    db.execute("PRAGMA query_only=ON")
    prior = db.total_changes
    check(["token", "tool"])
    assert db.total_changes == prior
    db.execute("PRAGMA query_only=OFF")
    wiki.refresh(db)
    assert val(db, "SELECT generation FROM wiki_state WHERE scope_id='east'") >= 10
    check(["token", "tool"])
    db.execute("UPDATE versions SET status='conflict' WHERE id=?", (explanation,))
    check(["token"])
    wiki.refresh(db)
    check(["token"])
    db.execute("UPDATE scopes SET enabled=0 WHERE id='east'")
    assert not wiki.gaps(db, 800, "en") and _read(db) == EMPTY
    db.execute("UPDATE scopes SET enabled=1 WHERE id='east'")
    db.execute("DELETE FROM knowledge WHERE id='token'")
    check([])
    wiki.refresh(db)
    check([])
    assert (
        val(db, "SELECT count(*) FROM wiki_suggestions WHERE body_en LIKE '%possible_explanations%'")
        == 0
    )


@pytest.mark.parametrize("decision", ["later", "dismiss"])
def test_a_decision_before_contextual_prompts_follows_the_original_subject_only(db, decision):
    from shiwen.knowledge.text import identifier

    _add(db, "theatre", "在戏剧中，如何理解舞台对话？", "先理解冲突。再分析人物目的。")
    _add(db, "software", "在版本管理中，如何合并分支？", "先理解冲突。检查同一文件的差异。")
    wiki.refresh(db)
    original = {g["knowledge_id"]: g["id"] for g in _read(db)["gaps"]}
    assert len(set(original.values())) == 2
    topic = val(db, "SELECT json_extract(note, '$.topic') FROM wiki_facts WHERE knowledge_id='theatre'")
    legacy = identifier("gap", "east", topic, "冲突")
    insert(db, "gap_decisions", id=legacy, knowledge_id="theatre", decision=decision, decided_at=80)
    db.execute("UPDATE wiki_state SET generation=9")
    db.execute("UPDATE wiki_facts SET generation=9")
    for warm in (False, True):
        if warm:
            wiki.refresh(db)
        db.execute("PRAGMA query_only=ON")
        writes = db.total_changes
        for language in ("zh-CN", "en"):
            [visible] = _read(db, locale=language)["gaps"]
            assert visible["id"] == original["software"]
            assert [visible] == wiki.gaps(db, 800, language, scope_id="east")
            later = wiki.gaps(db, 80 + 7 * 86400, language, scope_id="east")
            expected = {original["software"]}
            if decision == "later":
                expected.add(legacy)
            assert {g["id"] for g in later} == expected
        assert db.total_changes == writes
        db.execute("PRAGMA query_only=OFF")
    assert [tuple(r) for r in db.execute("SELECT * FROM gap_decisions")] == [
        (legacy, "theatre", decision, 80)
    ]
    db.execute("DELETE FROM gap_decisions WHERE id=?", (legacy,))
    assert len(wiki.gaps(db, 800, "en")) == 2
    wiki.refresh(db, force=True)
    assert {g["knowledge_id"]: g["id"] for g in _read(db)["gaps"]} == original


def test_a_partial_hit_cannot_replace_an_older_explanation_after_projection_upgrade(db):
    _add(
        db,
        "question",
        "Why can a handle rotate?",
        "A bronze sleeve surrounds the pin. First understand pivot.",
    )
    _add(db, "early", "What is a pivot?", "A pivot is a fitting with a bronze sleeve.", at=20)
    for i in range(20):
        word = "bronze" if i % 2 else "sleeve"
        _add(
            db,
            f"detail{i}",
            "How is a pivot defined?",
            f"A pivot is a {word} support for fixture {i}.",
            at=30 + i,
        )

    def check(expected):
        for lang in ("zh-CN", "en"):
            page = _read(db, locale=lang)
            targets = {
                x["to_id"]
                for x in page["relations"]
                if x["kind"] == "prerequisite" and x["from_id"] == "question"
            }
            assert targets == expected
            assert wiki.gaps(db, 800, lang, scope_id="east") == page["gaps"]
            if not expected:
                [gap] = page["gaps"]
                assert set(gap["possible_explanations"]) == {"early", "late"}
            else:
                assert not page["gaps"]

    wiki.refresh(db)
    assert (
        val(
            db,
            """SELECT count(*) FROM wiki_facts WHERE knowledge_id LIKE 'detail%'
           AND json_extract(note,'$.definition_fields') IS NULL
           AND EXISTS (SELECT 1 FROM json_each(note,'$.concept_terms') WHERE value='pivot')""",
        )
        == 20
    )
    check({"early"})
    _add(db, "late", "What does pivot mean?", "A pivot is a bronze shaft inside a sleeve.", at=70)
    wiki.refresh(db)
    check(set())
    db.execute("UPDATE wiki_facts SET generation=10")
    db.execute("UPDATE wiki_state SET generation=10")
    db.execute("DELETE FROM wiki_suggestions")
    db.execute("PRAGMA query_only=ON")
    changes = db.total_changes
    check(set())
    assert db.total_changes == changes
    db.execute("PRAGMA query_only=OFF")
    wiki.refresh(db)
    assert val(db, "SELECT generation FROM wiki_state WHERE scope_id='east'") >= 11
    check(set())
    db.execute("DELETE FROM knowledge WHERE id='late'")
    check({"early"})
    wiki.refresh(db)
    check({"early"})
    assert not val(db, "SELECT count(*) FROM review_attempts")
    assert not val(db, "SELECT count(*) FROM gap_decisions")
    assert not val(db, "SELECT count(*) FROM jobs")


@pytest.mark.parametrize("prior_generation", [9, 11, 12, 13, 14, 15, wiki._GENERATION])
@pytest.mark.parametrize("action", ["later", "known", "dismiss"])
def test_prerequisite_decision_never_moves_to_another_source(db, prior_generation, action):
    from shiwen.knowledge.text import identifier

    # Several lessons with no explicitly named field can share a topic,
    # label and environment. Keep the decision on the lesson it came from.
    request = "First understand a stamp."
    _add(db, "first", "How do I label an envelope?", request, at=10)
    wiki.refresh(db)
    [original] = _read(db)["gaps"]
    assert original["target"] == "stamp"
    topic, environment, frame = db.execute(
        """SELECT json_extract(note,'$.topic'),json_extract(note,'$.scope'),
                  coalesce(json_extract(note,'$.study_frame'),'')
           FROM wiki_facts WHERE knowledge_id='first'"""
    ).fetchone()
    assert frame == ""
    handle = original["id"]
    if prior_generation == 9:
        handle = identifier("gap", "east", topic, "stamp")
    elif prior_generation == 11:
        handle = identifier("gap", "east", topic, "stamp", environment, frame)
    insert(db, "gap_decisions", id=handle, knowledge_id="first", decision=action, decided_at=100)
    _add(db, "second", "How should I mark a wax seal?", request, at=30)
    _add(db, "third", "How should I prepare for an exercise?", request, at=40)
    wiki.refresh(db)
    assert val(db, "SELECT count(DISTINCT json_extract(note,'$.topic')) FROM wiki_facts") == 1
    if prior_generation < wiki._GENERATION:
        db.execute("UPDATE wiki_state SET generation=?", (prior_generation,))
        db.execute("UPDATE wiki_facts SET generation=?", (prior_generation,))
        db.execute("DELETE FROM wiki_suggestions")

    first_seen = {}
    for stored in (False, True):
        if stored:
            wiki.refresh(db)
        db.execute("PRAGMA query_only=ON")
        writes = db.total_changes
        for locale in ("zh-CN", "en"):
            visible = _read(db, locale=locale)["gaps"]
            assert visible == wiki.gaps(db, 800, locale, scope_id="east")
            assert [gap["knowledge_id"] for gap in visible] == ["third", "second"]
            assert len({gap["id"] for gap in visible} | {handle}) == 3
            for gap in visible:
                kid = gap["knowledge_id"]
                assert first_seen.setdefault(kid, gap["id"]) == gap["id"]
                assert wiki.gaps(db, 800, locale, knowledge_ids={kid}) == [gap]
            deadline = 100 + 7 * 86400
            expected = {handle} if action == "later" else set()
            assert {
                g["id"] for g in wiki.gaps(db, deadline, locale, knowledge_ids={"first"})
            } == expected
        assert writes == db.total_changes
        db.execute("PRAGMA query_only=OFF")
    assert [tuple(row) for row in db.execute("SELECT * FROM gap_decisions")] == [
        (handle, "first", action, 100)
    ]
    db.execute("DELETE FROM gap_decisions WHERE id=?", (handle,))
    assert len(wiki.gaps(db, 800, "en")) == 3
    wiki.refresh(db, force=True)
    assert {g["knowledge_id"]: g["id"] for g in wiki.gaps(db, 800, "en")} == {
        **first_seen,
        "first": original["id"],
    }
    db.execute("DELETE FROM knowledge WHERE id='first'")
    wiki.refresh(db)
    assert {g["knowledge_id"]: g["id"] for g in wiki.gaps(db, 800, "en")} == first_seen


@pytest.mark.parametrize("legacy", [False, True])
def test_browser_can_reuse_a_restored_reminder_handle_after_rebuild(tmp_path, legacy):
    import secrets

    from fastapi.testclient import TestClient

    from shiwen.api import create_app
    from shiwen.knowledge.text import identifier

    app = create_app(tmp_path / "lessons.sqlite", worker=False, clock=lambda: 800)
    database = app.state.service.database
    with TestClient(app, headers={"X-Shiwen": "1"}) as browser:
        assert browser.post("/api/setup", json={"password": secrets.token_urlsafe(24)}).is_success
        with database.session(write=True) as db:
            insert(
                db,
                "scopes",
                id="east",
                kind="snapshot",
                label="School",
                account="sample",
                workspace="local",
                project="coast",
                first_at=1,
                retention="body",
            )
            _add(db, "first", "Where should I start?", "First understand a passage.")
            _add(db, "other", "How do I prepare for a task?", "First understand a passage.")
            wiki.refresh(db)
            initial = {g["knowledge_id"]: g["id"] for g in wiki.gaps(db, 800, "en")}
            assert set(initial) == {"first", "other"}
            key = initial["first"]
            if legacy:
                topic, env, frame = db.execute(
                    """SELECT json_extract(note,'$.topic'),json_extract(note,'$.scope'),
                        coalesce(json_extract(note,'$.study_frame'),'') FROM wiki_facts
                        WHERE knowledge_id='first'"""
                ).fetchone()
                key = identifier("gap", "east", topic, "passage", env, frame)
            insert(db, "gap_decisions", id=key, knowledge_id="first", decision="known", decided_at=20)
            wiki.refresh(db, force=True)

        def reminders():
            for locale in ("zh-CN", "en"):
                page = browser.get("/api/wiki", params={"locale": locale})
                assert page.is_success, page.text
                with database.session() as db:
                    assert page.json()["gaps"] == wiki.gaps(db, 800, locale)
            return {g["knowledge_id"]: g["id"] for g in page.json()["gaps"]}

        assert reminders() == {"other": initial["other"]}
        undo = f"/api/gaps/{key}"
        assert browser.post(undo, json={"decision": None}).is_success
        restored = reminders()
        assert restored == initial
        assert browser.post(undo, json={"decision": None}).is_success
        with database.session(write=True) as db:
            wiki.refresh(db, force=True)
            assert not val(db, "SELECT count(*) FROM gap_decisions")
        assert reminders() == restored
        assert browser.post(f"/api/gaps/{restored['first']}", json={"decision": "later"}).is_success
        assert reminders() == {"other": initial["other"]}
        with database.session(write=True) as db:
            db.execute("UPDATE scopes SET enabled=0")
        assert browser.post(f"/api/gaps/{restored['first']}", json={"decision": None}).is_success
        assert not reminders()
        with database.session(write=True) as db:
            assert val(db, "SELECT count(*) FROM gap_decisions") == 1
            db.execute("UPDATE scopes SET enabled=1")
        assert reminders() == {"other": initial["other"]}


def test_qualified_examples_follow_the_source_and_never_become_prerequisite_edges(db):
    _add(db, "study", "How can I get ready for class?", "First understand a latch.")
    prompt = "In cabinet design, what does a latch mean?"
    text = "A cabinet latch is a fitting that holds a door closed."
    visible = _add(db, "hardware", prompt, text, at=20)
    _add(db, "separate", prompt, text, sid="west", at=24)
    _add(db, "title", "What is a latch?", "Latch is printed on the fifth page.", at=25)

    def check(expected):
        for locale in ("en", "zh-CN"):
            [reminder] = wiki.gaps(db, 800, locale)
            assert reminder["knowledge_id"] == "study"
            assert reminder.get("possible_explanations", []) == expected
            assert _read(db, "east", locale)["gaps"] == [reminder]
            assert not wiki.relations(db, 800, locale, scope_id="east", knowledge_id="study")
        return reminder["id"]

    initial = check(["hardware"])
    wiki.refresh(db)
    assert check(["hardware"]) == initial
    # Local reading of an existing note doesn't rely on a model grant.
    db.execute("UPDATE scopes SET allow_model=0, first_at=23 WHERE id='east'")
    assert check(["hardware"]) == initial
    db.execute("UPDATE scopes SET enabled=0 WHERE id='east'")
    assert not wiki.gaps(db, 800, "en")
    db.execute("UPDATE scopes SET enabled=1 WHERE id='east'")
    assert check(["hardware"]) == initial
    db.execute("UPDATE versions SET status='conflict' WHERE id=?", (visible,))
    assert check([]) == initial
    wiki.refresh(db)
    assert check([]) == initial
    db.execute("UPDATE versions SET status='pending' WHERE id=?", (visible,))
    assert check(["hardware"]) == initial
    insert(db, "gap_decisions", id=initial, knowledge_id="study", decision="known", decided_at=40)
    wiki.refresh(db, force=True)
    assert not wiki.gaps(db, 800, "en")
    assert not _read(db)["gaps"]
    assert not val(db, "SELECT count(*) FROM relations")
    assert not val(db, "SELECT count(*) FROM jobs")


def test_a_redacted_mirror_cannot_borrow_an_explanation_from_the_other_scope(db):
    question = "In joinery, what is a tenon?"
    for scope in ("east", "west"):
        _add(db, scope, "In joinery, how do I start?", "First understand a tenon.", sid=scope)
    _add(db, "full", question, "A tenon is a projection cut to fit a matching mortise.", mirror="pair")
    _add(db, "masked", question, "[redacted]", mirror="pair", sid="west")

    def check(owner):
        for rebuild in (None, False, True):
            if rebuild is not None:
                wiki.refresh(db, force=rebuild)
            db.execute("PRAGMA query_only=ON")
            before = db.total_changes
            page = _read(db, None)
            visible = {kid for topic in page["topics"] for kid in topic["knowledge_ids"]}
            assert visible == {"east", "west", owner}
            assert {(r["from_id"], r["to_id"]) for r in page["relations"]} == (
                {("east", "full")} if owner == "full" else set()
            )
            expected = {"west"} if owner == "full" else {"east", "west"}
            assert {g["knowledge_id"] for g in page["gaps"]} == expected
            assert not any(g.get("possible_explanations") for g in page["gaps"])
            assert wiki.gaps(db, 800, "en") == page["gaps"]
            assert before == db.total_changes
            db.execute("PRAGMA query_only=OFF")

    check("full")
    insert(db, "exclusions", id="block", scope_id="east", thread_id="full")
    check("masked")
    db.execute("DELETE FROM exclusions WHERE id='block'")
    check("full")
