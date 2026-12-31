"""Permission checks, short budget transactions and provider dispatch."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from pydantic import ValidationError

from . import connections, protocol, subscription
from .config import (
    OPERATIONS,
    GatewayError,
    Operation,
    Profiles,
    Route,
    Settings,
    decode,
    digest,
    encode,
)
from .connections import ConnectionRoute, Credentials, PublicTransport
from .vault import Vault


@dataclass(frozen=True)
class _Policy:
    revision: int
    settings: Settings
    bindings: dict


def _policy(conn: sqlite3.Connection) -> _Policy:
    row = conn.execute(
        "SELECT revision,settings,bindings FROM gateway_settings WHERE singleton=1"
    ).fetchone()
    if not row:
        return _Policy(0, Settings(), {})
    return _Policy(row[0], Settings.model_validate(decode(row[1])), decode(row[2]))


def _day(now: int) -> str:
    return datetime.fromtimestamp(now, ZoneInfo("Asia/Shanghai")).date().isoformat()


def _recent_attempts(conn: sqlite3.Connection, now: int) -> tuple[int, int | None]:
    # Bound retries and rejected requests as well as billable inference.
    recent, first = conn.execute(
        "SELECT COUNT(*), MIN(started_at) FROM gateway_attempts WHERE started_at > ?",
        (now - 60,),
    ).fetchone()
    return recent, first


def _usage(conn: sqlite3.Connection, now: int) -> dict:
    day = _day(now)
    row = conn.execute(
        """SELECT COUNT(*), COALESCE(SUM(cost_micros),0),
                  COALESCE(SUM(state IN ('uncertain','reserved') OR metered=0),0),
                  COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0)
             FROM gateway_attempts WHERE day=? AND state <> 'unsent'""",
        (day,),
    ).fetchone()
    return {
        "day": day,
        "calls": row[0],
        "cost_micros": row[1],
        "uncertain": row[2],
        "input_tokens": row[3],
        "output_tokens": row[4],
    }


def _prior_reason(db: sqlite3.Connection, key: str) -> Literal["duplicate", "unknown_usage"] | None:
    prior = db.execute(
        "SELECT state FROM gateway_attempts WHERE task_key=? AND state <> 'unsent'", (key,)
    ).fetchone()
    if not prior:
        return None
    return "unknown_usage" if prior[0] in ("reserved", "uncertain") else "duplicate"


def _check_unbilled(db: sqlite3.Connection, key: str) -> None:
    if reason := _prior_reason(db, key):
        raise GatewayError(reason)


def _task_key(operation: Operation, task_id: str) -> str:
    if not isinstance(task_id, str) or not task_id or len(task_id) > 2048:
        raise GatewayError("invalid_config")
    return digest(operation, task_id)


def replay_block(
    db: sqlite3.Connection, operation: Operation, task_id: str
) -> Literal["duplicate", "unknown_usage"] | None:
    """Describe a previous dispatch without contacting a provider or reserving any budget."""
    return _prior_reason(db, _task_key(operation, task_id))


def _estimate(operation: Operation, route: Route, query: protocol.Query) -> int:
    output = 0 if operation == "embed" else route.max_output_tokens
    return route.cost(len(query.data) + 256, output)


def _check_access(authorize: Callable[[], bool]):
    if not callable(authorize) or authorize() is not True:
        raise GatewayError("authorization")


class Gateway:
    """A task identifier addresses a single logical provider call, including retries."""

    def __init__(
        self,
        connect: Callable[[], sqlite3.Connection],
        profiles: Profiles | Sequence[Route] = (),
        *,
        clock: Callable[[], float] = time.time,
        vault: Vault | None = None,
        transport: httpx.BaseTransport | None = None,
        credentials: Credentials | None = None,
    ):
        self.connect = connect
        self.clock = clock
        self.transport = transport
        self.credentials = credentials
        if isinstance(profiles, Profiles):
            vault = vault or Vault(profiles.path)
            profiles = profiles.routes
        self.vault = vault
        self.routes = {r.id: r.model_copy(deep=True) for r in profiles}
        if len(self.routes) != len(profiles):
            raise GatewayError("invalid_config")

    @contextmanager
    def _db(self, *, write=False):
        with closing(self.connect()) as db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()

    def _available(self, db: sqlite3.Connection) -> dict[str, Route]:
        routes = self.routes.copy()
        if self.credentials:
            for route in connections.load(db):
                if route.id in routes:
                    raise GatewayError("invalid_config")
                routes[route.id] = route
        return routes

    def _stamp(self, route: Route) -> str:
        if isinstance(route, ConnectionRoute):
            return self.credentials.stamp(route, int(self.clock())) if self.credentials else ""
        if route.kind == "local":
            from .local import available

            return "offline" if available(Path(route.model_dir), route.model) else ""
        if route.auth == "none":
            return "anonymous"
        return self.vault.stamp(route) if self.vault is not None else ""

    def _read(self) -> _Policy:
        with self._db() as db:
            return _policy(db)

    def revision(self) -> int:
        return self._read().revision

    def enabled(self, operation: Operation) -> bool:
        policy = self._read()
        return operation in OPERATIONS and bool(
            getattr(policy.settings, operation) and policy.settings.daily_calls
        )

    def embedding_space(self) -> str:
        policy = self._read()
        route = self.routes.get(policy.settings.embed)
        if not route or not policy.settings.daily_calls:
            return ""
        stamp = self._stamp(route)
        if not stamp or policy.bindings.get("embed") != route.binding(stamp):
            return ""
        return digest(route.account, route.model, route.dimensions)

    def status(self) -> dict:
        now = int(self.clock())
        with self._db() as db:
            policy = _policy(db)
            usage = _usage(db, now)
            usage["attempts_last_minute"] = _recent_attempts(db, now)[0]
            last = db.execute("SELECT code FROM gateway_attempts ORDER BY id DESC LIMIT 1").fetchone()
            available = self._available(db)
            if self.credentials:
                usage["unpriced"] = db.execute(
                    """SELECT COUNT(*) FROM gateway_unpriced u JOIN gateway_attempts a ON a.id=u.attempt_id
                    WHERE a.day=? AND a.state<>'unsent'""",
                    (usage["day"],),
                ).fetchone()[0]
        routes = []
        for route in available.values():
            display = route.model
            try:
                grant = self._stamp(route)
                if grant and route.kind == "plan":
                    display = self.vault.display_name(route, grant)
                    if not display:
                        grant = ""
            except GatewayError:
                grant = ""
            routes.append(
                {
                    "id": route.id,
                    "model": route.model,
                    "display_name": display or route.model,
                    "profile": route.profile_label,
                    "kind": route.kind,
                    "paid": route.paid,
                    "operations": list(route.operations),
                    "ready": bool(grant),
                    "input_micros": route.input_micros,
                    "output_micros": route.output_micros,
                    **({"connection": route.public()} if isinstance(route, ConnectionRoute) else {}),
                }
            )
        return {
            "config": policy.settings.model_dump(),
            **({"can_remember": self.credentials.can_remember} if self.credentials else {}),
            "routes": routes,
            "revision": policy.revision,
            "usage": usage,
            "last_code": last[0] if last else None,
        }

    def _route(
        self, settings: Settings, operation: Operation, pending: ConnectionRoute | None = None
    ) -> Route:
        if operation not in OPERATIONS:
            raise GatewayError("invalid_config")
        selected = getattr(settings, operation)
        if not selected:
            raise GatewayError("disabled")
        if pending and selected == pending.id:
            route = pending
        elif self.credentials and selected.startswith("web-"):
            with self._db() as db:
                route = self._available(db).get(selected)
        else:
            route = self.routes.get(selected)
        if not route or operation not in route.operations:
            raise GatewayError("invalid_config")
        if (
            (route.paid or route.unpriced)
            and not settings.allow_paid
            or (route.kind == "plan" and not settings.allow_plan)
        ):
            raise GatewayError("consent")
        if isinstance(route, ConnectionRoute) and settings.daily_calls:
            if not route.remember and settings.background:
                raise GatewayError("connection_foreground")
            if route.unpriced and settings.daily_cost_micros:
                raise GatewayError("connection_prices")
        return route

    def require_ready(self, operation: Operation, *, expected_revision: int) -> Route:
        """Check the exact route and credential grant selected for a manual operation."""
        policy = self._read()
        if policy.revision != expected_revision:
            raise GatewayError("stale")
        if not policy.settings.daily_calls:
            raise GatewayError("disabled")
        route = self._route(policy.settings, operation)
        grant = self._binding(route, policy, operation)
        if route.kind == "plan" and not self.vault.display_name(route, grant):
            raise GatewayError("unsupported")
        return route

    def configure(
        self,
        config: dict,
        *,
        expected_revision: int | None = None,
        on_save: Callable[[sqlite3.Connection, int, bool], None] | None = None,
    ) -> dict:
        self.save_settings(config, expected_revision=expected_revision, on_save=on_save)
        return self.status()

    def save_settings(
        self,
        config: dict,
        *,
        expected_revision: int | None = None,
        on_save: Callable[[sqlite3.Connection, int, bool], None] | None = None,
        pending: ConnectionRoute | None = None,
        before_reconnect: Callable[[sqlite3.Connection], None] | None = None,
    ) -> int:
        """Return the committed revision without a fallible post-commit status read."""
        try:
            settings = Settings.model_validate(config)
        except ValidationError:
            raise GatewayError("invalid_config") from None
        bindings = {}
        recipients: set[str] = set()
        for operation in OPERATIONS:
            if settings.daily_calls and getattr(settings, operation):
                route = self._route(settings, operation, pending)
                grant = self._stamp(route)
                if not grant:
                    raise GatewayError("credential")
                if route.kind == "plan" and not self.vault.display_name(route, grant):
                    raise GatewayError("unsupported")
                bindings[operation] = route.binding(grant)
                if route.kind != "local":
                    recipients.add(digest(route.account, grant))
        with self._db(write=True) as db:
            prior = _policy(db)
            if expected_revision is not None and expected_revision != prior.revision:
                raise GatewayError("stale")
            if not settings.daily_calls:
                # A stop request must still work after removing a route or its key.
                # New selections still have to refer to known, permitted routes.
                for operation in OPERATIONS:
                    selected = getattr(settings, operation)
                    if selected and selected != getattr(prior.settings, operation):
                        self._route(settings, operation, pending)
            # Every new recipient, including the first, needs fresh source consent.
            # Retain the last recipient set while disabled to detect changes on re-enable.
            previous = set(prior.bindings.get("recipients", ()))
            if not bindings or not settings.daily_calls:
                recipients = previous
            bindings["recipients"] = sorted(recipients)
            reauthorize = bool(recipients - previous)
            revision = prior.revision
            if (
                not revision
                or prior.settings != settings
                or prior.bindings != bindings
                or db.execute("SELECT 1 FROM gateway_pauses LIMIT 1").fetchone()
            ):
                if before_reconnect is not None:
                    if (
                        not pending
                        or settings.generate != pending.id
                        or prior.settings != settings
                        or not reauthorize
                        or any(
                            prior.bindings.get(op) != bindings.get(op)
                            for op in OPERATIONS
                            if getattr(settings, op) != pending.id
                        )
                    ):
                        raise GatewayError("stale")
                    before_reconnect(db)
                revision += 1
                db.execute(
                    "INSERT OR REPLACE INTO gateway_settings VALUES (1,?,?,?)",
                    (revision, encode(settings.model_dump()).decode(), encode(bindings).decode()),
                )
                db.execute("DELETE FROM gateway_pauses")
            if on_save is not None:
                on_save(db, revision, reauthorize)
        return revision

    def _binding(self, route: Route, policy: _Policy, operation: Operation) -> str:
        grant = self._stamp(route)
        if not grant:
            raise GatewayError("credential")
        if policy.bindings.get(operation) != route.binding(grant):
            raise GatewayError("stale")
        return grant

    def require_unbilled(self, operation: Operation, task_ids: Sequence[str]) -> None:
        """Check prior identities during recovery. Reservation repeats the authoritative check."""
        with self._db() as db:
            for task_id in task_ids:
                _check_unbilled(db, _task_key(operation, task_id))

    @staticmethod
    def _check_capacity(
        db: sqlite3.Connection, key: str, route: Route, revision: int, cost: int, now: int
    ) -> None:
        policy = _policy(db)
        if revision != policy.revision:
            raise GatewayError("stale")
        _check_unbilled(db, key)
        pause = db.execute(
            "SELECT code,until_time FROM gateway_pauses WHERE account=? AND revision=?",
            (route.account, revision),
        ).fetchone()
        if pause and (pause[1] is None or pause[1] > now):
            delay = pause[1] - now if pause[1] else None
            raise GatewayError(pause[0], retryable=bool(delay), retry_after=delay)
        usage = _usage(db, now)
        settings = policy.settings
        if usage["calls"] >= settings.daily_calls or (
            route.paid and cost + usage["cost_micros"] > settings.daily_cost_micros
        ):
            raise GatewayError("budget")
        recent, first = _recent_attempts(db, now)
        if first is not None and recent >= settings.calls_per_minute:
            raise GatewayError("rate_limit", retryable=True, retry_after=first + 60 - now)

    def preview_generation(
        self,
        *,
        task_id: str,
        expected_revision: int,
        instructions: str,
        payload: dict,
        schema: dict,
        operation: Literal["generate", "verify"] = "generate",
    ) -> dict:
        """Check a foreground request without reserving funds or calling the provider."""
        if operation not in ("generate", "verify"):
            raise GatewayError("invalid_config")
        key = _task_key(operation, task_id)
        route = self.require_ready(operation, expected_revision=expected_revision)
        query = protocol.generation(route, instructions, payload, schema)
        cost = _estimate(operation, route, query)
        with self._db() as db:
            self._check_capacity(db, key, route, expected_revision, cost, int(self.clock()))
        return {
            "id": route.id,
            "profile": route.profile_label,
            "model": route.model,
            "kind": route.kind,
            "paid": route.paid,
            **({"connection": route.public()} if isinstance(route, ConnectionRoute) else {}),
            "max_output_tokens": route.max_output_tokens,
            "max_cost_micros": cost,
        }

    def _reserve(
        self, task_id: str, operation: Operation, policy: _Policy, route: Route, query: protocol.Query
    ) -> int:
        key = _task_key(operation, task_id)
        cost = _estimate(operation, route, query)
        with self._db(write=True) as db:
            now = int(self.clock())
            self._check_capacity(db, key, route, policy.revision, cost, now)
            attempt = db.execute(
                """INSERT INTO gateway_attempts
                (task_key,route_id,operation,revision,started_at,day,state,code,cost_micros)
                VALUES (?,?,?,?,?,?,'reserved','pending',?)""",
                (key, route.id, operation, policy.revision, now, _day(now), cost),
            ).lastrowid
            if route.unpriced:
                db.execute("INSERT INTO gateway_unpriced VALUES(?)", (attempt,))
            return attempt

    def _finish(
        self,
        attempt: int,
        route: Route,
        revision: int,
        started: float,
        receipt: protocol.Receipt,
        error: GatewayError | None,
    ):
        elapsed = round((time.monotonic() - started) * 1000)
        code = error.code if error else "ok"
        inputs, outputs = receipt.tokens or (None, None)
        amount = route.cost(inputs, outputs) if receipt.tokens else None
        if not receipt.sent or receipt.refused_before_inference:
            state, amount = "unsent", 0
        elif error is None:
            state = "complete"
        else:
            state = "failed" if receipt.tokens else "uncertain"
            error.retryable = False
        with self._db(write=True) as db:
            db.execute(
                """UPDATE gateway_attempts
                SET state=?,code=?,elapsed_ms=?,cost_micros=COALESCE(?,cost_micros),
                metered=?,input_tokens=?,output_tokens=? WHERE id=? AND state='reserved'""",
                (
                    state,
                    code,
                    elapsed,
                    amount,
                    int(receipt.tokens is not None),
                    inputs,
                    outputs,
                    attempt,
                ),
            )
            if code in ("quota", "credential", "rate_limit") and _policy(db).revision == revision:
                until = (
                    int(self.clock()) + min(error.retry_after or 60, 31_536_000)
                    if code == "rate_limit"
                    else None
                )
                db.execute(
                    "INSERT OR REPLACE INTO gateway_pauses VALUES (?,?,?,?)",
                    (route.account, revision, code, until),
                )

    def _run(
        self,
        *,
        task_id: str,
        operation: Operation,
        authorize: Callable[[], bool],
        background: bool,
        expected_revision: int | None,
        build: Callable[[Route], protocol.Query],
        response_check: protocol.ResponseCheck | None = None,
    ) -> dict | list[list[float]]:
        policy = self._read()
        if expected_revision is not None and expected_revision != policy.revision:
            raise GatewayError("stale")
        if not policy.settings.daily_calls:
            raise GatewayError("disabled")
        route = self._route(policy.settings, operation)
        if background and not policy.settings.background:
            raise GatewayError("consent")
        _check_access(authorize)
        grant = self._binding(route, policy, operation)
        query = build(route)
        try:
            attempt = self._reserve(task_id, operation, policy, route, query)
            receipt = protocol.Receipt(check=response_check or protocol.ResponseCheck())
            started = time.monotonic()
            failure = None
            try:
                _check_access(authorize)
                bearer = ""
                if isinstance(route, ConnectionRoute):
                    if not self.credentials:
                        raise GatewayError("credential")
                    bearer = self.credentials.bearer(route, grant, int(self.clock()))
                elif route.auth == "system":
                    bearer = subscription.token(
                        route, self.vault, grant, int(self.clock()), self.transport
                    )
                self._binding(route, policy, operation)
                if self.revision() != policy.revision:
                    raise GatewayError("stale")
                _check_access(authorize)
                transport = self.transport
                if isinstance(route, ConnectionRoute) and transport is None:
                    transport = PublicTransport()
                result = protocol.send(route, query, receipt, bearer, transport)
                _check_access(authorize)
                self._binding(route, policy, operation)
                if self.revision() != policy.revision:
                    raise GatewayError("stale")
                return result
            except GatewayError as error:
                if error.code == "invalid_output" and receipt.sent:
                    error.response_stage = receipt.check.failure
                failure = error
                raise
            except BaseException:
                failure = GatewayError("cancelled")
                raise
            finally:
                self._finish(attempt, route, policy.revision, started, receipt, failure)
        except GatewayError as error:
            if error.code in ("quota", "budget", "rate_limit"):
                error.fallback_to_rules = policy.settings.on_limit == "rules"
            raise

    def generate(
        self,
        *,
        task_id: str,
        operation: Literal["generate", "verify"] = "generate",
        instructions: str,
        payload: dict,
        schema: dict,
        authorize: Callable[[], bool],
        background: bool = False,
        expected_revision: int | None = None,
        response_check: protocol.ResponseCheck | None = None,
        stored_exchange: bool = False,
        trial: bool = False,
    ) -> dict:
        if operation not in ("generate", "verify"):
            raise GatewayError("invalid_config")
        # Only a foreground extraction with a pinned recipient can supply saved exchanges.
        if (stored_exchange or trial) and (
            background or operation != "generate" or expected_revision is None or response_check
        ):
            raise GatewayError("invalid_config")
        return self._run(
            task_id=task_id,
            operation=operation,
            authorize=authorize,
            background=background,
            expected_revision=expected_revision,
            build=lambda route: protocol.generation(
                route, instructions, payload, schema, stored_exchange=stored_exchange, trial=trial
            ),
            response_check=response_check,
        )

    def embed(
        self,
        *,
        task_id: str,
        texts: list[str],
        query: bool = False,
        authorize: Callable[[], bool],
        background: bool = False,
        expected_revision: int | None = None,
    ) -> list[list[float]]:
        return self._run(
            task_id=task_id,
            operation="embed",
            authorize=authorize,
            background=background,
            expected_revision=expected_revision,
            build=lambda route: protocol.embeddings(route, texts, query=query),
        )
