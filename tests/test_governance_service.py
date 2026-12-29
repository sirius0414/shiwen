"""Repair jobs via the assembled service using a disposable library and in-process transport."""

from __future__ import annotations

import json
import secrets
from contextlib import closing

import httpx
import pytest
from fastapi.testclient import TestClient

from shiwen import backup, learning
from shiwen.api import create_app
from shiwen.db import uid, val
from shiwen.gateway import Gateway, Route

NOW = 1_790_301_000


class Host:
    def __init__(self, service, client, *, restored=False):
        self.db = service.database
        self.worker = service.pipeline
        self.client = client
        self.calls = []
        routes = [
            Route(
                id=name,
                model=name,
                base_url=f"https://{name}.invalid/v1",
                auth="none",
                kind="compatible",
                operations=["embed"],
                dimensions=3,
                input_micros=1_000_000,
                output_micros=0,
            )
            for name in ("vectors", "replacement")
        ]
        self.gateway = Gateway(
            self.db.connect, routes, clock=service.clock, transport=httpx.MockTransport(self.send)
        )
        self.worker.gateway = service.gateway = self.gateway
        self.post("setup", password=secrets.token_urlsafe(24))
        if restored:
            (self.scope,) = self.settings()["scopes"]
            return
        self.scope = self.post(
            "scopes",
            kind="chat",
            personal=True,
            account="demo",
            workspace="personal",
            project="sky",
            label="Astronomy",
            first_at=NOW - 100,
            retention="body",
            allow_model=True,
        )
        offer = self.post(
            "devices", label="Desktop", scope_ids=[self.scope["id"]], permissions=["sync"]
        )
        bearer = self.post("device/pair", code=offer["code"])["token"]
        self.device = {"Authorization": "Bearer " + bearer}
        self.collect()
        assert self.worker.drain() == 1

    def post(self, path, **payload):
        response = self.client.post("/api/" + path, json=payload)
        assert response.is_success
        return response.json()

    def collect(self):
        ident = {"thread_id": "weather", "personal": True}
        payload = {
            "batch_id": uid(),
            "scope_id": self.scope["id"],
            "revision": self.scope["revision"],
            "start": NOW - 100,
            "stop": NOW,
            "status": "success",
            "messages": [
                dict(
                    ident,
                    role="user",
                    message_id="q",
                    sent_at=NOW - 2,
                    text="What causes the seasons on Earth?",
                ),
                dict(
                    ident,
                    role="assistant",
                    message_id="a",
                    parent_id="q",
                    sent_at=NOW - 1,
                    text="The Earth's tilted axis changes how much sunlight each region receives.",
                ),
            ],
        }
        response = self.client.post("/api/device/ingest", json=payload, headers=self.device)
        assert response.is_success
        return response.json()

    def send(self, request):
        assert request.url.path == "/v1/embeddings"
        self.calls.append(json.loads(request.content)["input"])
        return httpx.Response(
            200,
            json={
                "data": [{"index": i, "embedding": [1, 0, 0]} for i, _ in enumerate(self.calls[-1])],
                "usage": {"prompt_tokens": 7},
            },
        )

    def settings(self):
        return self.client.get("/api/settings").json()

    def index(self):
        return next(job for job in self.settings()["jobs"] if job["kind"] == "index")

    def configure(self, **overrides):
        config = {
            "embed": "vectors",
            "background": True,
            "allow_paid": True,
            "daily_calls": 10,
            "daily_cost_micros": 100_000,
            "expected_revision": self.gateway.revision(),
        }
        result = self.client.put("/api/models", json=config | overrides)
        assert result.is_success
        if "embed" not in overrides and not self.settings()["scopes"][0]["allow_model"]:
            # Grant the initial in-process recipient separately from choosing a model.
            self.patch(allow_model=True)

    def patch(self, **changes):
        result = self.client.patch("/api/scopes/" + self.scope["id"], json=changes)
        assert result.is_success
        self.scope = result.json()

    def remove(self):
        item = self.client.get("/api/export").json()["questions"][0]
        target = {"kind": "thread", "id": item["id"]}
        preview = self.post("removal/preview", **target)
        self.post("removal", **target, token=preview["token"], exclude=True)

    def count(self, query):
        with self.db.session() as db:
            return val(db, query)


