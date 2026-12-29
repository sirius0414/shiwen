"""Page an explicitly bound local project without resuming threads or executing turns."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from ..sources import ScanPoint, SourcePage
from .identity import CodexIdentity, account_key, project_key
from .messages import foreign_or_generated, identifier, overlaps, read_turn
from .protocol import GROUP_LIMIT, CodexUnavailable, Frame, ReadOnly, _remaining, connection
from .scan import Prefix, Restart, Scanner, fingerprint

_INTERACTIVE = ("cli", "vscode", "appServer")
_USER_ORIGINS = (None, "user", "realtime_voice", "chatgpt_handoff")
_AUTOMATIC = ("automation", "cron", "subagent", "guardian", "summary", "agent_created_thread")


class _Scope:
    def __init__(
        self,
        rpc: ReadOnly,
        directory: Path,
        identity: CodexIdentity,
        excluded: frozenset[str],
        verify_callback: Callable[[], None],
        require_user: bool = False,
    ):
        self.rpc = rpc
        self.directory = directory
        self.identity = identity
        self.excluded = excluded
        self.verify_callback = verify_callback
        self.require_user = require_user
        self.gap = ""
        self.threads: dict[str, Frame] = {}
        self.inherited: dict[str, tuple[set[str], str]] = {}

    def verify(self) -> None:
        self.verify_callback()
        if project_key(self.directory)[1] != self.identity.project:
            raise CodexUnavailable("codex_project", "denied")
        if account_key(self.rpc) != self.identity.account:
            raise CodexUnavailable("codex_identity", "denied")

    @staticmethod
    def _data(response: Frame) -> list[Frame]:
        data = response.get("data")
        if not isinstance(data, list) or not all(isinstance(entry, dict) for entry in data):
            raise CodexUnavailable("codex_format", "unreadable")
        return data

    def _group(self, method: str, params: list[Frame]) -> list[Frame]:
        self.verify()
        replies = self.rpc.batch(method, params)
        self.verify()
        if (
            not isinstance(replies, list)
            or len(replies) != len(params)
            or not all(isinstance(row, dict) for row in replies)
        ):
            raise CodexUnavailable("codex_format", "unreadable")
        if method != "thread/read":
            for reply in replies:
                self._data(reply)
        return replies

    def _blocks(
        self,
        method: str,
        *,
        since: int | None = None,
        first: Frame | None = None,
        recheck: Frame | None = None,
        **params: object,
    ) -> Iterator[list[Frame]]:
        seen: set[str] = set()
        previous: int | None = None
        while True:
            if first is not None:
                response, first = first, None
            else:
                if recheck is not None:
                    self._still_current(recheck)
                self.verify()
                response = self.rpc.call(method, params)
            data = self._data(response)
            if since is not None:
                for row in data:
                    updated = row.get("updatedAt")
                    if type(updated) is not int or updated < 0:
                        raise CodexUnavailable("codex_format", "unreadable")
                    if previous is not None and updated > previous:
                        # Never certify coverage if an indexed page changes while we traverse it.
                        self.gap = "codex_page"
                        since = None
                        break
                    previous = updated
            yield data
            if since is not None and previous is not None and previous < since:
                return
            cursor = response.get("nextCursor")
            if cursor is None and not response.get("hasMore"):
                return
            if not isinstance(cursor, str) or not cursor or cursor in seen or len(seen) >= 10000:
                raise CodexUnavailable("codex_page", "partial")
            params["cursor"] = cursor
            seen.add(cursor)

    def _pages(
        self, method: str, *, first: Frame | None = None, recheck: Frame | None = None, **params: object
    ) -> Iterator[Frame]:
        for block in self._blocks(method, first=first, recheck=recheck, **params):
            yield from block

    def _filters(self, archived: bool, parent: str | None, only: tuple[str, ...] = ()) -> Frame:
        fields: Frame = {
            "currentAccountOnly": True,
            "cwd": str(self.directory),
            "modelProviders": [],
            "sourceKinds": list(_INTERACTIVE),
            "useStateDbOnly": True,
            "sortKey": "updated_at",
            "sortDirection": "desc",
            "archived": archived,
            "limit": 50,
        }
        if self.excluded:
            fields["excludedThreadIds"] = sorted(self.excluded)
        if parent:
            fields["attachedToThreadId"] = parent
        if only:
            fields["includedThreadIds"] = list(only)
        return fields

    def _listing(
        self,
        archived: bool,
        parent: str | None = None,
        only: str | tuple[str, ...] = (),
        *,
        since: int | None = None,
        first: Frame | None = None,
    ) -> Iterator[Frame]:
        ids = (only,) if isinstance(only, str) else only
        fields = self._filters(archived, parent, ids)
        for rows in self._blocks("thread/list", since=since, first=first, **fields):
            yield from self._index_rows(rows, archived, parent, ids, since)

    def _index_rows(
        self,
        rows: list[Frame],
        archived: bool,
        parent: str | None,
        only: tuple[str, ...],
        since: int | None,
    ) -> Iterator[Frame]:
        # A list response can repeat the same project reference on every row.
        # Resolve it once for this response only. Re-read it on every later check.
        projects: dict[str, str] = {}
        for row in rows:
            try:
                tid = identifier(row.get("id"))
                for edge in ("forkedFromId", "attachedToThreadId"):
                    if row.get(edge) is not None:
                        identifier(row[edge])
            except CodexUnavailable as exc:
                if only:
                    raise
                self.gap = exc.code
                continue
            if tid in self.excluded or (only and tid not in only):
                raise CodexUnavailable("codex_exclusions", "denied")
            if not self._same_folder(row.get("cwd")):
                raise CodexUnavailable("codex_project", "denied")
            if type(row.get("updatedAt")) is not int or not 0 <= row["updatedAt"] < 32503680000:
                raise CodexUnavailable("codex_format", "unreadable")
            if since is not None and row["updatedAt"] < since:
                continue
            origin = row.get("threadSource")
            # The history index can omit this field. Each thread and ancestor still
            # needs an explicit user origin from thread/read before it is trusted.
            if self.require_user and origin not in (None, "user"):
                raise CodexUnavailable("codex_session", "denied")
            if foreign_or_generated(row) or row.get("ephemeral") is True or origin in _AUTOMATIC:
                if only:
                    raise CodexUnavailable("codex_session", "denied")
                continue
            if (
                row.get("attachedToThreadId") != parent
                or row.get("source") not in _INTERACTIVE
                or origin not in _USER_ORIGINS
                or row.get("ephemeral") is not False
            ):
                self.gap = "codex_unknown"
                continue
            project = ""
            if row.get("projectId") is not None:
                key = identifier(row["projectId"])
                if key not in projects:
                    projects[key] = self._local_project(key)
                if not projects[key]:
                    self.gap = "codex_unknown"
                    continue
                project = projects[key]
            # The list may carry a first-message preview. Never store or upload it.
            keep = ("id", "name", "projectId", "updatedAt", "forkedFromId", "attachedToThreadId")
            yield {key: row.get(key) for key in keep} | {
                "archived": archived,
                "indexProof": fingerprint(row, project),
                "origin": origin,
            }

    def _same_folder(self, value: object) -> bool:
        return isinstance(value, str) and os.path.normcase(value) == os.path.normcase(self.directory)

    def _local_project(self, value: object) -> str:
        project_id = identifier(value)
        self.verify()
        project = self.rpc.call("project/read", {"projectId": project_id}).get("project")
        if (
            not isinstance(project, dict)
            or project.get("id") != project_id
            or foreign_or_generated(project)
        ):
            return ""
        roots = project.get("roots")
        metadata = project.get("metadata")
        valid = (
            isinstance(metadata, dict)
            and not foreign_or_generated(metadata)
            and isinstance(roots, list)
            and len(roots) == 1
            and isinstance(roots[0], dict)
            and self._same_folder(roots[0].get("path"))
        )
        return fingerprint(project) if valid else ""

    def _origins(self, rows: list[Frame]) -> set[str]:
        """Classify sparse index rows before fetching any turn headers or bodies."""
        unknown = [row for row in rows if row["origin"] is None]
        skip: set[str] = set()
        for offset in range(0, len(unknown), GROUP_LIMIT):
            chunk = unknown[offset : offset + GROUP_LIMIT]
            requests = [{"threadId": row["id"], "includeTurns": False} for row in chunk]
            if callable(getattr(self.rpc, "batch", None)):
                replies = self._group("thread/read", requests)
            else:
                replies = []
                for request in requests:
                    self.verify()
                    replies.append(self.rpc.call("thread/read", request))
                self.verify()
            for row, reply in zip(chunk, replies, strict=True):
                tid = row["id"]
                meta = reply.get("thread")
                if (
                    not isinstance(meta, dict)
                    or meta.get("id") != tid
                    or meta.get("turns") != []
                    or not self._same_folder(meta.get("cwd"))
                ):
                    raise CodexUnavailable("codex_unknown", "partial")
                origin = meta.get("threadSource")
                if origin in _AUTOMATIC:
                    skip.add(tid)
                elif origin is None or origin not in _USER_ORIGINS or foreign_or_generated(meta):
                    skip.add(tid)
                    self.gap = "codex_unknown"
        return skip

    def _discover(
        self,
        parent: str | None = None,
        *,
        since: int | None = None,
        first: tuple[Frame, Frame] | None = None,
    ) -> list[str]:
        found = []
        for archived in (False, True):
            reply = first[int(archived)] if first else None
            for thread in self._listing(archived, parent, since=since, first=reply):
                tid = thread["id"]
                if tid in self.threads:
                    self.gap = "codex_page"
                    continue
                self.threads[tid] = thread
                found.append(tid)
        skip = self._origins([self.threads[tid] for tid in found])
        for tid in skip:
            del self.threads[tid]
        return [tid for tid in found if tid not in skip]

    def _metadata(self, tid: str) -> Frame:
        self.verify()
        result = self.rpc.call("thread/read", {"threadId": tid, "includeTurns": False})
        return self._check_metadata(tid, result)

    def _check_metadata(self, tid: str, result: Frame) -> Frame:
        meta = result.get("thread")
        if self.require_user and (not isinstance(meta, dict) or meta.get("threadSource") != "user"):
            raise CodexUnavailable("codex_session", "denied")
        if (
            not isinstance(meta, dict)
            or meta.get("id") != tid
            or meta.get("turns") != []
            or meta.get("ephemeral") is not False
            or not self._same_folder(meta.get("cwd"))
            or meta.get("source") not in _INTERACTIVE
            or meta.get("threadSource") not in _USER_ORIGINS
            or (
                tid in self.threads
                and (
                    meta.get("threadSource") is None
                    or self.threads[tid]["origin"] not in (None, meta["threadSource"])
                )
            )
            or foreign_or_generated(meta)
        ):
            raise CodexUnavailable("codex_unknown", "partial")
        return meta

    def _recheck(self, thread: Frame) -> Frame:
        current = list(self._listing(thread["archived"], thread["attachedToThreadId"], thread["id"]))
        if current != [thread]:
            raise CodexUnavailable("codex_partial", "partial")
        # Indexed listings may omit forkedFromId, even after the fork has persisted.
        return self._confirm(thread, self._metadata(thread["id"]))

    @staticmethod
    def _confirm(thread: Frame, meta: Frame) -> Frame:
        if (
            meta.get("projectId") != thread["projectId"]
            or meta.get("attachedToThreadId") != thread["attachedToThreadId"]
            or (thread["forkedFromId"] and thread["forkedFromId"] != meta.get("forkedFromId"))
        ):
            raise CodexUnavailable("codex_unknown", "partial")
        return thread | {"forkedFromId": meta.get("forkedFromId"), "proof": fingerprint(meta)}

    def _fresh(self, tid: str) -> None:
        # Only the trusted local SessionStart integration may attest to an unindexed first turn.
        meta = self._metadata(tid)
        if (
            meta.get("preview") != ""
            or meta.get("threadSource") != "user"
            or meta.get("name") not in (None, "")
            or any(
                meta.get(k) is not None
                for k in ("attachedToThreadId", "parentThreadId", "forkedFromId")
            )
            or (meta.get("projectId") is not None and not self._local_project(meta["projectId"]))
        ):
            raise CodexUnavailable("codex_session", "denied")

    @staticmethod
    def _turn_params(tid: str) -> Frame:
        return {"threadId": tid, "itemsView": "notLoaded", "limit": 50, "sortDirection": "desc"}

    def _turns(self, tid: str, first: Frame | None = None) -> Iterator[Frame]:
        seen: set[str] = set()
        for turn in self._pages("thread/turns/list", first=first, **self._turn_params(tid)):
            key = identifier(turn.get("id"))
            if key in seen:
                # Overlapping pages can hide another turn, even if the duplicate
                # has identical timestamps and the cursor itself has advanced.
                raise CodexUnavailable("codex_page", "partial")
            seen.add(key)
            yield turn

    @staticmethod
    def _link(frame: Frame, relation: str, parent: Frame) -> None:
        if frame[relation] != parent["id"]:
            raise CodexUnavailable("codex_partial", "partial")
        frame["proof"] = fingerprint(frame["proof"], relation, parent)

    def _lineage(self, tid: str) -> Frame:
        """Recheck both edges, even when only the attached parent is present."""
        verified: dict[str, Frame] = {}
        checking: set[str] = set()

        def visit(key: str) -> Frame:
            if key in verified:
                return verified[key]
            if key in checking or key in self.excluded or len(checking) >= 32:
                raise CodexUnavailable("codex_partial", "partial")
            checking.add(key)
            if key not in self.threads:
                # The branch may be recent while its authorized parent predates this window.
                indexed = list(self._listing(False, None, key)) or list(self._listing(True, None, key))
                if len(indexed) != 1:
                    raise CodexUnavailable("codex_partial", "partial")
                self.threads[key] = indexed[0]
            frame = self._recheck(self.threads[key])
            for relation in ("attachedToThreadId", "forkedFromId"):
                if frame[relation] is not None:
                    parent = visit(identifier(frame[relation]))
                    self._link(frame, relation, parent)
            checking.remove(key)
            verified[key] = frame
            return frame

        return visit(tid)

    def _still_current(self, thread: Frame) -> None:
        if self._lineage(thread["id"]) != thread:
            raise CodexUnavailable("codex_partial", "partial")

    def _parent_turns(self, thread: Frame) -> tuple[set[str], str]:
        # Ordinary forks can expose their parent's exact turns and item IDs.
        if thread["forkedFromId"] is None:
            return set(), ""
        original = identifier(thread["forkedFromId"])
        if original not in self.inherited:
            ids: set[str] = set()
            proof = ""
            for turn in self._turns(original):
                ids.add(identifier(turn.get("id")))
                proof = fingerprint(proof, turn)
            self.inherited[original] = ids, proof
        return self.inherited[original]

    def _read(
        self,
        thread: Frame,
        start: int,
        stop: int,
        trace: Prefix,
        *,
        replay: bool,
        first: Frame | None = None,
        pause: Callable[[], bool] | None = None,
    ) -> Iterator[SourcePage]:
        updated = thread["updatedAt"]
        if type(updated) is not int or updated < 0:
            raise CodexUnavailable("codex_format", "unreadable")
        if updated < start:
            return
        if first is None:
            thread = self._lineage(thread["id"])
        if thread["forkedFromId"] or thread["attachedToThreadId"] or trace.pending:
            trace.detail = True
        inherited, proof = self._parent_turns(thread)
        trace.add("thread", thread, proof)
        for number, turn in enumerate(self._turns(thread["id"], first), 1):
            turn_id = identifier(turn.get("id"))
            trace.add("turn", turn)
            if trace.pending and not replay:
                if number == trace.pending.turns:
                    if self.gap or trace.point(number) != trace.pending:
                        raise Restart
                    self._still_current(thread)
                    self.verify()
                    receipt, trace.pending = trace.pending, None
                    yield SourcePage(checkpoint=receipt, resumed=True)
                continue
            if turn_id in inherited or foreign_or_generated(turn) or not overlaps(turn, start, stop):
                continue
            if turn.get("items") or turn.get("itemsView", "notLoaded") != "notLoaded":
                raise CodexUnavailable("codex_format", "unreadable")
            if replay:
                continue
            try:
                page = self._body(thread, turn, start, stop)
            except CodexUnavailable as exc:
                if (
                    not trace.digest
                    or trace.children is None
                    or exc.code not in ("codex_page", "codex_format")
                    or exc.status not in ("partial", "unreadable")
                ):
                    raise
                # Preserve a structural gap across a later healthy sibling's receipt.
                # Never issue a cut for this root, but finish checking its headers.
                trace.broken = True
                yield SourcePage(status="partial", code=exc.code)
                continue
            if page.messages or page.status != "success":
                if page.status != "success" or any(
                    not m.complete or m.precision in {"unknown", "boundary"} for m in page.messages
                ):
                    trace.detail = True
                yield page
            # An entire turn is the smallest safe cut. Keep short conversations
            # together and still expose periodic checkpoints on long threads.
            if pause and number >= 8 and not (self.gap or trace.broken):
                stop_now = pause()
                if stop_now or not number % 16:
                    self.verify()
                    yield SourcePage(checkpoint=trace.point(number), yielded=stop_now)
                    if stop_now:
                        return

    def _body(self, thread: Frame, turn: Frame, start: int, stop: int) -> SourcePage:
        entries = self._pages(
            "thread/items/list",
            recheck=thread,
            threadId=thread["id"],
            turnId=turn["id"],
            deferOutput={"commandExecution": True, "mcpToolCall": True},
            limit=24,
            sortDirection="asc",
        )
        page = read_turn(
            entries, thread=thread, turn=turn, archived=thread["archived"], start=start, stop=stop
        )
        if page.messages or page.status != "success":
            # Never expose a body before re-checking both ancestry edges.
            self._still_current(thread)
            self.verify()
        return page


def _bound_folder(project_dir: Path, identity: CodexIdentity, excluded: frozenset[str]) -> Path:
    if not isinstance(identity, CodexIdentity):
        raise CodexUnavailable("codex_identity", "denied")
    if not isinstance(excluded, frozenset) or len(excluded) > 100:
        raise CodexUnavailable("codex_exclusions")
    for tid in excluded:
        identifier(tid)
    root, key = project_key(project_dir)
    if key != identity.project:
        raise CodexUnavailable("codex_project", "denied")
    return root


def verify_session(
    project_dir: Path,
    session_id: str,
    *,
    identity: CodexIdentity,
    side: bool,
    excluded_threads: frozenset[str],
    timeout: float = 0.8,
    parent_id: str | None = None,
    fresh_start: bool = False,
    require_user: bool = False,
) -> None:
    """Verify a session without querying unrelated threads or turns.

    A fresh start requires a trusted, single-use SessionStart attestation from the caller.
    """
    deadline = time.monotonic() + timeout
    _remaining(deadline)
    root = _bound_folder(project_dir, identity, excluded_threads)
    identifier(session_id)
    if (
        type(side) is not bool
        or side != (parent_id is not None)
        or session_id in excluded_threads
        or type(fresh_start) is not bool
        or type(require_user) is not bool
        or (side and fresh_start)
    ):
        raise CodexUnavailable("codex_session", "denied")
    if parent_id is not None:
        identifier(parent_id)
        if parent_id in excluded_threads or parent_id == session_id:
            raise CodexUnavailable("codex_session", "denied")

    def check_time() -> None:
        _remaining(deadline)

    with connection(deadline=deadline, check_schema=True, side=side, bounded=True) as rpc:
        scope = _Scope(rpc, root, identity, excluded_threads, check_time, require_user)
        verified: set[str] = set()
        checking: set[str] = set()

        def verify(tid: str, parent: str | None) -> None:
            if tid in excluded_threads or tid in checking or len(checking) >= 32:
                raise CodexUnavailable("codex_session", "denied")
            checking.add(tid)
            indexed = list(scope._listing(False, parent, tid))
            if not indexed:
                indexed = list(scope._listing(True, parent, tid))
            if not indexed and not scope.gap and fresh_start and session_id == tid:
                scope._fresh(tid)
                return
            if len(indexed) != 1 or scope.gap:
                raise CodexUnavailable("codex_session", "denied")
            thread = scope._recheck(indexed[0])
            origin = thread["forkedFromId"]
            if origin is not None and identifier(origin) not in verified:
                verify(origin, None)
            verified.add(tid)
            checking.remove(tid)

        if parent_id is not None:
            verify(parent_id, None)
        if session_id in verified:
            raise CodexUnavailable("codex_session", "denied")
        verify(session_id, parent_id)
        scope.verify()
    check_time()


def read_codex(
    project_dir: Path,
    *,
    start: int,
    stop: int,
    identity: CodexIdentity,
    verify_callback: Callable[[], None],
    side: bool = False,
    excluded_threads: frozenset[str] = frozenset(),
    resume: ScanPoint | None = None,
    should_yield: Callable[[], bool] | None = None,
) -> Iterator[SourcePage]:
    """Only scan a separately authorized profile and project. No implicit home-directory fallback."""
    try:
        if type(start) is not int or type(stop) is not int or not 0 <= start < stop < 32503680000:
            raise CodexUnavailable("codex_window", "denied")
        if type(side) is not bool or not callable(verify_callback):
            raise CodexUnavailable("codex_identity", "denied")
        if (resume is not None and not isinstance(resume, ScanPoint)) or (
            should_yield is not None and not callable(should_yield)
        ):
            raise CodexUnavailable("codex_window", "denied")
        verify_callback()
        root = _bound_folder(project_dir, identity, excluded_threads)
        with connection(deadline=time.monotonic() + 12, check_schema=True, side=side) as rpc:
            scope = _Scope(rpc, root, identity, excluded_threads, verify_callback)
            yield from Scanner(scope, start, stop, side).scan(resume, should_yield)
    except CodexUnavailable as exc:
        yield SourcePage(status=exc.status, code=exc.code)
