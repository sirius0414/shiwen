"""Exercise independent side and main authorization on reads and writes."""

from __future__ import annotations

from secrets import token_urlsafe

import pytest
from fastapi.testclient import TestClient

from shiwen import devices, ingest
from shiwen.api import create_app
from shiwen.contracts import Batch, ScopePatch
from shiwen.db import Problem, day, midnight, val

START = midnight("2026-04-02")
NOW = START + 25 * 86400


def ok(response):
    assert response.is_success, response.json()
    return response.json()


class Reader:
    def __init__(self, client):
        self.client = client
        self.storage = client.app.state.service.database
        ok(client.post("/api/setup", json={"password": token_urlsafe(24)}))
        self.main = self.grant("codex", START + 10)
        self.side = self.grant("side", START)
        self.other = self.grant("codex", START, project="Polar")
        self.headers = self.pair(self.main, self.side, self.other)

    def grant(self, kind, start, project="Optics"):
        return ok(
            self.client.post(
                "/api/scopes",
                json={
                    "kind": kind,
                    "project": project,
                    "first_at": start,
                    "account": "Guest",
                    "workspace": "Dawn",
                    "label": kind,
                    "personal": True,
                    "retention": "body",
                },
            )
        )["id"]

    def pair(self, *grants):
        invite = ok(
            self.client.post(
                "/api/devices",
                json={"label": "Notebook", "permissions": ["sync"], "scope_ids": list(grants)},
            )
        )
        auth = ok(self.client.post("/api/device/pair", json={"code": invite["code"]}))
        return {"Authorization": "Bearer " + auth["token"]}

    def call(self, path, payload, *, headers=None):
        return self.client.post("/api/device/" + path, json=payload, headers=headers or self.headers)

    def plan(self, headers=None):
        result = ok(
            self.call("plan", {}, headers=(headers or self.headers) | {"X-Shiwen-Metadata": "1"})
        )
        return next(scope for scope in result["scopes"] if scope["id"] == self.side)

    def batch(self, **changes):
        return {
            "batch_id": "cold",
            "scope_id": self.side,
            "revision": 1,
            "parent": {"scope_id": self.main, "revision": 1},
            "start": START + 10,
            "stop": NOW,
            "status": "success",
            "messages": [
                {
                    "thread_id": "side-one",
                    "message_id": "q",
                    "personal": True,
                    "role": "user",
                    "text": "Why do lenses focus light?",
                    "sent_at": START + 200,
                }
            ],
            **changes,
        }


@pytest.fixture
def library(tmp_path):
    clock = [NOW]
    app = create_app(tmp_path / "reader.db", worker=False, clock=lambda: clock[0])
    with TestClient(app, headers={"X-Shiwen": "1"}) as client:
        yield Reader(client), clock


def test_effective_date_and_no_parent_do_not_offer_wider_scans(library):
    r, _ = library
    forbidden = r.pair(r.side, r.other)
    missing = r.plan(forbidden)
    assert missing["paused"] and missing["windows"] == []
    permitted = r.plan()
    assert permitted["first_at"] == START + 10
    assert permitted["windows"] == [{"start": START + 10, "stop": NOW}]
    assert r.call("ingest", r.batch(), headers=forbidden).status_code == 403
    assert r.call("ingest", r.batch(start=START + 9)).status_code == 400
    assert ok(r.call("ingest", r.batch()))["accepted"] == 1
    path = f"/api/scopes/{r.side}/backfill"
    assert ok(r.client.post(path, json={"day": day(START)}))["queued"]
    work = r.plan()["windows"][0]
    assert len(work.pop("request_id")) == 32
    assert work == {"start": START + 10, "stop": START + 86400}
    ok(r.client.patch("/api/scopes/" + r.main, json={"first_at": START + 2 * 86400}))
    assert r.plan()["first_at"] == START + 2 * 86400
    assert r.client.post(path, json={"day": day(START)}).status_code == 400
    with r.storage.session() as db:
        assert val(db, "SELECT count(*) FROM messages") == 1
        assert val(db, "SELECT count(*) FROM backfills") == 0
        assert val(db, "SELECT count(*) FROM history_sweeps") == 0
        assert val(db, "SELECT parent_revision FROM side_receipts") == 1


