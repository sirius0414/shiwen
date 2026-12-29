"""Explicit practice ownership must survive priority corrections, never a source withdrawal."""

from contextlib import closing
from secrets import token_urlsafe

import pytest
from fastapi.testclient import TestClient
from test_end_to_end import DAY, Session, ok, run
from test_owner_study_feedback import daily, decision, future, ledger, mark, report, task

from shiwen import backup
from shiwen.api import create_app
from shiwen.db import Database, initialize_connection


@pytest.fixture
def joined(tmp_path):
    with run(tmp_path / "flow.sqlite") as s:
        d = s.device("Desk", "sync", "review")
        alt = s.device("Standby", "review")
        k, path, mid = future(s, d, 1)
        decision(s, path, "forgot")
        s.settings(reminders=True, remind_time="00:00", limit=1)
        ctx = {"scope_id": s.sid, "session_id": "session", "revision": 1}
        [p] = ok(s.post(d, "today", claim=True, **ctx))["reviews"]
        assert p["reason"] == "forgot"
        assert ok(s.post(d, "delivered", day=p["day"], **ctx))["delivered"]
        yield s, d, alt, k, path, mid, p, ctx


def owner(s, p, action):
    return s.client.post(
        "/api/review/" + p["id"], json={"action": action, "version": p["version"], "confirm": True}
    )


def reject(s, d, p, ctx, action):
    r = s.post(d, "review", id=p["id"], version=p["version"], action=action, confirm=True, **ctx)
    assert r.status_code in (401, 403, 404, 409)
    assert not any(r.json().get(k) for k in ("answer", "current", "hint", "prompt"))


def no_device(s, d, alt, p, ctx):
    for dv in (d, alt):
        for context in [ctx, {}]:
            for action in ("hint", "reveal", "assisted"):
                reject(s, dv, p, context, action)


def manual(s, k, p):
    selected = ok(s.client.post("/api/review/practice", json={"knowledge_id": k, "kind": p["kind"]}))
    assert p["id"] == selected["id"]
    return selected


@pytest.mark.parametrize("next_intent", [None, "mute", "wrong", "not_understood", "confirm"])
def test_keep_only_open_manual_from_a_prior_notification(joined, next_intent):
    s, d, alt, k, path, _mid, p, ctx = joined
    original = ledger(s)
    selected = manual(s, k, p)
    shown = mark(s, p, "hint")
    decision(s, path, next_intent)
    assert not daily(s)
    no_device(s, d, alt, p, ctx)
    again = manual(s, k, p)
    assert again["reason"] == "manual" and again["hint_at"] == shown["hint_at"]
    assert again["prompt"] == selected["prompt"]
    assert ledger(s) == original
    decision(s, path, "forgot")
    assert not daily(s)
    assert ok(owner(s, selected, "assisted"))["grade"] == "assisted"
    no_device(s, d, alt, p, ctx)
    assert ok(owner(s, shown, "assisted"))["grade"] == "assisted"
    assert ledger(s)["grades"] == original["grades"] + 1


@pytest.mark.parametrize("interaction", ["hint", "reveal", "skip", None])
def test_cues_and_reading_are_not_manual_open(joined, interaction):
    s, d, alt, k, path, _mid, p, ctx = joined
    initial = ledger(s)
    assert daily(s)[0]["id"] == p["id"]
    if interaction:
        mark(s, p, interaction)
    decision(s, path, None)
    assert not daily(s)
    assert owner(s, p, "miss").status_code == 409
    no_device(s, d, alt, p, ctx)
    assert ledger(s) == initial
    new = task(s, k)
    assert new["id"] != p["id"] and new["reason"] == "manual"


def test_repeated_reaffirmations_never_transfer_a_receipt_or_duplicate_grades(joined):
    s, d, _alt, _k, path, _mid, p, ctx = joined
    initial = ledger(s)
    seen = [p]
    for _ in range(3):
        mark(s, seen[-1], "skip")
        decision(s, path, "confirm")
        assert not daily(s)
        decision(s, path, "forgot")
        for _ in range(2):
            ok(s.client.post(path, json={"decision": "forgot"}))
        [fresh] = daily(s)
        for stale in seen:
            assert owner(s, stale, "miss").status_code == 409
            reject(s, d, stale, {}, "reveal")
        assert fresh["id"] not in [z["id"] for z in seen]
        assert not fresh["deferred"] and fresh["reason"] == "forgot"
        assert not ok(s.post(d, "today", **ctx))["reviews"]
        assert not ok(s.post(d, "today", claim=True, **ctx))["reviews"]
        reject(s, d, fresh, ctx, "miss")
        assert not ok(s.client.get("/api/review/plan"))["deferred"]
        seen.append(fresh)
    assert ledger(s) == initial
    mark(s, fresh, "independent")
    decision(s, path, "mute")
    decision(s, path, "forgot")
    [current] = daily(s)
    assert current["id"] == fresh["id"] and current["grade"] == "independent"
    assert ledger(s)["grades"] == initial["grades"] + 1


