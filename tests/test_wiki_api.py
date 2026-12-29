"""Real HTTP application with the disposable isolated example database."""

from fastapi.testclient import TestClient

from shiwen.api import create_app


def test_private_routes_scoped_catalog_changes_and_reused_review_identity(tmp_path):
    app = create_app(tmp_path / "notes.sqlite", demo=True, worker=False, clock=lambda: 1_754_123_000)
    with TestClient(app, headers={"X-Shiwen": "1"}) as browser:
        view = browser.get("/demo/api/wiki?locale=en").json()
        source = view["topics"][0]
        kid = source["knowledge_ids"][0]
        body = {
            "scope_id": source["scope_id"],
            "revision": source["revision"],
            "kind": "create",
            "knowledge_ids": [kid],
            "title": "Field observations",
        }
        assert browser.post("/api/wiki/changes", json=body).status_code == 401
        assert (
            browser.post(
                "/demo/api/wiki/changes", json=body, headers={"Origin": "https://invalid.example"}
            ).status_code
            == 403
        )
        assert (
            browser.post("/demo/api/wiki/changes", json=body | {"grade": "independent"}).status_code
            == 422
        )
        before = browser.get("/demo/api/today").json()["reviews"]
        result = browser.post("/demo/api/wiki/changes", json=body)
        assert result.status_code == 200, result.text
        topic = result.json()["topic_id"]
        assert browser.post("/demo/api/wiki/changes", json=body).status_code == 409
        zh = browser.get("/demo/api/wiki?locale=zh-CN").json()
        changed = next(t for t in zh["topics"] if t["id"] == topic)
        assert changed["entries"][0]["id"] == kid and changed["manual"]
        assert changed["title"] == "Field observations"
        first = browser.post("/demo/api/knowledge", json={"topic_id": source["id"]}).json()["items"]
        shared = browser.post("/demo/api/knowledge", json={"topic_id": topic}).json()["items"]
        assert [entry for entry in first if entry["id"] == kid] == shared
        after = browser.get("/demo/api/today").json()["reviews"]
        assert [r["id"] for r in after] == [r["id"] for r in before]
        latest = zh["undo"][0]
        token = {"scope_id": source["scope_id"], "revision": latest["revision"]}
        path = f"/demo/api/wiki/changes/{latest['id']}/undo"
        assert browser.post(path, json=token).status_code == 200
        assert browser.post(path, json=token).status_code == 409
        assert "Field observations" not in browser.get("/demo/api/wiki").text


def test_paged_topic_reader_and_destination_endpoints_are_scoped_and_strict(tmp_path):
    app = create_app(tmp_path / "articles.sqlite", demo=True, worker=False, clock=lambda: 1_754_123_000)
    with TestClient(app, headers={"X-Shiwen": "1"}) as browser:
        path = "/demo/api/wiki"
        assert browser.post("/api/wiki", json={}).status_code == 401
        assert (
            browser.post(path, json={}, headers={"Origin": "https://invalid.example"}).status_code
            == 403
        )
        for bad in (
            {"limit": 0},
            {"limit": 101},
            {"limit": True},
            {"offset": -1},
            {"query": "x" * 513},
            {"extra": True},
        ):
            assert browser.post(path, json=bad).status_code == 422
        full = browser.get(path + "?locale=en").json()
        last = full["topics"][-1]
        page = browser.post(path + "?locale=en", json={"topic_id": last["id"], "limit": 1}).json()
        assert page["topic_available"] is True
        assert page["topics"] == [last]
        assert page["directory"]["total"] == len(full["topics"])
        assert page["directory"]["offset"] == len(full["topics"]) - 1
        assert page["directory"]["items"] == [
            {k: last[k] for k in ("id", "scope_id", "title", "updated_at", "pending_update")}
        ]
        typed = browser.post(
            path + "?locale=en", json={"query": last["title"].swapcase(), "directory_only": True}
        ).json()
        assert typed["directory"]["total"] == 1 and typed["topics"] == []
        assert set(typed["directory"]["items"][0]) == {
            "id",
            "scope_id",
            "title",
            "updated_at",
            "pending_update",
        }
        assert typed["directory"]["items"][0]["pending_update"] is False
        missing = browser.post(path, json={"topic_id": "nonexistent"}).json()
        assert not missing["topics"] and missing["directory"]["total"] == len(full["topics"])
        assert missing["topic_available"] is False
        filtered = browser.post(
            path, json={"topic_id": last["id"], "directory_only": True, "query": "unrelated title"}
        ).json()
        assert filtered["topic_available"] is True and not filtered["topics"]
        assert not filtered["directory"]["items"]
        assert "topic_available" not in typed
        body = {"scope_id": last["scope_id"], "exclude_id": last["id"]}
        targets = browser.post(path + "/directory", json=body).json()
        assert targets["total"] == len(full["topics"]) - 1
        assert last["id"] not in {t["id"] for t in targets["items"]}
        assert all("entries" not in t for t in targets["items"])
        assert (
            browser.post(path + "/directory", json={**body, "scope_id": "unknown"}).json()["total"] == 0
        )
        assert browser.post(path + "/directory", json={**body, "limit": True}).status_code == 422


def test_undo_needs_a_fresh_confirmation_after_an_edit_in_another_tab(tmp_path):
    app = create_app(tmp_path / "editor.sqlite", demo=True, worker=False, clock=lambda: 1_754_123_000)
    path = "/demo/api/wiki"
    with TestClient(app, headers={"X-Shiwen": "1"}) as browser:
        (article,) = browser.post(path + "?locale=en", json={}).json()["topics"]
        located = {"topic_id": article["id"]}
        scope = {"scope_id": article["scope_id"]}
        original = {"kind": "rename", "revision": article["revision"], "title": "Field notes"}
        assert browser.post(path + "/changes", json=located | scope | original).status_code == 200
        before = browser.post(path + "?locale=en", json=located).json()
        (rename,) = before["undo"]
        rename_path = path + "/changes/" + rename["id"] + "/undo"
        old = scope | {"revision": rename["revision"]}
        change = browser.post(path + "/changes", json=located | old | {"kind": "confirm"})
        assert change.status_code == 200
        assert browser.post(rename_path, json=old).status_code == 409
        refreshed = browser.post(path + "?locale=zh-CN", json=located | {"directory_only": True}).json()
        (latest,) = refreshed["undo"]
        assert latest["kind"] == "confirm" and latest["revision"] == refreshed["topic_revision"]
        confirm_path = path + "/changes/" + latest["id"] + "/undo"
        assert (
            browser.post(confirm_path, json=scope | {"revision": latest["revision"]}).status_code == 200
        )
        # The visible title and action now match the old screen again. The
        # explicit intervening action must still invalidate the old confirmation.
        assert browser.post(rename_path, json=old).status_code == 409
        current = browser.post(path + "?locale=en", json=located).json()
        assert current["topics"][0]["title"] == original["title"]
        assert current["undo"][0]["id"] == rename["id"]
        assert current["topic_revision"] != old["revision"]
        assert (
            browser.post(rename_path, json=scope | {"revision": current["topic_revision"]}).status_code
            == 200
        )
        restored = browser.post(path + "?locale=en", json=located).json()
        assert restored["topics"][0]["title"] == article["title"]
        assert restored["topics"][0]["entries"] == article["entries"]
        assert not restored.get("undo")