def test_joint_authorization_is_read_only_and_checked_again_after_preview(library):
    r, clock = library
    clock[0] += 120
    item = r.batch()
    check = {key: item[key] for key in ("scope_id", "revision", "parent")}
    valid = {"start": START + 10, "stop": NOW}
    assert ok(r.call("verify", {**check, "window": valid})) == {"enabled": True}
    for wrong in ({"start": START + 9, "stop": NOW}, {"start": NOW, "stop": NOW + 500}):
        assert r.call("verify", {**check, "window": wrong}).json()["code"] == "invalid_window"
    for parent in (None, {"scope_id": r.other, "revision": 1}, {"scope_id": r.side, "revision": 1}):
        assert r.call("verify", {**check, "parent": parent}).status_code == 403
        assert r.call("ingest", {**item, "parent": parent}).status_code == 403
    assert r.call("ingest", r.batch(parent=None, messages=[])).status_code == 403
    assert r.call("ingest", r.batch(scope_id=r.main)).status_code == 403
    with r.storage.session() as db:
        assert val(db, "SELECT max(last_seen) FROM devices") == NOW
        assert val(db, "SELECT count(*) FROM receipts") == 0
    ok(r.client.patch("/api/scopes/" + r.main, json={"paused": True}))
    assert r.call("verify", check).json()["code"] == "grant_changed"
    assert r.call("ingest", item).json()["code"] == "grant_changed"
    assert not r.plan()["windows"]


def test_old_unbound_side_check_never_authorizes_or_disposes_of_a_live_pending_batch(library):
    r, _ = library
    legacy = {"scope_id": r.side, "revision": 1, "background": False}
    assert r.call("verify", legacy).status_code == 428
    assert r.call("verify", legacy, headers=r.pair(r.side)).status_code == 403
    assert r.call("ingest", r.batch(parent=None)).status_code == 403
    assert r.call("verify", {**legacy, "parent": {"scope_id": r.main, "revision": 1}}).is_success
    ok(r.client.patch("/api/scopes/" + r.main, json={"enabled": False}))
    assert r.call("verify", legacy).status_code == 403
    with r.storage.session() as db:
        assert val(db, "SELECT count(*) FROM receipts") == 0


@pytest.mark.parametrize("change", ["disabled", "updated", "excluded"])
def test_side_upload_rechecks_parent_between_preparation_and_commit(library, change):
    r, _ = library
    item = Batch.model_validate(r.batch())
    with r.storage.session() as db:
        device = devices.authorize(db, r.headers["Authorization"], NOW, permission="sync", touch=False)
        grant = ingest.preflight(db, device, item, NOW)
    prepared = ingest.prepare(item, grant)
    with r.storage.session(write=True) as db:
        if change == "excluded":
            db.execute(
                "INSERT INTO exclusions(id,scope_id,thread_id) VALUES('x',?,'side-one')", (r.main,)
            )
            assert "side-one" in ingest.preflight(db, device, item, NOW).excluded
            receipt = ingest.store(db, device, prepared, NOW)
            assert receipt["skipped"] == 1 and receipt["accepted"] == 0
        else:
            patch = ScopePatch(enabled=False) if change == "disabled" else ScopePatch(lookup=True)
            devices.patch_scope(db, r.main, patch, NOW)
            with pytest.raises(Problem, match="scope_denied|grant_changed"):
                ingest.store(db, device, prepared, NOW)
            assert val(db, "SELECT count(*) FROM receipts") == 0
        assert val(db, "SELECT count(*) FROM messages") == 0
        assert val(db, "SELECT count(*) FROM jobs") == 0
