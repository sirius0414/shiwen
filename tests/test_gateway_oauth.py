"""Subscription protocol tests use an ephemeral issuer, transport and secret store."""

import json
import sqlite3
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from shiwen.gateway import Gateway, GatewayError, Route
from shiwen.gateway import subscription as auth
from shiwen.gateway.vault import Vault

PLAN = Route(id="plan", kind="plan", model="sample", operations=["generate", "verify"])
CALL = {
    "task_id": "t",
    "instructions": "Return JSON for the following weather station.",
    "payload": {"place": "Station 4"},
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {"unit": {"type": "string"}},
        "required": ["unit"],
    },
    "authorize": lambda: True,
}
CONF = {"generate": "plan", "allow_plan": True, "daily_calls": 20, "calls_per_minute": 20}
CALLBACK = "http://127.0.0.1:1/auth/callback"
ISSUED = "example-client"
GRANT = "synthetic-plan-example"
DONE = {
    "type": "response.completed",
    "response": {
        "status": "completed",
        "usage": {"input_tokens": 100, "output_tokens": 20},
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": '{"unit":"毫米"}'}],
            }
        ],
    },
}
DELTA = {"type": "response.output_text.delta", "delta": "ignore partial data"}


class FakeKeyring:
    key = None

    def get_password(self, name, label):
        return self.key

    def set_password(self, name, label, key):
        self.key = key


def event_stream(events):
    raw = ": start\r\n\r\n"
    raw += "".join("data: " + json.dumps(e, ensure_ascii=False) + "\r\n\r\n" for e in events)
    data = raw.encode()
    return httpx.Response(
        200,
        content=(data[i : i + 7] for i in range(0, len(data), 7)),
        headers={"Content-Type": "text/event-stream; charset=utf-8"},
    )


class Issuer:
    def __init__(self, key):
        self.key = key
        self.client_id = ISSUED
        self.nonce = ""
        self.claims = {}
        self.scopes = auth.SCOPES
        self.forms = []
        self.replies = [DELTA, DONE]
        self.metadata = {
            "issuer": auth.ISSUER,
            "jwks_uri": auth.ISSUER + "/jwks",
            "revocation_endpoint": auth.ISSUER + "/revoke",
        }
        self.revocation = 200
        self.admission = None
        self.refresh_error = None
        self.models = [
            {"slug": "internal", "visibility": "hide", "display_name": "Internal"},
            {"slug": PLAN.model, "visibility": "list", "display_name": "Sample text"},
        ]
        self.calls = []
        self.auth_urls = []
        self.revoke_data = None

    def callback(self, record, consent):
        attempt = auth.Attempt(record["host_id"], CALLBACK, record.get("client_id", auth.DYNAMIC))
        self.auth_urls.append(parse_qs(urlsplit(attempt.url(consent)).query))
        self.nonce = attempt.nonce
        return attempt, attempt.exchange(
            auth.CALLBACK
            + "?"
            + urlencode({"code": "abc", "state": attempt.state, "client_id": self.client_id})
        )

    def handle(self, request):
        self.calls.append(request)
        url = str(request.url)
        if url == auth.TOKEN:
            form = parse_qs(request.content.decode())
            self.forms.append(form)
            if form["grant_type"] == ["refresh_token"] and self.refresh_error:
                return httpx.Response(400, json={"error": self.refresh_error})
            now = int(time.time())
            claims = {
                "sub": "example-identity",
                "iss": auth.ISSUER,
                "aud": self.client_id,
                "iat": now,
                "nonce": self.nonce,
                "exp": now + 120,
                "email": "fiction@example.invalid",
                **self.claims,
            }
            signed = jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "example-key"})
            return httpx.Response(
                200,
                json={
                    "id_token": signed,
                    "access_token": GRANT,
                    "refresh_token": f"renew-{len(self.forms)}",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "scope": self.scopes,
                },
            )
        if url == auth.DISCOVERY:
            return httpx.Response(200, json=self.metadata)
        if url == auth.ISSUER + "/jwks":
            jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
            return httpx.Response(200, json={"keys": [{**jwk, "kid": "example-key", "use": "sig"}]})
        if url == auth.ISSUER + "/revoke":
            self.revoke_data = parse_qs(request.content.decode())
            return httpx.Response(self.revocation)
        assert request.headers["Authorization"] == "Bearer " + GRANT
        if url == auth.OPENAI + "/models":
            return httpx.Response(200, json={"models": self.models})
        assert url == auth.OPENAI + "/responses"
        if self.admission:
            return self.admission
        return event_stream(self.replies)


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def rig(tmp_path, signing_key, monkeypatch):
    issuer = Issuer(signing_key)
    monkeypatch.setattr(auth, "_callback", issuer.callback)
    vault = Vault(tmp_path / "models.json", backend=FakeKeyring())
    transport = httpx.MockTransport(issuer.handle)

    def connect():
        return sqlite3.connect(tmp_path / "library.sqlite", isolation_level=None)

    with closing(connect()) as db:
        db.executescript((Path(__file__).parents[1] / "shiwen/gateway/schema.sql").read_text())
    gateway = Gateway(connect, [PLAN], vault=vault, transport=transport)
    return issuer, vault, gateway


