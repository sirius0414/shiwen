from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from importlib.resources import files

import pytest
from fsrs import Card, Rating, Scheduler

from shiwen import learning
from shiwen.db import Problem, day, register_functions, val

DAY = 86_400
NOW = int(datetime(2025, 5, 2, 15, 58, tzinfo=UTC).timestamp())
ANSWER = "A notch separates the two edges."
RULE = "Only the first sample is aligned."
EXCEPTION = "The final run has no notch."


def _database(path=":memory:") -> sqlite3.Connection:
    db = sqlite3.connect(path, isolation_level=None)
    register_functions(db)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    for package in ("shiwen", "shiwen.learning"):
        db.executescript(files(package).joinpath("schema.sql").read_text(encoding="utf-8"))
    return db


@pytest.fixture
def db():
    connection = _database()
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
    finally:
        connection.close()


def _add(
    db,
    key="k",
    *,
    scope="collection",
    version=None,
    status="pending",
    domain="Geometry",
    question="What separates these two edges?",
    answer=ANSWER,
    hint="Think about the boundary.",
    conditions=RULE,
    exceptions=EXCEPTION,
    at=NOW - DAY,
    preference="auto",
):
    vid = version or f"v-{key}"
    db.execute(
        """INSERT OR IGNORE INTO scopes
           (id,kind,label,account,workspace,project,first_at,retention)
           VALUES (?, 'snapshot', 'Notes', 'solo', 'desk', ?, 0, 'body')""",
        (scope, scope),
    )
    db.execute(
        """INSERT INTO knowledge(id,scope_id,knowledge_key,subject,active_id,created_at,preference)
           VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET active_id=excluded.active_id""",
        (key, scope, key, key, vid, at, preference),
    )
    for role, text in (("user", question), ("assistant", answer)):
        mid, rev = f"{vid}-{role}", f"{vid}-r-{role}"
        db.execute(
            """INSERT INTO messages(id,scope_id,thread_id,external_id,parent_id,branch,turn_id,role,title,
                                    received_at,sent_at,precision,day,head)
               VALUES (?,?,?,?,?, 'main', 'turn', ?, 'Notebook', ?, ?, 'message', ?, ?)""",
            (
                mid,
                scope,
                f"thread-{key}",
                f"ext-{mid}",
                f"ext-{vid}-user" if role == "assistant" else None,
                role,
                at,
                at,
                day(at),
                rev,
            ),
        )
        db.execute(
            """INSERT INTO revisions(id,message_id,revision,text,complete,received_at)
               VALUES (?,?,1,?,1,?)""",
            (rev, mid, text, at),
        )
    db.execute("INSERT INTO revision_parents VALUES(?,1,1)", (f"{vid}-r-assistant",))
    db.execute(
        """INSERT INTO versions
           (id,knowledge_id,anchor_id,question,answer,scope,domain,scene,hint,conditions,exceptions,
            reason,status,reviewable,candidate,created_at)
           VALUES (?,?,?,?,?,'baseline',?,'study',?,?,?, '', ?,1,'{}',?)""",
        (vid, key, f"{vid}-r-user", question, answer, domain, hint, conditions, exceptions, status, at),
    )
    for role in ("user", "assistant"):
        db.execute(
            """INSERT INTO evidence(version_id,revision_id,start,end,usage)
               VALUES (?,?,0,1,?)""",
            (vid, f"{vid}-r-{role}", "question" if role == "user" else "support"),
        )
    db.execute(
        """INSERT INTO parts(id,message_id,question,knowledge_id,version_id)
           VALUES (?,?,?,?,?)""",
        (f"{vid}-part", f"{vid}-user", question, key, vid),
    )


def _practice(db, at, grade, key="k", *, kind="recall"):
    item = learning.practice(db, key, at, kind=kind)
    return learning.act(db, item["id"], grade, at)


def _count(db, table):
    return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def _fails(code, fn, *args, **kwargs):
    with pytest.raises(Problem) as error:
        fn(*args, **kwargs)
    assert error.value.code == code
    return error.value


def test_reading_cues_and_skips_never_grade(db):
    _add(db)
    (item,) = learning.daily(db, NOW)
    assert item["day"] == "2025-05-02"
    assert item["reason"] == "new"
    assert item["message_id"] == "ext-v-k-user"
    assert item["answer"] is item["hint"] is item["conditions"] is item["exceptions"] is None
    rid = item["id"]
    assert learning.practice(db, "k", NOW)["id"] == rid
    assert learning.act(db, rid, "hint", NOW + 1)["hint"]
    assert learning.act(db, rid, "hint", NOW + 2)["hint_at"] == NOW + 1
    assert learning.act(db, rid, "reveal", NOW + 3)["answer"] == ANSWER
    assert learning.act(db, rid, "skip", NOW + 4)["deferred"]
    assert learning.claim(db, NOW + 5) == []
    _fails("review_deferred", learning.act, db, rid, "miss", NOW + 6)
    assert not learning.act(db, rid, "resume", NOW + 7)["deferred"]
    _fails("hint_used", learning.act, db, rid, "independent", NOW + 8)
    assert _count(db, "review_cards") == _count(db, "review_changes") == 0
    result = learning.act(db, rid, "independent", NOW + 9, confirm=True)
    assert result["grade"] == "independent" and result["version"] == 1


def test_daily_claim_is_shared_and_masks_revealed_answers(db):
    _add(db, "one", scope="one")
    _add(db, "two", scope="two")
    web = learning.daily(db, NOW)
    assert len(web) == 2
    first = web[0]
    rid = first["id"]
    learning.act(db, rid, "reveal", NOW + 1)
    assert learning.claim(db, NOW + 2, scope_ids=["other"]) == []
    assert learning.delivery(db, day(NOW)) is None
    (claim,) = learning.claim(db, NOW + 3, scope_ids=[first["scope_id"]])
    assert claim["id"] == rid and claim["answer"] is None
    assert learning.delivery(db, day(NOW))["delivered_at"] is None
    assert learning.claim(db, NOW + 4) == []
    assert not learning.delivered(db, day(NOW), NOW + 5, scope_ids=["other"])
    assert learning.delivered(db, day(NOW), NOW + 6)
    assert learning.delivered(db, day(NOW), NOW + 7)
    assert learning.delivery(db, day(NOW))["delivered_at"] == NOW + 6
    assert len(learning.daily(db, NOW + 8)) == 2
    assert _count(db, "review_notice_items") == _count(db, "review_notices") == 1


def test_device_only_receives_explicitly_requested_solution_fields(db):
    _add(db)
    [item] = learning.daily(db, NOW)
    rid = item["id"]
    owner = learning.act(db, rid, "hint", NOW)
    revealed = learning.act(db, rid, "reveal", NOW)
    assert owner["hint"] and revealed["answer"] == ANSWER
    scopes = ["collection"]

    def hidden(response):
        for key in ("hint", "answer", "conditions", "exceptions"):
            assert response[key] is None and revealed[key] not in str(response)

    def respond(action, **kwargs):
        return learning.act(db, rid, action, NOW + 1, scope_ids=scopes, via="codex", **kwargs)

    hidden(learning.daily(db, NOW, scope_ids=scopes)[0])
    hidden(learning.claim(db, NOW, scope_ids=scopes)[0])
    hidden(learning.read(db, rid, NOW, scope_ids=scopes))
    hidden(respond("skip"))
    hidden(respond("resume"))
    hint = respond("hint")
    assert hint["hint"] == owner["hint"]
    assert hint["answer"] is hint["conditions"] is hint["exceptions"] is None
    answer = respond("reveal")
    assert answer["hint"] is None
    assert (answer["answer"], answer["conditions"], answer["exceptions"]) == (ANSWER, RULE, EXCEPTION)
    hidden(_fails("hint_used", respond, "independent").current)
    hidden(respond("assisted"))
    hidden(respond("assisted"))
    hidden(_fails("grade_conflict", respond, "miss").current)
    hidden(respond("miss", confirm=True, version=1))
    hidden(learning.daily(db, NOW + 2, scope_ids=scopes)[0])
    assert respond("reveal")["answer"] == ANSWER
    assert learning.read(db, rid, NOW + 2)["answer"] == ANSWER
    assert _count(db, "review_cards") == 1 and _count(db, "review_changes") == 2


@pytest.mark.parametrize(
    "narrow",
    [
        "UPDATE scopes SET first_at=first_at+1",
        "UPDATE messages SET sent_at=sent_at-1 WHERE role='assistant'",
        "UPDATE messages SET sent_at=NULL WHERE role='assistant'",
        "UPDATE messages SET precision='unknown' WHERE role='user'",
        "UPDATE messages SET day=NULL WHERE role='assistant'",
    ],
)
def test_device_requires_current_date_authority_for_every_citation(db, narrow):
    _add(db)
    db.execute("UPDATE scopes SET first_at=?", (NOW - DAY,))
    scopes = ["collection"]
    [offered] = learning.claim(db, NOW, scope_ids=scopes, recipient="reader")
    db.execute(narrow)
    assert learning.daily(db, NOW + 1, scope_ids=scopes) == []
    assert not learning.delivery(db, day(NOW), scope_ids=scopes)
    assert not learning.delivered(db, day(NOW), NOW + 1, scope_ids=scopes, recipient="reader")
    _fails("review_unavailable", learning.read, db, offered["id"], NOW + 1, scope_ids=scopes)
    for action in ("hint", "reveal", "skip", "resume", "independent", "assisted", "miss"):
        _fails("review_unavailable", learning.act, db, offered["id"], action, NOW + 1, scope_ids=scopes)
    _fails("review_unavailable", learning.practice, db, "k", NOW + 1, kind="apply", scope_ids=scopes)
    assert _count(db, "review_changes") == 0
    assert _count(db, "review_attempts") == 1
    assert learning.delivery(db, day(NOW))["delivered_at"] is None
    assert learning.read(db, offered["id"], NOW + 2)["id"] == offered["id"]
    assert learning.act(db, offered["id"], "reveal", NOW + 2)["answer"] == ANSWER


