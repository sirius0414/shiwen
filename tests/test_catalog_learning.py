"""Read the daily view and linked evidence through the same store as the local worker."""

import json
from contextlib import closing

import pytest

from shiwen import backup, catalog, learning
from shiwen.contracts import Batch, Incoming
from shiwen.db import Database, Problem, insert, midnight, val
from shiwen.gateway import Gateway
from shiwen.ingest import ingest
from shiwen.worker import Pipeline

START = midnight("2025-03-20")
NOW = midnight("2025-03-21")
DEVICE = {"id": "reader", "scope_ids": ["notes"], "label": "Reader"}
QUESTION = "How does retry jitter work?"
ANSWER = "Use a random delay of 30 seconds to spread retry traffic."


def entry(key, text, *, when=0, parent=None, title=""):
    return Incoming(
        thread_id="lecture",
        message_id=key,
        role="assistant" if parent else "user",
        parent_id=parent,
        title=title,
        text=text,
        sent_at=START + when,
        personal=True,
    )


@pytest.fixture
def notes(tmp_path):
    database = Database(tmp_path / "example.sqlite")
    database.initialize()
    with database.session(write=True) as db:
        insert(
            db,
            "scopes",
            id="notes",
            kind="chat",
            label="Study",
            account="demo",
            workspace="solo",
            project="observatory",
            first_at=0,
            retention="body",
        )
        insert(
            db,
            "devices",
            id=DEVICE["id"],
            label=DEVICE["label"],
            permissions='["sync"]',
            expires_at=NOW + 60,
        )
        insert(db, "access_grants", device_id=DEVICE["id"], scope_id="notes")

    def collect(*messages):
        received = max([NOW - 1, *[m.sent_at for m in messages]])
        with database.session(write=True) as db:
            batch = Batch(
                batch_id=str(val(db, "SELECT COUNT(*) FROM receipts")),
                scope_id="notes",
                revision=1,
                status="success",
                start=0,
                stop=received + 1,
                messages=list(messages),
            )
            ingest(db, DEVICE, batch, received)
        Pipeline(database, Gateway(database.connect), lambda: received).drain()

    return database, collect


def test_a_compound_prompt_counts_once_and_keeps_links_to_both_items(notes):
    database, collect = notes
    collect(
        entry("q", "Why do rivers bend? How do deltas grow?"),
        entry(
            "r",
            "1. Uneven bank erosion deepens bends.\n2. Sediment accumulates at a river mouth.",
            when=2,
            parent="q",
        ),
        entry("c", "I am using a tripod.", when=3),
        entry("t", "Could you move the legend to the right?", when=4),
        entry("new", "What is a levee?", when=86400),
    )
    with database.session(write=True) as db:
        result = catalog.today(db, NOW)
        assert result["day"] == "2025-03-21" and result["yesterday"] == "2025-03-20"
        assert result["stats"] == {
            "messages": 3,
            "questions": 1,
            "requests": 1,
            "context": 1,
            "knowledge": 2,
            "repeated": 0,
            "conflicts": 0,
            "backfilled": 0,
        }
        [highlight] = result["highlights"]
        assert highlight["message_id"] == "q"
        assert len(highlight["knowledge_ids"]) == 2
        period = learning.insights(db, NOW, start=START, stop=NOW)["period"]
        assert period["questions"] == 1 and period["introduced"] == 2
        assert period["attempts"] == 0
        for kid in highlight["knowledge_ids"]:
            detail = catalog.knowledge(db, kid, NOW)
            [asked] = detail["questions"]
            assert set(asked["knowledge_ids"]) == set(highlight["knowledge_ids"])
            assert asked["complete"] is True and asked["archived"] is False
            [version] = detail["versions"]
            assert any(
                quote["usage"] == "support" and detail["answer"] in quote["text"]
                for quote in version["evidence"]
            )
        for metric, field in (
            ("messages", "messages"),
            ("questions", "questions"),
            ("requests", "requests"),
            ("context", "context"),
            ("introduced", "knowledge"),
            ("revisited", "repeated"),
            ("received", "backfilled"),
            ("conflicts", "conflicts"),
        ):
            page = learning.details(db, NOW, metric=metric, start=START, stop=NOW)
            assert page["total"] == len(page["items"]) == result["stats"][field]
            for record in page["items"]:
                assert START <= record["at"] < NOW
                linked = catalog.question(db, record["message_id"])
                if metric == "introduced":
                    assert record["knowledge_id"] in linked["knowledge_ids"]
                    assert record["first_at"] == START
        assert learning.details(db, NOW, metric="questions", start=START + 1, stop=NOW)["total"] == 0


def test_revisits_count_distinct_items_even_without_text_matches(notes):
    database, collect = notes
    collect(
        entry("old", QUESTION, when=-20),
        entry("old-a", ANSWER, when=-19, parent="old"),
        entry("q", QUESTION),
        entry("a", ANSWER, when=2, parent="q"),
        entry("again", QUESTION, when=10),
        entry("again-a", ANSWER, when=13, parent="again"),
    )
    with database.session(write=True) as db:
        db.execute("DELETE FROM matches")
        first = catalog.today(db, NOW)
        assert first["stats"]["questions"] == 2
        assert first["stats"]["repeated"] == 1
        assert first["stats"]["knowledge"] == 0
        assert first["stats"]["backfilled"] == 1
        assert len(first["reviews"]) == 1
        assert catalog.today(db, NOW) == first
        [revisit] = learning.details(db, NOW, metric="revisited", start=START, stop=NOW)["items"]
        assert revisit["at"] == START + 10 and revisit["first_at"] == START - 20
        assert catalog.question(db, revisit["message_id"])["message_id"] == "again"
        [received] = learning.details(db, NOW, metric="received", start=START, stop=NOW)["items"]
        assert received["at"] == START - 20 and received["received_at"] == NOW - 1
        assert catalog.question(db, received["message_id"])["message_id"] == "old"


