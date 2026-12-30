"""Separate, expiring browser sessions and one-time enrollment for private devices."""

from __future__ import annotations

import asyncio
import secrets
import sqlite3
import threading
from collections import deque
from contextlib import contextmanager
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field
from starlette.types import ASGIApp, Receive, Scope, Send

from .contracts import Input
from .db import Problem, digest, get, put, val
from .gateway.connections import caller

COOKIE = "shiwen_session"
EXPIRY = 14 * 86400
MAX_BODY = 8 * 1024 * 1024
SMALL_BODY = 8 * 1024
STANDARD_BODY = 256 * 1024
BODY_TIMEOUT = 60
AUTH_ROUTES = {
    "/api/setup",
    "/api/login",
    "/api/logout",
    "/api/account/password",
    "/api/account/logout-others",
    "/api/device/pair",
}
HASHER = PasswordHasher()
Password = Annotated[str, Field(min_length=12, max_length=256)]


class Login(Input):
    password: str = Field(min_length=1, max_length=256)


class Setup(Input):
    password: Password
    code: str | None = Field(default=None, max_length=256)


class Limiter:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.hits: dict[str, deque[int]] = {}

    def attempt(self, key: str, now: int) -> None:
        with self.lock:
            recent = self.hits.setdefault(key, deque())
            while recent and recent[0] + 60 <= now:
                recent.popleft()
            if len(recent) >= 8:
                raise Problem("rate_limit", 429)
            recent.append(now)