def test_inaccessible_date_does_not_consume_another_devices_daily_notice(db):
    _add(db, "older", scope="past", at=NOW - DAY)
    db.execute("UPDATE scopes SET first_at=?", (NOW,))
    assert not learning.claim(db, NOW, scope_ids=["past"], recipient="past")
    assert _count(db, "review_notices") == 0
    _add(db, "current", scope="present", at=NOW)
    [available] = learning.claim(db, NOW, scope_ids=["present"], recipient="present")
    assert available["knowledge_id"] == "current"
    assert learning.was_claimed(db, available["id"], NOW, recipient="present")
    assert {q["knowledge_id"] for q in learning.daily(db, NOW)} == {"older", "current"}


def test_concurrent_feedback_checks_revision_and_preserves_original_answer_time(db):
    _add(db)
    first = _practice(db, NOW, "assisted")
    rid = first["id"]
    again = learning.act(db, rid, "assisted", NOW + 3, via="codex")
    assert first == again
    conflict = _fails("grade_conflict", learning.act, db, rid, "miss", NOW + 4, via="codex")
    assert conflict.current["version"] == 1
    assert conflict.current["grade"] == "assisted"
    _fails("grade_conflict", learning.act, db, rid, "miss", NOW + 5, confirm=True)
    changed = learning.act(db, rid, "miss", NOW + 6, via="codex", version=1, confirm=True)
    assert changed["answered_at"] == NOW and changed["via"] == "codex"
    assert changed["version"] == 2
    _fails("grade_conflict", learning.act, db, rid, "assisted", NOW + 7, version=1, confirm=True)
    assert _count(db, "review_changes") == 2
    assert _count(db, "review_attempts") == _count(db, "review_cards") == 1
    report = learning.summary(db, NOW + 7)["report"]
    assert report["practiced"] == report["attempts"] == 1


def test_fsrs_ratings_and_due_day_priority(db):
    scheduler = Scheduler(learning_steps=(), relearning_steps=(), enable_fuzzing=False)
    now = datetime.fromtimestamp(NOW, UTC)
    due = {}
    for name, rating in (
        ("independent", Rating.Good),
        ("assisted", Rating.Hard),
        ("miss", Rating.Again),
    ):
        _add(db, name)
        due[name] = _practice(db, NOW, name, name)["due"]
        expected, _ = scheduler.review_card(Card(card_id=1, due=now), rating, now)
        assert due[name] == int(expected.due.timestamp())
    assert due["miss"] < due["independent"]
    for key in range(9):
        _add(db, f"new-{key}", preference="important", domain="Painting")
    plan = learning.daily(db, NOW + 20 * DAY, limit=3, minutes=2, focus="Painting")
    assert len(plan) == 2
    assert plan[0]["reason"] == "miss"
    assert all(q["knowledge_id"] in due for q in plan)
    short = learning.daily(db, NOW + 20 * DAY, limit=1)
    assert [q["id"] for q in short] == [plan[0]["id"]]
    assert len(learning.daily(db, NOW + 20 * DAY, limit=3)) == 3


def test_due_on_the_beijing_calendar_includes_answers_given_later_in_day(db):
    _add(db)
    due = _practice(db, NOW, "miss")["due"]
    expected = int(datetime.fromisoformat(day(due) + "T00:00:00+08:00").timestamp())
    assert expected < due
    assert not learning.daily(db, expected - 1)
    assert learning.daily(db, expected)[0]["reason"] == "miss"


def test_old_due_cards_rotate_under_daily_forgotten_flags_without_grading_a_skip(db):
    from shiwen.db import midnight

    _add(db, "related", preference="reference")
    for key in ("first", "second", "third", "fourth", "hold", "gone", "paused"):
        _add(db, key, scope="hidden" if key == "gone" else "collection")
        _practice(db, NOW, "miss", key)
    db.execute("UPDATE versions SET status='conflict' WHERE knowledge_id='hold'")
    db.execute("UPDATE scopes SET enabled=0 WHERE id='hidden'")
    db.execute("UPDATE knowledge SET preference='reference' WHERE id='paused'")
    due = db.execute("SELECT min(due) FROM review_cards").fetchone()[0]
    start = midnight(day(due)) + 6 * DAY
    offered = []
    for n in range(6):
        at = start + n * DAY
        key = f"flagged-{n}"
        _add(db, key, at=at - 2, preference="important", domain="Astronomy")
        db.execute(
            """INSERT INTO matches (id,current_id,previous_id,relation,reason,decision,decided_at)
               VALUES (?, 'v-related-user', ?, 'related', 'similar', 'forgot', ?)""",
            (key, f"v-{key}-user", at - 1),
        )
        settings = {"minutes": 1, "focus": "Astronomy"}
        preview = learning.plan(db, at, settings)
        assert preview["pending"] == 1 and preview["budget"] == 1
        [queued] = learning.claim(db, at, **settings)
        assert not learning.claim(db, at, **settings)
        [browser] = learning.daily(db, at + 1, **settings)
        assert browser["id"] == queued["id"]
        assert learning.practice(db, queued["knowledge_id"], at + 1)["id"] == queued["id"]
        if n == 1:
            learning.act(db, queued["id"], "skip", at + 2)
        offered.append(queued["knowledge_id"])
    assert offered[0] == "flagged-0" and offered[-1] == "flagged-5"
    assert set(offered[1:5]) == {"first", "second", "third", "fourth"}
    assert _count(db, "review_changes") == 7
    assert db.execute("SELECT count(*) FROM review_cards WHERE due<>?", (due,)).fetchone()[0] == 0


def test_beijing_dates_gate_estimates_and_forecasts_survive_replay(db):
    _add(db)
    first = _practice(db, NOW, "assisted")
    _practice(db, NOW + 10, "independent")
    _practice(db, NOW + 120, "independent")
    second = learning.timeline(db, "k", NOW + 120)
    assert second["probability"] is None and second["graded_days"] == 2
    assert second["curve"] == []
    assert all(r["predicted"] is None for r in second["reviews"])
    _practice(db, NOW + DAY + 120, "miss")
    third = learning.timeline(db, "k", NOW + DAY + 121)
    assert third["probability"] is not None and third["graded_days"] == 3
    assert third["curve"][0]["at"] == NOW + DAY + 120
    assert third["curve"][-1]["probability"] < third["curve"][0]["probability"]
    assert all(r["predicted"] is None for r in third["reviews"])
    fourth = _practice(db, NOW + 3 * DAY, "independent")
    old_prediction = fourth["predicted"]
    assert 0 < old_prediction < 1
    assert (
        learning.act(db, first["id"], "independent", NOW + 4 * DAY, confirm=True, version=1)["version"]
        == 2
    )
    later = learning.timeline(db, "k", NOW + 4 * DAY)
    assert later["reviews"][-1]["predicted"] == old_prediction
    cards = db.execute("SELECT * FROM review_cards").fetchall()
    learning.refresh(db, first["version_id"])
    assert cards == db.execute("SELECT * FROM review_cards").fetchall()
    assert later == learning.timeline(db, "k", NOW + 4 * DAY)
    report = learning.summary(db, NOW + 4 * DAY)["report"]
    assert report["calibration"][0]["samples"] == 1


@pytest.mark.parametrize("status", ["conflict", "stale", "invalid", "updated", "missing", "review"])
def test_ineligible_versions_never_reveal_or_accept_stale_feedback(db, status):
    _add(db, "first")
    _add(db, "second")
    item = learning.daily(db, NOW)[0]
    db.execute("UPDATE versions SET status = ? WHERE id = ?", (status, item["version_id"]))
    for action in ("hint", "reveal", "independent", "miss"):
        _fails("review_stale", learning.act, db, item["id"], action, NOW)
    _fails("review_unavailable", learning.practice, db, item["knowledge_id"], NOW)
    assert _count(db, "review_changes") == 0
    (remaining,) = learning.daily(db, NOW)
    assert remaining["knowledge_id"] != item["knowledge_id"]


def test_old_grade_is_readable_but_does_not_set_new_mastery(db):
    _add(db)
    old = _practice(db, NOW, "independent")
    pending = learning.practice(db, "k", NOW + DAY)
    db.execute("UPDATE versions SET status='conflict'")
    _fails("review_stale", learning.act, db, pending["id"], "miss", NOW + DAY)
    db.execute("UPDATE versions SET status='updated'")
    _add(db, version="replacement", status="confirmed", answer="A pale line.", at=NOW + DAY)
    _fails("review_stale", learning.act, db, pending["id"], "reveal", NOW + DAY)
    new = learning.practice(db, "k", NOW + DAY)
    assert new["version_id"] == "replacement"
    assert learning.act(db, new["id"], "reveal", NOW + DAY)["answer"] == "A pale line."
    details = learning.timeline(db, "k", NOW + DAY)
    assert details["graded_days"] == 0 and details["probability"] is None
    first, second, _ = details["reviews"]
    assert first["stale"] and first["grade"] == old["grade"] and first["answer"] == ANSWER
    assert second["stale"] and second["grade"] is None and second["answer"] is None


