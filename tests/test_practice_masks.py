"""Only complete exercise text with live, attributable citations can be practiced."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
import test_end_to_end as demo
import test_learning
import test_lookup
from test_backup import PHRASE, memory_db
from test_lookup import AT, capture

from shiwen import backup, devices, learning, library, practice_upgrade
from shiwen.contracts import ScopePatch
from shiwen.db import PRACTICE_VIEW_MARKER, Database, Problem, register_functions, val

db = test_lookup.db
QUESTION = "How do curtains block light?"
ANSWER = "A dense fabric stops external light."


def active(db):
    (item,) = db.execute("SELECT * FROM active_versions")
    return item


def change(db, **fields):
    row = active(db)
    library.edit(db, row["knowledge_id"], row["version_id"], fields, AT)
    return active(db)


def blocked(db):
    row = active(db)
    assert not row["eligible"]
    assert not learning.daily(db, AT)
    with pytest.raises(Problem, match="review_unavailable"):
        learning.practice(db, row["knowledge_id"], AT)
    assert not val(db, "SELECT 1 FROM review_attempts")


@pytest.mark.parametrize(
    "raw",
    ["author@example.invalid", "A dense fabric stops [redacted].", "Article 【已隐藏】."],
)
def test_confirmation_cannot_fill_a_gap_but_a_complete_manual_correction_can(db, raw):
    capture(db, q=QUESTION, a=raw, confirmed=False)
    initial = active(db)
    blocked(db)
    confirmed = change(db, status="confirmed")
    assert confirmed["verified"] and confirmed["version_id"] == initial["version_id"]
    blocked(db)
    fixed = change(db, answer=ANSWER)
    assert fixed["eligible"] and fixed["version_id"] != initial["version_id"]
    assert (
        val(db, "SELECT answer FROM versions WHERE id=?", (initial["version_id"],)) == initial["answer"]
    )
    [review] = learning.daily(db, AT)
    assert learning.act(db, review["id"], "reveal", AT)["answer"] == ANSWER


@pytest.mark.parametrize(
    ("field", "text"),
    [
        ("question", "How can we cover [REDACTED]?"),
        ("answer", "The curtain blocks ［ｒｅｄａｃｔｅｄ］."),
        ("answer", "The fabric is < masked >."),
        ("answer", "使用【已脱敏】材料。"),
        ("conditions", "Only under [hidden] light."),
        ("exceptions", "Except when [removed]."),
        ("scope", "For [redacted]."),
    ],
)
def test_a_masked_edit_disables_practice_even_on_an_approved_version(db, field, text):
    capture(db, q=QUESTION, a=ANSWER)
    original = active(db)
    assert original["eligible"]
    assert change(db, **{field: text})["verified"]
    blocked(db)
    assert change(db, **{field: original[field]})["eligible"]
    assert len(learning.daily(db, AT)) == 1


def test_an_unrelated_redacted_sentence_does_not_invalidate_the_selected_answer(db):
    capture(db, q=QUESTION, a=ANSWER + " Contact: author@example.invalid.", confirmed=False)
    assert val(db, "SELECT 1 FROM revisions WHERE instr(text,'[redacted]')")
    row = active(db)
    assert row["eligible"] and row["answer"] == ANSWER
    [item] = learning.daily(db, AT)
    assert learning.act(db, item["id"], "reveal", AT)["answer"] == ANSWER


def test_a_large_group_of_confirmed_but_masked_versions_is_filtered_in_one_query(db):
    for index in range(100):
        test_learning._add(
            db,
            key=f"archived-{index}",
            scope="lab",
            status="confirmed",
            answer="A [redacted] fabric.",
            at=AT - 500,
        )
    statements = []
    db.set_trace_callback(statements.append)
    try:
        assert not learning.daily(db, AT)
        assert len(statements) < 20
        statements.clear()
        test_learning._add(db, key="valid", scope="lab", at=AT - 10)
        statements.clear()
        [item] = learning.daily(db, AT)
        assert item["knowledge_id"] == "valid"
        assert len(statements) < 30
    finally:
        db.set_trace_callback(None)


@pytest.mark.parametrize("usage", ["question", "support"])
@pytest.mark.parametrize(
    "issue", ["absent", "role", "empty", "invisible", "punctuation", "overrun", "start", "end"]
)
def test_confirmation_does_not_repair_a_missing_or_invalid_citation(db, usage, issue):
    capture(db, q=QUESTION, a=ANSWER)
    rev = val(db, "SELECT revision_id FROM evidence WHERE usage=?", (usage,))
    assert active(db)["eligible"] and rev
    if issue == "role":
        db.execute("UPDATE messages SET role='tool' WHERE head=?", (rev,))
    elif issue in {"empty", "invisible", "punctuation"}:
        mark = {"empty": " \t\n　", "invisible": "\u200b\ufeff\u2060", "punctuation": "!?。！？"}[issue]
        db.execute("UPDATE revisions SET text=? WHERE id=?", (mark * 60, rev))
    elif issue in {"start", "end"}:
        db.execute(f"UPDATE evidence SET {issue}={issue}+0.5 WHERE revision_id=?", (rev,))
    elif issue == "overrun":
        db.execute("UPDATE evidence SET end=end+100 WHERE revision_id=?", (rev,))
    else:
        db.execute("DELETE FROM evidence WHERE usage=?", (usage,))
    blocked(db)


def test_owner_edits_require_readable_content_but_single_numbers_and_symbols_are_valid(tmp_path):
    with demo.run(tmp_path / "study.db") as session:
        turns = demo.messages("lesson")
        turns[0]["text"], turns[1]["text"] = QUESTION, ANSWER
        demo.ok(session.post(session.device("Desk", "sync"), "ingest", **session.batch("first", turns)))
        session.drain()
        [row] = demo.ok(session.client.post("/api/knowledge", json={}))["items"]
        endpoint = "/api/knowledge/" + row["id"]
        for text, eligible in (("!?。！？", False), ("π", True), ("[redacted]", False), ("42", True)):
            demo.ok(
                session.client.patch(endpoint, json={"version_id": row["version_id"], "answer": text})
            )
            [row] = demo.ok(session.client.post("/api/knowledge", json={}))["items"]
            assert bool(row["eligible"]) is eligible


def test_existing_book_gets_one_view_refresh_and_read_only_connections_share_the_rule(
    db, tmp_path, monkeypatch
):
    capture(db, q=QUESTION, a="[Redacted]")
    # Simulate an older view while keeping the same persistent tables.
    prior = val(db, "SELECT sql FROM sqlite_schema WHERE name='visible_versions'")
    legacy = prior.replace(PRACTICE_VIEW_MARKER, "").replace(
        "shiwen_practice_text(v.question,v.answer,v.scope,v.conditions,v.exceptions)", "1"
    )
    assert legacy != prior
    db.execute("DROP VIEW visible_versions")
    db.execute(legacy)
    assert active(db)["eligible"]
    db.commit()
    store = Database(tmp_path / "example.db")
    with closing(sqlite3.connect(store.path)) as copy:
        db.backup(copy)
    stages = []
    stage = practice_upgrade.stage

    def observe(conn):
        stages.append(True)
        stage(conn)

    monkeypatch.setattr(practice_upgrade, "stage", observe)
    for _ in range(2):
        store.initialize(create=False)
        with store.session() as conn:
            assert active(conn)["verified"] and not active(conn)["eligible"]
    assert stages == [True]
    with closing(sqlite3.connect(store.path.as_uri() + "?mode=ro", uri=True)) as conn:
        register_functions(conn)
        assert val(conn, "SELECT eligible FROM delivery_versions") == 0
        assert val(conn, "PRAGMA integrity_check") == "ok"


def test_restore_keeps_grades_but_a_masked_successor_cannot_reenter_the_queue(db, tmp_path):
    capture(db, q=QUESTION, a=ANSWER)
    initial = active(db)
    kid = initial["knowledge_id"]
    item = learning.practice(db, kid, AT)
    learning.act(db, item["id"], "independent", AT)
    change(db, answer="The curtain is made from [redacted].")
    db.commit()
    target = tmp_path / "transfer.swb"
    backup.create_backup(db, target, PHRASE, now=AT + 10)
    with memory_db() as restored:
        later = AT + 86400
        backup.restore_backup(restored, target, PHRASE, now=later)
        assert not val(restored, "SELECT 1 FROM visible_versions")
        with restored:
            restored.execute("BEGIN IMMEDIATE")
            devices.patch_scope(restored, "lab", ScopePatch(enabled=True), later)
            current = active(restored)
            assert current["verified"] and not current["eligible"]
            assert not learning.daily(restored, later)
            [old] = learning.timeline(restored, kid, later)["reviews"]
            assert old["grade"] == "independent" and old["version_id"] == initial["version_id"]
            assert old["answer"] == ANSWER
            library.edit(restored, kid, current["version_id"], {"answer": ANSWER}, later)
            assert learning.practice(restored, kid, later)["answer"] is None
