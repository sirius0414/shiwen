from __future__ import annotations

import json

import httpx
import pytest

from shiwen.client.errors import ClientError
from shiwen.client.state import Connection, DeviceState
from shiwen.client.transport import DeviceAPI, server_origin


class VolatileVault:
    def __init__(self):
        self.items = {}

    def set_password(self, service, username, password):
        self.items[service, username] = password

    def get_password(self, service, username):
        return self.items.get((service, username))

    def delete_password(self, service, username):
        del self.items[service, username]


@pytest.fixture
def link():
    return Connection("https://library.invalid", "example", "fictional-only")


def test_rejection_guard_requires_the_same_origin_and_bearer(tmp_path, link):
    with DeviceState.create(tmp_path / "device", link, vault=VolatileVault()) as state:
        state.control(background=True)
        for server, token in (("https://other.invalid", link.token), (link.server, "another")):
            with DeviceAPI(server, token) as api, pytest.raises(ClientError, match="invalid_pairing"):
                api.bind_device(state)
        state.check_local(background=True)


@pytest.mark.parametrize("route", ["lookup", "search", "today", "review", "delivered"])
def test_rejection_also_stops_background_after_interactive_use(tmp_path, link, route):
    transport = httpx.MockTransport(lambda _: httpx.Response(401, json={"code": "unauthorized"}))
    with DeviceState.create(tmp_path / "device", link, vault=VolatileVault()) as state:
        state.control(background=True)
        with (
            DeviceAPI(
                link.server, link.token, transport=transport, on_unauthorized=state.unauthorized
            ) as api,
            pytest.raises(ClientError, match="unauthorized"),
        ):
            api.post(route)
        assert state.connection() == link
        with pytest.raises(ClientError, match="background_denied"):
            state.check_local(background=True)


def test_state_reopens_with_an_authenticated_upload_and_no_cleartext(tmp_path, link):
    vault = VolatileVault()
    folder = tmp_path / "state"
    upload = {"text": "An imaginary day on Eris", "batch_id": "a"}
    with DeviceState.create(folder, link, vault=vault) as state:
        state.put("pending", "fictional-project", upload)
        with pytest.raises(ClientError, match="already_paired"):
            DeviceState.create(folder, link, vault=vault)
        with pytest.raises(RuntimeError), state.transaction():
            state.remove("pending", "fictional-project")
            raise RuntimeError
    assert len(vault.items) == 1
    assert link.token not in repr(link)
    data = (folder / "client.sqlite3").read_bytes()
    for private in (
        link.token,
        link.server,
        "fictional-project",
        upload["text"],
        *vault.items.values(),
    ):
        assert private.encode() not in data
    with pytest.raises(ClientError, match="vault_unavailable"):
        DeviceState.open(folder, vault=VolatileVault())
    with DeviceState.open(folder, vault=vault) as state:
        assert state.connection() == link
        assert list(state.all("pending")) == [("fictional-project", upload)]
        state.db.execute("UPDATE entries SET kind='other' WHERE kind='pending'")
        with pytest.raises(ClientError, match="invalid_state"):
            state.get("other", "fictional-project")
        state.forget(vault=vault)
        assert not vault.items
    with pytest.raises(ClientError, match="not_paired"):
        DeviceState.open(folder, vault=vault)
    with DeviceState.create(folder, link, vault=vault) as state:
        assert list(state.all("pending")) == []


def test_unavailable_vault_does_not_create_a_plaintext_fallback(tmp_path, link):
    vault = VolatileVault()
    vault.set_password = lambda *_: (_ for _ in ()).throw(OSError("fictional vault"))
    with pytest.raises(ClientError, match="vault_unavailable"):
        DeviceState.create(tmp_path / "state", link, vault=vault)
    with pytest.raises(ClientError, match="not_paired"):
        DeviceState.open(tmp_path / "state", vault=vault)
    assert not vault.items