def test_next_day_cannot_rescue_unsubmitted_manual(joined):
    s, d, alt, k, path, _mid, p, ctx = joined
    initial = ledger(s)
    q = manual(s, k, p)
    decision(s, path, None)
    s.clock[0] += DAY
    assert not daily(s) and owner(s, q, "assisted").status_code == 409
    no_device(s, d, alt, p, ctx)
    assert task(s, k)["id"] != p["id"]
    assert ledger(s) == initial


@pytest.mark.parametrize("mode", ["range", "revoke", "delete"])
def test_same_credentials_after_contraction_revocation_and_real_removal(joined, mode):
    s, d, alt, k, path, mid, p, ctx = joined
    initial = ledger(s)
    manual(s, k, p)
    decision(s, path, "not_understood")
    assert report(s, mid)["linked"]
    if mode == "delete":
        body = {"kind": "knowledge", "id": k}
        plan = ok(s.client.post("/api/removal/preview", json=body))
        assert plan["reviews"] == 4
        ok(s.client.post("/api/removal", json={**body, "token": plan["token"], "exclude": True}))
        assert owner(s, p, "independent").status_code == 404
        assert s.client.get("/api/knowledge/" + k).status_code == 404
        assert not ledger(s)["grades"] and not ledger(s)["cards"]
        with s.client.app.state.service.database.session() as db:
            assert not db.execute("SELECT 1 FROM review_manual_requests").fetchone()
    elif mode == "revoke":
        ok(s.client.patch("/api/scopes/" + s.sid, json={"enabled": False}))
        assert owner(s, p, "independent").status_code in (404, 409)
        assert not report(s, mid)["linked"] and ledger(s) == initial
        no_device(s, d, alt, p, ctx)
        ok(s.client.patch("/api/scopes/" + s.sid, json={"enabled": True}))
        s.drain()
        assert owner(s, p, "independent").status_code == 409 and ledger(s) == initial
        assert task(s, k)["id"] != p["id"]
    else:
        ok(s.client.patch("/api/scopes/" + s.sid, json={"first_at": s.clock[0] - 60}))
        assert not report(s, mid)["linked"]
        assert ok(owner(s, p, "assisted"))["grade"] == "assisted"
        assert ledger(s)["grades"] == initial["grades"] + 1
    no_device(s, d, alt, p, ctx)


@pytest.mark.parametrize("phase", ["opened", "retracted", "owner_graded", "renewed"])
def test_restoration_stops_pending_and_keeps_owner_scores_but_no_prior_handles(joined, tmp_path, phase):
    s, d, alt, k, path, _mid, p, ctx = joined
    if phase != "renewed":
        manual(s, k, p)
    if phase != "opened":
        decision(s, path, None)
    if phase == "owner_graded":
        mark(s, p, "independent")
    if phase == "renewed":
        decision(s, path, "forgot")
        assert daily(s)[0]["id"] != p["id"]
    at = s.clock[0] + 30
    state = ledger(s)
    secret = token_urlsafe(24)
    fn = tmp_path / "feedback.bak"
    with closing(s.client.app.state.service.database.connect()) as db:
        meta = backup.create_backup(db, fn, secret, now=at)
    assert "review_manual_requests" not in meta["counts"]
    dest = tmp_path / "imported.sqlite"
    target = Database(dest)
    target.initialize()
    with closing(target.connect()) as db:
        backup.restore_backup(db, fn, secret, now=at)
        assert not db.execute("SELECT 1 FROM review_manual_requests").fetchone()
        assert not db.execute(
            "SELECT 1 FROM review_attempts WHERE grade IS NULL AND invalidated_at IS NULL"
        ).fetchone()
    app = create_app(dest, worker=False, clock=lambda: at)
    with TestClient(app, headers={"X-Shiwen": "1"}) as c:
        ok(c.post("/api/setup", json={"password": token_urlsafe(24)}))
        other = Session.__new__(Session)
        other.client, other.clock, other.sid = c, [at], s.sid
        assert ledger(other) == state
        no_device(other, d, alt, p, ctx)
        ok(c.patch("/api/settings", json={"paused": False, "reminders": True, "remind_time": "00:00"}))
        enabled = ok(c.patch("/api/scopes/" + s.sid, json={"enabled": True, "paused": False}))
        other.drain()
        dev = other.device("Fresh", "review")
        newctx = ctx | {"revision": enabled["revision"]}
        no_device(other, dev, alt, p, newctx)
        if phase == "owner_graded":
            assert ok(owner(other, p, "independent"))["grade"] == "independent"
        else:
            assert owner(other, p, "independent").status_code == 409
        assert ledger(other) == state


def test_local_table_upgrade_does_not_guess_prior_openings(joined):
    s, d, alt, k, path, _mid, p, ctx = joined
    # Exercise the exact startup route of a prior local installation.
    initial = ledger(s)
    with closing(s.client.app.state.service.database.connect()) as db:
        db.execute("DROP TABLE review_manual_requests")
        initialize_connection(db)
        initialize_connection(db)
        assert not db.execute("SELECT 1 FROM review_manual_requests").fetchone()
    decision(s, path, None)
    no_device(s, d, alt, p, ctx)
    assert owner(s, p, "miss").status_code == 409 and task(s, k)["id"] != p["id"]
    assert ledger(s) == initial