@pytest.mark.parametrize(
    "precision,expected", [("boundary", 0), ("unknown", 0), ("turn", 1), ("message", 1)]
)
def test_only_a_dated_question_counts_as_a_late_arrival(notes, precision, expected):
    database, collect = notes
    question = entry("q", QUESTION, when=-30).model_copy(update={"precision": precision})
    answer = entry("a", ANSWER, when=-29, parent="q")
    collect(question, answer)
    with database.session(write=True) as db:
        assert catalog.today(db, NOW)["stats"]["backfilled"] == expected
        mid = val(db, "SELECT id FROM messages WHERE external_id='q'")
        original = catalog.question(db, mid)
        expected_day = "2025-03-19" if expected else None
        assert (original["day"], original["precision"]) == (expected_day, precision)
        [reply] = original["answers"]
        assert (reply["day"], reply["precision"]) == ("2025-03-19", "message")
        [kid] = original["knowledge_ids"]
        [version] = catalog.knowledge(db, kid, NOW)["versions"]
        assert {(e["message_id"], e["day"], e["precision"]) for e in version["evidence"]} == {
            ("q", expected_day, precision),
            ("a", "2025-03-19", "message"),
        }
        for metric in ("received", "backfilled"):
            page = learning.details(db, NOW, metric=metric, start=START, stop=NOW)
            assert page["total"] == len(page["items"]) == expected
            if expected:
                [item] = page["items"]
                assert item["at"] == START - 30 and item["received_at"] == NOW - 1
                assert item["precision"] == precision
        period = learning.insights(db, NOW, start=START, stop=NOW)["period"]
        assert period["backfilled"] == expected
        assert ("backfill" in period["warnings"]) == bool(expected)
        prior = learning.insights(db, NOW, start=START - 86400, stop=START)["period"]
        assert prior["questions"] == prior["introduced"] == expected

    # A later rescan can settle the date. It must not duplicate the question.
    collect(question.model_copy(update={"precision": "message"}), answer)
    with database.session(write=True) as db:
        assert catalog.today(db, NOW)["stats"]["backfilled"] == 1
        [late] = learning.details(db, NOW, metric="received", start=START, stop=NOW)["items"]
        assert late["precision"] == "message" and late["at"] == START - 30
        prior = learning.insights(db, NOW, start=START - 86400, stop=START)["period"]
        assert prior["questions"] == prior["introduced"] == 1


@pytest.mark.parametrize("stage", ["pending", "graded", "previous_rating"])
def test_exact_message_time_corrects_a_cross_midnight_turn_once(notes, stage):
    database, collect = notes
    question = entry("q", QUESTION, when=-30).model_copy(update={"precision": "turn"})
    answer = entry("a", ANSWER, when=10, parent="q")
    collect(question, answer)
    with database.session(write=True) as db:
        kid = val(db, "SELECT knowledge_id FROM active_versions")
        if stage == "previous_rating":
            prior = learning.practice(db, kid, NOW - 1)
            learning.act(db, prior["id"], "miss", NOW - 1)
        before = catalog.today(db, NOW)
        assert before["stats"]["backfilled"] == 1 and before["stats"]["questions"] == 0
        [offered] = before["reviews"]
        assert offered["source_at"] == START - 30 and offered["source_precision"] == "turn"
        if stage == "graded":
            learning.act(db, offered["id"], "assisted", NOW + 1)
        timetable = list(db.execute("SELECT * FROM review_cards"))
        snapshots = list(db.execute("SELECT * FROM review_attempts ORDER BY seq"))
    precise = question.model_copy(update={"precision": "message", "sent_at": START + 5})
    collect(precise, answer)
    collect(precise, answer)
    with database.session(write=True) as db:
        later = catalog.today(db, NOW + 2)
        assert later["stats"]["backfilled"] == 0
        assert later["stats"]["knowledge"] == later["stats"]["questions"] == 1
        [item] = later["reviews"]
        assert item["id"] == offered["id"] and item["version_id"] == offered["version_id"]
        assert item["source_at"] == START + 5 and item["source_precision"] == "message"
        if stage == "pending":
            assert item["last_at"] == START + 5 and item["last_precision"] == "message"
        elif stage == "graded":
            assert item["last_at"] is None and item["grade"] == "assisted"
        else:
            assert item["last_at"] == NOW - 1 and item["last_precision"] is None
        assert timetable == list(db.execute("SELECT * FROM review_cards"))
        assert snapshots == list(db.execute("SELECT * FROM review_attempts ORDER BY seq"))
        [record] = learning.summary(db, NOW + 2)["items"]
        assert record["first_at"] == record["last_asked_at"] == START + 5
        assert record["first_precision"] == record["last_asked_precision"] == "message"
        history = learning.timeline(db, kid, NOW + 2)
        [asked] = [e for e in history["events"] if e["kind"].startswith("asked")]
        assert asked["at"] == START + 5 and asked["precision"] == "message"
        prior = learning.insights(db, NOW + 2, start=START - 86400, stop=START)["period"]
        assert prior["questions"] == prior["introduced"] == 0


def test_undated_repeats_do_not_shift_the_first_or_last_question(notes):
    database, collect = notes
    collect(
        entry("old", QUESTION, when=-20).model_copy(update={"precision": "boundary"}),
        entry("old-a", ANSWER, when=-19, parent="old"),
        entry("q", QUESTION).model_copy(update={"precision": "turn"}),
        entry("a", ANSWER, when=2, parent="q"),
        entry("late", QUESTION, when=30).model_copy(update={"precision": "unknown"}),
        entry("late-a", ANSWER, when=33, parent="late"),
    )
    with database.session(write=True) as db:
        stats = catalog.today(db, NOW)["stats"]
        assert stats["questions"] == stats["knowledge"] == 1
        assert stats["repeated"] == stats["backfilled"] == 0
        period = learning.insights(db, NOW, start=START, stop=NOW)["period"]
        assert period["introduced"] == 1 and period["revisited"] == period["backfilled"] == 0
        [topic] = period["topics"]
        [example] = topic["examples"]
        assert example["last_at"] == START and example["last_precision"] == "turn"
        [new] = learning.details(db, NOW, metric="introduced", start=START, stop=NOW)["items"]
        assert new["first_at"] == new["at"] == START
        assert new["first_precision"] == new["precision"] == "turn"
        [subject] = learning.summary(db, NOW)["items"]
        assert subject["ask_count"] == 3
        assert subject["first_at"] == subject["last_asked_at"] == subject["last_at"] == START
        assert subject["first_precision"] == subject["last_asked_precision"] == "turn"
        assert subject["last_precision"] == "turn"
        history = learning.timeline(db, subject["knowledge_id"], NOW)
        [asked] = [e for e in history["events"] if e["kind"].startswith("asked")]
        assert asked["at"] == START and asked["precision"] == "turn"


