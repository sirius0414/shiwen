"""Owner-defined HTTPS connections. Browser grants never enter a portable snapshot."""

from __future__ import annotations

import os
import re
import secrets
import socket
import sqlite3
import sys
import threading
from contextvars import ContextVar
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import Field, SecretStr, model_validator

from ..contracts import Alias
from ..privacy import safe_for_model
from .config import GatewayError, Route, decode, digest, encode
from .transport import check, read_object, request
from .vault import Vault

caller: ContextVar[str] = ContextVar("gateway_browser_session", default="")
Protocol = Literal["responses", "chat"]
ReasoningEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
_EFFORT_KEY = "gateway.reasoning."
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._/+-]{0,159}")
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
MAX_CONNECTIONS = 32


def _public(address: str) -> bool:
    ip = ip_address(address)
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def endpoint(value: str) -> str:
    """Validate without resolving or probing an endpoint during configuration."""
    value = value.strip().rstrip("/")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if (
            parsed.scheme != "https"
            or not host
            or not value.isascii()
            or not value.isprintable()
            or len(value) > 512
            or any(c in value for c in " \\?#%@")
            or parsed.port == 0
            or parsed.netloc.endswith(":")
            or not re.fullmatch(r"[/A-Za-z0-9._~-]*", parsed.path)
            or any(part in (".", "..") for part in parsed.path.split("/"))
            or parsed.path.endswith(("/responses", "/models", "/chat/completions"))
        ):
            raise ValueError
        try:
            ip_address(host)
        except ValueError:
            if (
                "." not in host
                or host.endswith((".localhost", ".local", ".internal"))
                or not all(_HOST.fullmatch(label) for label in host.split("."))
                or len(host) > 253
                or not host.rsplit(".", 1)[1][0].isalpha()
            ):
                raise ValueError from None
        else:
            if not _public(host):
                raise ValueError
        return str(httpx.URL(value)).rstrip("/")
    except (ValueError, httpx.InvalidURL, UnicodeError):
        raise GatewayError("connection_url") from None


class PublicTransport(httpx.HTTPTransport):
    """Connect only to the validated address, keeping the provider's Host and TLS identity."""

    def __init__(self):
        super().__init__(trust_env=False)

    def handle_request(self, req: httpx.Request) -> httpx.Response:
        host = req.url.host
        try:
            addresses = [
                r[4][0] for r in socket.getaddrinfo(host, req.url.port or 443, type=socket.SOCK_STREAM)
            ]
        except (OSError, UnicodeError):
            raise GatewayError("offline") from None
        if not addresses or not all(_public(ip) for ip in addresses):
            raise GatewayError("connection_url")
        pinned = httpx.Request(
            req.method,
            req.url.copy_with(host=addresses[0]),
            headers=req.headers,
            stream=req.stream,
            extensions={**req.extensions, "sni_hostname": host},
        )
        return super().handle_request(pinned)


def available_models(base: str, key: str, transport: httpx.BaseTransport | None) -> list[str]:
    address = endpoint(base)
    with request(transport or PublicTransport(), "GET", address + "/models", bearer=key) as response:
        check(response)
        data = read_object(response, 2_000_000).get("data")
    if not isinstance(data, list):
        raise GatewayError("invalid_output")
    options = set()
    for record in data:
        name = record.get("id") if isinstance(record, dict) else None
        if (
            isinstance(name, str)
            and _MODEL.fullmatch(name)
            and key not in name
            and safe_for_model(name)
        ):
            options.add(name)
    if not options:
        raise GatewayError("no_connection_models")
    return sorted(options)[:2000]


class ConnectionRoute(Route):
    """Browser profiles have distinct credential slots even at the same provider."""

    id: str = Field(pattern=r"^web-[0-9a-f]{32}$")
    kind: Literal["compatible"] = "compatible"
    auth: Literal["system"] = "system"
    label: Alias
    protocol: Protocol
    reasoning_effort: ReasoningEffort | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    remember: bool
    slot: str = Field(pattern=r"^[a-f0-9]{32}$", repr=False)

    @model_validator(mode="after")
    def _web_route(self):
        if (
            self.operations != ["generate", "verify"]
            or (self.chat_completions and self.reasoning_effort == "max")
            or endpoint(self.base_url) != self.base_url
            or not self.label.strip()
            or not safe_for_model(self.label)
            or not safe_for_model(self.model)
        ):
            raise ValueError("invalid_connection")
        return self

    def binding(self, grant: str) -> str:
        return digest(self.model_dump(exclude={"label"}), grant)

    @property
    def account(self) -> str:
        return digest("browser", self.id, self.slot, self.protocol, self.base_url)

    @property
    def chat_completions(self) -> bool:
        return self.protocol == "chat"

    @property
    def unpriced(self) -> bool:
        return not self.paid

    @property
    def version(self) -> str:
        return digest(self.model_dump())

    def public(self) -> dict:
        return {
            "label": self.label,
            "protocol": self.protocol,
            "reasoning_effort": self.reasoning_effort,
            "base_url": self.base_url,
            "remember": self.remember,
            "format": self.format,
            "version": self.version,
            "unpriced": self.unpriced,
        }