@pytest.fixture
def host(tmp_path):
    app = create_app(tmp_path / "library.db", worker=False, clock=lambda: NOW)
    with TestClient(app, headers={"X-Shiwen": "1"}) as client:
        yield Host(app.state.service, client)


def test_service_index_control_grant_and_removal(host):
    doc = host.client.get("/api/export").json()
    assert doc["complete"] and len(doc["knowledge"]) == 1
    item = doc["knowledge"][0]
    assert host.client.patch(
        "/api/knowledge/" + item["id"],
        json={"version_id": item["version_id"], "note": "Observe in June."},
    ).is_success
    assert host.post("rebuild", kind="index") == {"queued": 1}
    assert host.post("rebuild", kind="index") == {"queued": 0}
    job = host.index()
    assert job["state"] == "queued" and job["generation"] == 1
    path = "jobs/" + job["id"]
    host.post(path, action="cancel")
    assert host.worker.drain() == 0 and host.index()["state"] == "cancelled"
    host.post(path, action="retry")
    assert host.worker.drain() > 1
    assert host.index()["processed"] == 2 and host.index()["state"] == "done"
    assert host.client.get("/api/export").json()["knowledge"][0]["note"] == "Observe in June."
    host.post("rebuild", kind="index")
    assert host.index()["generation"] == 2
    assert host.client.post("/api/" + path, json={"action": "retry"}).status_code == 404
    host.remove()
    assert host.worker.drain() == 0
    assert host.client.get("/api/export").json()["questions"] == []
    assert not host.count("SELECT count(*) FROM search_documents")
    marker = host.settings()["exclusions"][0]
    assert host.client.delete("/api/exclusions/" + marker["id"]).is_success
    assert host.worker.drain() == 0
    assert host.client.get("/api/export").json()["questions"] == []
    assert host.post("backup", enabled=False)["enabled"] is False
    assert not host.calls


def test_authorized_missing_vectors_only_and_rule_replay(host):
    host.configure()
    before = host.count("SELECT generation FROM messages WHERE role='user'")
    assert host.post("rebuild", kind="knowledge") == {"queued": 1}
    assert host.worker.drain() == 1
    assert host.count("SELECT generation FROM messages WHERE role='user'") == before
    assert not host.calls
    assert host.post("rebuild", kind="index") == {"queued": 1}
    assert host.count("SELECT count(*) FROM index_embeddings") == 1
    host.worker.drain()
    assert host.index()["state"] == "done" and len(host.calls) == 1
    assert host.count("SELECT count(*) FROM search_vectors") == 2
    assert host.count("SELECT count(*) FROM index_embeddings") == 0
    assert host.count("SELECT count(*) FROM index_embedding_tasks") == 0
    for erase in (False, True):
        if erase:
            with host.db.session(write=True) as db:
                db.execute("DELETE FROM search_vectors")
        host.post("rebuild", kind="index")
        host.worker.drain()
        assert host.index()["state"] == "done"
        assert host.count("SELECT count(*) FROM jobs WHERE kind='embed'") == 1
        assert len(host.calls) == 1
    assert host.gateway.status()["usage"]["cost_micros"] == 7


@pytest.mark.parametrize(
    "barrier", ["paused", "disabled", "model", "background", "budget", "daily", "policy", "account"]
)
def test_index_observes_current_grants_and_budgets(host, barrier):
    config = {
        "daily_cost_micros": 1 if barrier == "budget" else 100_000,
        "daily_calls": 0 if barrier == "daily" else 10,
        "background": barrier != "background",
    }
    host.configure(**config)
    host.post("rebuild", kind="index")
    if barrier == "paused":
        host.patch(paused=True)
        host.patch(paused=False)
    elif barrier == "disabled":
        host.patch(enabled=False)
        host.patch(enabled=True)
    elif barrier == "model":
        host.patch(allow_model=False)
        host.patch(allow_model=True)
    elif barrier == "policy":
        host.configure(daily_calls=50)
    elif barrier == "account":
        host.configure(embed="replacement")
        host.patch(allow_model=True)
    elif barrier in {"background", "daily"}:
        # Enabling a route after a text-only repair was requested is not consent for that repair.
        host.configure()
    host.worker.drain()
    assert not host.calls
    assert host.count("SELECT count(*) FROM gateway_attempts") == 0
    assert host.count("SELECT count(*) FROM search_vectors") == 0
    assert host.count("SELECT count(*) FROM index_embeddings") == 0