def test_undated_source_stays_undated_after_hints_rating_and_restore(notes, tmp_path):
    database, collect = notes
    collect(
        entry("q", QUESTION, when=-30).model_copy(update={"precision": "boundary"}),
        entry("a", ANSWER, parent="q", when=-29),
    )
    with database.session(write=True) as db:
        [subject] = learning.summary(db, NOW)["items"]
        assert subject["first_at"] is subject["last_at"] is subject["last_asked_at"] is None
        [offer] = learning.daily(db, NOW)
        assert offer["last_at"] is offer["source_at"] is None
        assert not learning.claim(db, NOW, scope_ids=["notes"])
        rid = offer["id"]
        first = learning.act(db, rid, "hint", NOW + 1)
        second = learning.act(db, rid, "hint2", NOW + 2)
        assert first["hint"] and second["hint2"] and first["hint"] != second["hint2"]
        assert not first["answer"] and not second["answer"]
        rated = learning.act(db, rid, "assisted", NOW + 3)
        # Older releases could snapshot the uncertain timestamp in the offer.
        db.execute("UPDATE review_attempts SET last_at=? WHERE id=?", (START - 30, rid))
        before = learning.summary(db, NOW + 4)
        assert before["report"]["attempts"] == 1
        assert before["items"][0]["last_at"] == NOW + 3
        assert before["items"][0]["last_asked_at"] is None

    archive = tmp_path / "library.swb"
    phrase = "a synthetic archive phrase"
    with closing(database.connect()) as db:
        backup.create_backup(db, archive, phrase, now=NOW + 10)
    restored = Database(tmp_path / "restored.sqlite")
    restored.initialize()
    with closing(restored.connect()) as db:
        backup.restore_backup(db, archive, phrase, now=NOW + 20)
        assert learning.summary(db, NOW + 25)["items"] == []
    with restored.session(write=True) as db:
        from shiwen import devices
        from shiwen.contracts import ScopePatch

        devices.patch_scope(db, "notes", ScopePatch(enabled=True), NOW + 25)
        restored_summary = learning.summary(db, NOW + 25)
        assert restored_summary["report"]["outcomes"] == before["report"]["outcomes"]
        [current] = restored_summary["items"]
        assert current["first_at"] is current["last_asked_at"] is None
        assert current["last_at"] == NOW + 3 and current["due"] == rated["due"]
        history = learning.timeline(db, subject["knowledge_id"], NOW + 25)
        assert [event["kind"] for event in history["events"]] == [
            "practice",
            "hint",
            "hint2",
            "assisted",
        ]
        [prior] = history["reviews"]
        assert prior["source_at"] is prior["last_at"] is None
        assert prior["hint"] == first["hint"] and prior["hint2"] == second["hint2"]
        assert val(db, "SELECT last_at FROM review_attempts WHERE id=?", (rid,)) == START - 30
        [later] = learning.daily(db, NOW + 86400)
        assert later["source_at"] is None and later["last_at"] == NOW + 3
        assert later["last_precision"] is None


def test_user_correction_is_evidence_but_not_a_question(notes):
    database, collect = notes
    collect(entry("q", QUESTION), entry("a", ANSWER, when=1, parent="q"))
    collect(entry("c", "Correction: random delay should be 50 seconds.", when=5))
    with database.session(write=True) as db:
        result = catalog.today(db, NOW)
        assert result["stats"]["questions"] == 1
        assert result["stats"]["conflicts"] == 1
        assert not result["reviews"]
        kid = val(db, "SELECT id FROM knowledge")
        detail = catalog.knowledge(db, kid, NOW)
        assert [q["message_id"] for q in detail["questions"]] == ["q"]
        assert len(detail["versions"]) == 2
        assert any(
            quote["message_id"] == "c" and quote["usage"] == "correction"
            for version in detail["versions"]
            for quote in version["evidence"]
        )


def test_pending_answers_in_thread_titles_stay_out_of_the_brief(notes):
    database, collect = notes
    collect(entry("q", QUESTION, title=ANSWER), entry("a", ANSWER, parent="q", when=1))
    with database.session(write=True) as db:
        brief = catalog.today(db, NOW)
        [review] = brief["reviews"]
        assert ANSWER not in json.dumps(brief)
        learning.act(db, review["id"], "reveal", NOW + 1)
        revealed = catalog.today(db, NOW + 2)
        assert revealed["highlights"][0]["title"] == ANSWER
        assert revealed["reviews"][0]["grade"] is None


def test_a_known_expansion_and_reversed_name_stay_hidden_until_reveal(notes):
    database, collect = notes
    title = "A lesson on SQL (Structured Query Language)"
    collect(
        entry("q", "What does SQL stand for?", title=title),
        entry("a", "Structured Query Language (SQL).", parent="q", when=1),
        entry("second", "An introduction to Structured Query Language.", when=2),
    )
    with database.session(write=True) as db:
        brief = catalog.today(db, NOW)
        [item] = brief["reviews"]
        assert "Structured Query Language" not in json.dumps(brief)
        learning.act(db, item["id"], "hint2", NOW)
        hidden = learning.details(db, NOW, metric="messages", start=START, stop=NOW)
        assert hidden["total"] == 2
        assert hidden["items"][0]["question"] == ""
        assert hidden["items"][1]["question"] == "What does SQL stand for?"
        learning.act(db, item["id"], "reveal", NOW)
        assert title in json.dumps(catalog.today(db, NOW))
        visible = learning.details(db, NOW, metric="messages", start=START, stop=NOW)
        assert "Structured Query Language" in visible["items"][0]["question"]


def test_a_pending_answer_inside_another_message_is_counted_and_initially_hidden(notes):
    database, collect = notes
    collect(
        entry("q", QUESTION), entry("a", ANSWER, parent="q", when=1), entry("context", ANSWER, when=2)
    )
    with database.session(write=True) as db:
        brief = catalog.today(db, NOW)
        [item] = brief["reviews"]

        def messages():
            return learning.details(db, NOW, metric="messages", start=START, stop=NOW)

        before = messages()
        assert before["total"] == 2 and before["items"][0]["question"] == ""
        assert ANSWER not in json.dumps(before)
        learning.act(db, item["id"], "reveal", NOW)
        after = messages()
        assert after["items"][0]["question"] == ANSWER
        assert after["items"][0]["message_id"] == before["items"][0]["message_id"]
        db.execute("UPDATE scopes SET enabled=0")
        assert not messages()["items"]


def test_hiding_the_source_removes_evidence_and_reminders(notes):
    database, collect = notes
    collect(entry("q", QUESTION), entry("a", ANSWER, parent="q", when=1))
    with database.session(write=True) as db:
        before = catalog.today(db, NOW)
        assert before["gaps"] and before["highlights"]
        kid = before["reviews"][0]["knowledge_id"]
        db.execute("UPDATE scopes SET enabled=0")
        hidden = catalog.today(db, NOW)
        assert not any(hidden["stats"].values())
        for key in ("highlights", "reviews", "gaps", "matches"):
            assert hidden[key] == []
        with pytest.raises(Problem, match="not_found"):
            catalog.knowledge(db, kid, NOW)