def activate(rig):
    provider, vault, gateway = rig
    choices = auth.login(PLAN, vault, transport=gateway.transport)
    assert choices == [(PLAN.model, "Sample text")]
    gateway.configure(CONF)
    return provider, vault, gateway


def test_dynamic_registration_pkce_catalog_and_terminal(rig):
    provider, vault, gateway = activate(rig)
    (url,) = provider.auth_urls
    (form,) = provider.forms
    assert url["agent_name_hint"] == ["Shiwen"]
    assert url["client_id"] == [auth.DYNAMIC]
    assert url["scope"] == [auth.SCOPES]
    assert url["ext_agent_host_id"][0].startswith("urn:uuid:")
    assert form["client_id"] == [ISSUED]
    assert url["code_challenge"] == [auth._challenge(form["code_verifier"][0])]
    assert url["code_challenge_method"] == ["S256"]
    assert form["redirect_uri"] == [CALLBACK]
    assert form["resource"] == [auth.OPENAI]
    assert "client_secret" not in form
    assert GRANT.encode() not in vault.path.read_bytes()
    assert GRANT not in json.dumps(gateway.status())
    assert gateway.generate(**CALL) == {"unit": "毫米"}
    body = json.loads(provider.calls[-1].content)
    assert set(body) == {"store", "stream", "instructions", "input", "model", "text"}
    assert body["stream"] is True and body["store"] is False
    assert body["model"] == PLAN.model
    assert isinstance(body["input"], list)
    assert gateway.status()["usage"]["output_tokens"] == 20
    assert gateway.status()["usage"]["cost_micros"] == 0
    assert auth.logout(PLAN, vault, transport=gateway.transport)
    assert provider.revoke_data["token"] == ["renew-1"]
    with pytest.raises(GatewayError, match="credential"):
        gateway.generate(**CALL)
    auth.login(PLAN, vault, transport=gateway.transport)
    assert provider.auth_urls[-1]["client_id"] == [ISSUED]
    assert provider.auth_urls[-1]["ext_agent_host_id"] == url["ext_agent_host_id"]
    assert "agent_name_hint" not in provider.auth_urls[-1]
    assert provider.auth_urls[-1]["state"] != url["state"]
    with pytest.raises(GatewayError, match="stale"):
        gateway.generate(**CALL)


def test_scope_declined_then_reconsent(rig):
    provider, vault, gateway = rig
    provider.scopes = "openid profile email"
    with pytest.raises(GatewayError, match="consent"):
        auth.login(PLAN, vault, transport=gateway.transport)
    with pytest.raises(GatewayError, match="credential"):
        gateway.configure(CONF)
    assert not vault.stamp(PLAN)
    assert not any(str(r.url).startswith(auth.OPENAI) for r in provider.calls)
    provider.scopes = auth.SCOPES
    auth.login(PLAN, vault, transport=gateway.transport, consent=True)
    assert provider.auth_urls[-1]["prompt"] == ["consent"]


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "wrong"},
        {"exp": 10},
        {"iss": "https://other.invalid"},
        {"nonce": "wrong"},
        {"azp": "wrong"},
        {"sub": ""},
    ],
)
def test_identity_constraints_before_saving_grant(claims, rig):
    provider, vault, gateway = rig
    provider.claims = claims
    with pytest.raises(GatewayError, match="credential"):
        auth.login(PLAN, vault, transport=gateway.transport)
    assert not vault.stamp(PLAN)


def test_discovery_confined_to_issuer_and_remote_logout_uncertain(rig):
    provider, vault, gateway = activate(rig)
    provider.metadata["revocation_endpoint"] = "https://other.invalid/revoke"
    assert not auth.logout(PLAN, vault, transport=gateway.transport)
    assert not vault.stamp(PLAN)
    assert provider.revoke_data is None


