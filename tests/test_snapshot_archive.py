"""A ZIP is a local source for an explicit selection, never a batch to upload."""

import json
import os
import stat
import zipfile
from pathlib import Path

import pytest
import test_client_desktop as desktop
from test_client_desktop import _action, _snapshot_row, _upload

from shiwen.client import snapshot, snapshot_archive
from shiwen.client.errors import ClientError
from shiwen.db import val

service = desktop.service
snapshot_device = desktop.snapshot_device


def _write(path, members, *, method=zipfile.ZIP_DEFLATED, comment=b""):
    with zipfile.ZipFile(path, "w", compression=method) as archive:
        archive.comment = comment
        for name, rows in members:
            archive.writestr(name, rows if isinstance(rows, bytes) else json.dumps(rows))


def _archive(device):
    client, fields = device
    path = Path(fields["file"]).with_suffix(".ZIP")
    return client, {**fields, "file": str(path)}, path


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
@pytest.mark.parametrize("comment", [b"", b"local copy"])
def test_selected_pages_cross_shards_without_opening_attachments(
    snapshot_device, service, monkeypatch, compression, comment
):
    client, fields, path = _archive(snapshot_device)
    rows = [_snapshot_row(i, service.start) for i in range(24)]
    names = ["Study/conversations-000.json", "Study/conversations-001.json"]
    _write(
        path,
        [
            (names[1], rows[18:] + [rows[0]]),
            ("Study/shared_conversations.json", b"not a conversation"),
            ("Study/account.json", b"unrelated"),
            ("Study/images/photo.jpg", b"unrelated"),
            (names[0], rows[:18]),
        ],
        method=compression,
        comment=comment,
    )
    members = []
    original = zipfile.ZipFile.open

    def trace(instance, info, *args, **kw):
        assert info.filename in names
        members.append(info.filename)
        return original(instance, info, *args, **kw)

    monkeypatch.setattr(zipfile.ZipFile, "open", trace)
    with pytest.raises(ClientError, match="snapshot_zip_preview"):
        snapshot.selected_file(path, personal=True)
    for retry in [False, True]:
        service.calls.clear()
        first = _action(client, "preview", offset=0, **fields)
        assert first["ok"] and first["total"] == 23 and first["skipped"] == 2
        assert first["items"][0]["title"].startswith("Lecture 1 ")
        last = _action(client, "preview", offset=20, confirmation=first["confirmation"], **fields)
        assert len(last["items"]) == 3 and "ingest" not in service.calls
        assert "PRIVATE" not in json.dumps(first) + json.dumps(last)
        request = _upload(fields, first, first["items"][0]["id"], last["items"][-1]["id"])
        report = _action(client, "snapshot", **request)
        assert report["ok"] and report["accepted"] == (0 if retry else 4)
        assert report["duplicates"] == (4 if retry else 0) and report["last_sync"] is None
        assert _action(client, "snapshot", **request)["code"] == "snapshot_changed"
    assert members == names * 6
    with service.storage.session() as db:
        assert val(db, "SELECT count(*) FROM windows") == 0
        assert val(db, "SELECT count(*) FROM messages") == 4
        assert {r[0] for r in db.execute("SELECT thread_id FROM messages")} == {"thread-1", "thread-23"}
    assert not (path.parent / "Study").exists()


@pytest.mark.parametrize("separator", ["-", "_", ".", ""])
def test_numeric_sort_and_one_based_series(tmp_path, separator):
    path = tmp_path / "notes.zip"
    _write(path, [(f"CONVERSATIONS{separator}{i}.JSON", [i]) for i in range(12, 0, -1)])
    assert snapshot.read_document(path)[0] == list(range(1, 13))


@pytest.mark.parametrize(
    "members",
    [
        ["export.html"],
        ["conversations-002.json"],
        ["conversations-0.json", "conversations-2.json"],
        ["conversations.json", "conversations-1.json"],
        ["conversations-1.json", "conversations_001.json"],
        ["conversations.JSON", "Conversations.json"],
        ["A/conversations-1.json", "B/conversations-2.json"],
        ["A/B/conversations.json"],
        ["../conversations.json"],
        [r"folder\conversations.json"],
        ["/conversations.json"],
        ["./conversations.json"],
        ["A//conversations.json"],
        ["conversations.json/"],
        ["conversations.json", "../attachments/data"],
    ],
)
def test_unrecognized_incomplete_or_ambiguous_layout(tmp_path, members):
    path = tmp_path / "notes.zip"
    _write(path, [(name, []) for name in members])
    with pytest.raises(ClientError, match="invalid_snapshot"):
        snapshot.read_document(path)


