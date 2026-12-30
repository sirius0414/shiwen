"""Owner-defined connections and metered probes on isolated synthetic services."""

import json
import socket
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from test_distill import draft, reading
from test_distill_api import begin, post, sample
from test_gateway import CHAT, RESPONSE, SyntheticStore
from test_workflow_gateway import NOW, Workflow

from shiwen import auth, devices
from shiwen.api import create_app
from shiwen.contracts import ScopePatch
from shiwen.db import digest
from shiwen.gateway import GatewayError
from shiwen.gateway import connections as links

ROOT = "/api/models/connections"
BASE = "https://provider.invalid/v1"
KEY = "inert-example"
ENDPOINT = {"base_url": BASE, "protocol": "responses", "api_key": KEY, "expected_revision": 0}
SETUP = ENDPOINT | {
    "model": "sample-text",
    "label": "Example",
    "activate": True,
    "allow_charges": True,
    "daily_calls": 6,
}


def dispatch(req, rig):
    rig.calls.append(req)
    if rig.response is not None:
        return rig.response
    if req.method == "GET":
        return httpx.Response(200, json={"data": [{"id": n} for n in ("z", "a", "a", "a b", KEY)]})
    body = json.loads(req.content)
    chat = "messages" in body
    content = body["messages"][1] if chat else body["input"][0]
    data = json.loads(content["content"])
    assert set(data) == {"numbers"} and len(data["numbers"]) == 2
    answer = json.dumps({"answer": sum(data["numbers"]) + rig.offset})
    result = deepcopy(CHAT if chat else RESPONSE)
    if hasattr(rig, "reported"):
        result["model"] = rig.reported
    if chat:
        result["choices"][0]["message"]["content"] = answer
    else:
        result["output"][1]["content"][0]["text"] = answer
    if rig.unmetered:
        result.pop("usage")
    return httpx.Response(200, json=result)


@pytest.fixture
def owner(tmp_path):
    flow = Workflow(tmp_path / "test.sqlite", configure=False)
    app = create_app(
        flow.db.path, worker=False, clock=lambda: flow.now, hosts=("localhost", "server.invalid")
    )
    env = app.state.service
    env.gateway.credentials.vault._backend = SyntheticStore()
    with env.database.session(True) as db:
        for token in ("primary", "other"):
            db.execute("INSERT INTO sessions VALUES (?,?)", (digest("session", token), NOW + 1200))
    with TestClient(app, base_url="http://localhost", headers={"X-Shiwen": "1"}) as web:
        web.cookies.set(auth.COOKIE, "primary")
        rig = SimpleNamespace(
            web=web, flow=flow, env=env, calls=[], offset=0, response=None, unmetered=False
        )
        env.gateway.transport = httpx.MockTransport(lambda req: dispatch(req, rig))
        yield rig


def send(owner, suffix="", body=SETUP, error=None):
    response = owner.web.post(ROOT + suffix, json=body)
    assert KEY not in response.text
    if error:
        assert response.is_error and response.json() == {"code": error}, response.text
    else:
        assert response.status_code == 200, response.text
    return response.json()


def state(owner):
    result = owner.web.get("/api/models")
    assert result.status_code == 200 and KEY not in result.text
    return result.json()


def ref(saved):
    return {"id": saved["id"], "version": saved["version"], "expected_revision": saved["revision"]}


def probe(owner, saved, error=None, attempt="1"):
    return send(owner, "/test", ref(saved) | {"request_id": attempt * 32}, error)


