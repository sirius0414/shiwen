"""Keep voluntary learning signals separate from explicitly graded recall."""

import pytest
from test_end_to_end import DAY, messages, ok, run


def post(s, d, thread, qa):
    m = messages(thread, at=s.clock[0] - 120)
    m[0]["text"], m[1]["text"] = qa
    ok(s.post(d, "ingest", **s.batch(thread, m)))
    s.drain()
    return next(
        e for e in ok(s.client.post("/api/questions", json={}))["items"] if e["thread_id"] == thread
    )


QA = [
    ("为什么长曝光能拍到星轨？", "地球自转使固定相机中的星点沿弧线移动，长曝光记录它们的连续位置。"),
    (
        "Why does a prism separate colors?",
        "A prism bends wavelengths by different amounts because the refractive index varies with wavelength.",
    ),
]


def pair(s, d, i):
    a = post(s, d, "first", QA[i])
    s.clock[0] += DAY
    b = post(s, d, "second", QA[i])
    assert a["knowledge_ids"] == b["knowledge_ids"]
    [m] = ok(s.client.get("/api/questions/" + b["id"]))["matches"]
    return a["knowledge_ids"][0], "/api/matches/" + m["id"], b["id"]


def mark(s, task, action, confirm=False):
    return ok(
        s.client.post(
            "/api/review/" + task["id"],
            json={"version": task["version"], "action": action, "confirm": confirm},
        )
    )


def decision(s, path, choice):
    s.clock[0] += 10
    ok(s.client.post(path, json={"decision": choice}))


def ledger(s):
    with s.client.app.state.service.database.session() as db:
        return {
            "cards": [
                list(r)
                for r in db.execute(
                    "SELECT due,last_grade,graded_days,last_review_at FROM review_cards ORDER BY version_id"
                )
            ],
            "grades": db.execute(
                "SELECT count(*) FROM review_attempts WHERE grade IS NOT NULL"
            ).fetchone()[0],
            "corrections": db.execute("SELECT count(*) FROM review_changes").fetchone()[0],
        }


def report(s, mid=None, since=None):
    param = {} if since is None else {"start": since}
    a, b = (
        ok(s.client.get("/api/review/insights", params={**param, "locale": lang}))
        for lang in ("en", "zh-CN")
    )
    assert a["difficulty_count"] == b["difficulty_count"]
    assert a["period"]["questions"] == b["period"]["questions"]
    assert (a["next"] or {}).get("reason") == (b["next"] or {}).get("reason")
    page = ok(
        s.client.post(
            "/api/review/details",
            json={"start": a["period"]["start"], "stop": a["period"]["stop"], "metric": "difficulties"},
        )
    )
    assert page["total"] == a["difficulty_count"]
    return {
        "questions": a["period"]["questions"],
        "attempts": a["period"]["attempts"],
        "days": a["period"]["days"],
        "difficulties": a["difficulty_count"],
        "next": (a["next"] or {}).get("reason"),
        "linked": any(x["message_id"] == mid and x["declared"] for x in page["items"]),
        "open_question": bool(a["open_question"]),
        "difficult_at": next((x["at"] for x in page["items"] if x["declared"]), None),
    }


def future(s, d, i):
    k, path, mid = pair(s, d, i)
    for _x in range(3):
        p = ok(s.client.post("/api/review/practice", json={"knowledge_id": k}))
        mark(s, p, "independent")
        s.clock[0] += DAY
    assert not ok(s.client.get("/api/today"))["reviews"]
    assert ledger(s)["cards"][0][0] > s.clock[0] + 4 * DAY
    return k, path, mid


@pytest.fixture(params=[0, 1], ids=["zh", "en"])
def case(request, tmp_path):
    with run(tmp_path / "check.sqlite") as s:
        yield s, s.device("checking", "review", "sync"), request.param


def daily(s):
    return ok(s.client.get("/api/today"))["reviews"]


def task(s, k):
    return ok(s.client.post("/api/review/practice", json={"knowledge_id": k}))