@pytest.mark.parametrize(
    "case", ["substitution", "corrupt", "missing", "duplicate", "symlink", "compression"]
)
def test_bad_shard_never_sends_a_valid_sibling(snapshot_device, service, case):
    client, fields, path = _archive(snapshot_device)
    row = _snapshot_row(1, service.start)
    second = json.dumps([_snapshot_row(2, service.start)]).encode()

    def write(payload):
        info = zipfile.ZipInfo("conversations-2.json")
        if case == "symlink":
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
        if case == "compression":
            info.compress_type = zipfile.ZIP_BZIP2
        _write(path, [("conversations-1.json", [row]), (info, payload)], method=zipfile.ZIP_STORED)

    if case == "duplicate":
        second = b'[{"id":"x","id":"y","mapping":{}}]'
    write(second)
    if case == "substitution":
        first = _action(client, "preview", offset=0, **fields)
        previous = path.stat()
        write(second.replace(b"meteor", b"comets"))
        assert path.stat().st_size == previous.st_size
        os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        result = _action(client, "snapshot", **_upload(fields, first))
        assert result["code"] == "snapshot_changed"
    else:
        if case == "corrupt":
            path.write_bytes(path.read_bytes().replace(second, second.replace(b"meteor", b"comets")))
        elif case == "missing":
            path.write_bytes(path.read_bytes()[:-5])
        assert _action(client, "preview", offset=0, **fields)["code"] == "invalid_snapshot"
    assert "ingest" not in service.calls


@pytest.mark.parametrize("limit", ["entries", "directory", "archive", "expanded"])
def test_size_checks_precede_member_access(tmp_path, monkeypatch, limit):
    path = tmp_path / "notes.zip"
    _write(path, [("conversations1.json", []), ("conversations2.json", [])])
    if limit == "expanded":
        monkeypatch.setattr(snapshot, "_MAX_SIZE", 3)
    else:
        key = {"entries": "_MAX_ENTRIES", "directory": "_MAX_DIRECTORY", "archive": "MAX_ARCHIVE"}[
            limit
        ]
        monkeypatch.setattr(snapshot_archive, key, 1)

    def unexpected(*args, **kwargs):
        pytest.fail("member opened")

    monkeypatch.setattr(zipfile.ZipFile, "open", unexpected)
    with pytest.raises(ClientError, match="snapshot_size"):
        snapshot.read_document(path)


@pytest.mark.parametrize(
    "grant",
    [
        {"workspaceRouting": {"project_id": "different"}},
        {"workspace_routing": {"accountId": "different"}},
        {"workspaceRouting": {"workspaceId": "different"}},
        {"metadata": {"workspaceRouting": {"type": "business"}}},
        {"owner": {"account_id": "different"}},
        {"account": {"id": "example", "type": "enterprise"}},
        {"project": {"id": "stars", "kind": "team"}},
        {"workspaceRouting": "unknown"},
    ],
)
def test_routing_metadata_cannot_override_a_personal_scope(snapshot_device, service, grant):
    client, fields, path = _archive(snapshot_device)
    primary = _snapshot_row(0, service.start)
    primary["metadata"] = {"mode": "work", "workspaceRouting": {"workspaceId": "personal"}}
    _write(path, [("conversations.json", [primary, _snapshot_row(1, service.start) | grant])])
    result = _action(client, "preview", offset=0, **fields)
    assert result["total"] == 1 and result["skipped"] == 1
    assert result["items"][0]["title"].startswith("Lecture 0 ")
    assert "ingest" not in service.calls