@pytest.mark.parametrize("chat", [True, False])
@pytest.mark.parametrize("priced", [True, False])
def test_probe_reaches_selected_generation_endpoint_and_checks_billing(owner, chat, priced):
    details = SETUP.copy()
    if chat:
        details.update(protocol="chat", format="json_object")
    if priced:
        details.update(input_micros=1_000_000, output_micros=2_000_000, daily_cost_micros=1_000_000)
    saved = send(owner, body=details)
    data = state(owner)
    assert not owner.calls and not data["config"]["background"]
    assert data["config"]["generate"] == saved["id"]
    assert data["routes"][0]["ready"]
    assert data["routes"][0]["connection"]["unpriced"] != priced
    assert data["usage"]["calls"] == 0
    check = probe(owner, saved)
    assert len(owner.calls) == 1 and check["answer"] == sum(check["numbers"])
    assert check["model_match"] == "unreported"
    req = owner.calls[0]
    assert req.method == "POST" and req.headers["authorization"] == "Bearer " + KEY
    assert req.url == BASE + ("/chat/completions" if chat else "/responses")
    body = json.loads(req.content)
    assert not {"reasoning", "reasoning_effort"}.intersection(body)
    if chat:
        assert body["response_format"] == {"type": "json_object"}
    else:
        assert body["store"] is False and body["text"]["format"]["strict"]
    assert check["usage"]["input_tokens"] == (12 if chat else 1200)
    assert check["usage"]["output_tokens"] == (3 if chat else 300)
    assert check["usage"]["cost_micros"] == ((18 if chat else 1800) if priced else None)
    assert state(owner)["usage"]["unpriced"] == int(not priced)
    probe(owner, saved, "duplicate")
    assert len(owner.calls) == 1
    with owner.env.database.session() as db:
        assert KEY not in "\n".join(db.iterdump())


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize("effort", ["none", "minimal", "low", "medium", "high", "xhigh", "max"])
def test_effort_is_explicit_and_protocol_specific(owner, protocol, effort):
    details = SETUP | {"protocol": protocol, "reasoning_effort": effort}
    if protocol == "chat" and effort == "max":
        send(owner, body=details, error="invalid_config")
        assert not owner.calls and not state(owner)["routes"]
        return
    saved = send(owner, body=details)
    assert state(owner)["routes"][0]["connection"]["reasoning_effort"] == effort
    assert not owner.calls
    probe(owner, saved)
    (request,) = owner.calls
    data = json.loads(request.content)
    if protocol == "chat":
        assert data["reasoning_effort"] == effort and "reasoning" not in data
    else:
        assert data["reasoning"] == {"effort": effort} and "reasoning_effort" not in data
    with owner.env.database.session() as db:
        assert KEY not in "\n".join(db.iterdump())
        (record,) = db.execute("SELECT definition FROM gateway_connections").fetchone()
        assert "reasoning_effort" not in json.loads(record)
    send(owner, "/remove", ref(saved))
    with owner.env.database.session() as db:
        assert not db.execute(
            "SELECT 1 FROM local_config WHERE key LIKE 'gateway.reasoning.%'"
        ).fetchall()


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_extraction_uses_the_probed_route_and_effort_for_both_passes(owner, protocol):
    owner.flow.collect()
    owner.flow.worker.drain()
    details = {"protocol": protocol, "model": "group/sample-text", "reasoning_effort": "high"}
    saved = send(owner, body=SETUP | details)
    owner.reported = "sample-text"
    probe(owner, saved)
    with owner.env.database.session(True) as db:
        devices.patch_scope(db, owner.flow.scope, ScopePatch(allow_model=True), NOW)
    owner.options = {
        "language": "en",
        "scopes": [owner.flow.scope],
        "expected_revision": saved["revision"],
    }

    def respond(request):
        owner.calls.append(request)
        body = json.loads(request.content)
        chat = protocol == "chat"
        message = body["messages"][1] if chat else body["input"][0]
        packet = json.loads(message["content"])
        answer = json.dumps(reading(packet) if "core" in packet else draft(packet))
        result = deepcopy(CHAT if chat else RESPONSE)
        result["model"] = owner.reported
        if chat:
            result["choices"][0]["message"]["content"] = answer
        else:
            result["output"][1]["content"][0]["text"] = answer
        return httpx.Response(200, json=result)

    owner.env.gateway.transport = httpx.MockTransport(respond)
    action = begin(owner, sample(owner))
    first = post(owner, "/next", action)
    assert first["usage"]["reading"] == 1
    second = post(owner, "/next", action | {"cursor": first["cursor"]})
    assert second["state"] == "complete" and second["usage"]["synthesis"] == 1
    assert len(owner.calls) == 3
    for request in owner.calls:
        body = json.loads(request.content)
        assert body["model"] == details["model"]
        if protocol == "chat":
            assert body["reasoning_effort"] == "high" and "reasoning" not in body
        else:
            assert body["reasoning"] == {"effort": "high"} and "reasoning_effort" not in body


