"""Ordering is a presentation choice. Identity, consent, and evidence stay independent."""

import json
import os
import zipfile
from pathlib import Path

import pytest
import test_client_desktop as desk
from test_client_desktop import _action, _snapshot_row, _upload
from test_snapshot_archive import _archive, _write

from shiwen.client import selection, snapshot
from shiwen.client.state import DeviceState
from shiwen.db import val

service = desk.service
snapshot_device = desk.snapshot_device


def _minutes(n, service, q, a):
    row = _snapshot_row(n, service.start)
    for key, offset in (("question", q), ("visible", a)):
        row["mapping"][key]["message"]["create_time"] = (
            service.start + offset if offset is not None else None
        )
    return row


def _latest(listing, n):
    return selection._thread(listing["confirmation"], f"thread-{n}")


@pytest.mark.parametrize("small", [0, 1024 * 1024])
def test_latest_is_the_last_visible_message_only(snapshot_device, service, monkeypatch, small):
    monkeypatch.setattr(selection, "_SMALL_DOCUMENT", small)
    client, fields, path = _archive(snapshot_device)
    before = _minutes(0, service, -1, 803)
    deferred = _minutes(1, service, 120, 901)
    orphan = _minutes(2, service, 110, 780)
    orphan["mapping"]["visible"]["parent"] = "root"
    latest = _minutes(3, service, 2, 760)
    latest["is_archived"] = True
    no_time = _minutes(4, service, None, None)
    foreign = _minutes(5, service, 830, 850) | {"ownerId": "someone_else"}
    hidden = _minutes(6, service, 125, 899)
    hidden["mapping"]["visible"]["message"]["metadata"] = {"isSummary": True}
    sibling = _minutes(7, service, 40, 45) | {"update_time": service.now - 1}
    sibling["mapping"]["discard"]["message"]["create_time"] = service.now - 2
    duplicate = _minutes(8, service, 880, 889)
    linear = _minutes(9, service, 320, 500)
    del linear["current_node"], linear["mapping"]["discard"]
    tie = _minutes(10, service, 10, 500)
    only_future = _minutes(11, service, 900, 904)
    disabled = _minutes(12, service, 889, 898)
    disabled["mapping"]["root"]["ownerId"] = "someone_else"
    for row in (before, orphan, foreign, duplicate, only_future, disabled):
        for node in row["mapping"].values():
            if node["message"]:
                node["message"]["content"]["parts"] = ["unavailable"]
    for row in (hidden, deferred):
        row["mapping"]["visible"]["message"]["content"]["parts"] = ["unavailable"]
    source = snapshot._text

    def inspect(message):
        assert "unavailable" not in message["content"]["parts"]
        return source(message)

    monkeypatch.setattr(snapshot, "_text", inspect)
    _write(
        path,
        [
            ("conversations-02.json", [duplicate, linear, tie, only_future, disabled]),
            (
                "conversations-01.json",
                [before, deferred, orphan, latest, no_time, foreign, hidden, sibling, duplicate],
            ),
        ],
    )
    page = _action(client, "preview", offset=0, **fields)
    assert page["ok"] and page["total"] == 7 and page["skipped"] == 7
    assert [row["id"] for row in page["items"]] == [_latest(page, i) for i in (3, 9, 10, 6, 1, 7, 4)]
    assert page["items"][0]["archived"] and page["items"][4]["partial"]
    assert page["items"][-1]["last_at"] is None and page["items"][-1]["undated"] == 2
    with DeviceState.open(client.folder, vault=client.vault) as device:
        state = device.get("preview", fields["scope_id"])
        assert state["sizes"] == [9, 5]
        assert state["order"] == [3, 10, 11, 6, 1, 7, 4] and len(state["shown"]) == 7
        serialized = json.dumps(state)
        for private in (
            "Lecture",
            "thread-",
            "meteor",
            fields["file"],
            str(service.start + 760),
            "PRIVATE_HEADING",
        ):
            assert private not in serialized
    assert "ingest" not in service.calls
    reply = _action(client, "snapshot", **_upload(fields, page, _latest(page, 3), _latest(page, 10)))
    assert reply["ok"] and reply["accepted"] == 4
    with service.storage.session() as db:
        assert {r[0] for r in db.execute("SELECT thread_id FROM messages")} == {"thread-3", "thread-10"}
        assert val(db, "SELECT count(*) FROM windows") == 0