@pytest.mark.parametrize("new", ["mute", "confirm", "not_understood", None])
def test_due_uses_same_pending_question(case, new):
    s, d, i = case
    k, path, _ = pair(s, d, i)
    mark(s, task(s, k), "independent")
    original = ledger(s)
    s.clock[0] = original["cards"][0][0] + 1
    decision(s, path, "forgot")
    [old] = daily(s)
    assert old["reason"] == "forgot"
    mark(s, old, "hint")
    decision(s, path, new)
    [current] = daily(s)
    assert current["id"] == old["id"] and current["reason"] == "due" and current["hint_at"] is not None
    assert ledger(s) == original and old["prompt"] == current["prompt"]
    assert mark(s, current, "assisted")["grade"] == "assisted"
    assert ledger(s)["grades"] == 2


def test_manual_only_not_removed(case):
    s, d, i = case
    k, path, _ = future(s, d, i)
    manual = task(s, k)
    state = ledger(s)
    decision(s, path, "forgot")
    decision(s, path, "mute")
    assert not daily(s) and task(s, k)["id"] == manual["id"] and ledger(s) == state
    assert mark(s, manual, "miss")["grade"] == "miss"


def test_two_independent_requests(case):
    s, d, i = case
    k, path, _mid = future(s, d, i)
    third = post(s, d, "third", QA[i])
    assert third["knowledge_ids"] == [k]
    [last] = ok(s.client.get("/api/questions/" + third["id"]))["matches"]
    other = "/api/matches/" + last["id"]
    assert path != other
    initial = ledger(s)
    decision(s, path, "forgot")
    decision(s, other, "forgot")
    [task0] = daily(s)
    decision(s, path, "confirm")
    [task1] = daily(s)
    assert task0["id"] == task1["id"] and task1["reason"] == "forgot"
    decision(s, other, None)
    assert not daily(s) and ledger(s) == initial


def test_replacement_budget_never_inherits_claim(case):
    s, d, i = case
    k, path, _mid = future(s, d, i)
    s.settings(reminders=True, remind_time="00:00", limit=1)
    other = post(s, d, "new", QA[1 - i])
    alt = other["knowledge_ids"][0]
    assert alt != k
    decision(s, path, "forgot")
    ctx = {"scope_id": s.sid, "session_id": "topic", "revision": 1}
    [before] = ok(s.post(d, "today", claim=True, **ctx))["reviews"]
    assert before["knowledge_id"] == k and before["reason"] == "forgot"
    decision(s, path, None)
    [after] = daily(s)
    assert after["knowledge_id"] == alt
    assert not ok(s.post(d, "today", **ctx))["reviews"]
    assert not ok(s.post(d, "today", claim=True, **ctx))["reviews"]
    assert s.post(d, "review", **ctx, id=before["id"], action="miss", version=0).status_code == 409
    assert s.post(d, "review", **ctx, id=after["id"], action="miss", version=0).status_code == 403
    assert ledger(s)["grades"] == 3


def test_never_graded_and_skipped(case):
    s, d, i = case
    k, path, _ = pair(s, d, i)
    decision(s, path, "forgot")
    [before] = daily(s)
    assert before["reason"] == "forgot"
    mark(s, before, "skip")
    decision(s, path, None)
    assert not daily(s)
    assert not ok(s.client.get("/api/review/plan"))["deferred"]
    assert not ledger(s)["grades"]
    manual = task(s, k)
    assert manual["id"] != before["id"] and manual["reason"] == "manual"


def test_manual_correction_and_undo(case):
    s, d, i = case
    _k, path, mid = pair(s, d, i)
    decision(s, path, "not_understood")
    when = s.clock[0]
    s.clock[0] += 1
    decision(s, path, "not_understood")
    r = report(s, mid)
    assert r["difficult_at"] == when and r["next"] == "declared"
    view = ok(s.client.get("/api/review/insights"))
    [e] = view["difficulties"]
    assert e["feedback_id"] == path.split("/")[-1] and not e["review_ids"]
    decision(s, path, "confirm")
    assert not report(s, mid)["difficulties"] and not report(s, mid)["next"]
    decision(s, path, None)
    assert report(s, mid)["next"] == "check"
    assert not ledger(s)["grades"]