def test_edit_effort_keeps_grant_but_invalidates_old_requests_and_can_be_reset(owner):
    first = send(owner)
    with owner.env.database.session(True) as db:
        devices.patch_scope(db, owner.flow.scope, ScopePatch(allow_model=True), NOW)
        (route,) = links.load(db)
        (record,) = db.execute("SELECT definition FROM gateway_connections").fetchone()
        assert first["version"] == links.digest(json.loads(record))
    edit = SETUP | ref(first)
    edit.pop("api_key")
    send(owner, body=edit | {"reasoning_effort": "unsupported"}, error="invalid_input")
    second = send(owner, body=edit | {"reasoning_effort": "low"})
    assert second["revision"] > first["revision"] and second["version"] != first["version"]
    probe(owner, first, "stale_config")
    assert not owner.calls
    with owner.env.database.session() as db:
        (current,) = links.load(db)
        assert current.account == route.account and current.reasoning_effort == "low"
        assert db.execute("SELECT allow_model FROM scopes").fetchone()[0]
    # An editor that predates this option cannot accidentally reset the same model.
    preserved = send(owner, body=edit | ref(second))
    assert preserved == second
    probe(owner, preserved)
    assert json.loads(owner.calls[-1].content)["reasoning"] == {"effort": "low"}
    reset = send(owner, body=edit | ref(preserved) | {"reasoning_effort": None})
    assert reset["version"] == first["version"] and reset["revision"] > second["revision"]
    assert state(owner)["routes"][0]["connection"]["reasoning_effort"] is None
    probe(owner, reset)
    assert "reasoning" not in json.loads(owner.calls[-1].content)


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize(
    ("reported", "match"),
    [
        ("group/sample-text", "exact"),
        ("group/sample-text-2025-01-01", "version"),
        ("sample-text", "unprefixed"),
        ("sample-text-2025-01-01", "unprefixed"),
    ],
)
def test_probe_preserves_requested_route_and_checks_the_returned_name(owner, protocol, reported, match):
    model = "group/sample-text"
    saved = send(owner, body=SETUP | {"protocol": protocol, "model": model})
    owner.reported = reported
    receipt = probe(owner, saved)
    assert receipt["model"] == model and receipt["model_match"] == match
    assert receipt["answer"] == sum(receipt["numbers"])
    (request,) = owner.calls
    assert json.loads(request.content)["model"] == model
    assert state(owner)["usage"]["calls"] == 1


@pytest.mark.parametrize(
    ("model", "reported"),
    [
        ("group/sample-text", "other/sample-text"),
        ("group/sample-text", "sample-text-latest"),
        ("group/sample-text", "sample"),
        ("group/sample-text", "group/other"),
        ("group/sample-text", None),
        ("group/sample-text", KEY),
        ("sample-text", "group/sample-text"),
        ("sample-text", "other"),
        ("group/team/sample-text", "sample-text"),
        ("group/", ""),
    ],
)
def test_probe_rejects_other_models_without_echoing_provider_fields(owner, model, reported):
    saved = send(owner, body=SETUP | {"model": model})
    owner.reported = reported
    probe(owner, saved, "connection_model_mismatch")
    assert len(owner.calls) == 1 and state(owner)["usage"]["calls"] == 1
    assert state(owner)["last_code"] == "invalid_output"


@pytest.mark.parametrize(
    ("value", "error"),
    [
        (None, "connection_message"),
        (KEY, "connection_json"),
        ('{"answer":1,"answer":2}', "connection_json"),
        ('{"answer":"42"}', "connection_schema"),
        ('{"answer":42,"extra":true}', "connection_schema"),
    ],
)
def test_probe_distinguishes_response_failures_without_repeating_inference(owner, value, error):
    saved = send(owner, body=SETUP | {"model": "group/sample-text"})
    body = deepcopy(RESPONSE)
    body["model"] = "sample-text"
    if value is None:
        body["output"] = []
    else:
        body["output"][1]["content"][0]["text"] = value
    owner.response = httpx.Response(200, json=body)
    probe(owner, saved, error)
    assert len(owner.calls) == 1 and state(owner)["usage"]["calls"] == 1


def test_probe_handles_invalid_http_body_without_echoing_raw_text(owner):
    saved = send(owner)
    owner.response = httpx.Response(200, text=KEY)
    probe(owner, saved, "connection_response")
    assert len(owner.calls) == 1 and state(owner)["usage"]["uncertain"] == 1