def test_question_rating_and_correction_use_distinct_calendar_rules(notes):
    database, collect = notes
    collect(entry("q", QUESTION), entry("a", ANSWER, parent="q", when=1))
    later = NOW + 86400
    end = later + 100
    with database.session(write=True) as db:
        [original] = learning.daily(db, NOW)
        saved = learning.act(db, original["id"], "miss", NOW + 20)
        changed = learning.act(
            db, original["id"], "assisted", later, confirm=True, version=saved["version"]
        )
        assert changed["answered_at"] == NOW + 20
        trial = learning.practice(db, original["knowledge_id"], later + 5)
        learning.act(db, trial["id"], "hint2", later + 6)
        learning.act(db, trial["id"], "reveal", later + 7)
        learning.act(db, trial["id"], "skip", later + 8)
        period = learning.insights(db, end, start=START)["period"]
        report = learning.summary(db, end, start=START)["report"]
        assert period["days"] == 2 and period["questions"] == 1
        assert period["practice_days"] == report["days"] == 1
        assert period["attempts"] == report["attempts"] == report["unanswered"] == 1

        def records(metric):
            return learning.details(db, end, metric=metric, start=START, stop=end + 1)["items"]

        activity = records("days")
        assert [(x["date"], x["questions"], x["attempts"]) for x in activity] == [
            ("2025-03-21", 0, 1),
            ("2025-03-20", 1, 0),
        ]
        assert records("practice_days") == [activity[0]]
        [grade] = records("attempts")
        assert grade["at"] == NOW + 20 and grade["grade"] == "assisted"
        [ungraded] = records("unanswered")
        assert ungraded["at"] == later + 5 and ungraded["review_id"] == trial["id"]
        correction_day = learning.summary(db, end, start=later)["report"]
        assert correction_day["attempts"] == correction_day["days"] == 0
        assert correction_day["unanswered"] == 1


def test_calendar_activity_detects_gaps_and_never_counts_late_arrivals_as_current_questions(notes):
    database, collect = notes
    jan = midnight("2025-01-12")
    feb = midnight("2025-02-01")
    mar = midnight("2025-03-01")
    collect(
        entry("early", QUESTION, when=jan - START),
        entry("early-a", ANSWER, when=jan - START + 1, parent="early"),
        entry("late", QUESTION),
        entry("late-a", ANSWER, when=1, parent="late"),
    )
    with database.session(write=True) as db:
        db.execute("UPDATE windows SET stop=?", (feb,))
        insert(db, "windows", device_id=DEVICE["id"], scope_id="notes", start=mar, stop=NOW)
        report = learning.insights(db, NOW, start=jan)
        first, second, third = report["months"]
        assert first["questions"] == first["introduced"] == 1
        assert "backfill" in first["warnings"]
        assert second["questions"] == 0 and "missing" in second["warnings"]
        assert third["questions"] == third["backfilled"] == 1
        assert "partial_month" in third["warnings"] and "backfill" in third["warnings"]
        assert third["introduced"] == 0
        assert report["period"]["practiced"] == 0 and report["period"]["days"] == 2
        assert report["difficulties"] == [] and report["next"]["reason"] == "check"
        assert len(report["next"]["question_ids"]) == 2
        hidden = learning.insights(db, NOW, start=jan, scope_ids=[])
        assert hidden["next"] is None and not hidden["period"]["topics"]
        assert all(month["questions"] == 0 for month in hidden["months"])


def test_capture_days_need_every_paired_device_and_current_receipts(notes):
    from shiwen import devices
    from shiwen.contracts import DeviceCreate, ScopePatch
    from shiwen.db import put

    database, _ = notes
    seconds = 86400
    start = NOW - 3 * seconds
    with database.session(write=True) as db:
        db.execute("DELETE FROM access_grants")
        db.execute("UPDATE scopes SET kind='codex' WHERE id='notes'")

        def pair(label, sync=True):
            grant = devices.enroll(
                db,
                DeviceCreate(
                    label=label, scope_ids=["notes"], permissions=["sync" if sync else "review"]
                ),
                NOW,
            )
            paired = devices.pair(db, grant["code"], NOW)
            return devices.authorize(db, "Bearer " + paired["token"], NOW)

        def mark(device, lo, hi, *, status="success", revision=1):
            ingest(
                db,
                device,
                Batch(
                    scope_id="notes",
                    revision=revision,
                    batch_id=str(val(db, "SELECT count(*) FROM receipts")),
                    status=status,
                    start=lo,
                    stop=hi,
                ),
                NOW,
            )

        def period(lo=start, hi=NOW):
            result = learning.insights(db, NOW, start=lo, stop=hi)["period"]
            assert result["days"] == result["questions"] == result["practice_days"] == 0
            return result["coverage"], result["warnings"]

        left = pair("North")
        right = pair("South")
        pair("No sync", False)
        mark(left, start, NOW)
        mark(right, start, start + seconds)
        mark(right, start + seconds + 1, NOW)
        coverage, warnings = period()
        assert coverage["whole_days"] == 3 and coverage["pairs"] == 2 and coverage["covered_days"] == 2
        assert coverage["ranges"] == [
            {"first": "2025-03-20", "last": "2025-03-20", "covered": True},
            {"first": "2025-03-19", "last": "2025-03-19", "covered": False},
            {"first": "2025-03-18", "last": "2025-03-18", "covered": True},
        ]
        assert warnings == ["missing"]
        partial, _ = period(start + 1, NOW - 1)
        assert partial["whole_days"] == 1 and partial["covered_days"] == 0
        assert period(start, start + 5)[0]["whole_days"] == 0
        mark(right, start + seconds, start + seconds + 1)
        full, warnings = period()
        assert full["covered_days"] == 3 and not warnings and len(full["ranges"]) == 1
        mark(left, START, START + 1, status="partial")
        assert period()[0]["covered_days"] == 2
        devices.revoke(db, left["id"])
        current, warnings = period()
        assert current["pairs"] == 1 and current["covered_days"] == 3 and warnings == ["sources"]

        devices.patch_scope(db, "notes", ScopePatch(lookup=True), NOW)
        old, warnings = period()
        assert old["covered_days"] == 0 and "revision" in warnings
        mark(right, start, NOW, revision=2)
        assert period()[0]["covered_days"] == 3
        devices.patch_scope(db, "notes", ScopePatch(first_at=start + 1), NOW)
        mark(right, start + 1, NOW, revision=3)
        assert period()[0]["covered_days"] == 2
        put(db, "prefs", {"paused": True})
        db.execute("UPDATE devices SET last_seen=?", (start,))
        current, warnings = period()
        assert "paused" in warnings and "quiet" in warnings and current["last_seen"] == start
        devices.revoke(db, right["id"])
        unknown, warnings = period()
        assert "unpaired" in warnings and unknown["covered_days"] is None and unknown["pairs"] == 0
        db.execute("UPDATE scopes SET kind='snapshot'")
        snapshots, warnings = period()
        assert "snapshot" in warnings and snapshots["covered_days"] is None


