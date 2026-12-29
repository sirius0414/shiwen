"""Exercise-specific, versioned cues over temporary books and real review routes."""

import sqlite3

import pytest
import test_end_to_end as demo
import test_learning as base

from shiwen import learning
from shiwen.client import notices, review
from shiwen.client.i18n import Language
from shiwen.db import SCHEMA_VERSION, Database, Problem, val
from shiwen.learning import guidance

QUESTION = "How does retry jitter work?"
ANSWER = "If a request can be repeated safely, allow a random delay of 30 seconds."
ALTERNATIVE = ANSWER.replace("30 seconds", "30000 ms")


def capture(s, device, question=QUESTION, answer=ANSWER):
    turns = demo.messages("class")
    turns[0]["text"], turns[1]["text"] = question, answer
    demo.ok(s.post(device, "ingest", **s.batch("initial", turns)))
    s.drain()
    [item] = demo.ok(s.client.get("/api/today"))["reviews"]
    return item


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_second_cue_and_equivalents_follow_the_item_not_the_later_language(tmp_path, capsys, locale):
    with demo.run(tmp_path / "example.db") as s:
        s.settings(locale=locale, reminders=True, remind_time="00:00")
        device = s.device("Desk", "sync", "review")
        other = s.device("Studio", "review")
        initial = capture(s, device)
        key = initial["id"]
        assert initial["has_hint2"] and initial["hint2"] is initial["hint2_at"] is None
        assert initial["equivalents"] == []
        context = {"scope_id": s.sid, "session_id": "test", "revision": 1}
        [issued] = demo.ok(s.post(device, "today", claim=True, **context))["reviews"]
        assert issued == initial
        payload = {"id": key, "version": 0, **context}
        assert s.post(other, "review", action="hint2", **payload).status_code == 403

        def action(name):
            return demo.ok(s.post(device, "review", action=name, **payload))

        ui = Language(locale)
        first = action("hint")
        assert first["hint"] and not first["hint2"] and not first["equivalents"]
        assert "exception" not in first["hint"] and "例外" not in first["hint"]
        guide = notices._feedback(first, ui, "hint")
        assert ("hint2" if locale == "en" else "再提示") in guide
        s.settings(locale="zh-CN" if locale == "en" else "en")
        s.clock[0] += 1
        second = action("hint2")
        assert second["hint2"] and second["hint2"] != first["hint"]
        assert "30" not in second["hint2"] and "delay" not in second["hint2"]
        assert ("the" if locale == "en" else "。") in second["hint2"]
        assert second["hint_at"] + 1 == second["hint2_at"]
        assert second["hint"] is second["answer"] is second["grade"] is None
        assert not second["equivalents"]
        assert second["hint2"] in notices._feedback(second, ui, "hint2")
        s.clock[0] += 2
        assert action("hint2") == second
        [current] = demo.ok(s.client.get("/api/today"))["reviews"]
        assert (current["hint"], current["hint2"]) == (first["hint"], second["hint2"])
        assert current["version"] == 0 and not current["equivalents"]
        response = s.post(device, "review", action="independent", **payload)
        assert response.status_code == 409 and response.json()["code"] == "hint_used"
        assert second["hint2"] not in response.text and "30000" not in response.text
        assert demo.ok(s.client.get("/api/review"))["report"]["attempts"] == 0
        revealed = action("reveal")
        assert revealed["equivalents"] == [ALTERNATIVE]
        assert revealed["hint2"] is None and revealed["hint"] is None
        assert ALTERNATIVE in notices._feedback(revealed, ui, "reveal")
        review._show({**revealed, "hint2": second["hint2"]}, ui, detail="hint2")
        text = capsys.readouterr().out
        assert second["hint2"] in text and ALTERNATIVE not in text and ANSWER not in text
        review._show(revealed, ui, detail="reveal")
        assert ALTERNATIVE in capsys.readouterr().out
        assert not action("assisted")["equivalents"]
        assert action("assisted")["hint2"] is None
        history = demo.ok(s.client.get("/api/review/" + initial["knowledge_id"]))
        [graded] = history["reviews"]
        assert graded["hint2"] == second["hint2"] and graded["equivalents"] == [ALTERNATIVE]
        assert [e["kind"] for e in history["events"] if e["review_id"] == key] == [
            "practice",
            "hint",
            "hint2",
            "reveal",
            "assisted",
        ]
        [exported] = demo.ok(s.client.get("/api/export"))["reviews"]
        assert exported["hint2_at"] == second["hint2_at"] and len(exported["changes"]) == 1


def test_cited_abbreviation_uses_no_invented_expansion(tmp_path):
    with demo.run(tmp_path / "example.db") as s:
        item = capture(
            s, s.device("Desk", "sync"), "What does SQL stand for?", "Structured Query Language (SQL)."
        )
        endpoint = "/api/review/" + item["id"]
        reply = "SQL (Structured Query Language)."
        other = demo.ok(
            s.client.post(endpoint + "/reflect", json={"text": "SQL (Standard Query Language)."})
        )
        assert other["state"] == "uncertain"
        check = demo.ok(s.client.post(endpoint + "/reflect", json={"text": reply}))
        assert check["state"] == "equivalent" and not check["matched"]
        assert check["equivalent"] == ["Structured Query Language (SQL)"]
        assert check["review"]["grade"] is None and not check["review"]["equivalents"]
        shown = demo.ok(s.client.post(endpoint, json={"action": "reveal", "version": 0}))
        assert shown["equivalents"] == [reply]