@pytest.mark.parametrize("cap", [1, 65536])
def test_reopened_page_keeps_stable_selection_without_caching_content(
    snapshot_device, service, monkeypatch, cap
):
    monkeypatch.setattr(selection, "_SMALL_DOCUMENT", 0)
    monkeypatch.setattr(selection, "_ORDER_LIMIT", cap)
    client, fields, path = _archive(snapshot_device)
    _write(
        path,
        [
            (
                f"conversations-{k}.json",
                [_minutes(i, service, 9, 20 + i) for i in range(20 * k, 20 * (k + 1))],
            )
            for k in range(3)
        ],
    )
    page = _action(client, "preview", offset=0, **fields)
    assert page["total"] == 60 and page["items"][0]["id"] == _latest(page, 59)
    assert (
        _action(client, "snapshot", **_upload(fields, page, _latest(page, 0)))["code"]
        == "snapshot_selection"
    )
    with DeviceState.open(client.folder, vault=client.vault) as device:
        remembered = device.get("preview", fields["scope_id"])
        assert (remembered["order"] is None) == (cap == 1)
    marks = []
    parse = selection.parse_records

    def part(data):
        marks.append(len(data))
        return parse(data)

    monkeypatch.setattr(selection, "parse_records", part)
    out = _action(client, "preview", offset=40, confirmation=page["confirmation"], **fields)
    assert out["items"][-1]["id"] == _latest(page, 0) and len(marks) == (7 if cap == 1 else 1)
    marks.clear()
    reply = _action(client, "snapshot", **_upload(fields, page, _latest(page, 59), _latest(page, 0)))
    assert reply["ok"] and reply["accepted"] == 4 and len(marks) == 2
    assert _action(client, "snapshot", **_upload(fields, page))["code"] == "snapshot_changed"
    with DeviceState.open(client.folder, vault=client.vault) as device:
        assert not device.get("preview", fields["scope_id"])


@pytest.mark.parametrize("stage", ["between", "next", "confirm"])
def test_same_size_unselected_shard_tamper_cancels_preview(
    snapshot_device, service, monkeypatch, stage
):
    monkeypatch.setattr(selection, "_SMALL_DOCUMENT", 0)
    client, fields, path = _archive(snapshot_device)
    rows = [_minutes(i, service, 2, 500 - i) for i in range(41)]
    for row in rows:
        row["title"] = "A"

    def write():
        _write(
            path,
            [
                ("conversations-1.json", rows[:20]),
                ("conversations-2.json", rows[20:40]),
                ("conversations-3.json", rows[40:]),
            ],
            method=zipfile.ZIP_STORED,
        )

    write()
    stat = path.stat()

    def change():
        rows[-1]["title"] = "B"
        write()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        assert snapshot._identity(path.stat(), snapshot._MAX_SIZE) == snapshot._identity(
            stat, snapshot._MAX_SIZE
        )

    if stage == "between":
        read = selection.read_document
        calls = []

        def altering(*args, **kwargs):
            reply = read(*args, **kwargs)
            calls.append(1)
            if len(calls) == 1:
                change()
            return reply

        monkeypatch.setattr(selection, "read_document", altering)
        result = _action(client, "preview", offset=0, **fields)
    else:
        page = _action(client, "preview", offset=0, **fields)
        assert page["ok"] and page["total"] == 41
        change()
        if stage == "next":
            result = _action(client, "preview", offset=20, confirmation=page["confirmation"], **fields)
        else:
            result = _action(client, "snapshot", **_upload(fields, page))
    assert not result["ok"] and result["code"] == "snapshot_changed"
    assert "ingest" not in service.calls


