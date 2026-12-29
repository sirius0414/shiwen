"""Snapshot links must refer to the observed parent revision, even across batches."""

import json

import pytest
import test_client_sync as sync
from test_client_sync import source

from shiwen.client import collector, selection, snapshot
from shiwen.client.errors import ClientError
from shiwen.client.plan import ClientScope, verify
from shiwen.contracts import Incoming, ParentVersion, Window

client = sync.client
WINDOW = Window(start=5, stop=300)


def node(key, parent, role, at, revision=1, **extra):
    return {
        "id": key,
        "parent": parent,
        "message": {
            "id": key,
            "author": {"role": role},
            "content": {"content_type": "text", "parts": ["How do shadows form?"]},
            "create_time": at,
            "revision": revision,
            **extra,
        },
    }


def tree():
    return {
        "id": "paper",
        "current_node": "answer",
        "mapping": {
            "q": node("q", None, "user", 10, 8),
            "ignored": node("ignored", "q", "assistant", 15, 9),
            "a": node("a", "q", "assistant", 20, 2),
            "f": node("f", "a", "user", 30, 5),
            "answer": node("answer", "f", "assistant", 40),
        },
    }


def read(item):
    scope = ClientScope.model_validate(source("snapshot"))
    return {m.message_id: m for m in snapshot.conversation_page(item, scope, WINDOW).messages}


@pytest.mark.parametrize("retention", ["body", "summary"])
@pytest.mark.parametrize("complete", [True, False])
def test_exact_parents_and_summary_retention(client, tmp_path, retention, complete):
    runner, server = client
    server.plan["scopes"] = [source("snapshot", retention=retention, windows=[])]
    record = tree()
    record["mapping"]["q"]["message"].update(truncated=not complete)
    record["mapping"]["q"]["message"]["content"]["parts"].append("\nsecret=PRIVATE_SYNTHETIC")
    current = read(record)
    assert current["a"].parent_version == ParentVersion(revision=8, complete=complete)
    assert current["f"].parent_version == ParentVersion(revision=2, complete=True)
    path = tmp_path / "paper.json"
    path.write_text(json.dumps(record))
    page = selection.preview(runner, "snapshot", path, personal=True)
    assert page["items"][0]["count"] == 4 and not server.batches
    reader = selection.confirmed_file(
        runner.state,
        path,
        personal=True,
        current_branch=True,
        confirmation=page["confirmation"],
        revision=page["revision"],
        thread_ids=[page["items"][0]["id"]],
    )
    (receipt,) = runner.snapshot("snapshot", reader)
    assert receipt.accepted == 4 and not receipt.complete
    (packet,) = server.batches
    assert "PRIVATE_SYNTHETIC" not in packet.model_dump_json()
    root, answer, follow, last = packet.messages
    assert [m.message_id for m in packet.messages] == ["q", "a", "f", "answer"]
    assert "parent_version" not in root.model_dump()
    for child, parent in ((answer, root), (follow, answer), (last, follow)):
        assert child.parent_id == parent.message_id
        assert child.parent_version == ParentVersion(revision=parent.revision, complete=parent.complete)
    assert root.complete == (complete and retention == "body")
    assert answer.complete == (retention == "body")
    old = answer.model_dump(exclude={"parent_version"})
    assert Incoming.model_validate(old).model_dump() == old


@pytest.mark.parametrize(
    "barrier",
    [
        "truncated",
        "missing_time",
        "earlier",
        "future",
        "hidden",
        "reserved",
        "invisible",
        "alias",
        "indirect",
    ],
)
def test_followup_never_certifies_an_unverified_parent(barrier):
    item = tree()
    nodes = item["mapping"]
    answer = nodes["a"]["message"]
    if barrier == "truncated":
        answer["truncated"] = True
    elif barrier == "missing_time":
        answer["create_time"] = None
    elif barrier == "earlier":
        answer["create_time"] = 4
    elif barrier == "future":
        answer["create_time"] = 300
    elif barrier == "hidden":
        answer["metadata"] = {"isSummary": True}
    elif barrier == "reserved":
        answer["content"]["parts"] = ["拾问 " + "a" * 32 + " 提示"]
    elif barrier == "alias":
        answer["id"] = "a-copy"
    elif barrier == "invisible":
        answer["content"]["parts"] = ["\u200b\t\u200f"]
    else:
        nodes["tool"] = node("tool", "a", "tool", 22)
        nodes["f"]["parent"] = "tool"
    messages = read(item)
    assert messages["f"].parent_id is None
    assert "parent_version" not in messages["f"].model_dump()
    assert messages["answer"].parent_version == ParentVersion(revision=5, complete=True)


