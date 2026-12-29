"""Local-only project and account authorization."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Literal

from ..contracts import Window
from .errors import ClientError
from .plan import ClientScope, Plan
from .sources import ScanPoint, SourcePage
from .state import DeviceState

Consent = Literal["lookup", "review"]


def enabled(state: DeviceState, scope_id: str, permission: Consent = "lookup") -> bool:
    grant = state.get(permission, scope_id)
    return grant is not None and grant.keys() == {"enabled"} and grant["enabled"] is True


def permitted(plan: Plan, scope: ClientScope, permission: Consent) -> bool:
    if scope.kind != "codex" or not scope.enabled or permission not in plan.permissions:
        return False
    if permission == "lookup":
        return scope.lookup
    return permission == "review" and plan.reminders and not scope.paused


def _revoke(state: DeviceState, scope_id: str, permission: Consent) -> None:
    state.remove(permission, scope_id)
    if permission == "review":
        state.remove("notice", scope_id)
    for key, _ in state.all("startup"):
        if key.startswith(scope_id + "\0"):
            state.remove("startup", key)


def stop(state: DeviceState, permission: Consent, scope_id: str | None = None) -> None:
    """Revoke locally, including when the server cannot be reached."""
    if permission not in ("lookup", "review"):
        raise ClientError("invalid_request")
    with state.transaction():
        if scope_id is not None:
            if not state.get("binding", scope_id):
                raise ClientError("binding_required")
            _revoke(state, scope_id, permission)
        else:
            for sid, _ in state.all(permission):
                _revoke(state, sid, permission)


def revoke_missing(state: DeviceState, plan: Plan) -> None:
    """Remove grants absent from an authoritative plan, keeping the local uninstaller usable."""
    active = {scope.id for scope in plan.scopes if scope.enabled}
    for permission in ("lookup", "review"):
        for scope_id, _ in state.all(permission):
            if scope_id not in active or permission not in plan.permissions:
                _revoke(state, scope_id, permission)


def project_directory(path: Path) -> Path:
    try:
        directory = path.expanduser().resolve(strict=True)
        valid = directory.is_dir() and directory not in (Path.home().resolve(), directory.parent)
    except (OSError, RuntimeError, ValueError):
        raise ClientError("invalid_project") from None
    if not valid:
        raise ClientError("invalid_project")
    return directory


def parent_scope(plan: Plan, side: ClientScope) -> ClientScope:
    parent_target = {**side.target, "kind": "codex"}
    parents = [scope for scope in plan.scopes if scope.target == parent_target]
    if len(parents) != 1:
        raise ClientError("parent_required")
    parents[0].check()
    return parents[0]


def binding(state: DeviceState, scope: ClientScope) -> dict[str, Any]:
    stored = state.get("binding", scope.id)
    if not stored or stored["target"] != scope.target:
        raise ClientError("binding_required")
    return stored


def bind_project(
    state: DeviceState,
    plan: Plan,
    scope_id: str,
    project: Path,
    *,
    personal: bool,
    allow_lookup: bool | None = None,
    allow_review: bool | None = None,
) -> None:
    if personal is not True:
        raise ClientError("personal_required")
    scope = plan.scope(scope_id)
    scope.check()
    if scope.kind not in {"codex", "side"} or not (
        allow_lookup or allow_review or "sync" in plan.permissions
    ):
        raise ClientError("scope_denied")
    grants: dict[Consent, bool | None] = {"lookup": allow_lookup, "review": allow_review}
    for permission, value in grants.items():
        if value is not None and type(value) is not bool:
            raise ClientError("invalid_request")
        if value and not permitted(plan, scope, permission):
            raise ClientError("scope_denied")
    directory = project_directory(project)
    parent = binding(state, parent_scope(plan, scope)) if scope.kind == "side" else None
    if parent and Path(parent["directory"]) != directory:
        raise ClientError("parent_required")
    from .codex import CodexUnavailable, authorize_codex

    try:
        identity = authorize_codex(directory).to_dict()
    except CodexUnavailable:
        raise ClientError("identity_unavailable") from None
    item = {"target": scope.target, "directory": str(directory), "identity": identity}
    if parent and parent["identity"] != identity:
        raise ClientError("identity_changed")
    with state.transaction():
        existing = state.get("binding", scope.id)
        if existing and existing != item:
            raise ClientError("identity_changed")
        for _, other in state.all("binding"):
            if Path(other["directory"]) == directory and (
                other["target"]["project"] != scope.project
                or other["target"]["account"] != scope.account
                or other["target"]["workspace"] != scope.workspace
            ):
                raise ClientError("identity_changed")
        state.put("binding", scope.id, item)
        for permission, value in grants.items():
            if value:
                state.put(permission, scope.id, {"enabled": True})
            elif value is False:
                _revoke(state, scope.id, permission)


def authorize(state: DeviceState, plan: Plan, scope_id: str, permission: Consent) -> None:
    stored = binding(state, plan.scope(scope_id))
    if permission not in ("review", "lookup"):
        raise ClientError("invalid_request")
    bind_project(
        state,
        plan,
        scope_id,
        Path(stored["directory"]),
        personal=True,
        allow_review=True if permission == "review" else None,
        allow_lookup=True if permission == "lookup" else None,
    )


def verify_identity(stored: dict[str, Any], *, timeout: float = 10) -> None:
    from .codex import CodexUnavailable, authorize_codex

    try:
        identity = authorize_codex(project_directory(Path(stored["directory"])), timeout=timeout)
    except (OSError, CodexUnavailable):
        raise ClientError("identity_unavailable") from None
    if identity.to_dict() != stored["identity"]:
        raise ClientError("identity_changed")


def codex_pages(
    state: DeviceState,
    plan: Plan,
    scope: ClientScope,
    window: Window,
    check: Callable[[], None],
    *,
    resume: ScanPoint | None = None,
    should_yield: Callable[[], bool] | None = None,
) -> Iterator[SourcePage]:
    try:
        stored = binding(state, scope)
        exclusions = set(scope.excluded_threads)
        parent = parent_scope(plan, scope) if scope.kind == "side" else None
        if parent:
            main = binding(state, parent)
            if main["identity"] != stored["identity"] or main["directory"] != stored["directory"]:
                raise ClientError("parent_required")
            exclusions.update(parent.excluded_threads)
    except ClientError as exc:
        yield SourcePage(status="denied", code=exc.code)
        return

    from .codex import CodexIdentity, read_codex

    check()
    yield from read_codex(
        Path(stored["directory"]),
        start=window.start,
        stop=window.stop,
        side=parent is not None,
        excluded_threads=frozenset(exclusions),
        identity=CodexIdentity.from_dict(stored["identity"]),
        verify_callback=check,
        resume=resume,
        should_yield=should_yield,
    )