def test_access_lost_before_interpreting_the_second_pass(snapshot_device, service, monkeypatch):
    monkeypatch.setattr(selection, "_SMALL_DOCUMENT", 0)
    client, fields, path = _archive(snapshot_device)
    _write(path, [(f"conversations-{i}.json", [_snapshot_row(i, service.start)]) for i in (1, 2)])
    read = selection.read_document

    def revoke(*args, **kwargs):
        reply = read(*args, **kwargs)
        service.revoke()
        return reply

    monkeypatch.setattr(selection, "read_document", revoke)
    monkeypatch.setattr(snapshot, "_text", lambda _: pytest.fail("read after revocation"))
    result = _action(client, "preview", offset=0, **fields)
    assert not result["ok"] and result["code"] == "unauthorized"
    assert "ingest" not in service.calls


def test_unknown_preview_order_cannot_be_reused_for_navigation(snapshot_device, service):
    client, fields = snapshot_device
    Path(fields["file"]).write_text(json.dumps([_snapshot_row(i, service.start) for i in range(21)]))
    page = _action(client, "preview", offset=0, **fields)
    with DeviceState.open(client.folder, vault=client.vault) as state:
        record = state.get("preview", fields["scope_id"])
        record["shown"] = sorted(record["shown"])
        for field in ("index", "sizes", "order"):
            record.pop(field)
        state.put("preview", fields["scope_id"], record)
    assert (
        _action(client, "preview", offset=20, confirmation=page["confirmation"], **fields)["code"]
        == "snapshot_changed"
    )
    assert (
        _action(client, "snapshot", **_upload(fields, page, _latest(page, 20)))["code"]
        == "snapshot_selection"
    )
    sent = _action(client, "snapshot", **_upload(fields, page))
    assert sent["ok"] and sent["accepted"] == 2


@pytest.mark.parametrize("archive", [False, True])
def test_single_part_needs_only_one_parse_for_the_first_page(
    snapshot_device, service, archive, monkeypatch
):
    client, fields = snapshot_device
    row = _snapshot_row(8, service.start)
    if archive:
        client, fields, path = _archive(snapshot_device)
        _write(path, [("account.json", b"ignored"), ("conversations.json", [row])])
    else:
        Path(fields["file"]).write_text(json.dumps([row]))
    monkeypatch.setattr(selection, "_SMALL_DOCUMENT", 0)
    actual = selection.parse_records
    seen = []

    def parse(data):
        seen.append(1)
        return actual(data)

    monkeypatch.setattr(selection, "parse_records", parse)
    page = _action(client, "preview", offset=0, **fields)
    assert page["ok"] and page["total"] == 1 and seen == [1]
    assert _action(client, "snapshot", **_upload(fields, page))["accepted"] == 2
    assert seen == [1, 1]


def test_recheck_before_fetching_uncached_page(snapshot_device, service, monkeypatch):
    client, fields = snapshot_device
    Path(fields["file"]).write_text(json.dumps([_snapshot_row(i, service.start) for i in range(21)]))
    monkeypatch.setattr(selection, "_ORDER_LIMIT", 1)
    page = _action(client, "preview", offset=0, **fields)
    rank = selection._rank

    def revoke(*args, **kwargs):
        result = rank(*args, **kwargs)
        service.revoke()
        return result

    monkeypatch.setattr(selection, "_rank", revoke)
    monkeypatch.setattr(selection, "_fetch", lambda *_: pytest.fail("reread after revocation"))
    result = _action(client, "preview", offset=20, confirmation=page["confirmation"], **fields)
    assert not result["ok"] and result["code"] == "unauthorized"
    assert "ingest" not in service.calls


def test_short_item_list_does_not_grant_consent(snapshot_device, service, monkeypatch):
    client, fields = snapshot_device
    rank = selection._rank

    def short(*args, **kwargs):
        digest, sizes, order, items = rank(*args, **kwargs)
        return digest, sizes, order, items[:-1]

    monkeypatch.setattr(selection, "_rank", short)
    result = _action(client, "preview", offset=0, **fields)
    assert not result["ok"] and result["code"] == "snapshot_changed"
    with DeviceState.open(client.folder, vault=client.vault) as state:
        assert state.get("preview", fields["scope_id"]) is None
    assert "ingest" not in service.calls