def test_historical_only_decision(case):
    s, d, i = case
    k, path, mid = pair(s, d, i)
    s.clock[0] += 8 * DAY
    start = s.clock[0]
    decision(s, path, "not_understood")
    r = report(s, mid, start)
    assert r["next"] == "declared" and r["difficult_at"] == s.clock[0]
    assert not any(r[key] for key in ("attempts", "questions", "days"))
    iv = ok(s.client.get("/api/review/insights", params={"start": start}))
    assert not iv["period"]["topics"] and not iv["period"]["verified"]
    assert not iv["period"]["practiced"] and not iv["period"]["practice_days"]
    # A later active grade may supersede this advice, not the earlier record.
    s.clock[0] += DAY
    mark(s, task(s, k), "independent")
    assert not report(s, mid)["difficulties"]
    historical = ok(s.client.get("/api/review/insights", params={"start": start, "stop": start + 100}))
    assert historical["difficulty_count"] == 1 and not historical["period"]["attempts"]


def test_hide_private_and_closed_difficulty(case):
    s, d, i = case
    _k, path, mid = pair(s, d, i)
    decision(s, path, "not_understood")
    assert report(s, mid)["linked"]
    assert s.client.patch("/api/scopes/" + s.sid, json={"enabled": False}).is_success
    assert not report(s, mid)["linked"]
    assert s.client.post(path, json={"decision": "mute"}).status_code == 404


def test_explicit_difficulty_precedes_previous_grade_and_respects_user_preferences(case):
    s, d, i = case
    k, path, mid = future(s, d, i)
    decision(s, path, "not_understood")
    assert report(s, mid)["linked"] and not daily(s)
    latest = ok(s.client.get("/api/knowledge/" + k))
    state = ledger(s)
    ok(
        s.client.patch(
            "/api/knowledge/" + k, json={"version_id": latest["version_id"], "preference": "reference"}
        )
    )
    value = report(s, mid)
    assert value["difficulties"] == 1 and not value["next"] and not daily(s)
    assert ledger(s) == state


def test_independent_evidence_not_deleted_by_mute(case):
    s, d, i = case
    k, path, mid = pair(s, d, i)
    for _n in range(2):
        mark(s, task(s, k), "assisted")
        s.clock[0] += DAY
    state = ledger(s)
    decision(s, path, "mute")
    assert ledger(s) == state
    assert report(s, mid)["next"] == "help" and report(s, mid)["difficulties"] == 1


@pytest.mark.parametrize("intent", ["forgot", "not_understood"])
def test_version_change_does_not_borrow_a_past_intention(case, intent):
    s, d, i = case
    k, path, mid = future(s, d, i)
    before = ledger(s)
    decision(s, path, intent)
    s.clock[0] += 2
    record = ok(s.client.get("/api/knowledge/" + k))
    edited = ok(
        s.client.patch(
            "/api/knowledge/" + k,
            json={"version_id": record["version_id"], "conditions": "Only for this experiment."},
        )
    )
    assert edited["version_id"] != record["version_id"]
    assert not report(s, mid)["difficulties"]
    assert all(p["reason"] != "forgot" for p in daily(s)) and ledger(s) == before


def test_no_unasked_check_after_mute_and_later_duplicate(case):
    s, d, i = case
    k, path, mid = pair(s, d, i)
    decision(s, path, "mute")
    assert not report(s, mid)["next"]
    s.clock[0] += DAY
    extra = post(s, d, "another", QA[i])
    assert extra["knowledge_ids"] == [k]
    assert not report(s, mid)["next"]
    decision(s, path, None)
    assert report(s, mid)["next"] == "check"


def test_no_explicit_uncertainty_for_excluded_range(case):
    s, d, i = case
    _k, path, mid = pair(s, d, i)
    decision(s, path, "not_understood")
    assert report(s, mid)["difficulties"] == 1
    ok(s.client.patch("/api/scopes/" + s.sid, json={"first_at": s.clock[0] - DAY + 500}))
    assert not report(s, mid)["difficulties"]


