"""Local snapshot preview and one-use consent for selected current conversation paths."""

from __future__ import annotations

import hashlib
import heapq
import json
import re
import secrets
from collections import Counter, deque
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from ..contracts import Window
from ..privacy import MASK
from .collector import Collector, PageReader, _protect
from .errors import ClientError
from .plan import ClientScope, Plan, verify
from .snapshot import conversation_page, document_pages, parse_records, read_document, thread_id
from .sources import SourcePage
from .state import DeviceState

_SMALL_DOCUMENT = 1024 * 1024
_ORDER_LIMIT = 65_536
PAGE_SIZE = 20
LIMIT = 100
_ID = re.compile(r"[a-f0-9]{32}")
_TOKEN = re.compile(r"[a-f0-9]{64}")


def _source(scope: ClientScope) -> str:
    grant = scope.model_dump(exclude={"windows", "due_at"})
    return hashlib.sha256(json.dumps(grant, sort_keys=True).encode()).hexdigest()


def _thread(token: str, key: str) -> str:
    # These selectors are valid only for a specific preview on the paired device.
    return hashlib.sha256((token + "\0" + key).encode()).hexdigest()[:32]


def _prior(state: DeviceState, scope: ClientScope, token: str, now: int) -> dict[str, Any]:
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise ClientError("snapshot_selection")
    record = state.get("preview", scope.id)
    if not (
        record
        and record["confirmation"] == token
        and record["revision"] == scope.revision
        and record["source"] == _source(scope)
        and 0 <= now - record["at"] <= 1800
    ):
        raise ClientError("snapshot_changed")
    return record


def _item(
    page: SourcePage,
    scope: ClientScope,
    window: Window,
    selector: str,
) -> dict[str, Any] | None:
    # Apply the same retention and redaction rules used at upload. Never return an unfiltered title.
    safe = [
        result for message in page.messages if (result := _protect(message, scope, window)) is not None
    ]
    question = next((m for m in safe if m.role == "user"), None)
    if not question:
        return None
    known = [m.sent_at for m in safe if m.sent_at is not None]
    return {
        "id": selector,
        "title": " ".join(question.title.split())[:80],
        "excerpt": " ".join(question.text.split())[:240],
        "count": len(safe),
        "first_at": min(known, default=None),
        "last_at": max(known, default=None),
        "undated": len(safe) - len(known),
        "redacted": sum(MASK in m.text for m in safe),
        "partial": page.status != "success"
        or len(known) != len(safe)
        or not all(m.complete for m in safe),
        "archived": question.archived,
    }


def _fetch(path: Path, fingerprint: str, sizes: list[int], indices: list[int]) -> list[Any]:
    # Decode the selected parts only, but check the bytes of every conversation part.
    rows: dict[int, Any] = {}
    pending = deque(sorted(indices))
    counts = iter(sizes)
    start = 0

    def take(body: bytes, _single: bool) -> None:
        nonlocal start
        size = next(counts, None)
        if size is None:
            raise ClientError("snapshot_changed")
        stop = start + size
        if pending and pending[0] < stop:
            records = parse_records(body)
            if len(records) != size:
                raise ClientError("snapshot_changed")
            while pending and pending[0] < stop:
                index = pending.popleft()
                rows[index] = records[index - start]
        start = stop

    _, current = read_document(path, visit=take)
    if current != fingerprint or next(counts, None) is not None or len(rows) != len(indices):
        raise ClientError("snapshot_changed")
    return [rows[i] for i in indices]


def _rank(
    path: Path,
    scope: ClientScope,
    window: Window,
    token: str,
    expected: str | None,
    verify_again: Callable[[], None],
) -> tuple[str, list[int], list[int], list[dict[str, Any]]]:
    # Establish uniqueness across all parts before interpreting any message.
    sizes: list[int] = []
    digests: deque[bytes] = deque()
    counts: Counter[str] = Counter()
    small: list[Any] | None = []
    limit = _SMALL_DOCUMENT

    def identify(body: bytes, single: bool) -> None:
        nonlocal small, limit
        records = parse_records(body)
        sizes.append(len(records))
        if not single:
            digests.append(hashlib.sha256(body).digest())
        counts.update(_thread(token, key) for row in records if (key := thread_id(row)))
        limit -= len(body)
        if single:
            # This part must fit in memory to parse at all. Reuse the same list.
            small = records
        elif limit < 0:
            small = None
        elif small is not None:
            small.extend(records)

    _, fingerprint = read_document(path, visit=identify)
    if expected and expected != fingerprint:
        raise ClientError("snapshot_changed")

    first: list[tuple[int, int, dict[str, Any]]] = []
    ranks: list[tuple[int, int]] = []
    position = 0

    def rank(records: list[Any]) -> None:
        nonlocal position
        for row in records:
            index = position
            position += 1
            key = thread_id(row)
            if not key or counts[selector := _thread(token, key)] != 1:
                continue
            item = _item(conversation_page(row, scope, window), scope, window, selector)
            if item is not None:
                # Unknown timestamps sort last. Equal times preserve source order.
                stamp = item["last_at"] if item["last_at"] is not None else -1
                ranks.append((stamp, -index))
                heapq.heappush(first, (stamp, -index, item))
                if len(first) > PAGE_SIZE:
                    heapq.heappop(first)

    if small is not None:
        rank(small)
    else:

        def inspect(body: bytes, _single: bool) -> None:
            if not digests or hashlib.sha256(body).digest() != digests.popleft():
                raise ClientError("snapshot_changed")
            rank(parse_records(body))

        verify_again()
        _, repeated = read_document(path, visit=inspect)
        if digests or fingerprint != repeated:
            raise ClientError("snapshot_changed")
    order = [-i for _, i in sorted(ranks, reverse=True)]
    return fingerprint, sizes, order, [item for _, _, item in sorted(first, reverse=True)]


