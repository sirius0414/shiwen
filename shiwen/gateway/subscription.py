"""App-specific Sign in with ChatGPT for a user-controlled local server."""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
import webbrowser
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt

from .config import OPENAI, GatewayError, Route
from .transport import check, error_code, failure, read_object, request
from .vault import Vault

ISSUER = "https://auth.openai.com"
AUTH = ISSUER + "/api/accounts/authorize"
TOKEN = ISSUER + "/api/accounts/oauth/token"
DISCOVERY = ISSUER + "/.well-known/openid-configuration"
DYNAMIC = "dynamic_agent_client"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
REQUIRED = {"resource.invoke", "chatgpt.tokens.use.direct"}
_REAUTH = {
    "invalid_grant",
    "invalid_refresh_token",
    "token_expired",
    "refresh_token_expired",
    "refresh_token_invalidated",
    "refresh_token_reused",
}
CALLBACK = "/auth/callback"
LOOPBACK = "127.0.0.1"


def _require(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or not value.isascii()
        or not value.isprintable()
        or " " in value
    ):
        raise GatewayError("credential")
    return value


def _opaque() -> str:
    return secrets.token_urlsafe(32)


def _challenge(verifier: str) -> str:
    value = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _matches(left: str, right: str) -> bool:
    return secrets.compare_digest(left.encode(), right.encode())


@dataclass(frozen=True, repr=False)
class Attempt:
    host_id: str
    redirect: str
    client_id: str = DYNAMIC
    state: str = field(default_factory=_opaque)
    nonce: str = field(default_factory=_opaque)
    verifier: str = field(default_factory=_opaque)

    def url(self, consent: bool = False) -> str:
        params = {
            "client_id": self.client_id,
            "ext_agent_host_id": self.host_id,
            "redirect_uri": self.redirect,
            "response_type": "code",
            "resource": OPENAI,
            "scope": SCOPES,
            "state": self.state,
            "nonce": self.nonce,
            "code_challenge_method": "S256",
            "code_challenge": _challenge(self.verifier),
        }
        if self.client_id == DYNAMIC:
            params["agent_name_hint"] = "Shiwen"
        elif consent:
            params["prompt"] = "consent"
        return AUTH + "?" + urlencode(params)

    def exchange(self, target: str) -> dict:
        url = urlsplit(target)
        params = parse_qs(url.query, keep_blank_values=True, max_num_fields=24)
        if (
            url.path != CALLBACK
            or url.scheme
            or url.netloc
            or url.fragment
            or any(len(items) != 1 for items in params.values())
            or not _matches(params.get("state", [""])[0], self.state)
            or params.get("iss", [ISSUER])[0] != ISSUER
        ):
            raise GatewayError("credential")
        if "error" in params:
            raise GatewayError("consent")
        client_id = _require(params.get("client_id", [self.client_id])[0])
        if client_id == DYNAMIC or (self.client_id != DYNAMIC and self.client_id != client_id):
            raise GatewayError("credential")
        return {
            "client_id": client_id,
            "grant_type": "authorization_code",
            "code": _require(params.get("code", [""])[0]),
            "code_verifier": self.verifier,
            "redirect_uri": self.redirect,
            "resource": OPENAI,
        }