def test_grant_change_needs_new_proof_without_rescanning_retained_history(notes):
    from shiwen import devices
    from shiwen.contracts import DeviceCreate, ScopePatch
    from shiwen.db import day

    database, _ = notes
    first = NOW - 32 * 86400
    with database.session(write=True) as db:
        db.execute("DELETE FROM access_grants")
        db.execute("UPDATE scopes SET kind='codex',first_at=?", (first,))
        invitation = devices.enroll(
            db, DeviceCreate(label="Notebook", scope_ids=["notes"], permissions=["sync"]), NOW
        )
        paired = devices.pair(db, invitation["code"], NOW)
        device = devices.authorize(db, "Bearer " + paired["token"], NOW)

        def receive(start, stop, revision, *, status="success", request_id=None):
            ingest(
                db,
                device,
                Batch(
                    scope_id="notes",
                    batch_id=str(val(db, "SELECT count(*) FROM receipts")),
                    start=start,
                    stop=stop,
                    revision=revision,
                    request_id=request_id,
                    status=status,
                ),
                NOW,
            )

        def planned():
            [source] = devices.plan(db, device, NOW)["scopes"]
            return source["windows"]

        def yesterday():
            [item] = catalog.today(db, NOW)["coverage"]
            return item

        receive(first, NOW, 1)
        assert yesterday()["complete"]
        existing = planned()
        assert existing == [{"start": NOW - 3 * 86400, "stop": NOW}]
        devices.patch_scope(db, "notes", ScopePatch(lookup=True), NOW)
        assert planned() == existing
        stale = yesterday()
        assert not stale["complete"] and stale["status"] == "grant_unverified"
        assert stale["gaps"] == [] and stale["last_success"] == NOW
        [recent] = devices.coverage(db, at=NOW)
        assert not recent["complete"] and recent["status"] == "grant_unverified"
        assert recent["last_success"] == NOW and recent["reason"] == "grant_changed"
        assert devices.coverage_intervals(db, device["id"], "notes") == [(first, NOW)]
        old = learning.insights(db, NOW, start=first, stop=NOW)["period"]
        assert old["coverage"]["covered_days"] == 0 and old["warnings"] == ["revision"]

        devices.backfill(db, "notes", day(first), NOW)
        earlier = planned()[0]
        assert planned() == [
            {"start": first, "stop": first + 86400, "request_id": earlier["request_id"]},
            *existing,
        ]
        receive(first, first + 86400, 2, request_id=earlier["request_id"])
        assert planned() == existing and not yesterday()["complete"]
        [recent] = devices.coverage(db, at=NOW)
        assert recent["complete"] and recent["status"] == "success"
        devices.backfill(db, "notes", day(START), NOW)
        receive(START, NOW - 1, 2)
        assert yesterday()["status"] == "grant_unverified"
        receive(NOW - 1, NOW, 2)
        assert yesterday()["complete"] and yesterday()["gaps"] == []
        after = learning.insights(db, NOW, start=first, stop=NOW)["period"]
        assert after["coverage"]["covered_days"] == 2 and after["warnings"] == ["revision"]
        assert val(db, "SELECT count(*) FROM receipts WHERE revision=1") == 1
        # A requested rescan still requires a matching completed batch.
        receive(START, NOW, 2)
        assert val(db, "SELECT count(*) FROM backfills") == 1
        receive(START, NOW, 2, request_id=planned()[0]["request_id"])
        assert not val(db, "SELECT count(*) FROM backfills")
        assert planned() == existing
        receive(first, first + 86400, 2, status="partial")
        assert yesterday()["complete"] and yesterday()["status"] == "success"
        assert yesterday()["start"] == START
        [recent] = devices.coverage(db, at=NOW)
        assert not recent["complete"] and recent["status"] == "partial"


def test_side_coverage_requires_the_current_parent_grant_on_the_same_device(notes):
    from shiwen import devices
    from shiwen.contracts import DeviceCreate, ScopePatch

    database, _ = notes
    with database.session(write=True) as db:
        db.execute("DELETE FROM access_grants")
        db.execute("UPDATE scopes SET kind='side',first_at=?", (START,))
        insert(
            db,
            "scopes",
            id="main",
            kind="codex",
            label="Project",
            account="demo",
            workspace="solo",
            project="observatory",
            first_at=START,
            retention="body",
        )
        invitation = devices.enroll(
            db, DeviceCreate(label="Desk", scope_ids=["main", "notes"], permissions=["sync"]), NOW
        )
        paired = devices.pair(db, invitation["code"], NOW)
        device = devices.authorize(db, "Bearer " + paired["token"], NOW)

        def receive(revision, start=START, stop=NOW, messages=()):
            ingest(
                db,
                device,
                Batch(
                    scope_id="notes",
                    batch_id=str(val(db, "SELECT count(*) FROM receipts")),
                    start=start,
                    stop=stop,
                    revision=1,
                    parent={"scope_id": "main", "revision": revision},
                    status="success",
                    messages=list(messages),
                ),
                NOW,
            )

        def side(*, daily=True):
            records = catalog.today(db, NOW)["coverage"] if daily else devices.coverage(db, at=NOW)
            return next(r for r in records if r["scope_id"] == "notes")

        def period():
            return learning.insights(db, NOW, start=START, stop=NOW, scope_ids=["notes"])["period"]

        receive(1, messages=[entry("q", QUESTION), entry("a", ANSWER, parent="q", when=1)])
        assert side()["complete"] and side(daily=False)["complete"]
        assert period()["coverage"]["covered_days"] == 1
        # Legacy windows and a successful side receipt alone cannot prove a parent.
        db.execute("DELETE FROM side_receipts")
        for daily in (True, False):
            stale = side(daily=daily)
            assert stale["status"] == "grant_unverified" and not stale["complete"]
        assert side()["gaps"] == [] and period()["warnings"] == ["revision"]
        receive(1)
        assert side()["complete"]
        devices.patch_scope(db, "main", ScopePatch(lookup=True), NOW)
        assert side()["status"] == side(daily=False)["status"] == "grant_unverified"
        assert period()["coverage"]["covered_days"] == 0
        receive(2, start=START + 1)
        assert side()["status"] == "grant_unverified" and side()["gaps"] == []
        receive(2, stop=START + 1)
        assert side()["complete"] and period()["coverage"]["covered_days"] == 1

        devices.patch_scope(db, "main", ScopePatch(first_at=START + 1), NOW)
        receive(3, start=START + 1)
        assert side()["complete"] and side()["first_at"] == START + 1
        assert period()["coverage"]["covered_days"] == 0 and period()["warnings"] == ["sources"]
        devices.patch_scope(db, "main", ScopePatch(paused=True), NOW)
        assert side()["status"] == "paused" and "paused" in period()["warnings"]
        db.execute("DELETE FROM access_grants WHERE scope_id='main'")
        assert side()["status"] == "denied" and side()["reason"] == "parent_required"
        assert side()["gaps"] == [] and side(daily=False)["schedule"] == "unavailable"
        remaining = period()
        assert remaining["coverage"]["pairs"] == 0
        assert remaining["coverage"]["covered_days"] is None
        assert val(db, "SELECT count(*) FROM visible_messages WHERE scope_id='notes'") == 2

    Pipeline(database, Gateway(database.connect), lambda: NOW).drain()
    with database.session() as db:
        assert period()["questions"] == 1


