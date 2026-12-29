"""A device must not treat an explicit file selection as a live background feed."""

from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_client_desktop import Service, _question

from shiwen import api, auth, devices
from shiwen.db import val


@pytest.mark.parametrize(
    "kind,allowed", [("snapshot", True), ("snapshot", False), ("codex", True), ("codex", False)]
)
def test_collection_grant_is_consistent_across_verification_and_receipt(tmp_path, kind, allowed):
    state = Service(tmp_path)
    sid = state.source(kind)
    state.settings(background=allowed)
    code = state.code(sid)
    with state.storage.session(write=True) as db:
        token = devices.pair(db, code, state.now)["token"]
    env = SimpleNamespace(
        database=state.storage,
        clock=lambda: state.now,
        pipeline=SimpleNamespace(wake=Event()),
        demo=False,
    )
    app = api._application(env)
    app.add_middleware(auth.Guard)
    grant = {"scope_id": sid, "revision": 1}
    item = {
        "messages": [_question(state.start + 60).model_dump()],
        "batch_id": "initial",
        "start": state.start,
        "stop": state.now,
        "status": "success",
    }
    with TestClient(app, headers={"X-Shiwen": "1", "Authorization": "Bearer " + token}) as client:
        for body, values in (
            (True, ()),
            (False, ("1",)),
            (True, ("1",)),
            (True, ("0",)),
            (False, ("0", "1")),
            (False, ("0,1",)),
        ):
            headers = [("X-Shiwen-Background", value) for value in values]
            for route, fields in (("verify", {}), ("ingest", item)):
                message = grant | fields | {"background": body}
                if route == "ingest":
                    message["batch_id"] = (
                        "test-" + str(body).lower() + "-" + "-".join(values).replace(",", "c")
                    )
                result = client.post("/api/device/" + route, headers=headers, json=message)
                if kind == "codex" and allowed:
                    assert result.is_success, result.text
                else:
                    assert result.status_code == 403 and result.json() == {"code": "background_denied"}
        if kind == "snapshot" or not allowed:
            with state.storage.session() as db:
                for table in ("receipts", "messages", "jobs", "observations"):
                    assert not val(db, "SELECT count(*) FROM " + table)
            assert not env.pipeline.wake.is_set()
        assert client.post("/api/device/verify", json=grant).is_success
        first = client.post("/api/device/ingest", json=grant | item)
        assert first.is_success, first.text
        assert env.pipeline.wake.is_set()
        if kind == "snapshot":
            repeat = client.post(
                "/api/device/ingest", json=grant | item, headers={"X-Shiwen-Background": "1"}
            )
            assert repeat.status_code == 403 and repeat.json()["code"] == "background_denied"
        with state.storage.session() as db:
            assert val(db, "SELECT count(*) FROM messages") == 1