def _queue_page(host):
    host.post("rebuild", kind="index")
    for _ in range(15):
        if host.count("SELECT count(*) FROM index_embedding_tasks"):
            return
        assert host.worker.run_one()
    pytest.fail("No child job created")


@pytest.mark.parametrize("barrier", ["cancel", "policy", "delete", "pause"])
def test_queued_repair_cannot_run_after_withdrawal(host, barrier):
    host.configure()
    _queue_page(host)
    if barrier == "cancel":
        path = "jobs/" + host.index()["id"]
        host.post(path, action="cancel")
        host.post(path, action="retry")
    elif barrier == "policy":
        host.configure(background=False)
        host.configure()
    elif barrier == "delete":
        host.remove()
    else:
        host.patch(paused=True)
        host.patch(paused=False)
    host.worker.drain()
    assert not host.calls and host.count("SELECT count(*) FROM index_embedding_tasks") == 0
    assert host.count("SELECT count(*) FROM gateway_attempts") == 0


@pytest.mark.parametrize("outcome", ["cancelled", "uncertain", "daily"])
def test_index_never_overrides_cancelled_uncertain_or_exhausted_usage(host, outcome):
    host.configure(daily_calls=1 if outcome == "daily" else 10)
    _queue_page(host)
    if outcome == "cancelled":
        owner = host.count("SELECT task_id FROM index_embedding_tasks")
        host.post("jobs/" + owner, action="cancel")
    elif outcome == "uncertain":

        def timeout(request):
            host.calls.append("inference")
            raise httpx.ReadTimeout("unconfirmed", request=request)

        host.gateway.transport = httpx.MockTransport(timeout)
    host.worker.drain()
    calls = len(host.calls)
    if outcome == "uncertain":
        assert host.gateway.status()["usage"]["uncertain"] == 1
        host.configure(embed="replacement")
        host.patch(allow_model=True)
    elif outcome == "daily":
        assert calls == 1
        with host.db.session(write=True) as db:
            db.execute("DELETE FROM search_vectors")
        host.configure(daily_calls=1, calls_per_minute=6)
    else:
        assert not calls
    host.post("rebuild", kind="index")
    host.worker.drain()
    assert len(host.calls) == calls
    assert host.count("SELECT count(*) FROM jobs WHERE kind='embed'") == 1
    assert host.count("SELECT count(*) FROM search_vectors") == 0


def test_knowledge_removal_forgets_task_without_reissuing_it(host):
    host.configure()
    _queue_page(host)
    item = host.client.get("/api/export").json()["knowledge"][0]
    target = {"kind": "knowledge", "id": item["id"]}
    preview = host.post("removal/preview", **target)
    host.post("removal", **target, token=preview["token"], exclude=True)
    host.worker.drain()
    assert host.count("SELECT count(*) FROM index_holds") == 1
    assert host.count("SELECT count(*) FROM jobs") == 0
    host.configure(embed="replacement")
    host.patch(allow_model=True)
    host.post("rebuild", kind="index")
    host.worker.drain()
    assert not host.calls and not host.count("SELECT count(*) FROM gateway_attempts")
    host.remove()
    assert host.count("SELECT count(*) FROM index_holds") == 0


def test_preview_also_binds_repair_that_would_be_cancelled(host):
    item = host.client.get("/api/export").json()["questions"][0]
    target = {"kind": "thread", "id": item["id"]}
    first = host.post("removal/preview", **target)
    host.post("rebuild", kind="index")
    second = host.post("removal/preview", **target)
    assert second["jobs"] == first["jobs"] + 1
    stale = host.client.post("/api/removal", json=target | {"token": first["token"], "exclude": True})
    assert stale.status_code == 409 and stale.json()["code"] == "stale_preview"
    assert host.worker.run_one()
    host.post("removal", **target, token=second["token"], exclude=True)
    assert host.index()["state"] == "cancelled"