class Guard:
    """Check origin before parsing any user-supplied JSON, including streamed bodies."""

    def __init__(self, app: ASGIApp, require_https: bool = False):
        self.app = app
        self.require_https = require_https

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        api = scope["path"].startswith(("/api/", "/demo/api/"))
        headers = request.headers

        async def secure(message):
            if message["type"] == "http.response.start":
                message["headers"].extend(
                    [
                        (b"x-content-type-options", b"nosniff"),
                        (b"x-frame-options", b"DENY"),
                        (b"referrer-policy", b"no-referrer"),
                        (b"cache-control", b"no-store"),
                        (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
                        (
                            b"content-security-policy",
                            b"default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'",
                        ),
                    ]
                )
            await send(message)

        async def deny(code: str, status: int):
            await JSONResponse({"code": code}, status)(scope, receive, secure)

        if self.require_https and scope["scheme"] != "https":
            await deny("https_required", 403)
            return
        if not api:
            await self.app(scope, receive, secure)
            return
        origin = headers.get("origin")
        expected = f"{scope['scheme']}://{headers.get('host', '')}"
        if (
            headers.get("x-shiwen") != "1"
            or (origin and origin.lower() != expected.lower())
            or headers.get("sec-fetch-site", "same-origin") not in {"same-origin", "none"}
        ):
            await deny("origin", 403)
            return
        body_receive = receive
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            if (
                request.method != "DELETE"
                and headers.get("content-type", "").split(";")[0].strip() != "application/json"
            ):
                await deny("json_required", 415)
                return
            path = scope["path"].removeprefix("/demo").rstrip("/")
            limit = (
                SMALL_BODY
                if path in AUTH_ROUTES
                else MAX_BODY
                if path == "/api/device/ingest"
                else STANDARD_BODY
            )
            length = headers.get("content-length")
            if length is not None:
                if len(length) > 20 or not length.isascii() or not length.isdecimal():
                    await deny("invalid_input", 400)
                    return
                if int(length) > limit:
                    await deny("too_large", 413)
                    return
            body = bytearray()
            try:
                async with asyncio.timeout(BODY_TIMEOUT):
                    while True:
                        incoming = await receive()
                        if incoming["type"] == "http.disconnect":
                            return
                        chunk = incoming.get("body", b"")
                        if len(body) + len(chunk) > limit:
                            await deny("too_large", 413)
                            return
                        body.extend(chunk)
                        if not incoming.get("more_body"):
                            break
            except TimeoutError:
                await deny("timeout", 408)
                return
            used = False

            async def replay():
                nonlocal used
                if used:
                    return await receive()
                used = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            body_receive = replay

        token = caller.set(digest("session", request.cookies.get(COOKIE, "")))
        try:
            await self.app(scope, body_receive, secure)
        finally:
            caller.reset(token)


def service(request: Request):
    return request.app.state.service


def logged_in(db: sqlite3.Connection, request: Request) -> bool:
    env = service(request)
    token = request.cookies.get(COOKIE)
    return env.demo or bool(
        token
        and val(
            db,
            "SELECT 1 FROM sessions WHERE digest=? AND expires_at>?",
            (digest("session", token), env.clock()),
        )
    )


@contextmanager
def session(request: Request, write: bool = False):
    env = service(request)
    with env.database.session(write) as db:
        if not logged_in(db, request):
            raise Problem("unauthorized", 401)
        yield db


def status(db: sqlite3.Connection, request: Request, *, authenticated: bool | None = None) -> dict:
    env = service(request)
    initial = not env.demo and not env.temporary and not get(db, "password")
    return {
        "authenticated": logged_in(db, request) if authenticated is None else authenticated,
        "demo": env.demo,
        "setup": initial,
        "code_required": bool(initial and env.setup_digest),
        "has_demo": env.has_demo,
        **({"temporary": True} if env.temporary else {}),
    }


def _issue(db: sqlite3.Connection, request: Request, response: Response) -> dict:
    now = service(request).clock()
    token = secrets.token_urlsafe(36)
    db.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
    db.execute("INSERT INTO sessions VALUES(?,?)", (digest("session", token), now + EXPIRY))
    response.set_cookie(
        COOKIE,
        token,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
        max_age=EXPIRY,
        path="/api",
    )
    return status(db, request, authenticated=True)


router = APIRouter()


@router.get("/session")
def current(request: Request):
    with service(request).database.session() as db:
        return status(db, request)


@router.post("/setup")
def setup(data: Setup, request: Request, response: Response):
    env = service(request)
    env.limiter.attempt("setup", env.clock())
    if (
        env.demo
        or env.temporary
        or (env.setup_digest and not secrets.compare_digest(env.setup_digest, digest(data.code or "")))
    ):
        raise Problem("invalid_setup", 403)
    if len(data.password.strip()) < 12:
        raise Problem("weak_password")
    with env.database.session() as db:
        if get(db, "password"):
            raise Problem("already_setup", 409)
    encoded = HASHER.hash(data.password)
    with env.database.session(True) as db:
        if get(db, "password"):
            raise Problem("already_setup", 409)
        put(db, "password", encoded)
        return _issue(db, request, response)


@router.post("/login")
def login(data: Login, request: Request, response: Response):
    env = service(request)
    env.limiter.attempt("login", env.clock())
    with env.database.session() as db:
        password = get(db, "password")
    try:
        if not password or not HASHER.verify(password, data.password):
            raise Problem("invalid_login", 401)
    except (Argon2Error, InvalidHashError):
        raise Problem("invalid_login", 401) from None
    with env.database.session(True) as db:
        if get(db, "password") != password:
            raise Problem("invalid_login", 401)
        return _issue(db, request, response)


@router.post("/logout")
def logout(request: Request, response: Response):
    with service(request).database.session(True) as db:
        db.execute(
            "DELETE FROM sessions WHERE digest=?", (digest("session", request.cookies.get(COOKIE, "")),)
        )
        response.delete_cookie(COOKIE, path="/api")
        if credentials := service(request).gateway.credentials:
            credentials.revoke(caller.get())
        return status(db, request, authenticated=False)


class Replacement(Login):
    new_password: Password


def _manage(data: Login, request: Request, response: Response) -> dict:
    env = service(request)
    if env.demo:
        raise Problem("demo", 403)
    with session(request) as db:
        current = get(db, "password")
    env.limiter.attempt("manage", env.clock())
    try:
        if not current or not HASHER.verify(current, data.password):
            raise Problem("invalid_password", 403)
    except (Argon2Error, InvalidHashError):
        raise Problem("invalid_password", 403) from None
    replacement = None
    if isinstance(data, Replacement):
        if len(data.new_password.strip()) < 12 or data.new_password == data.password:
            raise Problem("weak_password")
        replacement = HASHER.hash(data.new_password)
    # A simultaneous change or revocation must win over a slow password check.
    with session(request, write=True) as db:
        if get(db, "password") != current:
            raise Problem("unauthorized", 401)
        count = val(db, "SELECT count(*) FROM sessions WHERE expires_at>?", (env.clock(),))
        if replacement is not None:
            put(db, "password", replacement)
        db.execute("DELETE FROM sessions")
        if credentials := env.gateway.credentials:
            credentials.revoke()
        _issue(db, request, response)
        return {"revoked": max(0, count - 1)}


@router.post("/account/password")
def password(data: Replacement, request: Request, response: Response):
    return _manage(data, request, response)


@router.post("/account/logout-others")
def logout_others(data: Login, request: Request, response: Response):
    return _manage(data, request, response)