def test_difficulty_requires_multiple_days_of_current_evidence_and_links_to_the_next_topic(notes):
    database, collect = notes
    collect(
        entry("one", QUESTION),
        entry("one-a", ANSWER, when=1, parent="one"),
        entry("two", "How can a telescope track stars?", when=3),
        entry("two-a", "A motor compensates for the apparent motion of stars.", when=4, parent="two"),
    )
    with database.session(write=True) as db:
        key, vid = db.execute(
            "SELECT knowledge_id,version_id FROM active_versions WHERE question=?", (QUESTION,)
        ).fetchone()
        other = val(db, "SELECT knowledge_id FROM active_versions WHERE knowledge_id<>?", (key,))
        insert(
            db,
            "relations",
            id="prior",
            from_id=other,
            to_id=key,
            kind="prerequisite",
            reason="The measurement uses a retry loop.",
            confirmed=1,
        )
        earlier = learning.practice(db, key, NOW)
        learning.act(db, earlier["id"], "miss", NOW)
        another = learning.practice(db, key, NOW + 5)
        learning.act(db, another["id"], "hint", NOW + 6)
        learning.act(db, another["id"], "assisted", NOW + 8)
        assert not learning.insights(db, NOW + 10)["difficulties"]
        later = learning.practice(db, key, NOW + 86400)
        learning.act(db, later["id"], "assisted", NOW + 86400)
        result = learning.insights(db, NOW + 86401)
        [weak] = result["difficulties"]
        assert result["next"] == weak and weak["reason"] == "help"
        assert weak["days"] == 2 and weak["review_ids"] == [another["id"], later["id"]]
        assert [r["review_id"] for r in weak["assessments"]] == weak["review_ids"]
        assert [r["hinted"] for r in weak["assessments"]] == [True, False]
        assert [r["at"] for r in weak["assessments"]] == [NOW + 8, NOW + 86400]
        [link] = weak["links"]
        assert link["knowledge_id"] == other and not link["required"] and link["confirmed"]
        db.execute("UPDATE versions SET status='conflict' WHERE knowledge_id=?", (other,))
        assert not learning.insights(db, NOW + 86401)["next"]["links"]
        learning.act(db, later["id"], "independent", NOW + 86402, version=1, confirm=True)
        assert not learning.insights(db, NOW + 86402)["difficulties"]
        learning.delete_version(db, vid)
        empty = learning.insights(db, NOW + 86403)
        assert empty["next"] is None and empty["period"]["attempts"] == 0


def test_self_reported_confusion_has_a_source_but_no_invented_grade(notes):
    database, collect = notes
    collect(entry("text", "为什么我还是不懂光的折射？"))
    with database.session() as db:
        report = learning.insights(db, NOW, locale="zh-CN")
        [item] = report["difficulties"]
        assert item["reason"] == "declared" and not item["eligible"]
        assert item["question_ids"] == [val(db, "SELECT id FROM messages")]
        assert not item["review_ids"] and report["period"]["attempts"] == 0
        assert report["difficulty_count"] == 1
        [row] = learning.details(db, NOW, metric="difficulties", start=START, stop=NOW)["items"]
        assert row["declared"] and row["message_id"] == item["question_ids"][0]
        assert row["attempts"] == 0 and row["formats"] == []