def test_rotating_refresh_serialized_under_concurrency(rig):
    provider, vault, gateway = activate(rig)
    assert Counter(str(req.url) for req in provider.calls) == {
        auth.TOKEN: 1,
        auth.DISCOVERY: 1,
        auth.ISSUER + "/jwks": 1,
        auth.OPENAI + "/models": 1,
    }
    initial = len(provider.calls)
    with vault.edit(PLAN) as record:
        record["expires"] = 1

    def submit(i):
        return gateway.generate(**(CALL | {"task_id": str(i)}))

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(submit, range(4))) == [{"unit": "毫米"}] * 4
    assert Counter(str(req.url) for req in provider.calls[initial:]) == {
        auth.TOKEN: 1,
        auth.DISCOVERY: 1,
        auth.ISSUER + "/jwks": 1,
        auth.OPENAI + "/models": 4,
        auth.OPENAI + "/responses": 4,
    }
    assert gateway.status()["usage"]["calls"] == 4
    assert gateway.status()["usage"]["attempts_last_minute"] == 4
    assert len(provider.forms) == 2
    assert provider.forms[-1]["grant_type"] == ["refresh_token"]
    assert provider.forms[-1]["refresh_token"] == ["renew-1"]
    assert "scope" not in provider.forms[-1]
    assert auth.logout(PLAN, vault, transport=gateway.transport)
    assert provider.revoke_data["token"] == ["renew-2"]


def test_revoked_session_never_calls_inference(rig):
    provider, vault, gateway = activate(rig)
    with vault.edit(PLAN) as record:
        record["expires"] = 1
    provider.refresh_error = "invalid_grant"
    with pytest.raises(GatewayError):
        gateway.generate(**CALL)
    assert not vault.stamp(PLAN)
    assert not any(r.url.path.endswith("/responses") for r in provider.calls)


def test_selected_model_not_visible(rig):
    provider, _, gateway = activate(rig)
    provider.models[-1]["visibility"] = "hide"
    with pytest.raises(GatewayError, match="unsupported"):
        gateway.generate(**CALL)
    assert not any(r.url.path.endswith("/responses") for r in provider.calls)


@pytest.mark.parametrize(
    ("events", "code"),
    [
        ([DELTA], "incomplete"),
        ([{"type": "response.incomplete"}], "incomplete"),
        (
            [
                DELTA,
                {
                    "type": "response.failed",
                    "response": {"error": {"code": "subscription_sharing_usage_limit_exceeded"}},
                },
            ],
            "quota",
        ),
        (
            [
                DELTA,
                {
                    "type": "response.failed",
                    "response": {"error": {"code": "subscription_sharing_usage_unavailable"}},
                },
            ],
            "offline",
        ),
        (
            [{"type": "response.output_item.added", "item": {"type": "function_call"}}, DONE],
            "invalid_output",
        ),
        ([{"type": "error", "code": "other"}], "provider"),
        (
            [
                {
                    "type": "response.completed",
                    "response": {
                        "status": "completed",
                        "output": [
                            {"type": "message", "role": "assistant", "content": [{"type": "refusal"}]}
                        ],
                    },
                }
            ],
            "refused",
        ),
    ],
)
def test_no_partial_delivery_or_replay(events, code, rig):
    provider, _, gateway = activate(rig)
    provider.replies = events
    with pytest.raises(GatewayError, match=code) as result:
        gateway.generate(**CALL)
    assert not result.value.retryable
    count = len(provider.calls)
    with pytest.raises(GatewayError, match="unknown_usage"):
        gateway.generate(**CALL)
    if code == "quota":
        with pytest.raises(GatewayError, match="quota"):
            gateway.generate(**(CALL | {"task_id": "other"}))
    assert len(provider.calls) == count


def test_quota_error_freezes_same_registration_and_never_falls_back(rig):
    provider, _, gateway = activate(rig)
    provider.admission = httpx.Response(
        429, json={"error": {"code": "subscription_sharing_usage_limit_exceeded"}}
    )
    with pytest.raises(GatewayError, match="quota"):
        gateway.generate(**CALL)
    count = len(provider.calls)
    with pytest.raises(GatewayError, match="quota"):
        gateway.generate(**(CALL | {"task_id": "second"}))
    assert len(provider.calls) == count


def test_callbacks_reject_unbound_issuers_and_invalid_state():
    attempt = auth.Attempt("host", CALLBACK)
    for target in [
        "?state=x",
        "?code=abc",
        f"?state={attempt.state}&code=abc",
        f"?state={attempt.state}&client_id=x&code=a&code=b",
        f"?state={attempt.state}&client_id=x&code=a&iss=other",
    ]:
        with pytest.raises(GatewayError, match="credential"):
            attempt.exchange(auth.CALLBACK + target)
    with pytest.raises(GatewayError, match="consent"):
        attempt.exchange(auth.CALLBACK + f"?state={attempt.state}&error=access_denied")
    returning = auth.Attempt("host", CALLBACK, ISSUED)
    with pytest.raises(GatewayError, match="credential"):
        returning.exchange(auth.CALLBACK + f"?state={returning.state}&code=abc&client_id=wrong")
    assert (
        returning.exchange(auth.CALLBACK + f"?state={returning.state}&code=abc")["client_id"] == ISSUED
    )