def test_unauthorized_repair_does_not_resolve_route(host, monkeypatch):
    host.configure()
    host.client.cookies.clear()

    def forbidden(*args, **kwargs):
        pytest.fail("An unauthenticated call attempted model discovery")

    monkeypatch.setattr(host.gateway, "require_ready", forbidden)
    assert (
        host.client.post("/api/rebuild", json={"kind": "index"}, headers=host.device).status_code == 401
    )
    assert not host.count("SELECT count(*) FROM index_jobs")


@pytest.mark.parametrize("changed", ["scope", "policy"])
def test_grants_cannot_be_transferred_between_plan_and_commit(host, changed):
    from shiwen import maintenance

    host.configure()
    with host.db.session() as db:
        plan = maintenance.embedding_plan(db, host.gateway)
        assert plan
    if changed == "scope":
        host.patch(paused=True)
        host.patch(paused=False)
    else:
        host.configure(daily_calls=2)
    with host.db.session(write=True) as db:
        assert maintenance.schedule(db, NOW, plan) == 1
    assert host.count("SELECT count(*) FROM index_embeddings") == 0
    host.worker.drain()
    assert not host.calls and host.index()["state"] == "done"


def _search(host, area, **filters):
    return host.post(
        area, query="seasons", semantic=True, expected_revision=host.gateway.revision(), **filters
    )


@pytest.mark.parametrize("area", ["questions", "knowledge"])
def test_query_waits_for_authorized_current_vectors_of_matching_type(host, area):
    host.configure()
    assert _search(host, area)["semantic"] == "unavailable"
    assert not host.calls
    host.post("rebuild", kind="index")
    host.worker.drain()
    assert len(host.calls) == 1
    assert _search(host, area)["semantic"] == "active"
    assert len(host.calls) == 2
    kind = "message" if area == "questions" else "version"
    with host.db.session(write=True) as db:
        db.execute(
            """UPDATE search_vectors SET revision='obsolete'
                      WHERE document IN (SELECT row_id FROM search_documents WHERE doc_type=?)""",
            (kind,),
        )
    assert _search(host, area)["semantic"] == "unavailable"
    assert len(host.calls) == 2


@pytest.mark.parametrize("area", ["questions", "knowledge"])
def test_scoped_queries_do_not_spend_or_carry_over_authority(host, area):
    host.configure()
    host.post("rebuild", kind="index")
    host.worker.drain()
    authorized = host.scope["id"]
    other = host.post(
        "scopes",
        kind="work",
        personal=True,
        account="demo",
        workspace="personal",
        project="seasons",
        label="Field",
        first_at=NOW - 100,
        retention="body",
        allow_model=False,
    )
    offer = host.post("devices", label="Notebook", scope_ids=[other["id"]], permissions=["sync"])
    token = host.post("device/pair", code=offer["code"])["token"]
    initial = host.scope, host.device
    host.scope, host.device = other, {"Authorization": "Bearer " + token}
    host.collect()
    host.worker.drain()
    host.scope, host.device = initial
    for target in ({"scope_id": other["id"]}, {"source": "work"}):
        found = _search(host, area, **target)
        assert found["semantic"] == "unavailable"
        assert [item["scope_id"] for item in found["items"]] == [other["id"]]
    assert len(host.calls) == 1
    for target in ({"scope_id": authorized}, {"source": "chat"}):
        found = _search(host, area, **target)
        assert found["semantic"] == "active"
        assert [item["scope_id"] for item in found["items"]] == [authorized]
    assert len(host.calls) == 3
    host.patch(allow_model=False)
    for target in ({}, {"scope_id": authorized}):
        assert _search(host, area, **target)["semantic"] == "unavailable"
    host.patch(allow_model=True)
    assert _search(host, area)["semantic"] == "unavailable"
    assert len(host.calls) == 3
    host.patch(enabled=False)
    response = host.client.post(
        "/api/" + area,
        json={
            "semantic": True,
            "scope_id": authorized,
            "expected_revision": host.gateway.revision(),
            "query": "seasons",
        },
    )
    assert response.status_code == 403 and len(host.calls) == 3