@pytest.mark.parametrize(
    ("sql", "error"),
    [
        ("UPDATE scopes SET enabled = 0", "review_unavailable"),
        ("UPDATE revisions SET complete = 0", "review_stale"),
        ("UPDATE messages SET dirty = 1", "review_stale"),
        ("UPDATE knowledge SET preference = 'reference'", "review_stale"),
        ("UPDATE versions SET answer = 'Unexpected replacement.'", "review_stale"),
        ("DELETE FROM evidence", "review_stale"),
    ],
)
def test_every_action_rechecks_access_and_binding(db, sql, error):
    _add(db)
    (item,) = learning.daily(db, NOW)
    db.execute(sql)
    _fails(error, learning.act, db, item["id"], "miss", NOW)
    _fails(error, learning.act, db, item["id"], "reveal", NOW)
    assert learning.daily(db, NOW) == []
    assert _count(db, "review_changes") == 0


def test_scopes_never_leak_into_reports_or_device_calls(db):
    _add(db, "a", scope="a")
    _add(db, "b", scope="b")
    assert not learning.daily(db, NOW, scope_ids=[])
    assert _count(db, "review_attempts") == 0
    (item,) = learning.daily(db, NOW, scope_ids=["a"])
    _fails("review_unavailable", learning.act, db, item["id"], "hint", NOW, scope_ids=["b"])
    _fails("review_unavailable", learning.timeline, db, "a", NOW, scope_ids=["b"])
    learning.act(db, item["id"], "miss", NOW, scope_ids=["a"])
    summary = learning.summary(db, NOW, scope_ids=["b"])
    assert summary["report"]["attempts"] == 0
    assert summary["domains"][0]["total"] == 1
    assert [i["knowledge_id"] for i in summary["items"]] == ["b"]
    assert learning.summary(db, NOW, scope_ids=[])["domains"] == []


def test_revoked_then_reenabled_pending_attempt_stays_closed(db):
    _add(db)
    (item,) = learning.daily(db, NOW)
    assert learning.invalidate(db, NOW + 1, scope_id="collection") == 1
    assert learning.invalidate(db, NOW + 2, scope_id="collection") == 0
    _fails("review_stale", learning.act, db, item["id"], "miss", NOW + 5)
    assert not learning.daily(db, NOW + 5)
    assert learning.practice(db, "k", NOW + 5)["id"] != item["id"]


def test_delete_cascades_and_other_cards_remain(db):
    _add(db, "first")
    _add(db, "second")
    items = learning.claim(db, NOW)
    for item in items:
        learning.act(db, item["id"], "independent", NOW)
    db.execute("DELETE FROM knowledge WHERE id = 'first'")
    for table in ("review_attempts", "review_cards", "review_changes", "review_notice_items"):
        assert _count(db, table) == 1
    learning.delete_version(db, "v-second")
    for table in ("review_attempts", "review_cards", "review_changes", "review_notice_items"):
        assert _count(db, table) == 0
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_question_types_use_available_evidence_and_never_overwrite_a_prompt(db):
    _add(db)
    kinds = ("recall", "explain", "compare", "apply", "counterexample", "transfer")
    seen = []
    for index, kind in enumerate(kinds):
        item = learning.practice(db, "k", NOW + index, kind=kind, locale="zh-CN")
        assert item["kind"] == kind and item["answer"] is None
        assert ANSWER not in item["prompt"] and RULE not in item["prompt"]
        assert item == learning.practice(db, "k", NOW + index, kind=kind, locale="en")
        seen.append(item["prompt"])
        learning.act(db, item["id"], "independent", NOW + index)
    assert len(set(seen)) == 6
    summary = learning.summary(db, NOW + 10)
    assert summary["report"]["practiced"] == 1
    assert summary["report"]["repeated"] == 0
    assert summary["items"][0]["graded_days"] == 1
    assert summary["items"][0]["probability"] is None
    assert [i["prompt"] for i in learning.timeline(db, "k", NOW + 10)["reviews"]] == seen


def test_incomplete_evidence_falls_back_and_a_hint_never_quotes_solution(db):
    _add(db, hint=ANSWER, exceptions="")
    item = learning.practice(db, "k", NOW, kind="counterexample")
    assert item["kind"] == "recall"
    assert ANSWER not in learning.act(db, item["id"], "hint", NOW)["hint"]
    _add(db, "obvious", question="A notch separates the two edges?", answer="A notch")
    _add(db, "nothing", answer="")
    assert learning.daily(db, NOW) == []
    _fails("review_unavailable", learning.practice, db, "obvious", NOW)
    _fails("review_unavailable", learning.practice, db, "nothing", NOW)


@pytest.mark.parametrize(
    ("answer", "hint", "secret"),
    [
        ("A randomized offset spreads requests.", "Think about a randomized offset.", "offset"),
        ("Use a short TTL for this group.", "Start with the TTL.", "TTL"),
        ("采用随机偏移来错开失效时间。", "想想随机偏移的作用。", "随机偏移"),
        ("暂时降低重试频率。", "可以先等三十秒。", "三十秒"),
        ("the goal", "", "the goal"),
    ],
)
def test_cues_do_not_quote_distinctive_details_or_invent_quantities(db, answer, hint, secret):
    _add(db, answer=answer, hint=hint)
    [prompt] = learning.daily(db, NOW)
    cue = learning.act(db, prompt["id"], "hint", NOW)["hint"]
    assert cue and secret not in cue


def test_answer_in_an_extra_instruction_falls_back_and_quoted_solution_is_skipped(db):
    _add(db, "unsafe", question="What does a braid look like?", answer="A braid. It joins strands.")
    _fails("review_unavailable", learning.practice, db, "unsafe", NOW)
    _add(db, "fallback", answer="new project")
    item = learning.practice(db, "fallback", NOW, kind="apply")
    assert item["kind"] == "recall" and "new project" not in item["prompt"]
    assert learning.daily(db, NOW) == []


def test_a_single_negative_rule_cannot_be_its_own_counterexample(db):
    answer = "The glass does not transmit this wavelength."
    _add(db, answer=answer, exceptions=answer)
    for requested in ("compare", "transfer", "counterexample"):
        assert learning.practice(db, "k", NOW, kind=requested)["kind"] == "recall"
    assert _count(db, "review_attempts") == 1


def test_the_answer_alone_cannot_supply_a_distinct_prerequisite_or_exception(db):
    _add(db, conditions=ANSWER, exceptions=ANSWER)
    for requested in ("explain", "apply", "compare", "counterexample", "transfer"):
        assert learning.practice(db, "k", NOW, kind=requested)["kind"] == "recall"
    first = learning.practice(db, "k", NOW)
    learning.act(db, first["id"], "independent", NOW)
    second = _practice(db, NOW + DAY, "independent")
    [next_card] = learning.daily(db, second["due"] + DAY)
    assert (next_card["kind"], next_card["format_reason"]) == ("recall", "consolidate")
    assert _count(db, "review_changes") == 2


def test_generated_prompts_and_cues_do_not_quote_a_distinct_condition(db):
    _add(db, conditions="A new project.", hint="A new project.")
    assert learning.practice(db, "k", NOW, kind="apply")["kind"] == "recall"
    _add(db, key="other", conditions="The one before it.")
    item = learning.practice(db, "other", NOW, kind="explain")
    assert item["kind"] == "explain"
    hint = learning.act(db, item["id"], "hint", NOW)["hint"]
    assert hint and "the one before it" not in hint.lower()


def test_builtin_hint_uses_the_offered_language_and_is_stable_across_channels(db):
    from shiwen.knowledge.policy import hint_for

    question = "Why do frozen drops expand?"
    _add(db, question=question, hint=hint_for(question, "en"))
    [offered] = learning.daily(db, NOW, locale="zh-CN")
    assert learning.claim(db, NOW, locale="en") == [offered]
    revealed = learning.act(db, offered["id"], "hint", NOW + 1, via="codex")
    assert revealed["hint"] == hint_for(question, "zh-CN")
    assert learning.daily(db, NOW + 2, locale="en") == [revealed]


def test_evidence_comparison_is_local_ungraded_and_does_not_retain_answers(db):
    _add(db)
    (item,) = learning.daily(db, NOW)
    rid = item["id"]
    response = learning.reflect(db, rid, ANSWER, NOW)
    assert response["state"] == "partial"
    assert response["matched"] == ["A notch separates the two edges"]
    assert response["check"] == ["Only the first sample is aligned", "The final run has no notch"]
    assert response["review"]["grade"] is None
    literal = learning.reflect(db, rid, f"{ANSWER} {RULE} {EXCEPTION}", NOW + 1)
    assert literal["state"] == "literal"
    assert literal["check"] == []
    paraphrase = "A fictional scarlet test ribbon marks the gap."
    uncertain = learning.reflect(db, rid, paraphrase, NOW + 2, locale="zh-CN")
    assert uncertain["state"] == "uncertain"
    assert "暂时无法判断" in uncertain["follow_up"]
    assert paraphrase not in "\n".join(db.iterdump())
    assert _count(db, "review_cards") == 0
    _fails("hint_used", learning.act, db, rid, "independent", NOW + 3)
    _fails("review_text", learning.reflect, db, rid, "  ", NOW + 3)
    _fails("review_text", learning.reflect, db, rid, "a" * 4001, NOW + 3)
    db.execute("UPDATE scopes SET enabled=0")
    _fails("review_unavailable", learning.reflect, db, rid, ANSWER, NOW + 4)