def test_browser_callback_round_trip(monkeypatch):
    events = []
    threads = []

    def browser(url):
        args = parse_qs(urlsplit(url).query)
        callback = args["redirect_uri"][0]
        assert urlsplit(callback).hostname == "127.0.0.1"

        def visit():
            with httpx.Client(trust_env=False) as client:
                bad = client.get(callback, params={"state": "invalid"})
                events.append(bad.status_code)
                good = client.get(
                    callback, params={"state": args["state"][0], "code": "sample", "client_id": ISSUED}
                )
                events.append((good.status_code, good.headers["cache-control"], "sample" in good.text))

        thread = Thread(target=visit, daemon=True)
        thread.start()
        threads.append(thread)
        return True

    monkeypatch.setattr(auth.webbrowser, "open_new", browser)
    try:
        _, form = auth._callback({"host_id": "host"}, False)
    except PermissionError:
        pytest.skip("loopback sockets not permitted")
    for thread in threads:
        thread.join(timeout=2)
    assert form["client_id"] == ISSUED
    assert events == [400, (200, "no-store", False)]


def test_multiple_plan_profiles_are_isolated_and_share_only_the_host(rig):
    provider, vault, initial = activate(rig)
    alternate = Route(
        id="review", profile="alternate", kind="plan", model=PLAN.model, operations=["verify"]
    )
    provider.client_id = "second-client"
    provider.claims = {"sub": "another-identity"}
    provider.models[-1]["display_name"] = "Another sample"
    auth.login(alternate, vault, transport=initial.transport)
    assert vault.stamp(PLAN) and vault.stamp(alternate)
    assert vault.stamp(PLAN) != vault.stamp(alternate)
    first, second = provider.auth_urls
    assert first["ext_agent_host_id"] == second["ext_agent_host_id"]
    assert first["client_id"] == second["client_id"] == [auth.DYNAMIC]
    gateway = Gateway(initial.connect, [PLAN, alternate], vault=vault, transport=initial.transport)
    profiles = gateway.status()["routes"]
    assert [(item["profile"], item["display_name"]) for item in profiles] == [
        ("default", "Sample text"),
        ("alternate", "Another sample"),
    ]
    visible = json.dumps(profiles)
    assert "another-identity" not in visible and "second-client" not in visible
    assert "fiction@" not in visible and GRANT not in visible
    auth.logout(PLAN, vault, transport=gateway.transport)
    assert not vault.stamp(PLAN) and vault.stamp(alternate)
    assert provider.revoke_data["token"] == ["renew-1"]
    assert auth.models(alternate, vault, transport=gateway.transport) == [
        (PLAN.model, "Another sample")
    ]
    assert auth.logout(alternate, vault, transport=gateway.transport)
    assert provider.revoke_data["token"] == ["renew-2"]


def test_duplicate_issued_registration_cannot_be_claimed_by_a_second_label(rig):
    _, vault, gateway = activate(rig)
    previous = vault.stamp(PLAN)
    extra = Route(id="other", profile="other", kind="plan", model=PLAN.model, operations=["generate"])
    with pytest.raises(GatewayError, match="credential"):
        auth.login(extra, vault, transport=gateway.transport)
    assert not vault.stamp(extra) and vault.stamp(PLAN) == previous


def test_signin_cannot_replace_the_verified_identity_for_a_saved_profile(rig):
    provider, vault, gateway = activate(rig)
    assert auth.logout(PLAN, vault, transport=gateway.transport)
    provider.claims = {"sub": "different-identity"}
    with pytest.raises(GatewayError, match="credential"):
        auth.login(PLAN, vault, transport=gateway.transport)
    assert not vault.stamp(PLAN)


def test_revocation_retries_only_transient_failures(rig, monkeypatch):
    provider, vault, gateway = activate(rig)
    provider.revocation = 503
    waits = []
    monkeypatch.setattr(auth.time, "sleep", waits.append)
    assert not auth.logout(PLAN, vault, transport=gateway.transport)
    assert not vault.stamp(PLAN)
    assert len([req for req in provider.calls if req.url.path == "/revoke"]) == 3
    assert waits == [0.25, 0.5]