@pytest.mark.parametrize("area", ["questions", "knowledge"])
def test_query_rechecks_access_after_embedding_request(host, area):
    from shiwen import devices
    from shiwen.contracts import ScopePatch

    host.configure()
    host.post("rebuild", kind="index")
    host.worker.drain()

    def revoke(request):
        with host.db.session(write=True) as db:
            devices.patch_scope(db, host.scope["id"], ScopePatch(allow_model=False), NOW)
        return host.send(request)

    host.gateway.transport = httpx.MockTransport(revoke)
    assert _search(host, area)["semantic"] == "unavailable"
    assert len(host.calls) == 2
    assert not host.count("SELECT count(*) FROM search_vectors")
    assert _search(host, area)["semantic"] == "unavailable"
    assert len(host.calls) == 2


@pytest.fixture
def migrated(host, tmp_path):
    host.configure()
    host.post("rebuild", kind="index")
    host.worker.drain()
    assert len(host.calls) == 1
    with host.db.session(write=True) as db:
        kid = val(db, "SELECT id FROM knowledge")
        review = learning.practice(db, kid, NOW)
        learning.act(db, review["id"], "independent", NOW)
    file = tmp_path / "snapshot.swb"
    key = secrets.token_urlsafe(24)
    with closing(host.db.connect()) as db:
        metadata = backup.create_backup(db, file, key, now=NOW)
    app = create_app(tmp_path / "recovered.db", worker=False, clock=lambda: NOW)
    with closing(app.state.service.database.connect()) as db:
        assert backup.restore_backup(db, file, key, now=NOW) == metadata
        assert not val(db, "SELECT 1 FROM gateway_attempts")
        assert not val(db, "SELECT 1 FROM jobs")
        assert not val(db, "SELECT 1 FROM devices")
    with TestClient(app, headers={"X-Shiwen": "1"}) as client:
        new = Host(app.state.service, client, restored=True)
        assert not new.scope["enabled"] and not new.scope["allow_model"]
        assert new.count("SELECT count(*) FROM restored_messages") == 2
        yield new
        with new.db.session() as db:
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            if val(db, "SELECT 1 FROM messages"):
                assert (
                    val(db, "SELECT grade FROM review_attempts WHERE id=?", (review["id"],))
                    == "independent"
                )
                assert val(db, "SELECT count(*) FROM review_changes") == 1


def test_migrated_questions_need_individual_preview_for_remote_embedding(migrated):
    host = migrated
    host.configure()
    host.patch(enabled=True, paused=False, allow_model=True)
    host.worker.drain()
    for kind in ["knowledge", "index", "index"]:
        host.post("rebuild", kind=kind)
        host.worker.drain()
    assert not host.calls and not host.count("SELECT count(*) FROM gateway_attempts")
    assert host.count("SELECT count(*) FROM search_documents") == 2
    mid = host.count("SELECT id FROM messages WHERE role='user'")
    request = {"operation": "embed", "expected_revision": host.gateway.revision()}
    path = f"questions/{mid}/"
    preview = host.post(path + "preview", **request)
    assert not host.calls
    assert (
        host.client.post(
            "/api/" + path + "process", json=request | {"preview_id": "0" * 64}
        ).status_code
        == 409
    )
    assert host.post(path + "process", **request, preview_id=preview["preview_id"]) == {"queued": True}
    host.worker.drain()
    assert host.calls == [["What causes the seasons on Earth?"]]
    assert host.count("SELECT count(*) FROM search_vectors") == 2
    host.configure(embed="replacement")
    host.patch(allow_model=True)
    host.post("rebuild", kind="index")
    host.worker.drain()
    assert len(host.calls) == 1
    host.remove()
    assert not host.count("SELECT count(*) FROM restored_messages")


