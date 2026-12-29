"""Walk authorized root subtrees and revalidate same-window progress without storing cursors."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from itertools import groupby
from typing import TYPE_CHECKING

from ..sources import ScanPoint, SourcePage
from .protocol import GROUP_LIMIT, CodexUnavailable, Frame

if TYPE_CHECKING:
    from .reader import _Scope

_INDEX_LIMIT = 32
_FULL_REPLAY = 256


class Restart(Exception):
    """The acknowledged prefix changed before it could be restored."""


def fingerprint(*fields: object) -> str:
    try:
        body = json.dumps(fields, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        raise CodexUnavailable("codex_format", "unreadable") from None
    return hashlib.sha256(body.encode("ascii")).hexdigest()


@dataclass(slots=True)
class Prefix:
    """Keep the observation, never a cursor, source ID or message in a checkpoint."""

    digest: str
    compact: bool = False
    count: int = 0
    mask: bytearray = field(default_factory=bytearray)
    detail: bool = False
    pending: ScanPoint | None = None
    children: int | None = None
    incomplete_roots: int = 0
    expected_gaps: int = 0
    broken: bool = False

    def add(self, *values: object) -> None:
        if self.digest:
            self.digest = fingerprint(self.digest, *values)

    def point(self, turns: int = 0) -> ScanPoint:
        digest = self.digest
        if self.incomplete_roots:
            digest = fingerprint("incomplete-v1", digest, self.incomplete_roots)
        if self.children is not None:
            # A child with no turns in the interval need not change the running digest.
            # Bind the exact cut without changing the proof for a finished root.
            digest = fingerprint("side-v1", digest, self.count, self.children, turns)
        return ScanPoint(
            count=self.count - self.incomplete_roots,
            digest=digest,
            branches=self.mask.hex(),
            turns=turns,
            children=self.children,
            incomplete_roots=self.incomplete_roots,
        )

    def finish(self, before: str, root: Frame) -> None:
        if self.compact:
            # Recheck each branch in full. For already delivered, independent
            # roots, bind this round's observation to the complete index row.
            if not self.count % 8:
                self.mask.append(0)
            if self.detail:
                self.mask[-1] |= 1 << (self.count % 8)
            else:
                self.digest = fingerprint(before, "index", root)
        self.count += 1


@dataclass(slots=True)
class Root:
    thread: Frame
    listings: tuple[Frame, Frame] | None = None
    turns: Frame | None = None


class Scanner:
    def __init__(self, scope: _Scope, start: int, stop: int, side: bool):
        self.scope = scope
        self.start, self.stop, self.side = start, stop, side

    def _discover(self) -> list[str]:
        scope = self.scope
        scope.threads.clear()
        scope.inherited.clear()
        scope.gap = ""
        # A new attachment need not update the owner's timestamp.
        roots = scope._discover(since=None if self.side else self.start)
        return sorted(roots, key=lambda key: (scope.threads[key]["archived"], key))

    def _index(self, keys: tuple[str, ...], archived: bool, parent: str | None = None) -> None:
        scope = self.scope
        first = scope._group("thread/list", [scope._filters(archived, parent, keys)])[0]
        indexed = list(scope._listing(archived, parent, only=keys, first=first))
        if len(indexed) != len(keys) or {row["id"]: row for row in indexed} != {
            key: scope.threads[key] for key in keys
        }:
            raise CodexUnavailable("codex_partial", "partial")

    def _headers(self, keys: tuple[str, ...]) -> list[Frame]:
        scope = self.scope
        results = scope._group(
            "thread/read", [{"threadId": key, "includeTurns": False} for key in keys]
        )
        return [
            scope._confirm(scope.threads[key], scope._check_metadata(key, reply))
            for key, reply in zip(keys, results, strict=True)
        ]

    def _simple(self, rows: list[Frame], *, listings: bool) -> Iterator[Root]:
        scope = self.scope
        if listings:
            # Callers have resolved both edges, including forks omitted by the index.
            requests = [
                scope._filters(archived, row["id"]) for row in rows for archived in (False, True)
            ]
            replies = scope._group("thread/list", requests)
            for i, row in enumerate(rows):
                yield Root(row, (replies[i * 2], replies[i * 2 + 1]))
        else:
            pages = scope._group("thread/turns/list", [scope._turn_params(r["id"]) for r in rows])
            for row, page in zip(rows, pages, strict=True):
                yield Root(row, turns=page)

    def _roots(self, keys: list[str]) -> Iterator[Root]:
        scope = self.scope
        grouped = callable(getattr(scope.rpc, "batch", None))

        for archived, entries in groupby(keys, key=lambda key: scope.threads[key]["archived"]):
            members = list(entries)
            for i in range(0, len(members), _INDEX_LIMIT):
                chunk = tuple(members[i : i + _INDEX_LIMIT])
                if not grouped or len(chunk) == 1:
                    for key in chunk:
                        yield Root(scope.threads[key])
                    continue
                self._index(chunk, archived)
                size = GROUP_LIMIT // 2 if self.side else GROUP_LIMIT
                for offset in range(0, len(chunk), size):
                    rows = self._headers(chunk[offset : offset + size])
                    for fork, subset in groupby(rows, key=lambda row: row["forkedFromId"] is not None):
                        if fork:
                            for row in subset:
                                yield Root(scope.threads[row["id"]])
                        else:
                            yield from self._simple(list(subset), listings=self.side)

    def _siblings(self, owner: Frame, keys: list[str], *, listings: bool) -> Iterator[Root]:
        """Batch direct siblings only. Extra ancestry always takes the full lineage path."""
        scope = self.scope
        parent = owner["id"]
        grouped = (
            callable(getattr(scope.rpc, "batch", None))
            and owner["forkedFromId"] is None
            and owner["attachedToThreadId"] is None
        )
        size = GROUP_LIMIT // 2 if listings else GROUP_LIMIT
        for offset in range(0, len(keys), size):
            chunk = tuple(keys[offset : offset + size])
            if (
                grouped
                and len(chunk) > 1
                and all(scope.threads[k]["attachedToThreadId"] == parent for k in chunk)
            ):
                scope._still_current(owner)
                for archived in (False, True):
                    ids = tuple(k for k in chunk if scope.threads[k]["archived"] == archived)
                    if ids:
                        self._index(ids, archived, parent)
                rows = self._headers(chunk)
                if all(row["forkedFromId"] in (None, parent) for row in rows):
                    # Verify the common parent again before any child listing or turn header.
                    scope._still_current(owner)
                    for row in rows:
                        scope._link(row, "attachedToThreadId", owner)
                        if row["forkedFromId"] is not None:
                            scope._link(row, "forkedFromId", owner)
                    yield from self._simple(rows, listings=listings)
                    continue
            for key in chunk:
                yield Root(scope.threads[key])

    def _tree(self, root: Root, trace: Prefix) -> tuple[Frame, list[str]]:
        """Reconstruct all attachment and fork edges before accepting a subtree cut."""
        scope = self.scope
        targets: list[str] = []

        def visit(current: Root) -> Frame:
            parent = current.thread["id"]
            # No preview request until both ancestry edges have been checked.
            frame = current.thread if current.listings else scope._lineage(parent)
            trace.add("parent", frame)
            children = sorted(scope._discover(parent, first=current.listings))
            if children or frame["forkedFromId"]:
                trace.detail = True
            trace.add("children", children)
            targets.extend(children)
            # Keep the original stack order for receipts created by older readers.
            # Nested branches use _lineage's depth bound and independent checks.
            for child in self._siblings(frame, children[::-1], listings=True):
                visit(child)
            return frame

        owner = visit(root)
        return owner, targets

    def _side(
        self, root: Root, trace: Prefix, replay: bool, pause: Callable[[], bool] | None
    ) -> Iterator[SourcePage]:
        scope = self.scope
        owner, targets = self._tree(root, trace)
        cut = 0
        if trace.pending:
            done = trace.pending.children
            if scope.gap or done is None or done >= len(targets):
                raise Restart
            cut = done
        if replay or cut:
            previous = [
                key
                for key in (targets if replay else targets[:cut])
                if scope.threads[key]["updatedAt"] >= self.start
            ]
            # A group error may precede the original per-child failure by several
            # headers. Reproduce the original proof order until known gaps are past.
            prior = (
                (Root(scope.threads[key]) for key in previous)
                if replay and trace.incomplete_roots < trace.expected_gaps
                else self._siblings(owner, previous, listings=False)
            )
            for child in prior:
                yield from scope._read(
                    child.thread, self.start, self.stop, trace, replay=True, first=child.turns
                )
            if replay:
                return
        for index in range(cut, len(targets)):
            key = targets[index]
            trace.children = index
            if trace.pending:
                if scope.gap:
                    raise Restart
                if not trace.pending.turns:
                    if trace.point() != trace.pending:
                        raise Restart
                    scope.verify()
                    receipt, trace.pending = trace.pending, None
                    yield SourcePage(checkpoint=receipt, resumed=True)
            yield from scope._read(
                scope.threads[key], self.start, self.stop, trace, replay=False, pause=pause
            )
            if trace.pending:
                # A missing or shortened current child cannot borrow the next one's turns.
                raise Restart
            if trace.digest and not (scope.gap or trace.broken) and index + 1 < len(targets):
                trace.children = index + 1
                stop_now = bool(pause and pause())
                if stop_now:
                    scope.verify()
                yield SourcePage(checkpoint=trace.point(), yielded=stop_now)
                if stop_now:
                    return

    def _walk(
        self, keys: list[str], trace: Prefix, *, replay: bool, pause: Callable[[], bool] | None
    ) -> Iterator[SourcePage]:
        scope = self.scope
        for position, root in enumerate(self._roots(keys), 1):
            indexed = scope.threads[root.thread["id"]]
            before = trace.digest
            trace.detail = (replay and not self.side) or not trace.compact or bool(scope.gap)
            trace.broken = False
            trace.add("root", indexed)
            try:
                if self.side:
                    yield from self._side(root, trace, replay, pause)
                else:
                    yield from scope._read(
                        root.thread,
                        self.start,
                        self.stop,
                        trace,
                        replay=replay,
                        first=root.turns,
                        pause=pause,
                    )
            except CodexUnavailable as exc:
                if exc.status not in ("partial", "unreadable"):
                    raise
                scope.gap = exc.code
            finally:
                trace.children = None
            if trace.pending:
                raise Restart
            if scope.gap and trace.digest:
                trace.detail = True
                trace.broken = True
                trace.add("gap", scope.gap)
                if not replay:
                    yield SourcePage(status="partial", code=scope.gap)
                scope.gap = ""
            trace.finish(before, indexed)
            if self.side and trace.broken:
                # The failure itself can never advance a checkpoint. Later roots can
                # still finish. The stored window remains partial even after a restart.
                trace.incomplete_roots += 1
                continue
            if not replay and trace.digest:
                point = trace.point()
                if pause and position < len(keys) and pause():
                    scope.verify()
                    yield SourcePage(checkpoint=point, yielded=True)
                    return
                yield SourcePage(checkpoint=point)

    def _prefix(self, keys: list[str], trace: Prefix, resume: ScanPoint) -> None:
        # Never trust a server cursor across sessions. The ordered root index
        # was just acquired under fresh grants. The digest binds the mask too
        # through distinct index and detail encodings for every position.
        inside = bool(resume.turns or resume.children is not None)
        offset = resume.offset
        if (
            (resume.incomplete_roots and not self.side)
            or offset > len(keys)
            or (inside and (offset == len(keys) or self.side != (resume.children is not None)))
        ):
            raise Restart
        length = (offset + 7) // 8 if trace.compact else 0
        if len(resume.branches) != 2 * length:
            raise Restart
        mask = bytes.fromhex(resume.branches)
        if mask and offset % 8 and mask[-1] >> (offset % 8):
            raise Restart

        def detailed(offset: int) -> bool:
            # An empty root can acquire attachments without changing its own index.
            # Re-run both authorized child listings even for previously empty roots.
            return self.side or not trace.compact or bool(mask[offset // 8] & (1 << (offset % 8)))

        trace.expected_gaps = resume.incomplete_roots
        for deep, indexes in groupby(range(offset), key=detailed):
            if deep:
                selected = [keys[i] for i in indexes]
                for _ in self._walk(selected, trace, replay=True, pause=None):
                    raise CodexUnavailable("codex_format", "unreadable")
            else:
                for i in indexes:
                    trace.detail = False
                    trace.finish(trace.digest, self.scope.threads[keys[i]])
        if trace.count != offset or trace.incomplete_roots > resume.incomplete_roots:
            raise Restart
        # Replaying headers cannot rediscover missing item pages. Keep the earlier
        # count and its partial receipt until a fresh scan rechecks the bodies.
        trace.incomplete_roots = resume.incomplete_roots
        if inside:
            # The remainder of the proof includes the next root and its turn
            # headers. Do not signal recovery until that proof also matches.
            trace.pending = resume
        elif trace.point() != resume:
            raise Restart

    def _trace(self, keys: list[str], enabled: bool) -> Prefix:
        if not enabled:
            return Prefix("")
        scope = self.scope
        compact = len(keys) > _FULL_REPLAY
        return Prefix(
            fingerprint(
                "codex-v2",
                scope.identity.to_dict(),
                sorted(scope.excluded),
                self.start,
                self.stop,
                self.side,
                compact,
                scope.gap,
            ),
            compact,
        )

    def scan(
        self, resume: ScanPoint | None, should_yield: Callable[[], bool] | None
    ) -> Iterator[SourcePage]:
        scope = self.scope
        keys = self._discover()
        trace = self._trace(keys, resume is not None or should_yield is not None)
        while True:
            try:
                if resume:
                    self._prefix(keys, trace, resume)
                    keys = keys[resume.offset :]
                    if not trace.pending:
                        scope.verify()
                        yield SourcePage(checkpoint=resume, resumed=True)
                for page in self._walk(keys, trace, replay=False, pause=should_yield):
                    yield page
                    if page.yielded:
                        return
                break
            except Restart:
                # Only raised before a previous receipt has been accepted.
                resume = None
                keys = self._discover()
                trace = self._trace(keys, True)
        scope.verify()
        yield SourcePage(status="partial", code=scope.gap) if scope.gap else SourcePage()