@pytest.mark.parametrize(
    ("fact", "written", "equivalent"),
    [
        ("Retry after 30 seconds", "Retry after 0.5 minutes", True),
        ("Retry after 1,000 ms", "Retry after 1 second", True),
        ("等待一分钟后重试", "等待60秒后重试", True),
        ("Retry after 30 seconds", "Retry before 0.5 minutes", False),
        ("Retry after 30 seconds", "Retry after -0.5 minutes", False),
        ("Retry after 30 seconds", "Retry after 0.5 m", False),
        ("x+60 seconds", "x 1 minute", False),
        ("x²=9", "x2=9", False),
        ("x=9", "X=9", False),
    ],
)
def test_local_feedback_converts_explicit_durations_without_altering_other_symbols(
    db, fact, written, equivalent
):
    _add(db, answer=fact, conditions="", exceptions="")
    item = learning.practice(db, "k", NOW)
    result = learning.reflect(db, item["id"], written + ".", NOW + 1)
    assert result["matched"] == []
    assert result["state"] == ("duration" if equivalent else "uncertain")
    assert result["equivalent"] == ([fact] if equivalent else [])
    assert written not in "\n".join(db.iterdump())
    assert _count(db, "review_changes") == 0


def test_matching_duration_does_not_clear_independent_conditions(db):
    _add(db, answer="Use a delay of 2 seconds.", conditions="Only at idle.", exceptions="")
    item = learning.practice(db, "k", NOW)
    partial = learning.reflect(db, item["id"], "Use a delay of 2000 ms.", NOW)
    assert partial["state"] == "partial" and partial["check"] == ["Only at idle"]
    complete = learning.reflect(db, item["id"], "Use a delay of 2000 ms. Only at idle.", NOW + 1)
    assert complete["state"] == "duration" and complete["check"] == []
    assert complete["matched"] == ["Only at idle"]
    assert complete["equivalent"] == ["Use a delay of 2 seconds"]
    assert not complete["review"]["grade"]


def test_monthly_counts_are_sets_of_distinct_subjects_and_comparable_attempts(db):
    for i in range(8):
        key = f"entry-{i}"
        _add(db, key)
        if i < 2:
            _practice(db, NOW, "assisted", key)
        _practice(db, NOW + 3 * DAY, "independent", key)
        if i < 5:
            _practice(db, NOW + 11 * DAY, "independent", key)
    _practice(db, NOW + 12 * DAY, "independent", "entry-7", kind="apply")
    at = NOW + 13 * DAY
    report = learning.summary(db, at, start=NOW, stop=at + 1)["report"]
    assert report["practiced"] == 8
    assert report["repeated"] == 5
    assert report["improved"] == 2
    assert report["unverified"] == 3
    assert report["attempts"] == 16
    assert report["days"] == 4
    assert sum(len(g["review_ids"]) for g in report["groups"]) == report["attempts"]
    unobserved = learning.summary(db, at, start=NOW - 14 * DAY, stop=NOW)["report"]
    assert unobserved["practiced"] == unobserved["improved"] == unobserved["attempts"] == 0
    assert not unobserved["groups"]
    no_answers = learning.summary(db, at, start=NOW + 1, stop=NOW + 3 * DAY)["report"]
    assert no_answers["practiced"] == 0
    cohorts = {}
    for metric in ("practiced", "repeated", "improved", "unverified", "needs_help"):
        offset = 0
        entries = []
        while offset is not None:
            page = learning.details(
                db, at, start=NOW, stop=at + 1, metric=metric, offset=offset, limit=2
            )
            assert page["total"] == report[metric]
            entries.extend(page["items"])
            offset = page["next_offset"]
        cohorts[metric] = {entry["knowledge_id"] for entry in entries}
        assert len(cohorts[metric]) == len(entries) == report[metric]
    assert cohorts["improved"] == {"entry-0", "entry-1"}
    assert cohorts["improved"] < cohorts["repeated"] < cohorts["practiced"]
    assert cohorts["unverified"] == cohorts["practiced"] - cohorts["repeated"]
    assert "entry-7" in cohorts["unverified"]
    evidence = learning.details(
        db, at, start=NOW, stop=at + 1, metric="attempts", knowledge_id="entry-7"
    )
    assert [(r["kind"], r["gap_days"]) for r in evidence["items"]] == [
        ("apply", None),
        ("recall", None),
    ]
    [late] = learning.details(
        db, at, start=NOW, stop=at + 1, metric="attempts", knowledge_id="entry-0", limit=1
    )["items"]
    assert late["gap_days"] == 8


def test_practice_groups_trace_distinct_formats_and_newer_difficulties(db):
    _add(db)
    for i, grade in enumerate(("assisted", "independent", "independent", "miss", "assisted")):
        _practice(db, NOW + i * DAY, grade)
    for i in (0, 1, 2):
        _practice(db, NOW + (i + 5) * DAY, "assisted" if not i else "independent", kind="apply")
    until = NOW + 8 * DAY

    def inspect(metric, **options):
        return learning.details(db, until, metric=metric, start=NOW, stop=until, **options)["items"]

    [helped] = inspect("needs_help")
    [progress] = inspect("improved")
    [repeated] = inspect("repeated")
    assert helped["formats"] == ["recall"]
    assert progress["formats"] == ["apply"]
    assert set(repeated["formats"]) == {"recall", "apply"}
    [weak] = inspect("difficulties")
    assert weak["formats"] == ["recall"] and not weak["declared"]
    assert weak["at"] == NOW + 4 * DAY
    assert len(inspect("practice_days")) == 8
    assert len(inspect("days")) == 8
    assert sum(row["attempts"] for row in inspect("days")) == len(inspect("attempts"))
    [last, *_] = inspect("attempts")
    learning.act(db, last["review_id"], "miss", until, version=1, confirm=True)
    assert not inspect("improved")
    assert len(inspect("attempts")) == 8
    assert {r["day"] for r in learning.timeline(db, "k", until)["reviews"]} == {
        r["date"] for r in inspect("practice_days")
    }


def test_grades_and_unanswered_rows_follow_the_evidence_version(db):
    _add(db)
    old = _practice(db, NOW, "independent")
    db.execute("UPDATE versions SET status='updated'")
    _add(db, version="new", at=NOW + 1, answer="An unobstructed gap.")
    fresh = _practice(db, NOW + DAY, "independent")
    unanswered = learning.practice(db, "k", NOW + DAY + 1, kind="apply")
    until = NOW + 3 * DAY

    def details(metric):
        return learning.details(db, until, start=NOW, stop=until, metric=metric)

    assert details("repeated")["total"] == 0
    [entry] = details("unverified")["items"]
    assert entry["version_id"] == "new" and entry["attempts"] == 1
    for metric, expected in (
        ("attempts", fresh),
        ("retired_attempts", old),
        ("unanswered", unanswered),
    ):
        [record] = details(metric)["items"]
        assert record["version_id"] == expected["version_id"] and record["review_id"] == expected["id"]
        assert "answer" not in record and "hint" not in record
    db.execute("UPDATE scopes SET enabled=0")
    for metric in ("practiced", "unverified", "attempts", "retired_attempts", "unanswered", "days"):
        assert details(metric)["total"] == 0


def test_domain_evidence_uses_the_same_calendar_and_clock_rollback_as_counts(db):
    _add(db, "one")
    _add(db, "two")
    _add(db, "other", domain="Arts")
    for delta in (0, 1, 3):
        _practice(db, NOW + delta * DAY, "miss", "one")
    _practice(db, NOW + 4 * DAY, "independent", "two")
    for at in (NOW + 2 * DAY, NOW + 5 * DAY):
        memory = learning.summary(db, at, start=NOW)
        for domain in memory["domains"]:
            for key, number in domain.items():
                if key == "domain":
                    continue
                details = learning.details(
                    db, at, start=NOW, stop=at + 1, metric=key, domain=domain["domain"]
                )
                assert details["total"] == len(details["items"]) == number
                for row in details["items"]:
                    assert (
                        row["attempts"]
                        == learning.details(
                            db,
                            at,
                            start=NOW,
                            stop=at + 1,
                            metric="attempts",
                            knowledge_id=row["knowledge_id"],
                        )["total"]
                    )
                    assert (row["knowledge_id"] == "other") == (domain["domain"] == "Arts")


def test_clock_correction_preserves_due_order_and_repeated_but_untested_filter(db):
    for key in ("due", "again", "source", "other"):
        _add(db, key)
    db.execute("UPDATE parts SET knowledge_id='again',version_id='v-again' WHERE knowledge_id='source'")
    _practice(db, NOW, "miss", "due")
    for key in ("due", "again"):
        _practice(db, NOW + 4 * DAY, "independent", key)
    at = NOW + 2 * DAY
    snapshot = learning.summary(db, at)
    assert snapshot["domains"][0]["due"] == 1
    assert snapshot["items"][0]["knowledge_id"] == "due"
    assert snapshot["items"][0]["last_grade"] == "miss"
    [entry] = learning.summary(db, at, repeated_only=True)["items"]
    assert entry["knowledge_id"] == "again" and entry["last_grade"] is None
    [first] = learning.daily(db, at, limit=1)
    assert first["knowledge_id"] == "due" and first["reason"] == "miss"
    assert first["predicted"] is None
    assert any(
        row["knowledge_id"] == "again" and row["due"] is None
        for row in learning.plan(db, at, {"limit": 1})["deferred"]
    )
    assert not learning.summary(db, NOW + 5 * DAY, repeated_only=True)["items"]


def test_postponed_pages_match_one_queue_without_opening_more_exercises(db):
    for i in range(30):
        _add(db, f"entry-{i:02d}")
    [first, *_] = learning.daily(db, NOW)
    learning.act(db, first["id"], "skip", NOW + 1)
    queue = learning.plan(db, NOW + 2, {}, size=50)
    assert len(queue["deferred"]) == 28
    offset = 0
    seen = []
    while offset is not None:
        page = learning.plan(db, NOW + 2, {}, offset=offset)
        assert page["pending"] == 2 and page["spent"] == 0
        seen.extend(page["deferred"])
        offset = page["next_offset"]
    assert seen == queue["deferred"]
    assert _count(db, "review_attempts") == 3
    assert not _count(db, "review_changes")
    _fails("review_range", learning.plan, db, NOW, {}, offset=-1)


