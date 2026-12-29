"""Fixed collection windows, bounded batches, and per-source recovery."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from uuid import uuid4

from pydantic import ValidationError

from ..contracts import Batch, Incoming, Status, Window
from ..privacy import redact, summary_only, synthetic_instruction
from . import progress
from .bindings import codex_pages, parent_scope
from .errors import ClientError
from .outbox import Outbox, Receipt
from .plan import ClientScope, Plan, verify
from .sources import SourcePage
from .state import DeviceState
from .transport import DeviceAPI

# Leave room for the envelope and transport encoding.
_MESSAGE_LIMIT = 500
_BYTE_LIMIT = 6 * 1024 * 1024
_ROOT_BATCH = 256
_FLUSH_SECONDS = 20
# Leave time for a final authorization, upload and clean shutdown on either desktop.
_MAX_RESUME_SECONDS = 1200

PageReader = Callable[[ClientScope, Window, Callable[[], None]], Iterable[SourcePage]]


@dataclass(frozen=True, slots=True)
class Result:
    scope_id: str
    status: str
    accepted: int = 0
    duplicates: int = 0
    skipped: int = 0
    complete: bool = False
    reason: str = ""
    through: int | None = None

    @classmethod
    def received(cls, receipt: Receipt, reason: str, window: Window) -> Result:
        return cls(
            receipt.scope_id,
            receipt.status,
            receipt.accepted,
            receipt.duplicates,
            receipt.skipped,
            receipt.complete,
            reason,
            window.stop if receipt.complete else None,
        )


def _protect(message: Incoming, scope: ClientScope, window: Window) -> Incoming | None:
    if (
        message.personal is not True
        or message.automatic
        or message.thread_id in scope.excluded_threads
        or message.sent_at is not None
        and not window.start <= message.sent_at < window.stop
        or synthetic_instruction(message.text)
    ):
        return None
    summary = scope.retention == "summary" or message.role == "tool"
    text = summary_only(message.text) if summary else redact(message.text)
    if not text.strip():
        return None
    fields = message.model_dump()
    if scope.retention == "summary" and message.parent_version is not None:
        # The parent itself is delivered only as a summary.
        fields["parent_version"]["complete"] = False
    return Incoming.model_validate(
        {
            **fields,
            "text": text,
            "title": redact(message.title)[:320] if not summary else "",
            "complete": message.complete and not summary,
        }
    )


def _pack(
    pages: Iterable[SourcePage],
    scope: ClientScope,
    window: Window,
    *,
    background: bool,
    scan: progress.Scan | None = None,
) -> Iterator[Batch]:
    messages: list[Incoming] = []
    size = 0
    seen_page = False
    submitted = False
    status: Status = "success"
    reason = ""
    last_flush = time.monotonic()
    flushed = (0, 0)

    def packet(state: Status, code: str) -> Batch:
        return Batch(
            **window.model_dump(),
            batch_id=uuid4().hex,
            scope_id=scope.id,
            revision=scope.revision,
            background=background,
            status=state,
            reason=code if re.fullmatch(r"[a-z0-9_-]{0,80}", code) else "source_error",
            messages=messages,
        )

    try:
        for page in pages:
            if page.resumed:
                if (
                    not scan
                    or seen_page
                    or scan.active
                    or page.messages
                    or page.yielded
                    or page.status != "success"
                ):
                    raise ClientError("invalid_state")
                status, reason = scan.restore(page.checkpoint)
                flushed = scan.resume.point.position
                last_flush = time.monotonic()
                continue
            seen_page = True
            if page.status == "denied":
                messages.clear()
                yield packet("denied", page.code)
                return
            if page.status != "success":
                status = page.status
                reason = "source_error" if page.code in {"continuation", "interrupted"} else page.code
            for item in page.messages:
                try:
                    safe = _protect(item, scope, window)
                except ValidationError:
                    # Never reuse a masked locator for a different message.
                    status, reason = "partial", "source_error"
                    continue
                if safe is None:
                    continue
                if not item.complete and item.role != "tool" and status == "success":
                    status, reason = "preview", "source_truncated"
                if (
                    item.role != "tool"
                    and status == "success"
                    and (item.sent_at is None or item.precision in {"unknown", "boundary"})
                ):
                    # A later tool-only batch cannot close a gap found on an earlier page.
                    status, reason = "partial", "unknown_time"
                length = len(safe.model_dump_json().encode("utf-8")) + 1
                if len(messages) >= _MESSAGE_LIMIT or size + length > _BYTE_LIMIT:
                    yield packet("partial", "continuation")
                    submitted = True
                    messages = []
                    size = 0
                messages.append(safe)
                size += length
            if page.checkpoint:
                if not scan:
                    raise ClientError("invalid_state")
                scan.checkpoint(page.checkpoint, status, reason)
            if page.yielded:
                if not scan or not scan.active or scan.active == scan.resume:
                    raise ClientError("invalid_state")
                scan.yielded = True
                if messages or scan.active.point.position != flushed:
                    yield packet("partial", "continuation")
                return
            if page.checkpoint and (
                (messages and page.checkpoint.offset - flushed[0] >= _ROOT_BATCH)
                or time.monotonic() - last_flush >= _FLUSH_SECONDS
            ):
                # A verified cut can advance even without new in-window messages.
                yield packet("partial", "continuation")
                submitted = True
                messages = []
                size = 0
                flushed = page.checkpoint.position
                last_flush = time.monotonic()
    except (OSError, ValidationError):
        status, reason = "unreadable", "source_error"
    except ClientError as exc:
        if not exc.temporary:
            raise
        if messages:
            yield packet("partial", "interrupted")
        raise
    if not seen_page and status == "success":
        status, reason = "missing", "empty_reader"
    if (messages or submitted) and status not in ("success", "partial", "preview"):
        status = "partial"
    yield packet(status, reason)


def _remaining_windows(
    windows: list[Window],
    covered: Window,
    *,
    extend: bool = True,
) -> Iterator[Window]:
    """A rescan is separate work, even if its interval is fully covered."""
    for window in windows:
        if window.request_id and window.request_id != covered.request_id:
            yield window
            continue
        if window.stop <= covered.start or window.start >= covered.stop:
            yield window
            continue
        if not extend:
            # A sliced catch-up must finish. Leave the next rolling tail to
            # the regular schedule, so other sources get a turn.
            continue
        if window.stop > covered.stop:
            yield Window(start=covered.stop, stop=window.stop)
        if window.start < covered.start:
            yield Window(start=window.start, stop=covered.start)


class Collector:
    def __init__(
        self,
        state: DeviceState,
        api: DeviceAPI,
        *,
        reader: PageReader | None = None,
    ):
        self.state = state
        self.api = api
        if isinstance(api, DeviceAPI):
            api.bind_device(state)
        self.reader = reader
        self.outbox = Outbox(state, api)
        self.yielded = False

    def read_plan(self) -> Plan:
        # A slow plan response must not prune a newer grant or batch
        # committed by a second collector while this one was in flight.
        for _ in range(2):
            revision = self.state.data_version()
            plan = Plan.read(self.api, self.state.connection().device_id)
            if self.outbox.prune(plan, revision):
                return plan
        raise ClientError("pending")

    def _pages(
        self,
        plan: Plan,
        scope: ClientScope,
        window: Window,
        background: bool,
        reader: PageReader | None,
        scan: progress.Scan | None,
        deadline: float | None,
    ) -> Iterable[SourcePage]:
        parent = parent_scope(plan, scope) if scope.kind == "side" else None

        def check() -> None:
            self.state.check_local(background=background)
            verify(self.api, scope, background=background, parent=parent, window=window)

        check()
        if reader:
            return reader(scope, window, check)
        if scope.kind in ("codex", "side"):

            def codex() -> Iterator[SourcePage]:
                started = time.monotonic()
                until = deadline

                def due() -> bool:
                    return until is not None and time.monotonic() >= until

                for page in codex_pages(
                    self.state,
                    plan,
                    scope,
                    window,
                    check,
                    resume=scan.resume.point if scan and scan.resume else None,
                    should_yield=due,
                ):
                    if page.resumed and deadline is not None:
                        # Revalidating a long, unchanged prefix must not exhaust all the
                        # time for new work. This extra time applies only to this window.
                        until = min(
                            started + _MAX_RESUME_SECONDS, deadline + (time.monotonic() - started)
                        )
                    yield page

            return codex()
        return (SourcePage(status="unsupported", code="no_history_provider"),)

    def _collect(
        self,
        plan: Plan,
        scope: ClientScope,
        window: Window,
        *,
        background: bool,
        reader: PageReader | None = None,
        scan: progress.Scan | None = None,
        deadline: float | None = None,
        refresh: progress.Refresh | None = None,
    ) -> Iterator[Result]:
        if window.start < scope.first_at or window.stop > plan.now:
            raise ClientError("invalid_window")
        if window.request_id and not plan.metadata_clock:
            raise ClientError("server_update")
        pages = self._pages(plan, scope, window, background, reader, scan, deadline)
        for batch in _pack(pages, scope, window, background=background, scan=scan):
            # Preserve the observation time of historical rechecks through offline replay.
            # Omit extensions for an older service before sealing a new batch.
            if plan.metadata_clock:
                if (
                    refresh
                    or window.stop < plan.now
                    and (batch.messages or scope.kind in {"codex", "side"})
                ):
                    batch = batch.model_copy(update={"observed_at": plan.now})
            elif any(m.thread_updated_at is not None for m in batch.messages):
                batch = batch.model_copy(
                    update={
                        "messages": [
                            m.model_copy(update={"thread_updated_at": None}) for m in batch.messages
                        ]
                    }
                )
            if scope.kind == "snapshot":
                receipt = self.outbox.send_snapshot(scope, batch)
            else:
                more = batch.status == "partial" and batch.reason in {"continuation", "interrupted"}
                step = scan.advance(more=more) if scan else None
                self.outbox.stage(
                    plan,
                    scope,
                    batch,
                    advance=step,
                    catchup=bool(scan and scan.catchup),
                    refresh=refresh if not more or (step and step.after) else None,
                )
                receipt = self.outbox.release(plan, scope, batch, background=background)
            yield Result.received(receipt, batch.reason, window)

    def sync(
        self,
        *,
        scope_id: str | None = None,
        day: str | None = None,
        background: bool = False,
        plan: Plan | None = None,
        budget: float | None = None,
    ) -> Iterator[Result]:
        self.yielded = False
        deadline = time.monotonic() + budget if budget is not None else None
        self.state.check_local(background=background)
        plan = plan or self.read_plan()
        plan.check_sync(background=background)
        if day and background:
            raise ClientError("invalid_day")
        scopes = [plan.scope(scope_id)] if scope_id else plan.scopes
        # A continuously changing first source can invalidate its own prefix on
        # every tick. Rotate before reading so even an interrupted run yields
        # the next turn. The offset is a hint, never a stored permission.
        rotate = len(scopes) > 1
        start = (self.state.get("rotation", "") or {}).get("next", 0) if rotate else 0
        if type(start) is not int or not 0 <= start < len(scopes):
            start = 0
        for step in range(len(scopes)):
            index = (start + step) % len(scopes)
            scope = scopes[index]
            if not scope.enabled or scope.paused:
                if scope_id:
                    scope.check()
                continue
            try:
                if scope.kind == "snapshot":
                    if scope_id:
                        raise ClientError("snapshot_required")
                    continue
                # A previously authorized reader may have left an encrypted batch. Recheck
                # it once, but do not schedule new scans without an installed reader.
                unavailable = self.reader is None and scope.kind in {"chat", "work"}
                replay_only = background and unavailable
                if (
                    rotate
                    and not replay_only
                    and (
                        not background
                        or scope.due_at <= plan.now
                        or self.state.get("scan", scope.id)
                        or self.state.get("pending", scope.id)
                        or self.state.get("refresh", scope.id)
                    )
                ):
                    with self.state.transaction():
                        self.state.put("rotation", "", {"next": (index + 1) % len(scopes)})
                retried = self.outbox.retry(plan, scope, background=background)
                if retried:
                    yield Result.received(*retried[:3])
                    if unavailable and (
                        retried[0].complete or retried[1] in {"continuation", "interrupted"}
                    ):
                        # A late receipt from an older service or a part of an interrupted
                        # transfer does not prove this client can finish a history scan.
                        yield Result(scope.id, "unsupported", reason="no_history_provider")
                        continue
                if replay_only:
                    continue
                unfinished = retried is not None and retried[1] in {"continuation", "interrupted"}
                previous = progress.load(self.state, scope.id)
                grant = progress.grant_key(self.state, plan, scope)
                if previous and not previous.current(plan, grant):
                    raise ClientError("grant_changed")
                resuming = previous is not None and previous.day == day
                refresh = progress.refresh(self.state, scope.id) if day is None else None
                if refresh and refresh.grant != grant:
                    raise ClientError("grant_changed")
                catch_up = retried and retried[0].complete and plan.mode == "incremental"
                if (
                    background
                    and scope.due_at > plan.now
                    and not (unfinished or resuming or catch_up or refresh)
                ):
                    continue
                windows = [scope.day_window(day, plan.now)] if day else scope.windows
                planned = {(w.start, w.stop) for w in windows}
                # Recover newer messages first, then check late arrivals in
                # the overlap. Neither follow-up may spawn another one.
                again = refresh.overlaps(scope) if refresh else []
                if refresh:
                    windows = list(_remaining_windows(windows, refresh.window))
                if previous and resuming:
                    frozen = previous.window
                    windows = [
                        frozen,
                        *_remaining_windows(windows, frozen, extend=not previous.catchup),
                    ]
                elif (
                    day is None
                    and retried
                    and retried[0].complete
                    and (not refresh or retried[2] != refresh.window)
                ):
                    windows = list(_remaining_windows(windows, retried[2], extend=not retried[3]))
                for position, window in enumerate([*windows, *again]):
                    rechecking = position >= len(windows)
                    scan = progress.Scan(
                        plan,
                        grant,
                        window,
                        day,
                        previous,
                        catchup=rechecking or (window.start, window.stop) not in planned,
                    )
                    yield from self._collect(
                        plan,
                        scope,
                        window,
                        background=background,
                        reader=self.reader,
                        scan=scan,
                        deadline=deadline,
                        refresh=refresh if rechecking else None,
                    )
                    if scan.yielded:
                        self.yielded = True
                        return
                    previous = None
            except ClientError as exc:
                if exc.status == 401:
                    raise
                yield Result(scope.id, "error", reason=exc.code)

    def snapshot(
        self, scope_id: str, reader: PageReader, *, plan: Plan | None = None
    ) -> Iterator[Result]:
        self.state.check_local(background=False)
        plan = plan or self.read_plan()
        plan.check_sync(background=False)
        scope = plan.scope(scope_id)
        scope.check()
        if scope.kind != "snapshot":
            raise ClientError("snapshot_required")
        if scope.first_at >= plan.now:
            raise ClientError("invalid_window")
        window = Window(start=scope.first_at, stop=plan.now)
        yield from self._collect(plan, scope, window, background=False, reader=reader)