def _callback(record: dict, consent: bool) -> tuple[Attempt, dict]:
    """The browser returns only to an ephemeral listener on the server machine."""
    result: list[dict | GatewayError] = []

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(3.0)

        def do_GET(self):
            try:
                if self.headers.get("Host") != authority:
                    raise GatewayError("credential")
                result.append(attempt.exchange(self.path))
            except GatewayError as error:
                if error.code == "consent":
                    result.append(error)
            except ValueError:
                pass
            self.send_response(200 if result else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'")
            self.end_headers()
            self.wfile.write("Return to Shiwen to check the result. 请回到拾问查看结果。".encode())

    class Listener(HTTPServer):
        def handle_error(self, *args):
            # The default handler prints request details to stderr.
            pass

    with Listener((LOOPBACK, 0), Callback) as listener:
        authority = f"{LOOPBACK}:{listener.server_port}"
        attempt = Attempt(
            record["host_id"], f"http://{authority}{CALLBACK}", record.get("client_id", DYNAMIC)
        )
        if not webbrowser.open_new(attempt.url(consent)):
            raise GatewayError("credential")
        deadline = time.monotonic() + 180
        listener.timeout = 0.5
        while not result and time.monotonic() < deadline:
            listener.handle_request()
    if not result:
        raise GatewayError("timeout")
    if isinstance(result[0], GatewayError):
        raise result[0]
    return attempt, result[0]


def _discover(transport, name: str) -> str:
    with request(transport, "GET", DISCOVERY) as response:
        check(response)
        document = read_object(response, 65_536)
    uri = document.get(name)
    if document.get("issuer") != ISSUER or not isinstance(uri, str) or not uri.startswith(ISSUER + "/"):
        raise GatewayError("credential")
    return uri


def _identity(transport, token: str, client_id: str, nonce: str | None) -> str:
    """Accept a signed ID token from the fixed issuer for this registration only."""
    with request(transport, "GET", _discover(transport, "jwks_uri")) as response:
        check(response)
        keys = read_object(response, 131_072).get("keys")
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not isinstance(keys, list):
            raise GatewayError("credential")
        kid = _require(header.get("kid"))
        eligible = [
            k
            for k in keys
            if isinstance(k, dict)
            and k.get("kid") == kid
            and k.get("kty") == "RSA"
            and k.get("use", "sig") == "sig"
            and k.get("alg", "RS256") == "RS256"
        ]
        if len(eligible) != 1:
            raise GatewayError("credential")
        key = jwt.PyJWK.from_dict(eligible[0], algorithm="RS256")
        claims = jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
        if nonce is not None and not _matches(_require(claims.get("nonce")), nonce):
            raise GatewayError("credential")
        audiences = claims.get("aud")
        if ("azp" in claims or (isinstance(audiences, list) and len(audiences) > 1)) and (
            claims.get("azp") != client_id
        ):
            raise GatewayError("credential")
        return _require(claims.get("sub"))
    except (jwt.PyJWTError, TypeError, ValueError, KeyError):
        raise GatewayError("credential") from None


def _forget(record: dict):
    for name in set(record) - {"host_id", "subject", "client_id"}:
        record.pop(name)


def _update(record: dict, form: dict, transport, now: int, attempt: Attempt | None):
    with request(transport, "POST", TOKEN, data=form) as response:
        body = read_object(response, 131_072)
        if response.status_code != 200:
            if attempt is None and error_code(body) in _REAUTH:
                _forget(record)
                raise GatewayError("credential")
            raise failure(error_code(body), http=response.status_code)
    client_id = form["client_id"]
    if attempt is not None or body.get("id_token"):
        subject = _identity(
            transport, _require(body.get("id_token")), client_id, attempt.nonce if attempt else None
        )
        if record.get("subject", subject) != subject:
            raise GatewayError("credential")
        record.update(subject=subject, client_id=client_id, id_token=body["id_token"])
    expires = body.get("expires_in")
    if (
        not isinstance(body.get("token_type"), str)
        or body["token_type"].lower() != "bearer"
        or type(expires) is not int
        or not 0 < expires <= 86_400
    ):
        raise GatewayError("credential")
    scope = body.get("scope", record.get("scope") if attempt is None else None)
    if not isinstance(scope, str) or not REQUIRED.issubset(scope.split()):
        _forget(record)
        raise GatewayError("consent")
    record.update(
        access=_require(body.get("access_token")),
        refresh=_require(body.get("refresh_token")),
        scope=scope,
        expires=now + expires,
        grant=_opaque() if attempt is not None else record["grant"],
    )


def login(route: Route, vault: Vault, *, consent=False, transport=None) -> list[tuple[str, str]]:
    if route.kind != "plan":
        raise GatewayError("invalid_config")
    host_id = vault.host_id()
    with vault.edit(route, create=True) as record:
        if record.get("grant"):
            raise GatewayError("credential")
        record.setdefault("host_id", host_id)
        record["pending"] = pending = _opaque()
        hints = {key: record[key] for key in ("host_id", "client_id") if key in record}
    attempt, form = _callback(hints, consent)
    with vault.edit(route) as record:
        if record.get("pending") != pending:
            raise GatewayError("stale")
        record.pop("pending")
        _update(record, form, transport, int(time.time()), attempt)
        bearer, grant = record["access"], record["grant"]
    choices = _catalog(transport, bearer)
    vault.save_choices(route, grant, choices)
    return choices


def _catalog(transport: httpx.BaseTransport | None, bearer: str) -> list[tuple[str, str]]:
    with request(transport, "GET", OPENAI + "/models", bearer=bearer) as response:
        check(response)
        models = read_object(response).get("models")
    if not isinstance(models, list):
        raise GatewayError("invalid_output")
    return [
        (row["slug"], row.get("display_name", row["slug"]))
        for row in models
        if isinstance(row, dict)
        and row.get("visibility") == "list"
        and isinstance(row.get("slug"), str)
        and row["slug"].isprintable()
        and len(row["slug"]) <= 160
        and isinstance(row.get("display_name"), str)
        and row["display_name"].isprintable()
        and len(row["display_name"]) <= 160
    ]


def _access(route: Route, vault: Vault, stamp: str, now: int, transport) -> str:
    with vault.edit(route) as record:
        if not stamp or record.get("grant") != stamp:
            raise GatewayError("stale")
        if route.kind != "plan":
            return _require(record.get("key"))
        if not REQUIRED.issubset(record.get("scope", "").split()):
            raise GatewayError("consent")
        if record.get("expires", 0) <= now + 60:
            _update(
                record,
                {
                    "grant_type": "refresh_token",
                    "client_id": record["client_id"],
                    "refresh_token": record["refresh"],
                    "resource": OPENAI,
                },
                transport,
                now,
                None,
            )
        return _require(record.get("access"))


def models(route: Route, vault: Vault, *, transport=None) -> list[tuple[str, str]]:
    if route.kind != "plan":
        raise GatewayError("invalid_config")
    stamp = vault.stamp(route)
    bearer = _access(route, vault, stamp, int(time.time()), transport)
    choices = _catalog(transport, bearer)
    vault.save_choices(route, stamp, choices)
    return choices


def token(route: Route, vault: Vault, stamp: str, now: int, transport=None) -> str:
    bearer = _access(route, vault, stamp, now, transport)
    if route.kind == "plan":
        choices = _catalog(transport, bearer)
        vault.save_choices(route, stamp, choices)
        if route.model not in dict(choices):
            raise GatewayError("unsupported")
    return bearer


def logout(route: Route, vault: Vault, *, transport=None) -> bool:
    """Clear locally even if remote revocation cannot be confirmed."""
    if route.kind != "plan":
        raise GatewayError("invalid_config")
    with vault.edit(route) as record:
        refresh, client_id = record.get("refresh"), record.get("client_id")
        _forget(record)
    if not refresh:
        return True
    form = {"token": refresh, "token_type_hint": "refresh_token", "client_id": client_id}
    for attempt in range(3):
        if attempt:
            time.sleep(0.25 * 2 ** (attempt - 1))
        try:
            url = _discover(transport, "revocation_endpoint")
            with request(transport, "POST", url, data=form) as response:
                if response.status_code < 500:
                    return response.status_code == 200
        except GatewayError as error:
            if error.code not in {"offline", "timeout", "unknown_usage", "provider"}:
                return False
    return False
