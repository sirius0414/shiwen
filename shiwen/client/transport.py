"""Only JSON on the device API. Never forward a bearer to a redirect or a proxy."""

from __future__ import annotations

import json
import re
import ssl
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Self
from urllib.parse import urlsplit

import httpx

from .errors import ClientError

if TYPE_CHECKING:
    from .state import DeviceState

_ROUTES = frozenset(
    {"plan", "verify", "ingest", "access", "lookup", "search", "today", "review", "delivered"}
)
_MAX_RESPONSE = 4 * 1024 * 1024


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def server_origin(value: str) -> str:
    try:
        parsed = urlsplit(value)
        url = httpx.URL(value)
        if (
            not value.isascii()
            or any(ord(char) <= 32 or ord(char) == 127 for char in value)
            or any(char in value for char in "\\@%?#")
            or parsed.path not in ("", "/")
            or not parsed.hostname
            or parsed.port == 0
            or url.host != parsed.hostname
            or not (
                parsed.scheme == "https"
                or (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1"))
            )
        ):
            raise ValueError
    except (ValueError, httpx.InvalidURL):
        raise ClientError("invalid_server") from None
    return str(url).rstrip("/")


class DeviceAPI:
    def __init__(
        self,
        server: str,
        token: str | None = None,
        *,
        timeout: float = 20,
        transport: httpx.BaseTransport | None = None,
        verify: ssl.SSLContext | bool = True,
        on_unauthorized: Callable[[], None] | None = None,
    ):
        if verify is not True and not isinstance(verify, ssl.SSLContext):
            raise ClientError("invalid_server")
        if isinstance(verify, ssl.SSLContext) and (
            not verify.check_hostname or verify.verify_mode != ssl.CERT_REQUIRED
        ):
            raise ClientError("invalid_server")
        if token is not None and not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,2048}", token):
            raise ClientError("invalid_pairing")
        headers = {"X-Shiwen": "1", "Accept-Encoding": "identity"}
        if token:
            headers["Authorization"] = "Bearer " + token
        self.paired = bool(token)
        self._on_unauthorized = on_unauthorized
        self.http = httpx.Client(
            base_url=server_origin(server) + "/api/device/",
            headers=headers,
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
            transport=transport,
            verify=verify,
        )

    def bind_device(self, state: DeviceState) -> None:
        """A rejected bearer must never change a different local pairing."""
        link = state.connection()
        if (
            self.http.base_url != httpx.URL(server_origin(link.server) + "/api/device/")
            or self.http.headers.get("authorization") != "Bearer " + link.token
        ):
            raise ClientError("invalid_pairing")
        self._on_unauthorized = state.unauthorized

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.http.close()

    def post(
        self,
        route: str,
        payload: dict[str, Any] | None = None,
        *,
        background: bool = False,
        replay: bool = False,
    ) -> dict[str, Any]:
        if route not in (_ROUTES if self.paired else {"pair"}):
            raise ClientError("invalid_request")
        if (background or replay) and route != "ingest":
            raise ClientError("invalid_request")
        headers = {"X-Shiwen-Background": "1"} if background else {}
        if replay:
            headers["X-Shiwen-Replay"] = "1"
        if route == "plan":
            headers["X-Shiwen-Metadata"] = "1"
        try:
            with self.http.stream("POST", route, json=payload or {}, headers=headers) as response:
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ClientError("invalid_reply")
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > _MAX_RESPONSE:
                        raise ClientError("invalid_reply")
                    data.extend(chunk)
                status = response.status_code
                try:
                    reply = json.loads(data, object_pairs_hook=_unique)
                except (ValueError, RecursionError):
                    reply = None
                if 200 <= status < 300 and isinstance(reply, dict):
                    return reply
                obj = reply if isinstance(reply, dict) else {}
                code = obj.get("code")
                if status == 401 or code == "unauthorized":
                    content_type = response.headers.get("content-type", "").split(";")[0].strip()
                    if (
                        status != 401
                        or not self.paired
                        or "www-authenticate" in response.headers
                        or content_type.lower() != "application/json"
                        or obj != {"code": "unauthorized"}
                    ):
                        raise ClientError("invalid_reply", status=status)
                    if self._on_unauthorized:
                        self._on_unauthorized()
                if not isinstance(code, str) or not re.fullmatch("[a-z_]{1,64}", code):
                    code = "invalid_reply" if status < 400 else "rejected"
                current = obj.get("current")
                raise ClientError(
                    code, status=status, current=current if isinstance(current, dict) else None
                )
        except (OSError, httpx.HTTPError):
            raise ClientError("offline") from None
        finally:
            self.http.cookies.clear()