def test_help_and_domain_statistics_have_distinct_denominators(db):
    _add(db, "unseen")
    _add(db, "active")
    _add(db, "other", domain="Literature")
    _practice(db, NOW, "miss", "active")
    assert not learning.summary(db, NOW)["report"]["needs_help"]
    _practice(db, NOW + DAY, "assisted", "active")
    memory = learning.summary(db, NOW + 2 * DAY)
    assert memory["report"]["needs_help"] == 1
    geometry, literature = memory["domains"]
    assert geometry == {
        "domain": "Geometry",
        "total": 2,
        "untested": 1,
        "due": 1,
        "misses": 1,
        "completed": 1,
        "estimated": 0,
        "unknown": 2,
    }
    assert literature["total"] == literature["untested"] == 1
    assert not literature["misses"]
    _practice(db, NOW + 2 * DAY, "independent", "active")
    latest = learning.summary(db, NOW + 2 * DAY)
    assert latest["report"]["needs_help"] == 0
    assert latest["domains"][0]["estimated"] == 1
    assert latest["domains"][0]["unknown"] == 1
    page = learning.summary(db, NOW + 2 * DAY, limit=1, domain="Geometry")
    assert page["next_offset"] == 1
    page2 = learning.summary(db, NOW + 2 * DAY, limit=1, domain="Geometry", offset=1)
    assert page2["next_offset"] is None
    assert page["items"][0]["knowledge_id"] != page2["items"][0]["knowledge_id"]
    _fails("review_range", learning.summary, db, NOW, start=NOW, stop=NOW)


def test_reasking_and_marking_forgotten_only_adds_observed_events(db):
    _add(db)
    _add(db, "other", at=NOW - 500)
    db.execute(
        """INSERT INTO parts (id, message_id, question, knowledge_id, version_id)
           VALUES ('more','v-other-user','How can the edges be told apart?', 'k', 'v-k')"""
    )
    db.execute(
        """INSERT INTO matches (id,current_id,previous_id,relation,reason,decision,decided_at)
           VALUES ('m','v-other-user','v-k-user','related','related','forgot',?)""",
        (NOW - 300,),
    )
    details = learning.timeline(db, "k", NOW)
    assert [event["kind"] for event in details["events"]] == ["asked", "asked_again", "forgot"]
    assert details["graded_days"] == 0 and details["probability"] is None
    repeated = learning.summary(db, NOW, repeated_only=True)
    assert [item["knowledge_id"] for item in repeated["items"]] == ["k"]
    assert repeated["items"][0]["ask_count"] == 2
    assert not repeated["report"]["practiced"]
    assert learning.daily(db, NOW, limit=1)[0]["reason"] == "forgot"


def test_access_and_dates_apply_on_every_request(db):
    _add(db, "pending")
    _add(db, "confirmed", status="confirmed")
    _add(db, "off", preference="reference")
    _add(db, "temporary", preference="once")
    assert not learning.daily(db, NOW, minutes=0)
    assert not learning.daily(db, NOW, limit=0)
    (confirmed,) = learning.daily(db, NOW, confirmed_only=True)
    assert confirmed["knowledge_id"] == "confirmed"
    pending = next(r for r in learning.daily(db, NOW) if not r["verified"])
    _fails("review_stale", learning.act, db, pending["id"], "hint", NOW, confirmed_only=True)
    _fails("review_stale", learning.act, db, pending["id"], "miss", NOW + 120)
    _fails("review_action", learning.act, db, pending["id"], "guess", NOW)
    assert _count(db, "review_changes") == 0


