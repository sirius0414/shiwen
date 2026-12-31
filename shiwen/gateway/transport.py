"""A bounded, single-attempt HTTP transport for the configured recipient."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from email.utils import parsedate_to_datetime

import httpx

from .config import GatewayError, decode

MAX_REPLY = 4 * 1024 * 1024


def _retry_after(header: str | None) -> int | None:
    if not header:
        return None
    try:
        delay = (
            int(header) if header.isdigit() else parsedate_to_datetime(header).timestamp() - time.time()
        )
        return min(31_536_000, max(1, int(delay) + (0 if isinstance(delay, int) else 1)))
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def failure(code: object, *, http: int = 0, retry: str | None = None) -> GatewayError:
    """Translate only known signals. Never expose an upstream error body."""
    if code in (
        "insufficient_quota",
        "subscription_sharing_usage_limit_exceeded",
        "billing_hard_limit_reached",
    ):
        return GatewayError("quota")
    if code in ("subscription_sharing_user_unavailable", "subscription_sharing_usage_unavailable"):
        return GatewayError("offline", retryable=True, retry_after=_retry_after(retry))
    if http == 429:
        return GatewayError("rate_limit", retryable=True, retry_after=_retry_after(retry) or 60)
    if http in (401, 403) or code in (
        "subscription_sharing_user_not_eligible",
        "subscription_sharing_invalid_user",
        "chatpass_v2_scope_not_authorized",
        "chatpass_v2_invalid_authorization_context",
    ):
        return GatewayError("credential")
    if http in (400, 404, 405, 411, 413, 415, 422) or 300 <= http < 400:
        return GatewayError("unsupported")
    return GatewayError("provider")


# Keep HTTPX request URLs and HTTP Core header dumps out of application logs.
# A context-local switch leaves unrelated clients and workers unaffected.
_private = ContextVar("gateway_private_transport", default=False)


def _log_public(record: logging.LogRecord) -> bool:
    return not _private.get()


for _name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2"):
    logging.getLogger(_name).addFilter(_log_public)


@contextmanager
def _private_transport():
    token = _private.set(True)
    try:
        yield
    finally:
        _private.reset(token)


@contextmanager
def request(
    transport: httpx.BaseTransport | None,
    method: str,
    url: str,
    *,
    bearer: str = "",
    data: dict | None = None,
    payload: bytes | None = None,
    stream: bool = False,
    trial: bool = False,
) -> Iterator[httpx.Response]:
    headers = {
        "Accept": "text/event-stream" if stream else "application/json",
        "Accept-Encoding": "identity",
    }
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    if payload is not None:
        headers["Content-Type"] = "application/json"
    try:
        with (
            _private_transport(),
            httpx.Client(
                transport=transport,
                follow_redirects=False,
                trust_env=False,
                # A non-streaming extraction can take longer to produce its first byte.
                # Keep the read window below the NAS proxy's idle limit.
                timeout=httpx.Timeout(30.0, connect=6.0, read=70.0 if trial else 30.0),
            ) as client,
            client.stream(method, url, headers=headers, data=data, content=payload) as response,
        ):
            yield response
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        raise GatewayError("offline", retryable=True) from None
    except httpx.TimeoutException:
        raise GatewayError("timeout") from None
    except (httpx.HTTPError, OSError):
        raise GatewayError("unknown_usage") from None


def bounded(response: httpx.Response, limit: int = MAX_REPLY) -> Iterator[bytes]:
    remaining = limit
    deadline = time.monotonic() + 90
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise GatewayError("unsupported")
    for chunk in response.iter_bytes():
        if time.monotonic() > deadline:
            raise GatewayError("timeout")
        remaining -= len(chunk)
        if remaining < 0:
            raise GatewayError("too_large")
        yield chunk


def read_object(response: httpx.Response, limit: int = MAX_REPLY) -> dict:
    try:
        return decode(b"".join(bounded(response, limit)))
    except (TypeError, ValueError, RecursionError):
        raise GatewayError("invalid_output") from None


def error_code(body: dict) -> str:
    error = body.get("error")
    if isinstance(error, dict):
        error = error.get("code")
    return error if isinstance(error, str) else ""


def check(response: httpx.Response):
    if response.status_code == 200:
        return
    code = ""
    try:
        code = error_code(read_object(response, 65_536))
    except GatewayError:
        pass
    raise failure(code, http=response.status_code, retry=response.headers.get("Retry-After"))