def test_unprefixed_model_still_has_to_answer_correctly(owner):
    saved = send(owner, body=SETUP | {"model": "group/sample-text"})
    owner.reported = "sample-text"
    owner.offset = 1
    probe(owner, saved, "connection_answer")
    assert len(owner.calls) == 1


def test_list_only_returns_valid_ids_and_never_creates_an_inference(owner):
    assert send(owner, "/models", ENDPOINT) == {"models": ["a", "z"]}
    assert owner.calls[0].url == BASE + "/models" and owner.calls[0].method == "GET"
    assert not state(owner)["routes"]
    saved = send(owner)
    reuse = ENDPOINT | ref(saved)
    reuse.pop("api_key")
    assert send(owner, "/models", reuse) == {"models": ["a", "z"]}
    for delta in ({"protocol": "chat"}, {"base_url": "https://second.invalid/v1"}):
        send(owner, "/models", reuse | delta, "connection_key")
    assert len(owner.calls) == 2 and state(owner)["usage"]["calls"] == 0
    assert not owner.env.gateway.credentials.vault.path.exists()


def test_incorrect_completion_is_not_verified_or_refunded(owner):
    saved = send(owner)
    owner.offset = 1
    probe(owner, saved, "connection_answer")
    assert state(owner)["usage"]["calls"] == 1
    owner.offset = 0
    owner.unmetered = True
    report = probe(owner, saved, attempt="2")
    assert not report["usage"]["metered"] and report["usage"]["cost_micros"] is None
    assert state(owner)["usage"]["uncertain"] == 1


@pytest.mark.parametrize(
    ("status", "error"), [(401, "credential"), (307, "unsupported"), (200, "provider")]
)
def test_untrusted_provider_errors_and_redirects_do_not_leak_or_pass(owner, status, error):
    saved = send(owner)
    owner.response = httpx.Response(
        status, headers={"location": "https://other.invalid/"}, json={"error": KEY}
    )
    probe(owner, saved, error)
    assert len(owner.calls) == 1


def test_stale_requests_session_lifetime_and_key_rotation(owner):
    first = send(owner)
    owner.web.cookies.set(auth.COOKIE, "other")
    assert not state(owner)["routes"][0]["ready"]
    probe(owner, first, "credential")
    owner.web.cookies.set(auth.COOKIE, "primary")
    assert state(owner)["routes"][0]["ready"]
    with owner.env.database.session(True) as db:
        assert not db.execute("SELECT allow_model FROM scopes").fetchone()[0]
        devices.patch_scope(db, owner.flow.scope, ScopePatch(allow_model=True), NOW)
    payload = SETUP | ref(first)
    payload.pop("api_key")
    send(owner, body=payload | {"remember": True}, error="connection_key")
    send(owner, body=payload | {"base_url": "https://new.invalid/v1"}, error="connection_key")
    renamed = send(owner, body=payload | {"label": "Renamed"})
    assert renamed["revision"] == first["revision"] and renamed["version"] != first["version"]
    with owner.env.database.session() as db:
        assert db.execute("SELECT allow_model FROM scopes").fetchone()[0]
    probe(owner, first, "stale_config")
    changed = send(owner, body=payload | ref(renamed) | {"api_key": "rotated-example"})
    assert changed["revision"] > first["revision"]
    with owner.env.database.session() as db:
        assert not db.execute("SELECT allow_model FROM scopes").fetchone()[0]
    probe(owner, renamed, "stale_config")
    assert not owner.calls
    probe(owner, changed)
    assert owner.calls[0].headers["authorization"] == "Bearer rotated-example"
    assert owner.web.post("/api/logout", json={}).is_success
    assert not owner.env.gateway.credentials._memory
    send(owner, error="unauthorized")


def test_encrypted_server_key_can_be_removed_and_unselected(owner):
    saved = send(owner, body=SETUP | {"remember": True})
    vault = owner.env.gateway.credentials.vault
    assert vault.path.exists() and KEY.encode() not in vault.path.read_bytes()
    owner.web.cookies.set(auth.COOKIE, "other")
    probe(owner, saved)
    send(owner, "/remove", ref(saved))
    data = state(owner)
    assert not data["routes"] and not data["config"]["generate"] and not data["config"]["daily_calls"]
    with vault._db(read=True) as db:
        assert not db.execute("SELECT * FROM credentials").fetchall()
    assert data["usage"]["unpriced"] == 1