@pytest.mark.parametrize(
    "value",
    [
        "http://library.invalid",
        "https://user@library.invalid",
        "https://library.invalid/data",
        "https://library.invalid/?example=hello",
        "https://library.invalid#section",
        "http://127.0.0.1:0",
        "https://a.invalid\\b.invalid",
        "http://localhost.invalid/",
        "http://loca\nlhost",
        "https://[a:b",
        "",
    ],
)
def test_invalid_origins_are_rejected(value):
    with pytest.raises(ClientError, match="invalid_server"):
        server_origin(value)


def test_device_auth_never_follows_redirects_and_does_not_reuse_cookies(link):
    paths = []

    def upstream(request: httpx.Request):
        paths.append(request.url.path)
        assert request.headers["X-Shiwen"] == "1"
        assert request.method == "POST"
        assert request.url.host == "library.invalid"
        assert "cookie" not in request.headers
        if request.url.path.endswith("/pair"):
            assert "authorization" not in request.headers
            assert json.loads(request.content) == {"code": "unused"}
            return httpx.Response(200, json={"device_id": link.device_id, "token": link.token})
        assert request.headers["authorization"] == f"Bearer {link.token}"
        if request.url.path.endswith("/plan"):
            return httpx.Response(200, headers={"set-cookie": "ignore=ignored"}, json={"paused": True})
        if request.url.path.endswith("/ingest"):
            return httpx.Response(307, headers={"Location": "https://elsewhere.invalid/"})
        if request.url.path.endswith("/review"):
            return httpx.Response(409, json={"code": "grade_conflict", "current": {"version": 9}})
        raise httpx.ReadTimeout("unavailable")

    transport = httpx.MockTransport(upstream)
    with DeviceAPI(link.server, transport=transport) as api:
        assert api.post("pair", {"code": "unused"})["token"] == link.token
        with pytest.raises(ClientError, match="invalid_request"):
            api.post("plan")
    with DeviceAPI(link.server, link.token, transport=transport) as api:
        assert api.post("plan") == {"paused": True}
        with pytest.raises(ClientError, match="invalid_reply"):
            api.post("ingest")
        with pytest.raises(ClientError, match="grade_conflict") as conflict:
            api.post("review")
        assert conflict.value.current == {"version": 9}
        with pytest.raises(ClientError, match="offline"):
            api.post("today")
        with pytest.raises(ClientError, match="invalid_request"):
            api.post("pair")
        with pytest.raises(ClientError, match="invalid_request"):
            api.post("https://elsewhere.invalid/")
    assert paths == [f"/api/device/{route}" for route in ("pair", "plan", "ingest", "review", "today")]


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_state_rejects_linked_database_and_sidecar_files(tmp_path, link, suffix):
    from shiwen.client.state import local_status

    root = tmp_path / "device"
    vault = VolatileVault()
    with DeviceState.create(root, link, vault=vault):
        pass
    if suffix:
        path = root / ("client.sqlite3" + suffix)
        path.write_bytes(b"isolated")
        path.chmod(0o600)
    else:
        path = root / "client.sqlite3"
    try:
        (tmp_path / "alias").hardlink_to(path)
    except OSError:
        pytest.skip("This temporary volume lacks hard link support")
    with pytest.raises(ClientError, match="unsafe_folder"):
        local_status(root)
    with pytest.raises(ClientError, match="unsafe_folder"):
        DeviceState.open(root, vault=vault)


def test_iterating_sealed_records_allows_removal_without_skipping(tmp_path, link):
    vault = VolatileVault()
    with DeviceState.create(tmp_path / "state", link, vault=vault) as state:
        with state.transaction():
            for n in range(80):
                state.put("pending", str(n), {"index": n})
        with state.transaction():
            records = []
            for key, entry in state.all("pending"):
                records.append(entry["index"])
                state.remove("pending", key)
        assert sorted(records) == list(range(80)) and not list(state.all("pending"))