@pytest.mark.parametrize("boundary", ["before", "after", "hidden", "foreign", "invisible"])
def test_nonselected_question_cannot_lend_its_version(boundary):
    item = tree()
    source = item["mapping"]["q"]["message"]
    if boundary == "foreign":
        source["metadata"] = {"ownerId": "other"}
    elif boundary == "hidden":
        source["metadata"] = {"isVisuallyHiddenFromConversation": True}
    elif boundary == "invisible":
        source["content"]["parts"] = ["\u200b\t\u200f"]
    else:
        source["create_time"] = 4 if boundary == "before" else WINDOW.stop
    messages = read(item)
    assert not {"q", "a", "ignored"}.intersection(messages)
    if boundary == "foreign":
        assert not messages
    else:
        assert messages["f"].parent_version is None


@pytest.mark.parametrize("answer_time", [510, 509, 8, None])
def test_question_is_last_in_one_batch_and_answer_first_in_next(answer_time):
    scope = ClientScope.model_validate(source("snapshot"))
    record = {"id": "example", "mapping": {}, "current_node": "m500"}
    previous = None
    for n in range(501):
        key = f"m{n}"
        role = "user" if n == 0 or n % 2 else "assistant"
        record["mapping"][key] = node(key, previous, role, n + 10, n + 1)
        previous = key
    record["mapping"]["m500"]["message"]["create_time"] = answer_time
    window = Window(start=5, stop=600)
    page = snapshot.conversation_page(record, scope, window)
    first, second = collector._pack([page], scope, window, background=False)
    assert len(first.messages) == 500 and first.messages[-1].message_id == "m499"
    (answer,) = second.messages
    assert answer.message_id == "m500" and answer.parent_id == "m499"
    assert answer.sent_at == answer_time
    assert answer.parent_version == ParentVersion(revision=500, complete=True)


def test_old_server_cannot_accept_a_snapshot_without_parent_proofs(client, tmp_path, monkeypatch):
    runner, server = client
    server.plan["scopes"] = [source("snapshot", windows=[])]
    path = tmp_path / "paper.json"
    path.write_text(json.dumps(tree()))
    page = selection.preview(runner, "snapshot", path, personal=True)
    reader = selection.confirmed_file(
        runner.state,
        path,
        personal=True,
        current_branch=True,
        confirmation=page["confirmation"],
        revision=page["revision"],
        thread_ids=[page["items"][0]["id"]],
    )
    post = runner.api.post
    seen = []

    def unsupported(route, payload=None, **kwargs):
        if route == "verify":
            seen.append(payload)
            if "revision_parents" in payload:
                raise ClientError("invalid_input", status=422)
        return post(route, payload, **kwargs)

    monkeypatch.setattr(runner.api, "post", unsupported)

    def refused(*args, **kwargs):
        pytest.fail("A snapshot was opened before the service accepted revision proofs")

    monkeypatch.setattr(snapshot, "read_document", refused)
    monkeypatch.setattr(selection, "read_document", refused)
    with pytest.raises(ClientError, match="server_update"):
        selection.preview(runner, "snapshot", path, personal=True)
    for read in (reader, snapshot.selected_file(path, personal=True)):
        with pytest.raises(ClientError, match="server_update"):
            list(runner.snapshot("snapshot", read))
    assert [v["revision_parents"] for v in seen] == [True] * 3
    assert not server.batches and not runner.state.get("pending", "snapshot")
    verify(runner.api, ClientScope.model_validate(source("codex")), background=True)
    assert seen[-1] == {"scope_id": "codex", "revision": 1, "background": True}