def test_migrated_questions_can_rebuild_locally(migrated, monkeypatch):
    from shiwen import maintenance
    from shiwen.gateway import local

    host = migrated
    received = []
    route = Route(
        id="local",
        kind="local",
        auth="none",
        operations=["embed"],
        model_dir="installed",
        model="intfloat/multilingual-e5-small",
        dimensions=384,
    )

    def encode(directory, model, texts, *, query):
        assert query
        received.extend(texts)
        return [[1.0] + [0.0] * 383 for _ in texts]

    monkeypatch.setattr(local, "available", lambda *_: True)
    monkeypatch.setattr(local, "embed", encode)
    host.worker.gateway = host.gateway = host.client.app.state.service.gateway = Gateway(
        host.db.connect, [route], clock=lambda: NOW, transport=httpx.MockTransport(host.send)
    )
    host.configure(embed="local", allow_paid=False)
    host.patch(enabled=True, paused=False, allow_model=True)
    host.worker.drain()
    assert not received
    host.post("rebuild", kind="index")
    # A busy worker can complete the index cursor before its embedding job.
    with host.db.session(write=True) as db:
        for _ in range(12):
            if not maintenance.step(db, NOW):
                break
        assert not val(db, "SELECT 1 FROM index_embeddings")
        assert val(db, "SELECT 1 FROM checkpoints WHERE item_key='offline_repair'")
    host.worker.drain()
    assert received == ["What causes the seasons on Earth?"]
    assert host.count("SELECT count(*) FROM search_vectors WHERE dimensions=384") == 2
    assert not host.count("SELECT 1 FROM checkpoints")
    assert not host.calls


def _receipt(area, result):
    return {
        "area": area,
        "ids": [item["id"] for item in result["items"]],
        "revalidation": result["revalidation"],
        "topic_id": result.get("topic_id"),
    }


@pytest.mark.parametrize("area", ["questions", "knowledge"])
@pytest.mark.parametrize("change", ["pause", "model", "scope", "remove", "edit", "settings", "reader"])
def test_semantic_page_rechecks_the_same_reader_and_grants_without_another_call(host, area, change):
    from shiwen import auth
    from shiwen.db import digest

    host.configure()
    host.post("rebuild", kind="index")
    host.worker.drain()
    result = _search(host, area)
    assert result["semantic"] == "active" and len(result["items"]) == 1
    proof = _receipt(area, result)
    assert len(proof["revalidation"]) == 64
    sent = list(host.calls)
    assert host.post("search/revalidate", **proof) == {"valid": True}
    assert host.post("search/revalidate", **proof) == {"valid": True}
    if change == "pause":
        host.patch(paused=True)
        host.patch(paused=False)
    elif change == "model":
        host.patch(allow_model=False)
        host.patch(allow_model=True)
    elif change == "scope":
        host.patch(enabled=False)
    elif change == "remove":
        host.remove()
    elif change == "edit":
        record = result["items"][0]
        url = f"/api/{area}/{record['id']}"
        patch = (
            {"domain": "Astronomy", "expected_revision": host.client.get(url).json()["edit_revision"]}
            if area == "questions"
            else {"note": "Read later", "version_id": record["version_id"]}
        )
        response = host.client.patch(url, json=patch)
        assert response.is_success, response.text
    elif change == "settings":
        host.configure(daily_calls=12)
    else:
        second = secrets.token_urlsafe(32)
        with host.db.session(write=True) as db:
            db.execute("INSERT INTO sessions VALUES (?,?)", (digest("session", second), NOW + 600))
        host.client.cookies.clear()
        host.client.cookies.set(auth.COOKIE, second)
    assert host.post("search/revalidate", **proof) == {"valid": False}
    assert host.calls == sent


@pytest.mark.parametrize("area", ["questions", "knowledge"])
def test_fallback_receipt_rejects_partial_identity_or_unexpected_content(host, area):
    host.configure()
    result = _search(host, area)
    assert result["semantic"] == "unavailable"
    proof = _receipt(area, result)
    assert host.post("search/revalidate", **proof) == {"valid": True}
    assert "revalidation" not in host.post(area, query="seasons")
    for patch in (
        {"ids": proof["ids"] * 2},
        {"ids": ["unrelated"]},
        {"revalidation": "0" * 64},
        {"area": "questions" if area == "knowledge" else "knowledge"},
    ):
        assert host.post("search/revalidate", **(proof | patch)) == {"valid": False}
    for patch in ({"ids": []}, {"ids": ["x"] * 101}, {"query": "do not resubmit"}):
        response = host.client.post("/api/search/revalidate", json=proof | patch)
        assert response.status_code in {400, 422}
        assert "resubmit" not in response.text
    host.client.cookies.clear()
    response = host.client.post("/api/search/revalidate", json=proof, headers=host.device)
    assert response.status_code == 401
    assert not host.calls