def test_parallel_readers_claim_and_grade_one_shared_record(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing

    path = tmp_path / "synthetic.sqlite"
    with closing(_database(path)) as setup:
        _add(setup)

    def transaction(callback):
        with closing(sqlite3.connect(path, isolation_level=None)) as conn:
            register_functions(conn)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                return callback(conn)

    with ThreadPoolExecutor(max_workers=6) as pool:
        claims = list(pool.map(lambda _: transaction(lambda c: learning.claim(c, NOW)), range(6)))
        assert sum(bool(rows) for rows in claims) == 1
        rid = next(rows[0]["id"] for rows in claims if rows)
        grades = list(
            pool.map(lambda _: transaction(lambda c: learning.act(c, rid, "miss", NOW + 1)), range(6))
        )
        assert {r["version"] for r in grades} == {1}
    assert transaction(lambda c: _count(c, "review_changes")) == 1
    assert transaction(lambda c: _count(c, "review_notices")) == 1


def test_another_device_cannot_confirm_delivery_even_with_identical_grants(db):
    _add(db)
    (item,) = learning.claim(db, NOW, scope_ids=["collection"], recipient="reader-a")
    assert item["scope_id"] == "collection"
    assert not learning.delivered(db, day(NOW), NOW + 1, recipient="reader-b")
    assert not learning.delivered(db, day(NOW), NOW + 1)
    assert learning.delivery(db, day(NOW)) == {
        "channel": "codex",
        "day": day(NOW),
        "claimed_at": NOW,
        "delivered_at": None,
    }
    assert learning.delivered(db, day(NOW), NOW + 2, recipient="reader-a")
    assert learning.delivery(db, day(NOW))["delivered_at"] == NOW + 2


def test_manual_variant_does_not_modify_daily_prompt_or_add_another_notification(db):
    _add(db)
    (offered,) = learning.daily(db, NOW)
    other = learning.practice(db, "k", NOW, kind="transfer")
    assert offered["id"] != other["id"]
    assert other["kind"] == "transfer"
    assert learning.daily(db, NOW) == [offered]
    assert learning.claim(db, NOW)[0]["id"] == offered["id"]
    assert not learning.claim(db, NOW + 1)
    learning.act(db, other["id"], "independent", NOW + 1)
    learning.act(db, offered["id"], "independent", NOW + 2)
    assert learning.timeline(db, "k", NOW + 2)["graded_days"] == 1


def test_early_mark_for_review_only_changes_recommendation(db):
    _add(db)
    prior = _practice(db, NOW - DAY, "independent")
    assert prior["due"] > NOW
    _add(db, "related", preference="reference", at=NOW - 2)
    db.execute(
        """INSERT INTO matches (id,current_id,previous_id,relation,reason,decision,decided_at)
           VALUES ('related','v-related-user','v-k-user','related','similar','forgot',?)""",
        (NOW - 1,),
    )
    (recommendation,) = learning.daily(db, NOW)
    assert recommendation["reason"] == "forgot"
    assert learning.summary(db, NOW)["report"]["attempts"] == 1
    learning.act(db, recommendation["id"], "independent", NOW)
    assert learning.daily(db, NOW + DAY) == []


def test_materially_changed_content_after_an_offer_cannot_gain_a_grade(db):
    _add(db)
    (item,) = learning.daily(db, NOW)
    db.execute("UPDATE versions SET conditions = 'Another condition.'")
    _fails("review_stale", learning.act, db, item["id"], "independent", NOW)
    assert not learning.timeline(db, "k", NOW)["reviews"]
    assert not _count(db, "review_changes")


def test_support_cannot_be_borrowed_from_an_unrelated_turn(db):
    _add(db, "original")
    _add(db, "neighbor")
    db.execute(
        """INSERT INTO evidence(version_id,revision_id,start,end,usage)
           VALUES ('v-original','v-neighbor-r-assistant',0,1,'support')"""
    )
    assert not val(db, "SELECT eligible FROM active_versions WHERE knowledge_id='original'")
    assert val(db, "SELECT eligible FROM active_versions WHERE knowledge_id='neighbor'")
    assert not val(db, "SELECT 1 FROM delivery_versions WHERE knowledge_id='original'")
    assert [item["knowledge_id"] for item in learning.daily(db, NOW)] == ["neighbor"]


def test_excluding_ancillary_evidence_hides_affected_practice_and_preserves_others(db):
    _add(db, "original")
    _add(db, "supporting")
    _add(db, "separate")
    db.execute(
        """INSERT INTO evidence(version_id,revision_id,start,end,usage)
           VALUES ('v-original','v-supporting-r-assistant',0,1,'context')"""
    )
    old = _practice(db, NOW, "independent", "original")
    _practice(db, NOW, "independent", "separate")
    db.execute(
        """INSERT INTO exclusions(id,scope_id,thread_id) VALUES ('x','collection','thread-supporting')"""
    )
    _fails("review_unavailable", learning.act, db, old["id"], "miss", NOW + 1)
    _fails("review_unavailable", learning.timeline, db, "original", NOW + 1)
    summary = learning.summary(db, NOW + 1)
    assert summary["report"]["attempts"] == 1
    assert [item["knowledge_id"] for item in summary["items"]] == ["separate"]


def test_daily_plan_keeps_its_order_and_replaces_only_unavailable_slots(db):
    for key in ("a", "b", "c", "d"):
        _add(db, key)
    a, b, c = learning.daily(db, NOW)
    learning.act(db, c["id"], "miss", NOW + 1)
    assert [q["id"] for q in learning.daily(db, NOW + 2)] == [a["id"], b["id"], c["id"]]
    assert [q["id"] for q in learning.daily(db, NOW + 3, limit=1)] == [c["id"]]
    db.execute("UPDATE versions SET status='conflict' WHERE id=?", (a["version_id"],))
    visible = learning.daily(db, NOW + 4)
    assert [q["knowledge_id"] for q in visible] == ["b", "c", "d"]
    assert visible[1]["grade"] == "miss"
    assert learning.daily(db, NOW + 5) == visible
    _fails("review_stale", learning.act, db, a["id"], "miss", NOW + 5)


def test_original_source_time_is_not_replaced_by_latest_contact(db):
    _add(db, at=NOW - 20 * DAY)
    _practice(db, NOW, "miss")
    (due,) = learning.daily(db, NOW + DAY)
    assert due["source_at"] == NOW - 20 * DAY
    assert due["last_at"] == NOW


def test_legacy_locations_stay_private_without_changing_attempt_or_message_identity(db):
    from shiwen.learning.exercise import fingerprint

    _add(db)
    thread = "thread@example.invalid"
    message = "message@example.invalid"
    db.execute("UPDATE messages SET thread_id=?", (thread,))
    db.execute("UPDATE messages SET external_id=? WHERE role='user'", (message,))
    db.execute("UPDATE messages SET parent_id=? WHERE role='assistant'", (message,))
    [offered] = learning.daily(db, NOW)
    [claimed] = learning.claim(db, NOW, scope_ids=["collection"])
    assert claimed["id"] == offered["id"]
    marked = learning.act(db, claimed["id"], "miss", NOW + 1, scope_ids=["collection"])
    timeline = learning.timeline(db, "k", NOW + 2)
    [review] = timeline["reviews"]
    [active] = db.execute("SELECT * FROM active_versions").fetchall()
    assert active["message_id"] == message and active["thread_id"] == thread
    assert db.execute("SELECT fingerprint FROM review_attempts").fetchone()[0] == fingerprint(active)
    for row in offered, claimed, marked, review:
        assert thread not in str(row) and message not in str(row)
        assert row["id"] == offered["id"]
    [asked] = [e for e in timeline["events"] if e["kind"] == "asked"]
    assert asked["message_id"] == "v-k-user"
    [detail] = learning.details(db, NOW + 2, metric="questions", start=NOW - DAY, stop=NOW + 3)["items"]
    assert detail["message_id"] == asked["message_id"]


def test_disjoint_settings_have_distinct_immutable_prompts(db):
    _add(db, "one")
    _add(db, "two", answer="A marker separates the two edges.")
    db.executemany(
        "UPDATE versions SET scope = ? WHERE id = ?",
        [("production|linux", "v-one"), ("test|linux", "v-two")],
    )
    left = learning.practice(db, "one", NOW, locale="en")
    right = learning.practice(db, "two", NOW, locale="zh-CN")
    assert left["prompt"].startswith("Production · Linux")
    assert right["prompt"].startswith("测试环境 · Linux")
    assert left["answer"] is None and right["answer"] is None
    assert learning.practice(db, "one", NOW, locale="zh-CN") == left
    db.execute("UPDATE versions SET scope='test' WHERE id='v-one'")
    _fails("review_stale", learning.act, db, left["id"], "independent", NOW)
    assert _count(db, "review_changes") == 0


def test_setting_is_omitted_if_unknown_and_cannot_expose_answer(db):
    _add(db, "one")
    _add(db, "two", answer="Production.")
    db.execute("UPDATE versions SET scope='unspecified' WHERE id='v-one'")
    db.execute("UPDATE versions SET scope='production' WHERE id='v-two'")
    [item] = learning.daily(db, NOW)
    assert item["prompt"] == "What separates these two edges?"
    _fails("review_unavailable", learning.practice, db, "two", NOW)


def test_changed_version_does_not_reopen_an_already_spent_daily_slot(db):
    _add(db, "alpha")
    _add(db, "beta")
    [issued] = learning.daily(db, NOW, limit=1)
    learning.act(db, issued["id"], "independent", NOW)
    db.execute("UPDATE versions SET status='conflict' WHERE id=?", (issued["version_id"],))
    assert not learning.daily(db, NOW, limit=1)
    [other] = learning.daily(db, NOW, limit=2)
    assert other["knowledge_id"] != issued["knowledge_id"]
    assert _count(db, "review_attempts") == 2
    assert _count(db, "review_changes") == 1


def test_outcomes_separate_same_day_practice_and_predicted_samples(db):
    _add(db)
    _practice(db, NOW, "independent")
    _practice(db, NOW + 20, "miss")
    _practice(db, NOW + 120, "assisted")
    _practice(db, NOW + DAY + 120, "independent", kind="apply")
    report = learning.summary(db, NOW + 2 * DAY)["report"]
    assert report["days"] == 3
    assert not report["calibration"]
    outcomes = {(o["kind"], o["same_day"]): o for o in report["outcomes"]}
    assert outcomes["recall", False]["samples"] == 2
    assert outcomes["recall", False]["observed"] == 0.5
    assert outcomes["recall", False]["assisted"] == 1
    assert outcomes["recall", True]["samples"] == outcomes["recall", True]["miss"] == 1
    assert outcomes["apply", False]["observed"] == 1
    later = NOW + 4 * DAY
    reviewed = _practice(db, later, "independent")
    hinted = learning.practice(db, "k", later + 10)
    learning.act(db, hinted["id"], "hint", later + 12)
    learning.act(db, hinted["id"], "assisted", later + 14)
    report = learning.summary(db, later + 15)["report"]
    assert sum(o["samples"] for o in report["outcomes"]) == report["attempts"] == 6
    first, retry = report["calibration"]
    assert first["expected"] == reviewed["predicted"]
    assert first["observed"] == 1 and not first["same_day"] and not first["hinted"]
    assert retry["same_day"] and retry["hinted"] and retry["samples"] == 1
    assert retry["observed"] == retry["independent"] == 0
    learning.act(db, reviewed["id"], "miss", later + 20, confirm=True, version=1)
    changed = learning.summary(db, later + 21)["report"]
    assert changed["attempts"] == 6
    corrected = changed["calibration"][0]
    assert corrected["expected"] == first["expected"] and corrected["observed"] == 0
    assert changed["calibration"][1] == retry
    for group in changed["outcomes"] + changed["calibration"]:
        sample = {field: group[field] for field in ("kind", "hinted", "same_day")}
        if "model" in group:
            sample.update(model=group["model"], bucket=round(group["lower"] * 10))
        page = learning.details(
            db, later + 21, start=NOW, stop=later + 22, metric="attempts", sample=sample
        )
        assert len(page["items"]) == page["total"] == group["samples"]
        assert sum(entry["grade"] == "independent" for entry in page["items"]) == group["independent"]
        for entry in page["items"]:
            assert all(entry[field] == group[field] for field in ("kind", "hinted", "same_day"))
            if "model" in group:
                assert entry["model"] == group["model"] and entry["predicted"] == group["expected"]
        if "model" in group and not group["hinted"]:
            [corrected] = page["items"]
            assert corrected["review_id"] == reviewed["id"] and corrected["grade"] == "miss"
            assert corrected["predicted"] == reviewed["predicted"]


def test_manual_open_before_delivery_avoids_a_second_daily_prompt_and_preserves_order(db):
    for key in ("a", "b", "c", "d"):
        _add(db, key)
        _practice(db, NOW, "assisted", key)
    later = NOW + 30 * DAY
    manual = learning.practice(db, "a", later)
    [first, second] = learning.daily(db, later + 1, limit=2)
    assert "a" not in {first["knowledge_id"], second["knowledge_id"]}
    [claimed] = learning.claim(db, later + 2, limit=1, scope_ids=["collection"], recipient="receiver")
    assert first["id"] == claimed["id"]
    assert not learning.claim(db, later + 3, limit=3, scope_ids=["collection"], recipient="receiver")
    restored = learning.daily(db, later + 4)
    assert restored[:2] == [first, second]
    assert len({r["knowledge_id"] for r in restored + [manual]}) == 4
    assert _count(db, "review_changes") == 4


def test_brief_withholds_answer_sentences_and_equivalent_times_without_hiding_unrelated_units(db):
    _add(
        db,
        question="When should the device be reset?",
        answer="Wait for thirty ticks. Allow a delay of 30 seconds.",
        conditions="Require a stable release.",
        exceptions="",
    )
    [item] = learning.daily(db, NOW)
    safe = learning.brief.safe_to_show(db, NOW)
    for text in (
        "Waiting? Allow a delay of 30 seconds!",
        "测量等待三十秒。",
        "The timer shows ０．５ minutes.",
        "What if we wait 30000 ms?",
        "Ｗａｉｔ for THIRTY ticks!",
        "REQUIRE A STABLE RELEASE.",
    ):
        assert not safe(text)
    for text in ("30 bytes", "30 hours", "30 milliseconds", "trial30s", "130 seconds", item["prompt"]):
        assert safe(text)
    learning.act(db, item["id"], "hint", NOW + 1)
    assert not learning.brief.safe_to_show(db, NOW + 1)("30 seconds")
    learning.act(db, item["id"], "reveal", NOW + 2)
    assert learning.brief.safe_to_show(db, NOW + 2)("30 seconds")


@pytest.mark.parametrize("answer", ["Set the timer to 90 seconds.", "使用一分三十秒延时。"])
def test_elapsed_time_masks_only_contiguous_totals_in_a_brief(db, answer):
    _add(db, answer=answer)
    [issued] = learning.daily(db, NOW)
    safe = learning.brief.safe_to_show(db, NOW)
    for text in (
        "90s",
        "九十秒",
        "１ 分 ３０ 秒",
        "一分三十秒",
        "1 min 30 sec",
        "1 minute 30 seconds",
        "1.5 minutes",
    ):
        assert not safe(text)
    for text in (
        "30 seconds",
        "90 bytes",
        "190 seconds",
        "90 ms",
        "study90s",
        "0.9 minutes",
        "九十天",
        "九十分钟",
        "0.09 seconds",
        "10 秒",
        "有1分钟，另附30秒等待",
    ):
        assert safe(text)
    assert learning.act(db, issued["id"], "reveal", NOW)["answer"] == answer


def test_duration_conversion_preserves_the_question_but_masks_the_result(db):
    question = "How many milliseconds are in 30 seconds?"
    _add(db, question=question, answer="30,000 milliseconds.", conditions="", exceptions="")
    [test] = learning.daily(db, NOW)
    safe = learning.brief.safe_to_show(db, NOW)
    assert safe(question) and safe(test["prompt"])
    for result in ("30,000 milliseconds", "30000 ms", "三十秒", "３００００毫秒"):
        assert not safe(result)
        assert not safe(question, result)
    for other in ("3000 milliseconds", "30000 bytes", "130000ms", "sample30000ms"):
        assert safe(other)
    learning.act(db, test["id"], "reveal", NOW + 1)
    assert learning.brief.safe_to_show(db, NOW + 1)("30,000 milliseconds")


def test_history_can_be_inspected_without_counting_it_as_current_mastery(db):
    _add(db)
    early = _practice(db, NOW, "independent")
    repeated = _practice(db, NOW + DAY, "independent")
    db.execute("UPDATE versions SET status='updated'")
    _add(db, version="replacement", status="confirmed", answer="A grove of trees.", at=NOW + 2 * DAY)
    fresh = _practice(db, NOW + 3 * DAY, "miss")
    report = learning.summary(db, NOW + 4 * DAY)["report"]
    assert report["attempts"] == report["practiced"] == 1
    assert report["repeated"] == report["improved"] == 0
    assert report["retired_attempts"] == 2
    [history] = report["retired"]
    [current] = report["groups"]
    assert history["review_ids"] == [early["id"], repeated["id"]]
    assert history["repeated"] and not current["repeated"]
    assert current["review_ids"] == [fresh["id"]]
    db.execute("UPDATE scopes SET enabled=0")
    hidden = learning.summary(db, NOW + 4 * DAY)["report"]
    assert hidden["attempts"] == hidden["retired_attempts"] == 0
    assert not hidden["outcomes"] and not hidden["retired"]


def test_a_rolled_back_correction_is_retryable_and_the_audit_is_ordered(db):
    _add(db)
    initial = _practice(db, NOW, "miss")
    second = _practice(db, NOW + DAY, "assisted")
    before = learning.timeline(db, "k", NOW + 2 * DAY)
    db.execute("SAVEPOINT mobile_edit")
    learning.act(db, initial["id"], "independent", NOW + 2 * DAY, via="codex", version=1, confirm=True)
    db.execute("ROLLBACK TO mobile_edit")
    db.execute("RELEASE mobile_edit")
    assert learning.timeline(db, "k", NOW + 2 * DAY) == before
    retry = learning.act(
        db, initial["id"], "independent", NOW + 2 * DAY, via="codex", version=1, confirm=True
    )
    assert retry == learning.act(
        db, initial["id"], "independent", NOW + 3 * DAY, version=1, confirm=True
    )
    _fails(
        "grade_conflict",
        learning.act,
        db,
        initial["id"],
        "miss",
        NOW + 3 * DAY,
        version=1,
        confirm=True,
    )
    _fails("review_stale", learning.act, db, initial["id"], "miss", NOW + DAY, version=2, confirm=True)
    history = learning.timeline(db, "k", NOW + 4 * DAY)
    first, next_review = history["reviews"]
    assert first["changes"] == [
        {"grade": "miss", "version": 1, "via": "web", "at": NOW},
        {"grade": "independent", "version": 2, "via": "codex", "at": NOW + 2 * DAY},
    ]
    assert first["answered_at"] == NOW and next_review["id"] == second["id"]
    assert len(next_review["changes"]) == 1
    learning.refresh(db, initial["version_id"])
    assert history == learning.timeline(db, "k", NOW + 4 * DAY)


def test_same_second_and_out_of_order_grades_replay_exactly(db):
    _add(db)
    offered = learning.practice(db, "k", NOW)
    extra = learning.practice(db, "k", NOW, kind="apply")
    learning.act(db, extra["id"], "miss", NOW + 30)
    learning.act(db, offered["id"], "assisted", NOW + 30)
    _practice(db, NOW + 30, "independent", kind="explain")
    state = learning.timeline(db, "k", NOW + 31)
    assert len(state["reviews"]) == 3 and state["graded_days"] == 1
    card = db.execute("SELECT * FROM review_cards").fetchone()
    learning.refresh(db, offered["version_id"])
    assert card == db.execute("SELECT * FROM review_cards").fetchone()
    assert state == learning.timeline(db, "k", NOW + 31)


def test_clock_rollback_cannot_borrow_future_dates_or_backdate_a_grade(db):
    _add(db)
    _practice(db, NOW, "miss")
    _practice(db, NOW + DAY, "independent")
    future = _practice(db, NOW + 3 * DAY, "assisted")
    earlier = NOW + 2 * DAY
    history = learning.timeline(db, "k", earlier)
    assert history["graded_days"] == 2 and history["probability"] is None
    result = learning.summary(db, earlier)
    assert result["items"][0]["graded_days"] == 2
    assert result["items"][0]["probability"] is None
    assert result["domains"][0]["estimated"] == 0
    assert result["domains"][0]["unknown"] == 1
    expanded = learning.summary(db, earlier, start=NOW, stop=NOW + 4 * DAY)["report"]
    assert expanded["stop"] == earlier + 1 and expanded["attempts"] == 2
    assert future["id"] not in expanded["groups"][0]["review_ids"]
    pending = learning.practice(db, "k", earlier)
    assert pending["predicted"] is None
    assert pending["interval_seconds"] == DAY
    _fails("review_stale", learning.act, db, pending["id"], "miss", earlier - 1)
    learning.act(db, pending["id"], "independent", earlier)
    after = learning.timeline(db, "k", NOW + 4 * DAY)
    assert after["graded_days"] == 4 and after["reviews"][-1]["id"] == future["id"]
    assert after["reviews"][-1]["predicted"] is None
    learning.refresh(db, future["version_id"])
    assert learning.timeline(db, "k", NOW + 4 * DAY) == after


@pytest.mark.parametrize(
    "delta,expected", [(-1, "base"), (0, "focused"), (59, "focused"), (60, "base")]
)
def test_temporary_goal_requires_both_domain_and_scene(db, delta, expected):
    for key in ("base", "mixed", "focused"):
        _add(db, key, domain="Art" if key == "base" else "Physics", at=NOW - DAY)
    db.execute("UPDATE versions SET scene='lecture' WHERE id='v-focused'")
    goal = {
        "focus": "Physics",
        "focus_scene": "lecture",
        "focus_start": NOW,
        "focus_stop": NOW + 60,
        "limit": 1,
    }
    at = NOW + delta
    details = learning.plan(db, at, goal)
    assert details["focus_active"] == (expected == "focused")
    assert _count(db, "review_attempts") == 0
    [selected] = learning.claim(db, at, **goal)
    assert selected["knowledge_id"] == expected
    assert selected["reason"] == ("focus" if expected == "focused" else "new")
    assert learning.daily(db, at, **goal) == [selected]


def test_replacing_a_question_is_atomic_and_does_not_send_another_notice(db):
    _add(db, "first")
    _add(db, "next", at=NOW - 1)
    [first] = learning.claim(db, NOW, limit=1)
    settings = {"limit": 1}
    before = learning.plan(db, NOW, settings)
    assert before["deferred"][0]["delay"] == "budget" and before["pending"] == 1
    changed = learning.replace(db, first["id"], NOW + 1, settings)
    assert changed["replaced"] and len(changed["reviews"]) == 1
    [next_item] = changed["reviews"]
    assert next_item["knowledge_id"] == "next"
    _fails("review_stale", learning.act, db, first["id"], "miss", NOW + 2)
    assert not learning.replace(db, first["id"], NOW + 2, settings)["replaced"]
    assert not learning.replace(db, next_item["id"], NOW + 2, settings)["replaced"]
    assert not learning.claim(db, NOW + 2, limit=1)
    assert _count(db, "review_changes") == 0 and _count(db, "review_attempts") == 2
    assert learning.plan(db, NOW + 2, settings)["deferred"][0]["delay"] == "skipped"
    learning.act(db, next_item["id"], "skip", NOW + 3)
    assert learning.plan(db, NOW + 3, settings)["pending"] == 0
    learning.act(db, next_item["id"], "resume", NOW + 4)
    learning.act(db, next_item["id"], "assisted", NOW + 5)
    after = learning.plan(db, NOW + 6, settings)
    assert after["spent"] == 1 and after["pending"] == 0
    _fails("review_stale", learning.replace, db, next_item["id"], NOW + 6, settings)


def test_confirmed_prerequisite_and_reduced_budget_reuse_the_existing_prompt(db):
    _add(db, "alpha")
    _add(db, "basis")
    _add(db, "ignored", preference="reference")
    db.execute(
        "INSERT INTO relations(id,from_id,to_id,kind,reason,confirmed,hidden) VALUES('p','alpha','basis','prerequisite','Steps',1,0)"
    )
    basis, alpha = learning.daily(db, NOW)
    assert basis["knowledge_id"] == "basis" and basis["reason"] == "prerequisite"
    brief = learning.plan(db, NOW, {"limit": 1})
    assert [d["knowledge_id"] for d in brief["deferred"]] == ["alpha"]
    replacement = learning.replace(db, basis["id"], NOW + 1, {"limit": 1})
    assert replacement["reviews"] == [alpha]
    assert _count(db, "review_attempts") == 2


def test_ten_calendar_years_preserve_forecasts_and_actual_denominators(db):
    from shiwen.db import midnight

    start = midnight("2014-01-01") + 8 * 3600
    stop = midnight("2024-01-01") + 8 * 3600
    for number in range(12):
        _add(db, f"item-{number}", at=start - DAY)
    kinds = ("recall", "apply", "compare", "counterexample", "transfer", "explain")
    outcomes = ("independent", "assisted", "miss", "independent", "independent")
    ratings = {"independent": Rating.Good, "assisted": Rating.Hard, "miss": Rating.Again}
    reference = Scheduler(learning_steps=(), relearning_steps=(), enable_fuzzing=False)
    cards = {}
    graded = independent = estimated = 0
    for index, at in enumerate(range(start, stop, DAY)):
        key = f"item-{index % 12}"
        kind = kinds[(index // 12) % len(kinds)]
        offer = learning.practice(db, key, at, kind=kind)
        now = datetime.fromtimestamp(at, UTC)
        if index < 36:
            assert offer["predicted"] is None
        else:
            expected = reference.get_card_retrievability(cards[key], now)
            assert offer["predicted"] == round(expected, 6)
            estimated += 1
        result = outcomes[index % len(outcomes)]
        saved = learning.act(db, offer["id"], result, at)
        if index % 31 == 0:
            assert saved == learning.act(db, offer["id"], result, at + 1, via="codex")
        if index % 61 == 0:
            result = "miss" if result != "miss" else "independent"
            saved = learning.act(db, offer["id"], result, at + 3, version=1, confirm=True)
        prior = cards.get(key) or Card(card_id=index + 1, due=now)
        cards[key], _ = reference.review_card(prior, ratings[result], now)
        assert saved["due"] == int(cards[key].due.timestamp())
        independent += result == "independent"
        graded += 1
    report = learning.summary(db, stop, start=start, stop=stop)["report"]
    assert report["days"] == report["attempts"] == graded == 3652
    assert report["practiced"] == 12 and len(report["groups"]) == 12 * len(kinds)
    assert sum(record["samples"] for record in report["calibration"]) == estimated
    assert sum(record["independent"] for record in report["outcomes"]) == independent
    assert sum(record["samples"] for record in report["outcomes"]) == graded
    before = db.execute("SELECT * FROM review_cards ORDER BY version_id").fetchall()
    for row in before:
        learning.refresh(db, row["version_id"])
    assert before == db.execute("SELECT * FROM review_cards ORDER BY version_id").fetchall()


def test_temporary_focus_matches_either_ui_language_and_leaves_manual_names_exact(db):
    _add(db, "old", domain="Physics", at=NOW - 10 * DAY)
    _add(db, "target", domain="计算机")
    db.execute("UPDATE versions SET scene='排障' WHERE id='v-target'")
    [chosen] = learning.daily(db, NOW, limit=1, focus="computing", focus_scene="Troubleshooting")
    assert chosen["knowledge_id"] == "target" and chosen["reason"] == "focus"
    [other] = learning.daily(db, NOW + DAY, limit=1, focus="physics", focus_scene="study")
    assert other["knowledge_id"] == "old" and other["reason"] == "new"


def test_history_honors_confirmed_only_without_losing_earlier_grades(db):
    from shiwen.db import put

    _add(db)
    for index in range(3):
        _practice(db, NOW + index * DAY, "miss")
    pending = learning.practice(db, "k", NOW + 4 * DAY)
    learning.act(db, pending["id"], "reveal", NOW + 4 * DAY)
    put(db, "prefs", {"confirmed_only": True})
    results = learning.summary(db, NOW + 4 * DAY)
    assert not results["items"][0]["eligible"]
    assert results["domains"][0]["due"] == 0
    assert results["report"]["attempts"] == 3
    assert results["items"][0]["last_at"] == NOW + 2 * DAY
    assert results["items"][0]["last_asked_at"] == NOW - DAY
    history = learning.timeline(db, "k", NOW + 4 * DAY)
    assert history["reviews"][-1]["stale"] and history["reviews"][-1]["answer"] is None
    assert history["reviews"][0]["grade"] == "miss"


def test_conflict_suspends_estimates_but_keeps_the_rating_ledger(db):
    _add(db)
    for index in range(3):
        _practice(db, NOW + index * DAY, "miss")
    at = NOW + 3 * DAY
    assert learning.timeline(db, "k", at)["probability"] is not None
    db.execute("UPDATE versions SET status='conflict'")
    history = learning.timeline(db, "k", at)
    assert history["probability"] is None and history["curve"] == []
    assert len(history["reviews"]) == 3
    assert all(r["stale"] and r["changes"][0]["grade"] == "miss" for r in history["reviews"])
    results = learning.summary(db, at)
    [item] = results["items"]
    assert item["probability"] is None and item["due"] is None and not item["eligible"]
    [domain] = results["domains"]
    assert domain["estimated"] == domain["completed"] == domain["misses"] == 0
    assert domain["unknown"] == 1
    assert results["report"]["retired_attempts"] == 3
    assert not results["report"]["attempts"]
    db.execute("UPDATE versions SET status='confirmed'")
    assert learning.timeline(db, "k", at)["probability"] is not None


@pytest.mark.parametrize(
    ("previous", "following"),
    [
        ("recall", "explain"),
        ("explain", "apply"),
        ("apply", "compare"),
        ("compare", "counterexample"),
        ("counterexample", "transfer"),
    ],
)
def test_automatic_formats_wait_for_comparable_success_and_freeze_at_issue(db, previous, following):
    _add(db)
    initial = _practice(db, NOW, "independent", kind=previous)
    last = _practice(db, NOW + DAY, "independent", kind=previous)
    assert initial["format_reason"] is None and last["format_reason"] is None
    at = last["due"] + DAY
    [offered] = learning.daily(db, at, locale="zh-CN")
    assert (offered["kind"], offered["format_reason"]) == (following, "advance")
    assert offered["answer"] is None and ANSWER not in offered["prompt"]
    assert learning.claim(db, at + 1, locale="en") == [offered]
    learning.act(db, last["id"], "miss", at + 2, version=1, confirm=True)
    assert learning.daily(db, at + 3, locale="en") == [offered]
    assert _count(db, "review_cards") == 1
    assert db.execute("SELECT last_grade FROM review_cards").fetchone()[0] == "miss"
    assert _count(db, "review_changes") == 3
    manual = learning.practice(db, "k", at + 4, kind="recall")
    assert manual["id"] != offered["id"] and manual["format_reason"] is None
    assert learning.daily(db, at + 5) == [offered]


@pytest.mark.parametrize(
    ("previous", "grade", "following", "reason"),
    [
        ("apply", "assisted", "apply", "retry"),
        ("apply", "miss", "explain", "simplify"),
        ("recall", "miss", "recall", "retry"),
        ("transfer", "independent", "transfer", "consolidate"),
    ],
)
def test_automatic_formats_respond_to_difficulty_without_inventing_grades(
    db, previous, grade, following, reason
):
    _add(db)
    prior = _practice(db, NOW, grade, kind=previous)
    [offered] = learning.daily(db, prior["due"] + DAY)
    assert (offered["kind"], offered["format_reason"]) == (following, reason)
    assert _count(db, "review_changes") == 1


def test_automatic_formats_need_distinct_days_current_version_and_complete_evidence(db):
    _add(db, "same-day")
    _add(db, "missing", exceptions="")
    _add(db, "mixed")
    _add(db, "new")
    _add(db, "hinted")
    for key in ("same-day", "mixed", "new"):
        _practice(db, NOW, "independent", key)
    _practice(db, NOW + 1, "independent", "same-day")
    _practice(db, NOW + DAY, "independent", "mixed", kind="explain")
    _practice(db, NOW + DAY, "independent", "new")
    db.execute("UPDATE versions SET status='updated' WHERE id='v-new'")
    _add(db, "new", version="replacement", answer="A different mark.")
    for at in (NOW, NOW + DAY):
        _practice(db, at, "independent", "missing", kind="apply")
        hinted = learning.practice(db, "hinted", at)
        learning.act(db, hinted["id"], "hint", at)
        learning.act(db, hinted["id"], "independent", at, confirm=True)
    after_all = db.execute("SELECT max(due) FROM review_cards").fetchone()[0] + DAY
    offers = learning.daily(db, after_all, limit=5)
    assert {q["knowledge_id"]: (q["kind"], q["format_reason"]) for q in offers} == {
        "same-day": ("recall", "consolidate"),
        "mixed": ("explain", "consolidate"),
        "new": ("recall", None),
        "hinted": ("recall", "consolidate"),
        "missing": ("apply", "consolidate"),
    }


def test_ranked_candidates_are_rechecked_for_evidence_before_issue_or_preview(db):
    for key in ("incomplete", "changing", "safe", "pending"):
        _add(db, key, preference="important" if key in {"incomplete", "changing"} else "auto")
    db.execute("UPDATE revisions SET complete=0 WHERE id='v-incomplete-r-assistant'")
    db.execute("UPDATE messages SET dirty=1 WHERE id='v-changing-user'")
    assert {d["knowledge_id"] for d in learning.plan(db, NOW, {"limit": 0})["deferred"]} == {
        "safe",
        "pending",
    }
    assert not _count(db, "review_attempts")
    issued = learning.daily(db, NOW)
    assert {d["knowledge_id"] for d in issued} == {"safe", "pending"}
    assert learning.plan(db, NOW, {})["deferred"] == []