def test_difficulty_follows_only_current_confirmed_prerequisites(notes):
    import secrets

    from fastapi.testclient import TestClient

    from shiwen.api import create_app

    database, collect = notes
    collect(
        entry("a", "How can a telescope track stars?"),
        entry("a1", "A motor counteracts the apparent motion of stars.", when=1, parent="a"),
        entry("b", "Why do stars appear to move across the night sky?", when=2),
        entry("b1", "Earth rotates about its axis.", when=3, parent="b"),
    )
    with database.session(write=True) as db:
        telescope, sky = [
            dict(row)
            for row in db.execute(
                "SELECT knowledge_id,version_id FROM active_versions ORDER BY first_at"
            )
        ]
        for at in (NOW, NOW + 86400):
            test = learning.practice(db, at=at, **telescope)
            learning.act(db, test["id"], "assisted", at)

    app = create_app(database.path, worker=False, clock=lambda: NOW + 86401)
    with TestClient(app, headers={"X-Shiwen": "1"}) as browser:
        assert browser.post("/api/setup", json={"password": secrets.token_urlsafe(24)}).is_success
        link = {
            "from_id": telescope["knowledge_id"],
            "from_version_id": telescope["version_id"],
            "to_id": sky["knowledge_id"],
            "to_version_id": sky["version_id"],
            "kind": "prerequisite",
            "reason": "Tracking counteracts apparent motion.",
            "boundary": "This example assumes an equatorial mount.",
        }
        saved = browser.post("/api/relations", json=link)
        assert saved.is_success
        relation_id = saved.json()["id"]
        path = "/api/review/insights"
        manual = "/api/review/practice"
        [related] = browser.get(path).json()["next"]["links"]
        assert related["required"] and related["eligible"] and related["confirmed"]
        assert related["boundary"] == link["boundary"] and related["reason"] == link["reason"]
        assert related["version_id"] == sky["version_id"]
        assert not related["assessments"] and related["attempts"] == 0
        test = browser.post(manual, json=sky).json()
        assert test["version_id"] == sky["version_id"]
        assert not browser.get(path).json()["next"]["links"][0]["assessments"]
        assert browser.post(
            "/api/review/" + test["id"], json={"action": "independent", "version": 0}
        ).is_success
        [related] = browser.get(path).json()["next"]["links"]
        assert related["attempts"] == 1
        assert related["assessments"][0]["review_id"] == test["id"]
        assert browser.patch(
            "/api/knowledge/" + sky["knowledge_id"],
            json={
                "version_id": sky["version_id"],
                "answer": "From Earth the stars seem to turn because Earth rotates.",
            },
        ).is_success
        changed = browser.get(path).json()
        assert not changed["next"]["links"] and link["boundary"] not in str(changed)
        stale = browser.post(manual, json=sky)
        assert stale.status_code == 409 and "stale_version" in stale.text
        with database.session() as db:
            assert val(db, "SELECT count(*) FROM review_attempts") == 3
            link["to_version_id"] = val(
                db, "SELECT active_id FROM knowledge WHERE id=?", (sky["knowledge_id"],)
            )
        view = browser.get("/api/wiki").json()
        [relation] = [r for r in view["relations"] if r["id"] == relation_id]
        assert relation["review"]["needs_review"]
        link["expected_link"] = relation["revision"]
        assert browser.post("/api/relations", json=link).is_success
        [updated] = browser.get(path).json()["next"]["links"]
        assert updated["version_id"] == link["to_version_id"] != related["version_id"]
        assert not updated["assessments"] and updated["attempts"] == 0


def test_review_routes_share_the_browser_session_and_one_daily_budget(notes):
    import secrets

    from fastapi.testclient import TestClient

    from shiwen.api import create_app

    database, collect = notes
    collect(
        entry("one", QUESTION),
        entry("one-a", ANSWER, when=1, parent="one"),
        entry("two", "How can a telescope track stars?", when=3),
        entry("two-a", "A motor compensates for the apparent motion of stars.", when=4, parent="two"),
    )
    app = create_app(database.path, worker=False, clock=lambda: NOW)
    with TestClient(app, headers={"X-Shiwen": "1"}) as browser:
        query = {"start": START, "stop": NOW, "metric": "questions", "limit": 1}
        details = "/api/review/details"
        assert browser.post(details, json=query).status_code == 401
        for route in ("plan", "insights"):
            assert browser.get("/api/review/" + route).status_code == 401
        assert browser.post("/api/setup", json={"password": secrets.token_urlsafe(24)}).is_success
        page = browser.post(details, json=query).json()
        assert page["total"] == 2 and page["next_offset"] == 1
        next_page = browser.post(details, json={**query, "offset": page["next_offset"]}).json()
        assert next_page["next_offset"] is None and next_page["items"] != page["items"]
        assert browser.post(details, json={**query, "limit": 101}).status_code == 422
        assert browser.post(details, json={**query, "start": NOW}).status_code == 400
        assert browser.post(details, json={**query, "metric": "invalid"}).status_code == 400
        assert browser.post(details, json={**query, "domain": "Other"}).status_code == 400
        assert browser.post(details, json={**query, "knowledge_id": "unrelated"}).status_code == 400
        assert browser.post(details, json={**query, "topic_id": "absent"}).json()["total"] == 0
        assert browser.get("/api/review/plan?offset=-1").status_code == 400
        settings = {
            "limit": 1,
            "minutes": 5,
            "focus": "Computing",
            "focus_start": START,
            "focus_stop": NOW + 1,
        }
        assert browser.patch("/api/settings", json=settings).is_success
        before = browser.get("/api/review/plan").json()
        assert before["focus_active"] and before["budget"] == before["pending"] == 1
        [offer] = browser.get("/api/today").json()["reviews"]
        assert offer["reason"] == "focus"
        route = "/api/review/" + offer["id"] + "/replace"
        assert browser.post(route, json={"version": 2}).status_code == 422
        assert browser.post(route, json={"version": 0}).json()["replaced"]
        assert not browser.post(route, json={"version": 0}).json()["replaced"]
        [changed] = browser.get("/api/today").json()["reviews"]
        assert offer["id"] != changed["id"]
        assert browser.get("/api/review/insights?start=2&stop=1").status_code == 400
        learned = browser.get("/api/review/insights?locale=zh-CN").json()
        assert learned["period"]["questions"] == 2 and learned["period"]["attempts"] == 0


def test_knowledge_gaps_are_separate_from_grades_and_respect_user_decisions(notes):
    database, collect = notes
    collect(entry("q", QUESTION), entry("a", ANSWER, parent="q", when=2))
    with database.session(write=True) as db:
        activity = learning.insights(db, NOW, locale="en")
        gap = activity["open_question"]
        assert gap and not activity["difficulties"] and not activity["next"]
        assert gap["knowledge_id"] in [r[0] for r in db.execute("SELECT id FROM knowledge")]
        assert learning.insights(db, NOW, scope_ids=[])["open_question"] is None
        insert(
            db,
            "gap_decisions",
            id=gap["id"],
            knowledge_id=gap["knowledge_id"],
            decision="known",
            decided_at=NOW,
        )
        after = learning.insights(db, NOW + 1, locale="zh-CN")
        assert after["open_question"] is None and after["period"]["attempts"] == 0