def test_second_hint_alone_counts_once_and_never_changes_a_grade():
    db = base._database()
    try:
        base._add(db)
        [item] = learning.daily(db, base.NOW)
        key = item["id"]
        result = learning.act(db, key, "hint2", base.NOW + 1)
        assert result["hint2"] and result["hint_at"] == result["hint2_at"] == base.NOW + 1
        assert not result["equivalents"] and not result["grade"]
        with pytest.raises(Problem, match="hint_used"):
            learning.act(db, key, "independent", base.NOW + 2)
        learning.act(db, key, "independent", base.NOW + 2, confirm=True)
        assert learning.act(db, key, "hint2", base.NOW + 3)["version"] == 1
        assert val(db, "SELECT count(*) FROM review_changes") == 1
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE review_attempts SET hint2_at=answered_at+1")
    finally:
        db.close()


def test_explicit_initials_are_hidden_only_as_a_word_and_never_supplied_in_the_question():
    db = base._database()
    try:
        answer = "Artificial Intelligence (AI)."
        base._add(db, question="How is Artificial Intelligence abbreviated?", answer=answer)
        [item] = learning.daily(db, base.NOW)
        safe = learning.brief.safe_to_show(db, base.NOW)
        assert safe("The train moved on a rail.") and safe(item["prompt"])
        assert not safe("What is AI?") and not safe("提到ＡＩ。")
        base._add(db, "ambiguous", question="What is AI (Artificial Intelligence)?", answer=answer)
        with pytest.raises(Problem, match="review_unavailable"):
            learning.practice(db, "ambiguous", base.NOW)
        learning.act(db, item["id"], "reveal", base.NOW)
        assert learning.brief.safe_to_show(db, base.NOW)("What is AI?")
    finally:
        db.close()


def test_upgrade_keeps_existing_completed_and_pending_items_unchanged(tmp_path):
    store = Database(tmp_path / "book.db")
    store.initialize()
    with store.session(write=True) as db:
        base._add(db, "saved")
        base._add(db, "open")
        completed = base._practice(db, base.NOW, "independent", "saved")
        pending = learning.practice(db, "open", base.NOW)
        db.execute("ALTER TABLE review_attempts DROP COLUMN hint2_at")
        db.execute("ALTER TABLE review_attempts DROP COLUMN guidance")
        db.execute("ALTER TABLE messages DROP COLUMN split_version")
        db.execute("PRAGMA user_version=10")
    for _ in range(2):
        store.initialize(create=False)
        with store.session(write=True) as db:
            assert val(db, "PRAGMA user_version") == SCHEMA_VERSION
            assert val(db, "PRAGMA integrity_check") == "ok"
            assert val(db, "SELECT count(*) FROM review_attempts WHERE guidance IS NOT NULL") == 0
            for item in (completed, pending):
                assert learning.read(db, item["id"], base.NOW) == item | {"has_hint2": False}
            with pytest.raises(Problem, match="review_unavailable"):
                learning.act(db, pending["id"], "hint2", base.NOW)
            assert val(db, "SELECT count(*) FROM review_changes") == 1
    with store.session(write=True) as db:
        assert learning.act(db, pending["id"], "assisted", base.NOW + 1)["grade"] == "assisted"
        fresh = learning.practice(db, "open", base.NOW + 2)
        assert fresh["has_hint2"] and fresh["id"] != pending["id"]


def test_only_an_explicit_second_hint_command_is_recognized():
    key = "b" * 32
    assert notices.parse("Shiwen " + key + " hint2") == notices.parse("拾问 " + key + " 再提示")
    assert notices.parse("Shiwen " + key + " hint2").action == "hint2"
    assert "hint2" in review.ACTIONS and "hint2" in Language("en").help()
    for tail in ["hint3", "hint2 assisted", "confirm 0 hint2", "hint2\n", "hint2."]:
        assert notices.parse("Shiwen " + key + " " + tail) is None


@pytest.mark.parametrize(
    "source,other",
    [
        ("等待 30 秒。", "等待 30000 毫秒。"),
        ("间隔 300 毫秒。", "间隔 0.3 秒。"),
        ("等待 30 秒钟。", "等待 30000 毫秒。"),
        ("Hold 1.5 minutes.", "Hold 90 seconds."),
        ("Retry after 0.5 hours.", "Retry after 1800 seconds."),
        ("Use run30s.", None),
        ("The rate is 30 ms/s.", None),
        ("Wait 1 minute and 10 seconds.", None),
        ("等待一分30秒。", None),
        ("10 MS", None),
        ("1e2 seconds", None),
        ("10.0 ms²", None),
        ("30 m", None),
        ("--wait=30s", None),
        ("Use the literal 1s.", None),
        ("Type 30s.", None),
        ("请写成“10 分钟”。", None),
        ("2 ms / pixel", None),
        ("Use the value of run_10s.", None),
        ("The angle is 30 arc seconds.", None),
        ("pause(10s)", None),
    ],
)
def test_variants_convert_a_single_explicit_duration_only(source, other):
    result = guidance.equivalents("v1/en/recall/units/duration", "recall", source)
    assert result == ([other] if other else [])


def test_template_validation_rejects_wrong_kinds_unknown_versions_and_free_text():
    assert guidance.valid(None, "compare")
    assert guidance.valid("v1/en/recall/outline/plain", "recall")
    assert not guidance.valid("v1/en/recall/units/plain", "recall")
    assert not guidance.valid("v1/en/recall/outline/plain", "compare")
    for code in ("v2/en/compare/contrast/plain", "v1/en/compare/contrast/fake", "invented cue"):
        assert not guidance.valid(code) and guidance.hint(code, "compare") is None