def preview(
    runner: Collector,
    scope_id: str,
    path: Path,
    *,
    personal: bool,
    offset: int = 0,
    confirmation: str | None = None,
    plan: Plan | None = None,
) -> dict[str, Any]:
    if personal is not True:
        raise ClientError("personal_required")
    if type(offset) is not int or offset < 0 or offset % PAGE_SIZE or (offset and not confirmation):
        raise ClientError("snapshot_selection")
    state = runner.state
    state.check_local(background=False)
    plan = plan or runner.read_plan()
    plan.check_sync(background=False)
    scope = plan.scope(scope_id)
    if scope.kind != "snapshot":
        raise ClientError("snapshot_required")
    scope.check()
    if scope.first_at >= plan.now:
        raise ClientError("invalid_window")
    prior = _prior(state, scope, confirmation, plan.now) if confirmation is not None else None
    token = confirmation or secrets.token_hex(32)
    at = prior["at"] if prior else plan.now
    window = Window(start=scope.first_at, stop=at)

    def check() -> None:
        verify(runner.api, scope, background=False)
        state.check_local(background=False)

    check()
    if prior and prior.get("index") != 2:
        # Changing a still-open preview from file order to date order could skip rows.
        raise ClientError("snapshot_changed")
    rebuild = not prior or prior["order"] is None
    if rebuild:
        fingerprint, sizes, order, items = _rank(
            path, scope, window, token, prior["fingerprint"] if prior else None, check
        )
    else:
        fingerprint = prior["fingerprint"]
        sizes, order = prior["sizes"], prior["order"]
    count = sum(sizes)
    total = len(order)
    if offset and offset >= total:
        raise ClientError("snapshot_selection")
    indices = order[offset : offset + PAGE_SIZE]
    if not rebuild or offset:
        if rebuild:
            # An uncached order may require an additional pass to fetch this page.
            check()
        items = []
        records = _fetch(path, fingerprint, sizes, indices)
        for key, page in document_pages(records, scope, window):
            if not key or not (item := _item(page, scope, window, _thread(token, key))):
                raise ClientError("snapshot_changed")
            items.append(item)
    if len(items) != len(indices):
        raise ClientError("snapshot_changed")
    # Recheck after potentially expensive decoding, before displaying anything.
    check()
    with state.transaction():
        state.check_local(background=False)
        shown: dict[str, int] = {}
        if prior:
            current = _prior(state, scope, token, plan.now)
            shown.update(current["shown"])
        shown.update({item["id"]: i for item, i in zip(items, indices, strict=True)})
        state.put(
            "preview",
            scope_id,
            {
                "at": at,
                "index": 2,
                "sizes": sizes,
                "order": order if len(order) <= _ORDER_LIMIT else None,
                "fingerprint": fingerprint,
                "confirmation": token,
                "revision": scope.revision,
                "source": _source(scope),
                "shown": shown,
            },
        )
    return {
        "confirmation": token,
        "revision": scope.revision,
        "offset": offset,
        "items": items,
        "total": total,
        "skipped": count - total,
    }


def confirmed_file(
    state: DeviceState,
    path: Path,
    *,
    personal: bool,
    current_branch: bool,
    confirmation: str,
    revision: int,
    thread_ids: list[str],
) -> PageReader:
    if personal is not True:
        raise ClientError("personal_required")
    if (
        current_branch is not True
        or type(revision) is not int
        or revision < 1
        or not isinstance(thread_ids, list)
        or not 1 <= len(thread_ids) <= LIMIT
        or any(not isinstance(key, str) or not _ID.fullmatch(key) for key in thread_ids)
        or len(set(thread_ids)) != len(thread_ids)
    ):
        raise ClientError("snapshot_selection")
    chosen = set(thread_ids)

    def read(scope: ClientScope, window: Window, check: Callable[[], None]) -> Iterator[SourcePage]:
        if scope.kind != "snapshot":
            raise ClientError("snapshot_required")
        if revision != scope.revision:
            raise ClientError("snapshot_changed")
        with state.transaction():
            record = _prior(state, scope, confirmation, window.stop)
            if not chosen.issubset(record["shown"]):
                raise ClientError("snapshot_selection")
            state.remove("preview", scope.id)
        check()
        if record.get("index") == 2:
            records = _fetch(
                path, record["fingerprint"], record["sizes"], sorted(record["shown"][s] for s in chosen)
            )
        else:
            # The previous format recorded selectors but had no positional index.
            records, fingerprint = read_document(path)
            if fingerprint != record["fingerprint"]:
                raise ClientError("snapshot_changed")
        selected = {
            key
            for entry in records
            if (key := thread_id(entry)) and _thread(confirmation, key) in chosen
        }
        if len(selected) != len(chosen):
            raise ClientError("snapshot_changed")
        frozen = Window(start=scope.first_at, stop=record["at"])
        for _, page in document_pages(records, scope, frozen, selected=selected):
            state.check_local(background=False)
            if not page.messages:
                raise ClientError("snapshot_changed")
            yield page

    return read