def test_inactive_connections_duplicate_names_and_failed_transactions(owner):
    first = send(owner, body=SETUP | {"activate": False, "allow_charges": False})
    assert not state(owner)["config"]["generate"]
    probe(owner, first, "disabled_model")
    send(owner, error="connection_name")
    assert len(owner.env.gateway.credentials._memory) == 1
    assert not state(owner)["config"]["generate"]
    second = send(owner, body=SETUP | {"label": "Another"})
    first["revision"] = second["revision"]
    probe(owner, first, "connection_inactive")
    assert state(owner)["config"]["generate"] == second["id"] and not owner.calls


def test_require_current_owner_and_trusted_origin(owner):
    send(owner, body=SETUP | {"expected_revision": 7}, error="stale_config")
    send(owner, body=SETUP | {"allow_charges": False}, error="consent")
    send(owner, body=SETUP | {"api_key": KEY + " "}, error="connection_key")
    send(owner, body=SETUP | {"input_micros": 2}, error="connection_prices")
    send(owner, body=SETUP | {"input_micros": 2, "output_micros": 1}, error="budget")
    send(owner, body=SETUP | {"daily_cost_micros": 3}, error="connection_prices")
    send(owner, body=SETUP | {"model": KEY}, error="invalid_config")
    send(owner, body=SETUP | {"protocol": KEY}, error="invalid_input")
    res = owner.web.post("http://server.invalid" + ROOT, json=SETUP)
    assert res.json()["code"] == "https_required"
    owner.web.headers["origin"] = "https://other.invalid"
    send(owner, error="origin")
    del owner.web.headers["origin"]
    owner.env.temporary = True
    send(owner, error="authorization")
    assert not state(owner)["routes"] and not owner.calls


def test_unpriced_requests_need_consent_and_cannot_bypass_money_cap(owner):
    saved = send(owner)
    settings = state(owner)["config"] | {"expected_revision": saved["revision"]}
    for delta, code in [
        ({"allow_paid": False}, "consent"),
        ({"background": True}, "connection_foreground"),
        ({"daily_cost_micros": 20}, "connection_prices"),
    ]:
        res = owner.web.put("/api/models", json=settings | delta)
        assert res.json()["code"] == code
    tight = send(owner, body=SETUP | ref(saved) | {"daily_calls": 1})
    probe(owner, tight)
    probe(owner, tight, "budget", attempt="2")
    assert len(owner.calls) == 1


@pytest.mark.parametrize(
    "url",
    [
        "http://provider.invalid/v1",
        "https://localhost/v1",
        "https://[::1]/v1",
        "https://127.0.0.1/v1",
        "https://host.internal/v1",
        "https://name@provider.invalid/",
        BASE + "?credentials=none",
        BASE + "#test",
        BASE + "/responses",
        BASE + "/chat/completions",
        BASE + "/../a",
        BASE + "/models",
        BASE + "/%2e",
        BASE + "/" + KEY,
    ],
)
def test_bad_base_urls_fail_before_network_or_storage(owner, url):
    send(owner, "/models", ENDPOINT | {"base_url": url}, "connection_url")
    send(owner, body=SETUP | {"base_url": url}, error="connection_url")
    assert not owner.calls and not state(owner)["routes"]


def test_transport_rejects_private_dns_and_pins_public_address(monkeypatch):
    destinations = []

    def handle(self, request):
        destinations.append(request)
        return httpx.Response(200, json={"data": [{"id": "a"}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    addresses = ["127.0.0.1"]
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *args, **kwargs: [(0, 0, 0, "", (ip, 443)) for ip in addresses]
    )
    with pytest.raises(GatewayError, match="connection_url"):
        links.available_models(BASE, KEY, None)
    assert not destinations
    monkeypatch.setattr(links, "_public", lambda ip: ip == "192.0.2.1")
    addresses.append("192.0.2.1")
    with pytest.raises(GatewayError, match="connection_url"):
        links.available_models(BASE, KEY, None)
    addresses.pop(0)
    assert links.available_models(BASE, KEY, None) == ["a"]
    (req,) = destinations
    assert req.url.host == "192.0.2.1" and req.headers["host"] == "provider.invalid"
    assert req.extensions["sni_hostname"] == "provider.invalid"
