"""Release only authorized batches. Keep ciphertext until a matching receipt arrives."""

from __future__ import annotations

from uuid import uuid4

from pydantic import Field, ValidationError

from ..contracts import Batch, Identifier, Input, Status, Window
from . import progress
from .bindings import binding, parent_scope, revoke_missing, verify_identity
from .errors import ClientError
from .plan import ClientScope, Plan, verify
from .state import DeviceState
from .transport import DeviceAPI


class Receipt(Input):
    batch_id: Identifier
    scope_id: Identifier
    status: Status
    accepted: int = Field(ge=0)
    duplicates: int = Field(ge=0)
    skipped: int = Field(ge=0)
    complete: bool


class Outbox:
    def __init__(self, state: DeviceState, api: DeviceAPI):
        self.state = state
        self.api = api

    def prune(self, plan: Plan, revision: int) -> bool:
        scopes = {s.id: s for s in plan.scopes} if "sync" in plan.permissions else {}
        with self.state.transaction():
            if self.state.data_version() != revision:
                return False
            revoke_missing(self.state, plan)
            progress.prune(self.state, plan, scopes)
            for scope_id, preview in self.state.all("preview"):
                scope = scopes.get(scope_id)
                if not (
                    scope
                    and scope.enabled
                    and scope.kind == "snapshot"
                    and scope.revision == preview.get("revision")
                    and type(preview.get("at")) is int
                    and 0 <= plan.now - preview["at"] <= 1800
                ):
                    self.state.remove("preview", scope_id)
            for scope_id, row in self.state.all("pending"):
                scope = scopes.get(scope_id)
                packet = row["packet"]
                parent = scopes.get(row["parent_id"])
                if (
                    not scope
                    or scope.kind == "snapshot"
                    or row["target"] != scope.target
                    or row["parent_id"]
                    and (
                        not parent
                        or not parent.enabled
                        or row["parent_revision"] != parent.revision
                        or packet["start"] < parent.first_at
                        or any(
                            item.get("thread_id") in parent.excluded_threads
                            for item in packet["messages"]
                        )
                    )
                    or not scope.enabled
                    or packet["revision"] != scope.revision
                    or any(
                        item.get("thread_id") in scope.excluded_threads for item in packet["messages"]
                    )
                    or packet["start"] < scope.first_at
                ):
                    self.state.remove("pending", scope_id)
                    self.state.write_scan(scope_id, None)
                elif "advance" in row:
                    try:
                        step = progress.Advance.model_validate(row["advance"])
                        step.check(self.state, scope_id)
                        keep = not step.after or step.after.current(
                            plan, progress.grant_key(self.state, plan, scope)
                        )
                    except (ValidationError, ClientError):
                        keep = False
                    if not keep:
                        # The original batch still has its own independently verified authorization.
                        self.state.write_scan(scope_id, None)
                        row.pop("advance")
                        self.state.put("pending", scope_id, row)
        return True

    def stage(
        self,
        plan: Plan,
        scope: ClientScope,
        batch: Batch,
        *,
        advance: progress.Advance | None = None,
        catchup: bool = False,
        refresh: progress.Refresh | None = None,
    ) -> None:
        if scope.kind == "snapshot":
            raise ClientError("snapshot_required")
        parent = parent_scope(plan, scope) if scope.kind == "side" else None
        pending = {
            "packet": batch.model_dump(),
            "target": scope.target,
            "parent_id": parent.id if parent else None,
            "parent_revision": parent.revision if parent else None,
        }
        if catchup:
            pending["catchup"] = True
        with self.state.transaction():
            if refresh:
                current = progress.refresh(self.state, scope.id)
                if not current or current.marker != refresh.marker:
                    raise ClientError("pending")
                pending["refresh"] = refresh.marker
            if self.state.get("pending", batch.scope_id):
                raise ClientError("pending")
            if advance is not None:
                advance.check(self.state, scope.id)
                if advance.after or advance.before:
                    pending["advance"] = advance.model_dump()
            self.state.put("pending", batch.scope_id, pending)

    def retry(
        self, plan: Plan, scope: ClientScope, *, background: bool
    ) -> tuple[Receipt, str, Window, bool] | None:
        data = self.state.get("pending", scope.id)
        if not data:
            return None
        packet = data["packet"]
        if packet["revision"] > scope.revision or packet["stop"] > plan.now:
            raise ClientError("pending")
        if (
            scope.kind == "side"
            and data.get("parent_revision")
            and data["parent_revision"] > parent_scope(plan, scope).revision
        ):
            raise ClientError("pending")
        try:
            batch = Batch.model_validate(packet)
        except ValidationError:
            batch = None
        if not batch or batch.reason != packet.get("reason", ""):
            # A sealed packet from an older client can contain a now-protected source key.
            # Preserve the original gap and authorization, never the body or original receipt ID.
            try:
                batch = Batch(
                    batch_id=uuid4().hex,
                    scope_id=packet["scope_id"],
                    revision=packet["revision"],
                    start=packet["start"],
                    stop=packet["stop"],
                    background=packet.get("background", False),
                    status="unreadable",
                    reason="source_error",
                )
            except (KeyError, ValidationError):
                raise ClientError("invalid_request") from None
            if batch.scope_id != scope.id or batch.stop > plan.now or batch.start < scope.first_at:
                raise ClientError("invalid_window")
            with self.state.transaction():
                if self.state.get("pending", scope.id) != data:
                    raise ClientError("pending")
                self.state.write_scan(scope.id, None)
                data.pop("advance", None)
                self.state.put("pending", scope.id, {**data, "packet": batch.model_dump()})
        return (
            self.release(plan, scope, batch, background=background, retry=True),
            batch.reason,
            Window(start=batch.start, stop=batch.stop, request_id=batch.request_id),
            data.get("catchup") is True,
        )

    def _discard(
        self, batch: Batch, *, acknowledged: bool = False, refresh: progress.Refresh | None = None
    ) -> None:
        with self.state.transaction():
            current = self.state.get("pending", batch.scope_id)
            if current and current["packet"]["batch_id"] == batch.batch_id:
                if acknowledged and "advance" in current:
                    progress.Advance.model_validate(current["advance"]).commit(
                        self.state, batch.scope_id
                    )
                if acknowledged and current.get("refresh"):
                    # A durable checkpoint now owns any unfinished part.
                    pending = progress.refresh(self.state, batch.scope_id)
                    if pending and pending.marker == current["refresh"]:
                        if pending.window.stop > batch.stop:
                            changed = Window(start=batch.stop, stop=pending.window.stop)
                            tail = pending.model_copy(update={"window": changed})
                            self.state.put("refresh", batch.scope_id, tail.model_dump())
                        else:
                            self.state.remove("refresh", batch.scope_id)
                elif refresh and not self.state.get("refresh", batch.scope_id):
                    self.state.put("refresh", batch.scope_id, refresh.model_dump())
                elif not acknowledged:
                    self.state.write_scan(batch.scope_id, None)
                self.state.remove("pending", batch.scope_id)
            elif acknowledged:
                raise ClientError("pending")

    def release(
        self, plan: Plan, scope: ClientScope, batch: Batch, *, background: bool, retry: bool = False
    ) -> Receipt:
        if scope.id != batch.scope_id or scope.revision != batch.revision:
            self._discard(batch)
            raise ClientError("grant_changed")
        if not plan.metadata_clock and (
            batch.request_id is not None
            or batch.observed_at is not None
            or any(m.thread_updated_at is not None for m in batch.messages)
        ):
            # Never alter a sealed packet or drop it on a temporary server downgrade.
            raise ClientError("server_update")
        try:
            self.state.check_local(background=background)
            stored = self.state.get("pending", scope.id)
            if not stored or stored["packet"] != batch.model_dump():
                raise ClientError("pending")
            if stored["target"] != scope.target:
                raise ClientError("grant_changed")
            parent = parent_scope(plan, scope) if scope.kind == "side" else None
            if parent and (
                stored["parent_id"] != parent.id or stored["parent_revision"] != parent.revision
            ):
                raise ClientError("grant_changed")
            if scope.kind in {"codex", "side"} and (
                batch.messages or batch.status == "success" or stored.get("advance", {}).get("after")
            ):
                local = binding(self.state, scope)
                verify_identity(local)
                if parent and (
                    local["identity"] != binding(self.state, parent)["identity"]
                    or any(m.thread_id in parent.excluded_threads for m in batch.messages)
                ):
                    raise ClientError("grant_changed")
            verify(
                self.api,
                scope,
                background=background or batch.background,
                parent=parent,
                window=Window(start=batch.start, stop=batch.stop),
            )
            self.state.check_local(background=background)
            packet = batch.model_copy(update={"parent": parent.proof}) if parent else batch
            followup = None
            if (
                retry
                and batch.status == "success"
                and not stored.get("catchup")
                and not batch.request_id
                and scope.kind in {"codex", "side"}
            ):
                task = progress.Refresh(
                    window=Window(start=batch.start, stop=batch.stop),
                    grant=progress.grant_key(self.state, plan, scope),
                )
                if task.overlaps(scope):
                    followup = task
            receipt = self._post(scope, packet, background=background, replay=followup is not None)
        except ClientError as exc:
            if exc.status in (403, 404, 409, 410, 413, 422) or exc.code in {
                "grant_changed",
                "identity_changed",
            }:
                self._discard(batch)
            raise
        self._discard(batch, acknowledged=True, refresh=followup if receipt.complete else None)
        return receipt

    def send_snapshot(self, scope: ClientScope, batch: Batch) -> Receipt:
        """The selected file is never queued for replay by a later sync."""
        if (
            scope.kind != "snapshot"
            or scope.id != batch.scope_id
            or scope.revision != batch.revision
            or batch.background
        ):
            raise ClientError("scope_denied")
        self.state.check_local(background=False)
        verify(self.api, scope, background=False)
        self.state.check_local(background=False)
        return self._post(scope, batch, background=False)

    def _post(
        self, scope: ClientScope, batch: Batch, *, background: bool, replay: bool = False
    ) -> Receipt:
        try:
            packet = Batch.model_validate(batch.model_dump()).model_dump()
        except ValidationError:
            raise ClientError("invalid_request") from None
        try:
            receipt = Receipt.model_validate(
                self.api.post("ingest", packet, background=background, replay=replay)
            )
        except ValidationError:
            raise ClientError("invalid_reply") from None
        if (
            receipt.scope_id != batch.scope_id
            or receipt.batch_id != batch.batch_id
            or receipt.accepted + receipt.duplicates + receipt.skipped != len(batch.messages)
            or (
                receipt.status != batch.status
                and (batch.status, receipt.status) != ("success", "partial")
            )
            or receipt.complete != (receipt.status == "success" and scope.kind != "snapshot")
        ):
            raise ClientError("invalid_reply")
        return receipt
