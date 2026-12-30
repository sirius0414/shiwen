"""ASGI composition root. Only the service process owns the library and model routes."""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import (
    admin_api,
    answer_check_api,
    auth,
    comparison_api,
    connection_api,
    device_api,
    feedback_api,
    governance,
    library_api,
    matches_api,
    model_api,
    review_api,
    separation,
    topic_api,
)
from .backup import BackupError
from .db import Database, Problem, digest
from .distill import api as distillation_api
from .gateway import Gateway, GatewayError, load_profiles
from .gateway.connections import Credentials
from .gateway.vault import Vault
from .sample import populate
from .worker import Pipeline

log = logging.getLogger("shiwen")
WEB = Path(__file__).resolve().parent / "static"
if not (WEB / "index.html").exists():
    WEB = WEB.parents[1] / "web" / "dist"


def now() -> int:
    return int(time.time())


@dataclass
class Service:
    database: Database
    gateway: Gateway
    pipeline: Pipeline
    clock: Callable[[], int]
    limiter: auth.Limiter
    demo: bool
    has_demo: bool
    setup_digest: str | None
    temporary: bool = False


def _service(
    path: Path,
    clock: Callable[[], int],
    *,
    demo: bool = False,
    has_demo: bool = False,
    setup_code: str | None = None,
    model_config: Path | None = None,
    create: bool = True,
) -> Service:
    database = Database(path)
    database.initialize(create=create)
    routes = load_profiles(model_config) if model_config and not demo else ()
    secrets = (
        None if demo else Credentials(Vault(path.absolute().with_name(path.name + ".connections")))
    )
    gateway = Gateway(database.connect, profiles=routes, clock=clock, credentials=secrets)
    return Service(
        database,
        gateway,
        Pipeline(database, gateway, clock),
        clock,
        auth.Limiter(),
        demo,
        has_demo,
        digest(setup_code) if setup_code else None,
    )


def _application(env: Service, lifespan=None) -> FastAPI:
    app = FastAPI(title="Shiwen", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.service = env
    app.state.pipeline = env.pipeline

    @app.exception_handler(Problem)
    async def error(_: Request, exc: Problem):
        body = {"code": exc.code}
        if exc.current is not None:
            body["current"] = exc.current
        return JSONResponse(body, exc.status)

    @app.exception_handler(BackupError)
    @app.exception_handler(GatewayError)
    async def failed(_: Request, exc: BackupError | GatewayError):
        return JSONResponse({"code": exc.code}, 409)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    async def invalid(_: Request, exc: Exception):
        return JSONResponse({"code": "invalid_input"}, 422)

    @app.exception_handler(sqlite3.Error)
    async def storage(_: Request, exc: sqlite3.Error):
        log.warning("Database error (%s)", type(exc).__name__)
        return JSONResponse({"code": "storage"}, 503)

    @app.get("/health")
    def health():
        with env.database.session() as db:
            db.execute("SELECT 1 FROM local_config LIMIT 1")
        return {"status": "ok"}

    for module in (
        auth,
        admin_api,
        device_api,
        governance,
        library_api,
        answer_check_api,
        comparison_api,
        matches_api,
        review_api,
        feedback_api,
        separation,
        model_api,
        connection_api,
        distillation_api,
        topic_api,
    ):
        app.include_router(module.router, prefix="/api")
    return app


def _web(app: FastAPI, web_dir: Path):
    if (web_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=web_dir, html=True))
    else:

        @app.get("/")
        def missing_build():
            return PlainTextResponse("请先构建网页。 Build the web application first.", 503)


def create_app(
    path: Path,
    *,
    demo: bool = False,
    temporary: bool = False,
    clock: Callable[[], int] = now,
    worker: bool = True,
    setup_code: str | None = None,
    model_config: Path | None = None,
    hosts: Sequence[str] = ("127.0.0.1", "localhost", "testserver"),
    web_dir: Path = WEB,
    require_https: bool = False,
    create: bool = True,
) -> FastAPI:
    owner = _service(
        path, clock, has_demo=demo, setup_code=setup_code, model_config=model_config, create=create
    )
    owner.temporary = temporary
    services = [owner]
    examples = TemporaryDirectory(prefix="shiwen-sample-") if demo else None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            if worker:
                for env in services:
                    env.pipeline.start()
            yield
        finally:
            if worker:
                for env in services:
                    env.pipeline.shutdown()
            if examples:
                examples.cleanup()
            if owner.gateway.credentials:
                owner.gateway.credentials.revoke()

    app = _application(owner, lifespan)
    if examples:
        env = _service(Path(examples.name) / "sample.sqlite3", clock, demo=True)
        populate(env)
        services.append(env)
        sample = _application(env)
        _web(sample, web_dir)
        app.mount("/demo", sample)
    _web(app, web_dir)
    app.add_middleware(auth.Guard, require_https=require_https)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(hosts), www_redirect=False)
    return app