def load(db: sqlite3.Connection, identity: str | None = None) -> list[ConnectionRoute]:
    query = """SELECT g.id, g.definition, c.value FROM gateway_connections g
               LEFT JOIN local_config c ON c.key = ? || g.id"""
    params = [_EFFORT_KEY]
    if identity is not None:
        query += " WHERE g.id=?"
        params.append(identity)
    routes = []
    try:
        for key, body, setting in db.execute(query, params):
            definition = decode(body)
            if setting is not None:
                preference = decode(setting)
                if preference.get("version") == digest(definition):
                    definition["reasoning_effort"] = preference.get("effort")
            route = ConnectionRoute.model_validate(definition)
            if key != route.id:
                raise GatewayError("invalid_config")
            routes.append(route)
    except (TypeError, ValueError, RecursionError):
        raise GatewayError("invalid_config") from None
    return routes


def save(db: sqlite3.Connection, old: ConnectionRoute | None, new: ConnectionRoute | None):
    if old:
        found = load(db, old.id)
        if found != [old]:
            raise GatewayError("stale")
        db.execute("DELETE FROM gateway_connections WHERE id=?", (old.id,))
        db.execute("DELETE FROM local_config WHERE key=?", (_EFFORT_KEY + old.id,))
    if new:
        rows = load(db)
        if len(rows) >= MAX_CONNECTIONS:
            raise GatewayError("connection_limit")
        if any(item.label.casefold() == new.label.casefold() for item in rows):
            raise GatewayError("connection_name")
        # Keep the closed route definition readable on rollback. Bind the optional
        # preference to that definition so an older editor cannot transfer it to a new model.
        definition = new.model_dump(exclude={"reasoning_effort"})
        db.execute("INSERT INTO gateway_connections VALUES(?,?)", (new.id, encode(definition).decode()))
        if new.reasoning_effort:
            setting = {"version": digest(definition), "effort": new.reasoning_effort}
            db.execute(
                "INSERT INTO local_config VALUES(?,?)",
                (_EFFORT_KEY + new.id, encode(setting).decode()),
            )


@dataclass(frozen=True, repr=False)
class _Temporary:
    owner: str
    expires: int
    stamp: str
    key: SecretStr


class Credentials:
    def __init__(self, vault: Vault):
        self.vault = vault
        self._memory: dict[str, _Temporary] = {}
        self._lock = threading.RLock()

    @property
    def can_remember(self) -> bool:
        # Secret Service needs a session bus. Headless hosts can still use session keys.
        return sys.platform in ("darwin", "win32") or bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS"))

    def revoke(self, owner: str | None = None):
        with self._lock:
            for key, value in list(self._memory.items()):
                if owner is None or value.owner == owner:
                    self._memory.pop(key)

    def put(self, route: ConnectionRoute, key: SecretStr, expires: int):
        if route.remember:
            try:
                self.vault.set_key(route, key.get_secret_value())
            except GatewayError:
                raise GatewayError("connection_vault") from None
            return
        with self._lock:
            if not caller.get():
                raise GatewayError("authorization")
            self._memory[route.account] = _Temporary(caller.get(), expires, secrets.token_hex(16), key)

    def forget(self, route: ConnectionRoute):
        if route.remember:
            self.vault.remove_key(route)
        else:
            with self._lock:
                self._memory.pop(route.account, None)

    def _temporary(self, route: ConnectionRoute, now: int) -> _Temporary | None:
        item = self._memory.get(route.account)
        if item and item.expires <= now:
            self._memory.pop(route.account)
            return None
        if item and item.owner == caller.get():
            return item
        return None

    def stamp(self, route: ConnectionRoute, now: int) -> str:
        if route.remember:
            return self.vault.stamp(route)
        with self._lock:
            item = self._temporary(route, now)
            return item.stamp if item else ""

    def session_missing(self, route: ConnectionRoute, now: int) -> bool:
        """A key owned by another browser is not a lost session key."""
        with self._lock:
            item = self._memory.get(route.account)
            return not route.remember and (item is None or item.expires <= now)

    def bearer(self, route: ConnectionRoute, grant: str, now: int) -> str:
        if route.remember:
            with self.vault.edit(route) as record:
                if grant and record.get("grant") == grant:
                    return record["key"]
        else:
            with self._lock:
                item = self._temporary(route, now)
                if item and item.stamp == grant:
                    return item.key.get_secret_value()
        raise GatewayError("credential")