def test_revealing_in_the_browser_does_not_attach_answers_to_device_responses(notes):
    import secrets

    from fastapi.testclient import TestClient

    from shiwen.api import create_app

    database, collect = notes
    collect(entry("q", QUESTION), entry("a", ANSWER, when=1, parent="q"))
    app = create_app(database.path, worker=False, clock=lambda: NOW)
    with TestClient(app, headers={"X-Shiwen": "1"}) as client:
        assert client.post("/api/setup", json={"password": secrets.token_urlsafe(20)}).is_success
        grant = client.post(
            "/api/devices",
            json={"label": "Reader", "permissions": ["review"], "scope_ids": ["notes"]},
        ).json()
        token = client.post("/api/device/pair", json={"code": grant["code"]}).json()["token"]
        [issued] = client.get("/api/today").json()["reviews"]
        route = "/api/review/" + issued["id"]
        owner = client.post(route, json={"action": "reveal", "version": 0}).json()
        assert owner["answer"] == ANSWER
        client.cookies.clear()
        headers = {"Authorization": "Bearer " + token}
        assert client.get("/api/review", headers=headers).status_code == 401

        def action(choice):
            return client.post(
                "/api/device/review",
                headers=headers,
                json={"id": issued["id"], "version": 0, "action": choice},
            )

        listing = client.post("/api/device/today", headers=headers, json={})
        assert listing.is_success and ANSWER not in listing.text
        cue = action("hint")
        assert cue.json()["hint"] and ANSWER not in cue.text
        explicit = action("reveal").json()
        assert explicit["answer"] == ANSWER and explicit["hint"] is None
        for choice, expected in (("independent", 409), ("assisted", 200), ("miss", 409)):
            result = action(choice)
            assert result.status_code == expected
            assert ANSWER not in result.text and cue.json()["hint"] not in result.text
        [after] = client.post("/api/device/today", headers=headers, json={}).json()["reviews"]
        assert after["grade"] == "assisted"
        assert after["hint"] is after["answer"] is None


def test_previous_period_and_longest_retest_compare_like_formats(notes):
    database, collect = notes
    collect(entry("q", QUESTION), entry("a", ANSWER, parent="q", when=1))
    with database.session(write=True) as db:
        kid = val(db, "SELECT id FROM knowledge")
        for delta in (0, 1, 2, 5):
            when = NOW + delta * 86400
            exercise = learning.practice(db, kid, when)
            learning.act(db, exercise["id"], "independent", when)
        first = NOW + 2 * 86400
        stop = NOW + 6 * 86400
        activity = learning.insights(db, stop, start=first, stop=stop)
        assert activity["previous"]["stop"] == first
        assert activity["previous"]["practice_days"] == 2
        assert activity["period"]["practice_days"] == 2
        assert activity["period"]["longest_interval"] == 3
        retest = activity["period"]["retest"]
        assert retest["knowledge_id"] == kid
        assert [r["at"] for r in retest["assessments"]] == [first, NOW + 5 * 86400]
        assert all(r["grade"] == "independent" and r["kind"] == "recall" for r in retest["assessments"])
        assert activity["previous"]["longest_interval"] == 1
        assert activity["next"] is None


def test_repeated_questions_do_not_duplicate_reviews_or_rescue_disputed_grades(notes):
    database, collect = notes
    collect(
        entry("q", QUESTION),
        entry("a", ANSWER, when=1, parent="q"),
        entry("q2", QUESTION, when=2),
        entry("a2", ANSWER, when=3, parent="q2"),
    )
    with database.session(write=True) as db:
        kid = val(db, "SELECT id FROM knowledge")
        exercise = learning.practice(db, kid, NOW)
        learning.act(db, exercise["id"], "assisted", NOW + 1)
        history = learning.insights(db, NOW + 2, scope_ids=["notes"])
        [topic] = history["period"]["topics"]
        [example] = topic["examples"]
        assert topic["questions"] == len(example["question_ids"]) == 2
        assert topic["attempts"] == topic["practiced"] == 1
        assert example["review_ids"] == [exercise["id"]]
        assert not history["difficulties"] and not history["next"]
        db.execute("UPDATE versions SET status='conflict'")
        disputed = learning.insights(db, NOW + 3, scope_ids=["notes"])
        assert disputed["period"]["questions"] == 2
        assert disputed["period"]["attempts"] == 0
        assert not disputed["next"] and not disputed["difficulties"]
        assert learning.insights(db, NOW + 4, scope_ids=["unknown"])["period"]["topics"] == []


def test_current_wiki_references_are_grouped_without_recounting_a_shared_grade(notes):
    from shiwen import wiki
    from shiwen.topic_api import CatalogRevision, TopicEdit, change, undo

    database, collect = notes
    collect(entry("q", QUESTION), entry("a", ANSWER, when=1, parent="q"))
    with database.session(write=True) as db:
        kid = val(db, "SELECT id FROM knowledge")
        prompt = learning.practice(db, kid, NOW)
        learning.act(db, prompt["id"], "independent", NOW)

        def edit(kind, **options):
            revision = wiki.project(db, NOW, "en")["topics"][0]["revision"]
            return change(db, TopicEdit(scope_id="notes", revision=revision, kind=kind, **options), NOW)

        [topic] = wiki.project(db, NOW, "en")["topics"]
        edit("rename", topic_id=topic["id"], title="Network design")
        second = edit("create", knowledge_ids=[kid], title="Field notes")["topic_id"]
        result = learning.insights(db, NOW + 1)
        totals = result["period"]
        assert totals["questions"] == totals["practiced"] == totals["attempts"] == 1
        assert {t["title"] for t in totals["topics"]} == {"Network design", "Field notes"}
        for subtopic in totals["topics"]:
            assert subtopic["attempts"] == 1
            assert subtopic["examples"][0]["review_ids"] == [prompt["id"]]
            for metric in ("questions", "introduced", "revisited", "practiced", "verified", "attempts"):
                page = learning.details(
                    db, NOW + 1, start=START, stop=NOW + 2, metric=metric, topic_id=subtopic["id"]
                )
                assert page["total"] == subtopic[metric]
                if metric == "attempts":
                    assert page["items"][0]["review_id"] == prompt["id"]
        assert {t["id"] for t in result["months"][-1]["topics"]} == {topic["id"], second}
        edit("exclude", topic_id=second, knowledge_ids=[kid])
        edit("exclude", topic_id=topic["id"], knowledge_ids=[kid])
        uncategorized = learning.insights(db, NOW + 2)
        assert uncategorized["period"]["attempts"] == 1
        assert uncategorized["period"]["topics"][0]["title"] == ""
        assert not learning.details(
            db, NOW + 2, start=START, stop=NOW + 2, metric="questions", topic_id=second
        )["items"]
        assert (
            learning.details(db, NOW + 2, start=START, stop=NOW + 2, metric="questions", topic_id="")[
                "total"
            ]
            == 1
        )
        assert uncategorized["open_question"] is None
        [latest] = wiki.project(db, NOW, "en")["undo"]
        token = CatalogRevision(scope_id="notes", revision=latest["revision"])
        undo(db, latest["id"], token, NOW + 3)
        [restored] = learning.insights(db, NOW + 4)["period"]["topics"]
        assert restored["title"] == "Network design" and restored["attempts"] == 1
        db.execute("UPDATE scopes SET enabled=0")
        assert learning.insights(db, NOW + 5)["period"]["topics"] == []