@pytest.mark.parametrize(
    "grant",
    [
        {"owner": "other"},
        {"owner": {"id": "other", "type": "user"}},
        {"owner": {"type": "unknown"}},
        {"metadata": {"ownerId": "other"}},
        {"metadata": {"owner": {"account_id": "example", "id": "other"}}},
        {"workspaceRouting": {"ownerAccountId": "other"}},
        {"workspaceRouting": {"workspaceOwnerId": "other"}},
        {"workspaceRouting": {"owner": ["example", "other"]}},
        {"workspaceRouting": {"account": {"id": "example", "PlanType": "ChatGPTBusiness"}}},
        {"metadata": {"plan_type": "ChatGPT/Enterprise"}},
        {"project": {"id": "stars", "owner": {"id": "other"}}},
        {"account": {"id": "example", "kind": "ManagedWorkspace"}},
        {"account": {"id": "example", "organizationName": "Course"}},
        {"account_type": "unknown"},
        {"organization": {"type": "company"}},
        {"tenantId": "elsewhere"},
        {"company_id": "elsewhere"},
    ],
)
def test_unresolved_ownership_never_reaches_the_snapshot_reader(
    snapshot_device, service, monkeypatch, grant
):
    client, fields, path = _archive(snapshot_device)
    _write(path, [("conversations.json", [_snapshot_row(1, service.start) | grant])])
    monkeypatch.setattr(snapshot, "_text", lambda *_: pytest.fail("out-of-scope message"))
    result = _action(client, "preview", offset=0, **fields)
    assert result["ok"] and result["total"] == 0 and result["skipped"] == 1
    assert not result["items"] and "ingest" not in service.calls


def test_personal_ownership_and_mode_are_independent(snapshot_device, service):
    client, fields, path = _archive(snapshot_device)
    cases = [
        {"owner": "example"},
        {"owner": {"account_id": "example", "type": "user", "planType": "ChatGPT Pro"}},
        {"workspaceRouting": {"workspaceOwnerId": "example", "mode": "work"}},
        {"project": {"id": "stars", "type": "research", "owner": {"id": "example"}}},
    ]
    _write(
        path,
        [("conversations.json", [_snapshot_row(n, service.start) | d for n, d in enumerate(cases)])],
    )
    result = _action(client, "preview", offset=0, **fields)
    assert result["ok"] and result["total"] == len(cases) and result["skipped"] == 0
    assert "ingest" not in service.calls


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("placement", ["root", "question", "tool", "answer", "sibling", "internal"])
def test_selected_path_stops_at_foreign_ancestor_before_decoding_text(
    snapshot_device, service, monkeypatch, placement, explicit
):
    client, fields, path = _archive(snapshot_device)
    sample = _snapshot_row(0, service.start)
    nodes = sample["mapping"]
    if not explicit:
        del sample["current_node"]
    if placement != "sibling":
        del nodes["discard"]
    sample["update_time"] = service.start + 200
    if placement == "root":
        nodes["root"]["tenant"] = {"id": "foreign"}
    elif placement == "question":
        nodes["question"]["message"]["metadata"] = {"owner": "someone-else"}
    elif placement == "answer":
        nodes["visible"]["message"]["author"]["ownerId"] = "other"
    elif placement == "sibling":
        nodes["discard"]["workspace_id"] = "team"
    else:
        flags = (
            {"companyId": "elsewhere"}
            if placement == "tool"
            else {"isVisuallyHiddenFromConversation": True, "isUserAuthored": False}
        )
        nodes["intermediate"] = {
            "id": "intermediate",
            "parent": "question",
            "message": {"author": {"role": "tool"}, "metadata": flags},
        }
        nodes["visible"]["parent"] = "intermediate"
    decoded = []
    parse = snapshot._text

    def track(raw):
        decoded.append(raw["id"])
        return parse(raw)

    monkeypatch.setattr(snapshot, "_text", track)
    _write(path, [("conversations.json", [sample])])
    result = _action(client, "preview", offset=0, **fields)
    assert result["ok"] and "ingest" not in service.calls
    if placement in {"root", "question"}:
        assert result["total"] == 0 and not decoded
        return
    [item] = result["items"]
    if placement == "internal":
        assert item["title"] and decoded == ["question", "visible"]
        return
    assert decoded == (["question", "visible"] if placement == "sibling" else ["question"])
    assert not item["title"] and item["partial"] and item["count"] == len(decoded)