@pytest.mark.parametrize("intent", ["forgot", "not_understood"])
def test_do_not_assume_order_between_prior_version_and_decision_in_same_second(case, intent):
    s, d, i = case
    k, path, mid = future(s, d, i)
    before = ledger(s)
    decision(s, path, intent)
    record = ok(s.client.get("/api/knowledge/" + k))
    changed = ok(
        s.client.patch(
            "/api/knowledge/" + k,
            json={"version_id": record["version_id"], "conditions": "Only with a fixed base."},
        )
    )
    assert changed["version_id"] != record["version_id"]
    assert not report(s, mid)["difficulties"]
    assert all(p["reason"] != "forgot" for p in daily(s))
    assert ledger(s) == before
    decision(s, path, None)
    decision(s, path, intent)
    assert report(s, mid)["linked"] == (intent == "not_understood")


def test_reflection_and_manual_progress_are_not_grades(case):
    s, d, i = case
    k, path, mid = pair(s, d, i)
    decision(s, path, "not_understood")
    p = task(s, k)
    before = ledger(s)
    labels = [
        ["这个回答有帮助。", "我已经理解了。", "还是不太懂。"],
        ["This is helpful.", "I understand now.", "I am still confused."],
    ][i]
    for label in labels:
        reflect = ok(s.client.post("/api/review/" + p["id"] + "/reflect", json={"text": label}))
        assert reflect["review"]["hint_at"] is not None and reflect["review"]["grade"] is None
        assert ledger(s) == before
        assert report(s, mid)["linked"]
    s.clock[0] += 1
    first = mark(s, p, "independent", True)
    assert not report(s, mid)["difficulties"]
    state = ledger(s)
    assert state["grades"] == 1
    now = mark(s, first, "miss", True)
    assert report(s, mid)["linked"] and ledger(s)["grades"] == 1
    assert ledger(s)["cards"][0][1] == "miss"
    mark(s, now, "independent", True)
    assert not report(s, mid)["difficulties"]
    after = ledger(s)
    assert after["cards"] == state["cards"] and after["grades"] == 1
    assert after["corrections"] == state["corrections"] + 2


def test_reissue_in_same_second_does_not_block_original_confirmation(case):
    s, d, i = case
    k, path, mid = pair(s, d, i)
    ok(s.client.post(path, json={"decision": "not_understood"}))
    assert report(s, mid)["linked"] and ledger(s)["grades"] == 0
    ok(s.client.post(path, json={"decision": "forgot"}))
    [question] = daily(s)
    assert question["reason"] == "forgot" and question["knowledge_id"] == k


@pytest.mark.parametrize("reason", ["confirm", "not_understood", "wrong", "mute", None])
def test_withdrawal_preserves_performance_but_revokes_only_the_pending_offer(case, reason):
    s, d, i = case
    k, path, _mid = future(s, d, i)
    original = ledger(s)
    decision(s, path, "forgot")
    s.settings(reminders=True, remind_time="00:00")
    route = {"scope_id": s.sid, "session_id": "intent", "revision": 1}
    [p] = ok(s.post(d, "today", claim=True, **route))["reviews"]
    assert p["reason"] == "forgot"
    [web] = daily(s)
    assert p["id"] == web["id"]
    decision(s, path, reason)
    assert not daily(s) and not ok(s.post(d, "today", **route))["reviews"]
    assert not ok(s.client.get("/api/review/plan"))["pending"]
    assert (
        s.post(d, "review", **route, id=p["id"], version=p["version"], action="miss").status_code == 409
    )
    assert (
        s.client.post(
            "/api/review/" + p["id"], json={"action": "reveal", "version": p["version"]}
        ).status_code
        == 409
    )
    assert task(s, k)["id"] != p["id"] and ledger(s) == original


def test_graded_early_answer_survives_correction(case):
    s, d, i = case
    _k, path, _ = future(s, d, i)
    decision(s, path, "forgot")
    [p] = daily(s)
    mark(s, p, "assisted")
    state = ledger(s)
    decision(s, path, "confirm")
    [q] = daily(s)
    assert q["id"] == p["id"] and q["grade"] == "assisted"
    assert ledger(s) == state and state["grades"] == 4