@pytest.mark.parametrize("area", ["questions", "knowledge"])
def test_separate_results_keep_their_labels_and_exact_order(host, area):
    host.configure(background=False)
    host.scope = host.post(
        "scopes",
        kind="work",
        personal=True,
        account="demo",
        workspace="personal",
        project="studio",
        label="Photography",
        first_at=NOW - 100,
        retention="body",
    )
    offer = host.post("devices", label="Studio", scope_ids=[host.scope["id"]], permissions=["sync"])
    host.device = {"Authorization": "Bearer " + host.post("device/pair", code=offer["code"])["token"]}
    host.collect()
    host.worker.drain()
    page = _search(host, area)
    assert {(i["source"], i["scope_label"]) for i in page["items"]} == {
        ("work", "Photography"),
        ("chat", "Astronomy"),
    }
    proof = _receipt(area, page)
    assert host.post("search/revalidate", **proof)["valid"]
    for ids in (proof["ids"][::-1], proof["ids"][:1]):
        assert not host.post("search/revalidate", **(proof | {"ids": ids}))["valid"]
    single = _receipt(area, _search(host, area, source="chat"))
    host.patch(enabled=False)
    assert not host.post("search/revalidate", **proof)["valid"]
    assert host.post("search/revalidate", **single)["valid"]
    assert not host.calls


def test_answer_only_search_hit_expires_when_its_evidence_changes(host):
    host.configure(background=False)

    def replace(revision, caption):
        reply = {
            "thread_id": "weather",
            "personal": True,
            "role": "assistant",
            "message_id": "a",
            "parent_id": "q",
            "sent_at": NOW - 1,
            "revision": revision,
            "text": "The Earth's tilted axis changes how much sunlight each region receives. "
            + caption,
        }
        response = host.client.post(
            "/api/device/ingest",
            headers=host.device,
            json={
                "batch_id": uid(),
                "scope_id": host.scope["id"],
                "revision": host.scope["revision"],
                "start": NOW - 100,
                "stop": NOW,
                "status": "success",
                "messages": [reply],
            },
        )
        assert response.is_success and response.json()["accepted"] == 1
        host.worker.drain()

    replace(2, "Examples include sundials.")
    query = {"query": "sundials", "semantic": True, "expected_revision": host.gateway.revision()}
    result = host.post("questions", **query)
    proof = _receipt("questions", result)
    assert host.post("search/revalidate", **proof)["valid"]
    replace(3, "Examples include globes.")
    assert not host.post("questions", **query)["items"]
    assert not host.post("search/revalidate", **proof)["valid"]
    assert not host.calls


@pytest.mark.parametrize("area", ["questions", "knowledge"])
def test_removed_vectors_invalidate_the_cached_page_without_a_new_embedding(host, area):
    from shiwen import retrieval

    host.configure()
    host.post("rebuild", kind="index")
    host.worker.drain()
    proof = _receipt(area, _search(host, area))
    calls = list(host.calls)
    assert host.post("search/revalidate", **proof)["valid"]
    with host.db.session(write=True) as db:
        assert retrieval.clear_vectors(db, scope_id=host.scope["id"])
    assert not host.post("search/revalidate", **proof)["valid"]
    assert host.calls == calls


def test_topic_membership_is_rechecked_after_an_edit(host):
    host.configure(background=False)
    topic = host.client.get("/api/wiki").json()["topics"][0]
    custom = host.post(
        "wiki/changes",
        scope_id=topic["scope_id"],
        revision=topic["revision"],
        kind="create",
        knowledge_ids=topic["knowledge_ids"][:1],
        title="A field guide",
    )
    proof = _receipt("knowledge", _search(host, "knowledge", topic_id=custom["topic_id"]))
    assert host.post("search/revalidate", **proof)["valid"]
    assert not host.post("search/revalidate", **(proof | {"topic_id": None}))["valid"]
    action = host.client.get("/api/wiki").json()["undo"][0]
    host.post(
        "wiki/changes/" + action["id"] + "/undo",
        scope_id=topic["scope_id"],
        revision=action["revision"],
    )
    assert not host.post("search/revalidate", **proof)["valid"]
    assert not host.calls
