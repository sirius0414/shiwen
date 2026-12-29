"""Synthetic Codex protocol pages. No installed CLI, account or history is used."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy

import pytest

from shiwen.client.codex import (
    CodexIdentity,
    CodexUnavailable,
    authorize_codex,
    identity,
    read_codex,
    reader,
)
from shiwen.client.codex.messages import read_turn
from shiwen.client.errors import ClientError

T0 = 57_598
T1 = 57_600


def turn(key, at=T0, end=T1):
    return {
        "id": key,
        "status": "completed",
        "startedAt": at,
        "completedAt": end,
        "items": [],
        "itemsView": "notLoaded",
    }


def question(key, prompt="Why does a sundial need a latitude adjustment?", **fields):
    return {
        "id": key,
        "type": "userMessage",
        "content": [{"type": "text", "text": prompt}],
        **fields,
    }


def response(key, text="A gnomon should be parallel to the polar axis.", **fields):
    return {"id": key, "type": "agentMessage", "text": text, "phase": "final_answer", **fields}


def item(turn_id, value, at=None):
    clock = "completedAtMs" if value["type"] == "agentMessage" else "startedAtMs"
    return {"turnId": turn_id, "item": value, clock: None if at is None else at * 1000}


class History:
    def __init__(self, folder):
        self.folder = folder.resolve()
        self.subject = {
            "account": {"type": "chatgpt", "planType": "free"},
            "userId": "fictional-reader",
            "workspaceRouting": {"chatgptAccountId": "fictional-space"},
        }
        self.rows = {}
        self.turns = {}
        self.entries = {}
        self.calls = []
        self.metadata = {}
        self.unindexed = set()
        self.projects = {}
        self.cycle_method = None
        self.allowlisting_failure = False

    def add(self, key, *, archived=False, **extra):
        self.rows[key] = {
            "id": key,
            "cwd": str(self.folder),
            "source": "vscode",
            "threadSource": "user",
            "ephemeral": False,
            "preview": "never use the list preview",
            "turns": [],
            "updatedAt": T1,
            "archived": archived,
            **extra,
        }
        self.turns[key] = [turn("turn-" + key)]
        self.entries[key, "turn-" + key] = [
            item("turn-" + key, question("q-" + key), T0),
            item("turn-" + key, response("a-" + key), T1),
        ]

    def call(self, method, params, **_):
        self.calls.append((method, deepcopy(params)))
        if method == "account/read":
            assert params == {"refreshToken": False}
            return self.subject
        if method == "thread/list":
            assert params["currentAccountOnly"] is True
            assert params["cwd"] == str(self.folder)
            assert params["modelProviders"] == []
            assert set(params["sourceKinds"]) == {"cli", "vscode", "appServer"}
            assert params["useStateDbOnly"] is True
            assert params["sortKey"] == "updated_at"
            rows = [
                row
                for key, row in self.rows.items()
                if row["archived"] is params["archived"]
                and key not in self.unindexed
                and key in params.get("includedThreadIds", self.rows)
                and (self.allowlisting_failure or key not in params.get("excludedThreadIds", ()))
                and row.get("attachedToThreadId") == params.get("attachedToThreadId")
            ]
        elif method == "thread/read":
            assert params["includeTurns"] is False
            key = params["threadId"]
            return {"thread": self.rows[key] | self.metadata.get(key, {})}
        elif method == "project/read":
            return {"project": self.projects[params["projectId"]]}
        elif method == "thread/turns/list":
            assert params["itemsView"] == "notLoaded"
            rows = self.turns[params["threadId"]]
        elif method == "thread/items/list":
            assert params["sortDirection"] == "asc"
            assert params["deferOutput"] == {"commandExecution": True, "mcpToolCall": True}
            rows = self.entries[params["threadId"], params["turnId"]]
        else:
            pytest.fail(f"unexpected method {method}")
        cursor = int(params.get("cursor", "0"))
        following = str(cursor + 1) if cursor + 1 < len(rows) else None
        if self.cycle_method == method:
            following = "1"
        return {"data": rows[cursor : cursor + 1], "nextCursor": following}

    @contextmanager
    def connection(self, **_):
        yield self

    def scan(self, **opts):
        params = {
            "start": T0,
            "stop": T1 + 2,
            "verify_callback": lambda: None,
            "identity": self.binding,
        }
        return list(read_codex(self.folder, **(params | opts)))

    def requested(self, method):
        return [params for name, params in self.calls if name == method]


@pytest.fixture
def history(tmp_path, monkeypatch):
    stream = History(tmp_path)
    monkeypatch.setattr(identity, "connection", stream.connection)
    monkeypatch.setattr(reader, "connection", stream.connection)
    stream.binding = authorize_codex(stream.folder)
    stream.calls.clear()
    return stream


def flatten(pages):
    return [message for page in pages for message in page.messages]


@pytest.mark.parametrize(
    "replacement",
    [
        {"account": None},
        {"userId": None},
        {"userId": "other-profile"},
        {"account": {"type": "apiKey"}},
        {"workspaceRouting": {}},
        {"workspaceRouting": {"chatgptAccountId": "other-workspace"}},
        *(
            {"account": {"type": "chatgpt", "planType": plan}}
            for plan in ("business", "team", "enterprise", "edu", "unknown", "unrecognized")
        ),
    ],
)
def test_identity_is_required_even_for_list_projections(history, replacement):
    history.subject.update(replacement)
    pages = history.scan()
    assert [(page.status, page.code) for page in pages] == [("denied", "codex_identity")]
    assert not history.requested("thread/list")


def test_identity_is_bound_to_one_directory_and_storage_contains_no_name(history):
    data = history.binding.to_dict()
    assert "fictional" not in str(data) and str(history.folder) not in str(data)
    assert CodexIdentity.from_dict(data) == history.binding
    with pytest.raises(CodexUnavailable):
        CodexIdentity.from_dict(data | {"account": ""})
    other = history.folder / "other"
    other.mkdir()
    pages = history.scan(identity=authorize_codex(other))
    assert pages[0].status == "denied"
    assert not history.requested("thread/list")


def test_pages_archives_followups_and_exact_message_times(history):
    history.add("root")
    history.add("copy")
    history.add("older", archived=True, updatedAt=T1 + 1)
    history.turns["older"].append(turn("old", 1, 10))
    history.add("unchanged", updatedAt=5)
    result = history.scan()
    assert all(page.status == "success" for page in result)
    messages = flatten(result)
    assert len(messages) == 6
    assert len({msg.message_id for msg in messages}) == 6
    assert sum(msg.archived for msg in messages) == 2
    assert all(msg.precision == "message" for msg in messages)
    assert all(msg.thread_updated_at == history.rows[msg.thread_id]["updatedAt"] for msg in messages)
    assert {msg.parent_id for msg in messages if msg.role == "assistant"} == {
        "q-root",
        "q-copy",
        "q-older",
    }
    assert all("preview" not in msg.text + msg.title for msg in messages)
    assert not any(req["turnId"] == "old" for req in history.requested("thread/items/list"))
    assert "unchanged" not in {req["threadId"] for req in history.requested("thread/read")}


def test_late_reply_keeps_reference_to_previous_window(history):
    history.add("dawn")
    before = flatten(history.scan(stop=T1))
    after = flatten(history.scan(start=T1))
    assert [(m.role, m.sent_at) for m in before] == [("user", T0)]
    assert [(m.role, m.sent_at, m.parent_id) for m in after] == [("assistant", T1, "q-dawn")]


def test_missing_prompt_clock_is_not_a_date_grant(history):
    history.add("undated")
    history.turns["undated"][0]["startedAt"] = None
    history.entries["undated", "turn-undated"][0]["startedAtMs"] = None
    pages = history.scan()
    assert not flatten(pages)
    assert any(page.status == "partial" for page in pages)


def test_missing_item_time_marks_cross_date_ambiguity(history):
    history.add("dawn")
    for value in history.entries["dawn", "turn-dawn"]:
        value.pop("startedAtMs", None)
        value.pop("completedAtMs", None)
    result = flatten(history.scan())
    assert [msg.precision for msg in result] == ["boundary", "boundary"]


@pytest.mark.parametrize("status", ["inProgress", "failed", "interrupted", None])
def test_unfinished_answer_is_never_submitted_but_user_question_is_kept(history, status):
    history.add("live")
    state = history.turns["live"][0]
    state.update(status=status, completedAt=None)
    entries = history.entries["live", "turn-live"]
    answer = entries[1]
    answer.update(startedAtMs=(T0 + 1) * 1000, completedAtMs=None)
    for fragment in ("stream", "stream extended"):
        answer["item"]["text"] = fragment
        pages = history.scan()
        assert [(p.status, p.code) for p in pages if p.code] == [("partial", "codex_incomplete")]
        assert [(m.role, m.sent_at, m.complete) for m in flatten(pages)] == [("user", T0, True)]
        assert fragment not in str(pages)
    # A single paged read can also span multiple snapshots of the stream.
    entries.append(deepcopy(answer))
    entries[-1]["item"]["text"] += " again"
    assert [m.message_id for m in flatten(history.scan())] == ["q-live"]
    entries.pop()
    state.update(status="completed", completedAt=T1)
    answer["item"]["text"] = "Finished answer."
    answer["completedAtMs"] = T1 * 1000
    before = history.scan(stop=T1)
    after = history.scan(start=T1)
    assert all(p.status == "success" for p in before + after)
    assert [m.role for m in flatten(before)] == ["user"]
    (final,) = flatten(after)
    assert (final.role, final.sent_at, final.precision) == ("assistant", T1, "message")
    assert final.complete and final.parent_id == "q-live" and final.text == "Finished answer."
    assert flatten(history.scan(start=T1)) == [final]


@pytest.mark.parametrize(
    "changes",
    [
        {"phase": None},
        {"phase": "unknown"},
        {"truncated": True},
        {"isTruncated": True},
        {"outputDeferred": True},
    ],
)
def test_incomplete_or_uncertain_answers_keep_a_gap_without_publishing_text(history, changes):
    history.add("limited")
    answer = history.entries["limited", "turn-limited"][1]
    if "outputDeferred" in changes:
        answer.update(changes)
    else:
        answer["item"].update(changes)
    pages = history.scan()
    assert [m.role for m in flatten(pages)] == ["user"]
    assert pages[0].status == "partial" and pages[0].code == "codex_incomplete"
    assert answer["item"]["text"] not in str(pages)


def test_answer_start_time_cannot_become_a_precise_completion_time(history):
    history.add("late")
    answer = history.entries["late", "turn-late"][1]
    answer.update(startedAtMs=(T0 + 1) * 1000, completedAtMs=None)
    question, reply = flatten(history.scan())
    assert question.sent_at == T0 and question.precision == "message"
    assert reply.sent_at == T1 and reply.precision == "boundary"
    history.turns["late"][0]["completedAt"] = None
    pages = history.scan()
    assert [m.role for m in flatten(pages)] == ["user"]
    assert pages[0].status == "partial"


def test_unfinished_turn_without_assistant_marks_gap_and_keeps_each_question(history):
    history.add("live")
    history.turns["live"][0].update(status="failed", completedAt=None)
    entries = history.entries["live", "turn-live"]
    entries[1] = item("turn-live", question("another"), T0 + 1)
    pages = history.scan()
    assert pages[0].status == "partial"
    assert [m.message_id for m in flatten(pages)] == ["q-live", "another"]


def test_side_listing_does_not_require_a_recent_or_active_parent(history):
    history.add("owner", archived=True, updatedAt=1)
    history.add("side", attachedToThreadId="owner")
    pages = history.scan(side=True)
    assert [m.message_id for m in flatten(pages)] == ["q-side", "a-side"]
    assert not flatten(history.scan(side=True, excluded_threads=frozenset({"owner"})))


@pytest.mark.parametrize(
    "details", [{"isShared": True}, {"isTeam": True}, {"forkedFromId": "excluded"}]
)
def test_untrusted_parent_prevents_even_a_side_preview(history, details):
    history.add("owner", archived=True, updatedAt=1)
    history.add("side", attachedToThreadId="owner")
    history.metadata["owner"] = details
    pages = history.scan(side=True, excluded_threads=frozenset({"excluded"}))
    assert pages[-1].status == "partial"
    assert not flatten(pages)
    assert not any(req.get("attachedToThreadId") for req in history.requested("thread/list"))
    assert not history.requested("thread/turns/list")


def test_side_checks_attachment_and_distinct_fork_origin(history):
    history.add("parent")
    history.add("side", attachedToThreadId="parent", forkedFromId="excluded")
    history.add("nested", attachedToThreadId="side")
    pages = history.scan(side=True, excluded_threads=frozenset({"excluded"}))
    assert pages[-1].status == "partial"
    assert not flatten(pages)
    assert not any(req.get("attachedToThreadId") == "side" for req in history.requested("thread/list"))
    assert not history.requested("thread/turns/list")


def test_side_ancestor_is_checked_again_before_reading_any_turns(history):
    history.add("owner")
    history.add("side", attachedToThreadId="owner")
    original = history.call

    def change_after_listing(method, params, **kwargs):
        response = original(method, params, **kwargs)
        if method == "thread/list" and params.get("attachedToThreadId") == "owner":
            history.metadata["owner"] = {"workspaceType": "team"}
        return response

    history.call = change_after_listing
    pages = history.scan(side=True)
    assert pages[-1].status == "partial"
    assert not flatten(pages)
    assert not history.requested("thread/turns/list")


def test_inherited_turns_are_found_even_if_list_omits_lineage(history):
    history.add("root")
    history.add("branch")
    history.metadata["branch"] = {"forkedFromId": "root"}
    history.turns["branch"].append(turn("turn-root"))
    pages = history.scan()
    assert all(p.status == "success" for p in pages)
    assert len(flatten(pages)) == 4
    assert not any(
        req["threadId"] == "branch" and req["turnId"] == "turn-root"
        for req in history.requested("thread/items/list")
    )
    history.calls.clear()
    refused = history.scan(excluded_threads=frozenset({"root"}))
    assert refused[-1].status == "partial"
    assert not history.requested("thread/items/list")


def test_organization_subagent_and_automatic_records_get_no_body_read(history):
    history.add("worker", parentThreadId="another")
    history.add("auto", threadSource="automation")
    history.add("shared", isShared=True)
    history.add("hidden")
    history.add("org", workspaceKind="business")
    history.add("unrecognized", threadSource="unfamiliar")
    pages = history.scan(excluded_threads=frozenset({"hidden"}))
    assert pages[-1].status == "partial"
    assert not history.requested("thread/read")
    assert not history.requested("thread/items/list")


def test_disagreement_between_index_and_thread_metadata_stops_reads(history):
    history.add("stale")
    history.metadata["stale"] = {"isShared": True}
    assert history.scan()[-1].status == "partial"
    assert not history.requested("thread/turns/list")


@pytest.mark.parametrize("key", ["fork", "root"])
@pytest.mark.parametrize("index", [None, "omitted", "chatgpt_handoff", "automation"])
def test_user_only_session_requires_full_user_metadata_regardless_of_index(history, key, index):
    history.add("root")
    history.add("fork", forkedFromId="root")
    history.metadata[key] = {"threadSource": "user"}
    if index == "omitted":
        history.rows[key].pop("threadSource")
    else:
        history.rows[key]["threadSource"] = index
    if index in (None, "omitted"):
        verify(history, "fork", require_user=True)
        history.metadata[key] = {}
    with pytest.raises(CodexUnavailable, match="codex_session"):
        verify(history, "fork", require_user=True)
    assert not history.requested("thread/turns/list")


def test_named_local_project_requires_matching_roots(history):
    history.add("member", projectId="orbit")
    history.projects["orbit"] = {
        "id": "orbit",
        "metadata": {},
        "roots": [{"path": str(history.folder)}],
    }
    assert len(flatten(history.scan())) == 2
    history.calls.clear()
    history.projects["orbit"]["roots"].append({"path": str(history.folder / "other")})
    assert not flatten(history.scan())
    assert not history.requested("thread/read")


def test_exclusions_never_fall_back_to_a_broad_request(history):
    history.add("blocked")
    assert history.scan(excluded_threads=frozenset(map(str, range(101))))[0].status == "unsupported"
    assert not history.requested("thread/list")
    history.allowlisting_failure = True
    denied = history.scan(excluded_threads=frozenset({"blocked"}))
    assert denied[0].status == "denied"
    assert not history.requested("thread/read")


@pytest.mark.parametrize("method", ["thread/list", "thread/turns/list", "thread/items/list"])
def test_repeated_cursor_cannot_confirm_a_window(history, method):
    history.add("example")
    history.cycle_method = method
    assert history.scan()[-1].status == "partial"
    assert len(history.requested(method)) == 2


def test_revocation_before_next_page_prevents_more_item_requests(history):
    history.add("root")

    def revoke():
        if history.requested("thread/items/list"):
            raise ClientError("grant_changed")

    with pytest.raises(ClientError, match="grant_changed"):
        history.scan(verify_callback=revoke)
    assert len(history.requested("thread/items/list")) == 1


def test_credential_markers_are_redacted_across_segments_and_long_text_survives():
    q = question(
        "question",
        content=[
            {"type": "text", "text": "<environment_context>synthetic system material"},
            {"type": "text", "text": "Example pass"},
            {"type": "text", "text": "word=fictional-value\nWhat changes?"},
        ],
    )
    answer = "段落。" * 2500 + "仅适用于夏季。"
    entries = [
        item("turn", record, T0)
        for record in [
            question("auto", "Automation: generated"),
            q,
            q,
            {"type": "mcpToolCall", "result": "excluded"},
            response("status", "not an answer", phase="commentary"),
            response("answer", answer),
            question("hidden", isUserAuthored=False),
            response("wrong"),
        ]
    ]
    result = read_turn(
        entries, thread={"id": "root"}, turn=turn("turn"), archived=False, start=T0, stop=T1
    )
    assert result.status == "success"
    prompt, final = result.messages
    assert prompt.text == "Example [redacted]\nWhat changes?"
    assert final.text == answer and final.parent_id == "question"


def test_image_is_not_read_or_uploaded_and_blocks_full_coverage(history):
    history.add("image")
    first = history.entries["image", "turn-image"][0]
    first["item"]["content"].append({"type": "localImage", "path": "diagram.test"})
    pages = history.scan()
    assert pages[0].status == "preview"
    assert not flatten(pages)[0].complete
    assert "diagram.test" not in str(pages)


def test_malformed_entry_stays_local_and_other_threads_continue(history):
    history.add("bad")
    history.add("good")
    history.entries["bad", "turn-bad"][0]["turnId"] = "mismatch"
    pages = history.scan()
    assert [m.message_id for m in flatten(pages)] == ["q-good", "a-good"]
    assert pages[-1].status == "partial"


def test_no_matching_threads_is_an_explicit_empty_page(history):
    pages = history.scan()
    assert len(pages) == 1 and pages[0].status == "success" and pages[0].messages == ()


def verify(history, tid, **options):
    params = {"identity": history.binding, "side": False, "excluded_threads": frozenset()}
    return reader.verify_session(history.folder, tid, **(params | options))


def test_session_verification_only_reads_current_and_ancestor_metadata(history):
    history.add("main", archived=True)
    history.add("fork")
    history.add("unrelated")
    history.metadata["fork"] = {"forkedFromId": "main"}
    verify(history, "fork")
    assert all(
        req["includedThreadIds"] in (["main"], ["fork"]) for req in history.requested("thread/list")
    )
    assert {req["threadId"] for req in history.requested("thread/read")} == {"main", "fork"}
    assert not history.requested("thread/turns/list")
    assert not history.requested("thread/items/list")
    history.calls.clear()
    with pytest.raises(CodexUnavailable):
        verify(history, "fork", excluded_threads=frozenset({"main"}))
    assert not any(req["threadId"] == "main" for req in history.requested("thread/read"))


def test_session_verification_requires_explicit_parent_for_side(history):
    history.add("root")
    history.add("child", attachedToThreadId="root")
    with pytest.raises(CodexUnavailable):
        verify(history, "child", side=True)
    with pytest.raises(CodexUnavailable):
        verify(history, "child", side=True, parent_id="root", excluded_threads=frozenset({"root"}))
    assert history.calls == []
    with pytest.raises(CodexUnavailable):
        verify(history, "child")
    assert not history.requested("thread/read")
    verify(history, "child", side=True, parent_id="root")
    with pytest.raises(CodexUnavailable):
        verify(history, "root", side=True, parent_id="child")
    assert not history.requested("thread/turns/list")


@pytest.mark.parametrize("timeout", [-1, 0, float("nan"), float("inf")])
def test_no_session_read_without_time_budget(history, timeout):
    with pytest.raises(CodexUnavailable, match="codex_timeout"):
        verify(history, "missing", timeout=timeout)
    assert history.calls == []


def test_session_verification_rejects_unknown_identity_cycles_and_excluded_origins(history):
    history.add("auto", threadSource="automation")
    history.add("root")
    history.metadata["root"] = {"forkedFromId": "root"}
    for key in ("auto", "missing", "root"):
        with pytest.raises(CodexUnavailable) as exc:
            verify(history, key)
        assert exc.value.status == "denied"
    history.calls.clear()
    history.subject["userId"] = "another-account"
    with pytest.raises(CodexUnavailable, match="codex_identity"):
        verify(history, "root")
    assert not history.requested("thread/list")


def test_fresh_session_requires_empty_index_and_explicit_attestation(history):
    history.add("fresh", preview="")
    history.unindexed.add("fresh")
    with pytest.raises(CodexUnavailable):
        verify(history, "fresh")
    assert not history.requested("thread/read")
    verify(history, "fresh", fresh_start=True)
    assert history.requested("thread/read") == [{"threadId": "fresh", "includeTurns": False}]
    assert history.calls[-1][0] == "account/read"
    assert not history.requested("thread/turns/list")
    assert not history.requested("thread/items/list")


@pytest.mark.parametrize(
    "fields",
    [
        {"preview": "A prior message"},
        {"preview": None},
        {"name": "Prior thread"},
        {"threadSource": "automation"},
        {"threadSource": "chatgpt_handoff"},
        {"threadSource": None},
        {"source": "subAgent"},
        {"attachedToThreadId": "main"},
        {"forkedFromId": "main"},
        {"parentThreadId": "main"},
        {"ephemeral": True},
        {"isShared": True},
        {"isOrganization": True},
        {"turns": [turn("existing")]},
        {"cwd": "somewhere-else"},
    ],
)
def test_fresh_marker_does_not_bypass_metadata_checks(history, fields):
    history.add("fresh", preview="")
    history.unindexed.add("fresh")
    history.metadata["fresh"] = fields
    with pytest.raises(CodexUnavailable):
        verify(history, "fresh", fresh_start=True)
    assert not history.requested("thread/items/list")


def test_fresh_trial_does_not_reopen_an_ignored_index_result(history):
    history.add("auto", threadSource="automation")
    history.metadata["auto"] = {"threadSource": "user", "preview": ""}
    with pytest.raises(CodexUnavailable):
        verify(history, "auto", fresh_start=True)
    assert not history.requested("thread/read")
    history.calls.clear()
    with pytest.raises(CodexUnavailable):
        verify(history, "auto", side=True, parent_id="parent", fresh_start=True)
    with pytest.raises(CodexUnavailable):
        verify(history, "auto", fresh_start=True, excluded_threads=frozenset({"auto"}))
    assert not history.calls


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("parent_thread_id", "owner"),
        ("agentId", "agent"),
        ("agent_type", "worker"),
        ("subagentId", "worker"),
        ("parentSessionId", "owner"),
        ("isSubagent", True),
        ("workspace_type", "team"),
        ("workspace_kind", "business"),
        ("ephemeral", True),
        ("organizationName", "Example"),
        ("isTeam", True),
        ("is_enterprise", True),
        ("is_automation", True),
        ("automation_id", "schedule"),
        ("isPersonal", False),
        ("session_source", {"subAgent": {}}),
        ("source", "sub_agent"),
        ("metadata", {"author": {"is_subagent": True}}),
        ("metadata", {"workspace": {"kind": "team"}}),
        ("metadata", {"source": {"type": "automation"}}),
        ("source_kind", "subAgentThreadSpawn"),
        ("is_user_authored", False),
    ],
)
def test_negative_provenance_blocks_unknown_sources_at_every_layer(history, field, value):
    history.add("disallowed", **{field: value})
    assert not flatten(history.scan())
    assert not history.requested("thread/read")
    history.calls.clear()
    history.add("allowed")
    history.entries["allowed", "turn-allowed"][0][field] = value
    assert not flatten(history.scan())


@pytest.mark.parametrize("section", ["account", "workspaceRouting"])
@pytest.mark.parametrize(
    "flags",
    [
        {"organizationId": "group"},
        {"organization_name": "team"},
        {"isTeam": True},
        {"workspaceKind": "shared"},
        {"workspace": {"type": "enterprise"}},
    ],
)
def test_personal_plan_cannot_override_organization_marker(history, section, flags):
    history.subject[section].update(flags)
    with pytest.raises(CodexUnavailable, match="codex_identity"):
        authorize_codex(history.folder)
    assert history.scan()[0].status == "denied"
    assert not history.requested("thread/list")


def test_incremental_scan_stops_older_preview_pages_and_fetches_only_required_parent(history):
    history.add("branch")
    history.metadata["branch"] = {"forkedFromId": "old-parent"}
    history.add("older", updatedAt=5)
    history.add("old-parent", archived=True, updatedAt=4)
    history.add("oldest", updatedAt=3)
    history.add("archived", archived=True, updatedAt=2)
    pages = history.scan()
    assert all(page.status == "success" for page in pages)
    assert {m.thread_id for m in flatten(pages)} == {"branch"}
    projected = [req for req in history.requested("thread/list") if not req.get("includedThreadIds")]
    assert len(projected) == 3
    assert {req["threadId"] for req in history.requested("thread/read")} == {"branch", "old-parent"}
    assert {req["threadId"] for req in history.requested("thread/items/list")} == {"branch"}


def test_user_only_session_checks_index_metadata_and_all_ancestors(history):
    history.add("root")
    history.add("fork", forkedFromId="root")
    verify(history, "fork", require_user=True)
    history.rows["root"]["threadSource"] = None
    verify(history, "fork")
    with pytest.raises(CodexUnavailable, match="codex_session"):
        verify(history, "fork", require_user=True)
    history.rows["root"]["threadSource"] = "user"
    history.metadata["fork"] = {"threadSource": None}
    verify(history, "fork")
    with pytest.raises(CodexUnavailable, match="codex_session"):
        verify(history, "fork", require_user=True)
    assert not history.requested("thread/turns/list")


@pytest.mark.parametrize(
    "value",
    [
        "",
        None,
        "sk-FakeTestMarker",
        "fable@sample.invalid",
        "authorization:ExampleOnly",
        "password:ExampleOnly",
        "138" + "1234" + "5678",
        "192.0.2.13",
    ],
)
@pytest.mark.parametrize("location", ["thread", "turn", "ancestor", "question", "answer"])
def test_private_or_missing_origins_report_a_gap_without_masking(history, value, location):
    history.add("bad")
    history.add("good")
    if location == "thread":
        history.rows["bad"]["id"] = value
    elif location == "turn":
        history.turns["bad"][0]["id"] = value
    elif location == "ancestor":
        if value is None:
            # A null ancestor is a valid root. An invalid fork is not.
            history.rows["bad"]["forkedFromId"] = "malformed/"
        else:
            history.metadata["bad"] = {"forkedFromId": value}
    else:
        entry = history.entries["bad", "turn-bad"][int(location == "answer")]
        entry["item"]["id"] = value
    pages = history.scan()
    assert [m.message_id for m in flatten(pages)] == ["q-good", "a-good"]
    assert (pages[-1].status, pages[-1].code) == ("partial", "codex_format")
    if location in {"thread", "turn", "ancestor"}:
        assert {req["threadId"] for req in history.requested("thread/items/list")} == {"good"}
    if value:
        assert value not in str(pages) and value not in str(history.calls)


@pytest.mark.parametrize("field", ["message", "turn", "thread"])
def test_omitted_origin_fails_closed(history, field):
    history.add("missing")
    record = {
        "message": history.entries["missing", "turn-missing"][0]["item"],
        "turn": history.turns["missing"][0],
        "thread": history.rows["missing"],
    }[field]
    record.pop("id")
    pages = history.scan()
    assert not flatten(pages)
    assert pages[-1].status == "partial" and pages[-1].code == "codex_format"


def test_conflicting_item_ids_reject_the_entire_turn(history):
    history.add("collision")
    question, response = history.entries["collision", "turn-collision"]
    response["item"]["id"] = question["item"]["id"]
    pages = history.scan()
    assert not flatten(pages)
    assert pages[-1].status == "partial" and pages[-1].code == "codex_format"


def test_opaque_identifiers_are_preserved_byte_for_byte(history):
    tid = "000067c3-5474-40e5-8823-f89167c1dabc"
    key = "b" * 7 + "0" * 18 + "b" * 7
    history.add(tid)
    history.turns[tid] = [turn(key)]
    history.entries[tid, key] = [
        item(key, question("record_19.node+1"), T0),
        item(key, response("example-part-34"), T1),
    ]
    pages = history.scan()
    assert all(p.status == "success" for p in pages)
    q, a = flatten(pages)
    assert q.thread_id == a.thread_id == tid
    assert q.turn_id == a.turn_id == key
    assert a.parent_id == q.message_id == "record_19.node+1"
    assert a.message_id == "example-part-34"


def test_session_authorization_disallows_private_location_before_rpc(history):
    with pytest.raises(CodexUnavailable, match="codex_format"):
        verify(history, "fable@sample.invalid")
    with pytest.raises(CodexUnavailable, match="codex_format"):
        verify(history, "child", side=True, parent_id="fable@sample.invalid")
    assert not history.calls


def enable_groups(history):
    groups = []

    def batch(method, requests, **kwargs):
        assert method in {"thread/list", "thread/read", "thread/turns/list"}
        assert 1 <= len(requests) <= 16
        groups.append((method, deepcopy(requests)))
        return [history.call(method, body, **kwargs) for body in requests]

    history.batch = batch
    return groups


@pytest.mark.parametrize("grouped", [True, False])
def test_sparse_origins_do_not_block_personal_threads_or_expose_generated_turns(history, grouped):
    if grouped:
        enable_groups(history)
    for origin in ("automation", "agent_created_thread", "user"):
        history.add(origin, threadSource=None)
        history.metadata[origin] = {"threadSource": origin}
    history.add("visible")
    history.add("explicit", threadSource="agent_created_thread")
    pages = history.scan()
    assert all(page.status == "success" for page in pages)
    assert {message.thread_id for message in flatten(pages)} == {"visible", "user"}
    for method in ("thread/turns/list", "thread/items/list"):
        assert {params["threadId"] for params in history.requested(method)} == {"visible", "user"}
    assert all(params["threadId"] != "explicit" for params in history.requested("thread/read"))


@pytest.mark.parametrize("origin", [None, "unclassified"])
def test_unknown_metadata_cannot_prove_coverage_or_open_a_body(history, origin):
    history.add("opaque", threadSource=None)
    history.metadata["opaque"] = {"threadSource": origin}
    history.add("visible")
    enable_groups(history)
    pages = history.scan()
    assert pages[-1].status == "partial"
    assert {message.thread_id for message in flatten(pages)} == {"visible"}
    assert {p["threadId"] for p in history.requested("thread/turns/list")} == {"visible"}


def test_sparse_origin_rechecked_before_body(history):
    history.add("root", threadSource=None)
    history.metadata["root"] = {"threadSource": "user"}
    original = history.call

    def lose_origin(method, params, **kwargs):
        reply = original(method, params, **kwargs)
        if method == "thread/read":
            history.metadata["root"] = {"threadSource": None}
        return reply

    history.call = lose_origin
    assert history.scan()[-1].status == "partial"
    assert not history.requested("thread/turns/list")
    assert not history.requested("thread/items/list")


@pytest.mark.parametrize("side", [False, True])
def test_grouped_metadata_preserves_direct_results_and_limits(history, side):
    for n in range(35):
        history.add(f"root-{n}", archived=n == 34)
    history.add("branch")
    history.metadata["branch"] = {"forkedFromId": "root-0"}
    history.add("child", attachedToThreadId="root-0")
    history.add("nested", attachedToThreadId="child", archived=True)
    history.add("second", attachedToThreadId="root-0")
    history.add("hidden", attachedToThreadId="root-0")
    history.add("archive", attachedToThreadId="root-34", archived=True)
    options = {"side": side, "excluded_threads": frozenset({"hidden"})}
    serial = history.scan(**options)
    history.calls.clear()
    grouped = enable_groups(history)
    pages = history.scan(**options)
    assert all(p.status == "success" for p in pages)
    assert pages == serial
    assert len(flatten(pages)) == (8 if side else 72)
    assert max(len(group) for _, group in grouped) == 16
    assert any(len(q.get("includedThreadIds", [])) == 32 for q in history.requested("thread/list"))
    assert all(q["excludedThreadIds"] == ["hidden"] for q in history.requested("thread/list"))
    assert not any(m.thread_id == "hidden" for m in flatten(pages))


@pytest.mark.parametrize("stage", ["thread/list", "thread/read", "thread/turns/list"])
def test_grant_change_during_group_prevents_all_body_requests(history, stage):
    history.add("one")
    history.add("two")
    groups = enable_groups(history)

    def revoke():
        if groups and groups[-1][0] == stage:
            raise ClientError("grant_changed")

    with pytest.raises(ClientError, match="grant_changed"):
        history.scan(verify_callback=revoke)
    assert not history.requested("thread/items/list")


@pytest.mark.parametrize("change", ["foreign", "excluded", "missing", "mismatch"])
def test_one_bad_header_stops_its_entire_group(history, change):
    history.add("one")
    history.add("two")
    history.add("side", attachedToThreadId="one")
    enable_groups(history)
    original = history.batch

    def alter(method, params):
        replies = original(method, params)
        if method == "thread/read":
            if change == "missing":
                replies.pop()
            elif change == "foreign":
                replies[-1]["thread"]["isShared"] = True
            elif change == "excluded":
                replies[-1]["thread"]["id"] = "excluded"
            else:
                replies.reverse()
        return replies

    history.batch = alter
    pages = history.scan(side=True, excluded_threads=frozenset({"excluded"}))
    assert pages[-1].status != "success" and not flatten(pages)
    assert not history.requested("thread/turns/list")
    assert not any("attachedToThreadId" in entry for entry in history.requested("thread/list"))


@pytest.mark.parametrize("when", ["header", "first", "last"])
def test_parent_drift_stops_next_body_page_and_discards_changed_turn(history, when):
    history.add("one")
    history.add("two")
    history.add("side", attachedToThreadId="one")
    enable_groups(history)
    original = history.call

    def change(method, params, **kwargs):
        reply = original(method, params, **kwargs)
        if (
            (when == "header" and method == "thread/turns/list")
            or (when == "first" and method == "thread/items/list" and "cursor" not in params)
            or (when == "last" and method == "thread/items/list" and "cursor" in params)
        ):
            history.metadata["one"] = {"isShared": True}
        return reply

    history.call = change
    pages = history.scan(side=True)
    assert not flatten(pages) and pages[-1].status == "partial"
    assert len(history.requested("thread/items/list")) == ["header", "first", "last"].index(when)


@pytest.mark.parametrize("changed", [True, False])
def test_repeated_turn_id_cannot_certify_a_window(history, changed):
    history.add("overlap")
    repeat = deepcopy(history.turns["overlap"][0])
    if changed:
        repeat["completedAt"] += 1
    history.turns["overlap"].append(repeat)
    pages = history.scan()
    assert pages[-1].status == "partial" and pages[-1].code == "codex_page"
    assert len(flatten(pages)) == 2


@pytest.mark.parametrize("side", [False, True])
def test_checkpoint_reauthenticates_without_reading_confirmed_bodies(history, side):
    for key in ("one", "two", "three"):
        history.add(key)
        history.add("side-" + key, attachedToThreadId=key)
    enable_groups(history)
    full = flatten(history.scan(side=side))
    before = history.scan(side=side, should_yield=lambda: True)
    point = before[-1].checkpoint
    assert before[-1].yielded and point and point.count == 1
    assert "one" not in point.model_dump_json()
    history.calls.clear()
    after = history.scan(side=side, resume=point)
    assert after[0].resumed and after[0].checkpoint == point
    assert flatten(before) + flatten(after) == full
    assert history.requested("account/read")
    assert history.requested("thread/read")
    assert not any(q["threadId"] == full[0].thread_id for q in history.requested("thread/items/list"))


@pytest.mark.parametrize("changed", ["window", "archive", "fork", "metadata", "turn", "added"])
def test_stale_checkpoint_restarts_from_the_first_root(history, changed):
    history.add("one")
    history.add("two")
    history.add("side", attachedToThreadId="one")
    enable_groups(history)
    point = history.scan(side=True, should_yield=lambda: True)[-1].checkpoint
    assert point and point.count == 1
    options = {}
    if changed == "window":
        options["stop"] = T1 + 50
    elif changed == "archive":
        history.rows["side"]["archived"] = True
    elif changed == "fork":
        history.metadata["one"] = {"forkedFromId": "two"}
    elif changed == "metadata":
        history.metadata["one"] = {"originator": "changed"}
    elif changed == "turn":
        history.turns["side"][0]["completedAt"] += 1
    elif changed == "added":
        history.add("other", attachedToThreadId="one")
    after = history.scan(side=True, resume=point, **options)
    assert not any(p.resumed for p in after)
    assert any(m.thread_id == "side" for m in flatten(after))


def add_turns(history, key, count):
    history.turns[key] = []
    for n in range(count):
        tid = f"round-{key}-{n}"
        history.turns[key].append(turn(tid))
        history.entries[key, tid] = [
            item(tid, question(f"question-{key}-{n}"), T0),
            item(tid, response(f"reply-{key}-{n}"), T1),
        ]


@pytest.mark.parametrize("fork", [False, True])
@pytest.mark.parametrize("grouped", [False, True])
def test_checkpoint_inside_first_root_after_a_whole_turn(history, fork, grouped):
    history.add("first")
    history.add("parent")
    if fork:
        history.metadata["first"] = {"forkedFromId": "parent"}
    if grouped:
        enable_groups(history)
    add_turns(history, "first", 39)
    entire = flatten(history.scan())
    before = history.scan(should_yield=lambda: True)
    point = before[-1].checkpoint
    assert before[-1].yielded and point and point.position == (0, 8)
    assert len(flatten(before)) == 16
    assert "first" not in point.model_dump_json()
    history.calls.clear()
    more = history.scan(resume=point, should_yield=lambda: True)
    later = more[-1].checkpoint
    assert more[0].resumed and more[-1].yielded and later and later.position == (0, 9)
    assert {p["turnId"] for p in history.requested("thread/items/list")} == {"round-first-8"}
    end = history.scan(resume=later, should_yield=lambda: False)
    assert end[0].resumed and not end[-1].yielded
    assert [p.checkpoint.position for p in end if p.checkpoint] == [
        (0, 9),
        (0, 16),
        (0, 32),
        (1, 0),
        (2, 0),
    ]
    assert flatten(before) + flatten(more) + flatten(end) == entire


@pytest.mark.parametrize(
    "changed",
    ["root", "parent", "inherited", "turn", "short", "order", "mask", "hash", "count", "side"],
)
def test_mid_root_change_restarts_without_skipping_a_turn(history, changed):
    history.add("first")
    history.add("parent")
    history.add("child", attachedToThreadId="first")
    history.metadata["first"] = {"forkedFromId": "parent"}
    enable_groups(history)
    add_turns(history, "first", 15)
    point = history.scan(should_yield=lambda: True)[-1].checkpoint
    assert point and point.position == (0, 8)
    if changed == "root":
        history.metadata["first"]["originator"] = "demo"
    elif changed == "parent":
        history.metadata["parent"] = {"originator": "demo"}
    elif changed == "inherited":
        history.turns["parent"][0]["startedAt"] -= 1
    elif changed == "turn":
        history.turns["first"][1]["completedAt"] += 1
    elif changed == "short":
        del history.turns["first"][2:]
    elif changed == "order":
        history.turns["first"].reverse()
    elif changed == "mask":
        point = point.model_copy(update={"branches": "00"})
    elif changed == "hash":
        point = point.model_copy(update={"digest": "f" * 64})
    elif changed == "count":
        point = point.model_copy(update={"count": 2})
    after = history.scan(side=changed == "side", resume=point)
    assert not any(p.resumed for p in after)
    assert flatten(after) == flatten(history.scan(side=changed == "side"))


def large_index(history):
    for number in range(257):
        history.add(f"root-{number:03}")
    enable_groups(history)


@pytest.mark.parametrize("side", [False, True])
def test_large_prefix_revalidates_every_index_row_and_fully_checks_edges(history, side):
    large_index(history)
    history.metadata["root-001"] = {"forkedFromId": "root-003"}
    history.add("child", attachedToThreadId="root-002")
    checks = iter([False, False, True])
    before = history.scan(side=side, should_yield=lambda: next(checks))
    point = before[-1].checkpoint
    assert point and point.count == 3 and point.branches == ("06" if side else "02")
    history.calls.clear()
    after = history.scan(side=side, resume=point, should_yield=lambda: True)
    assert after[0].resumed and after[-1].checkpoint and after[-1].checkpoint.count == 4
    assert any(q["threadId"] == "root-000" for q in history.requested("thread/read")) is side
    assert any(q["threadId"] == "root-001" for q in history.requested("thread/read"))
    assert (
        len(
            [
                q
                for q in history.requested("thread/list")
                if "includedThreadIds" not in q and "attachedToThreadId" not in q
            ]
        )
        >= 257
    )
    assert not any(
        q["threadId"] in {"root-000", "root-001", "root-002", "child"}
        for q in history.requested("thread/items/list")
    )
    if side:
        assert any(q["threadId"] == "child" for q in history.requested("thread/read"))


@pytest.mark.parametrize("changed", ["root", "active", "branch", "mask", "extra", "odd", "flip"])
def test_large_prefix_restarts_on_changed_metadata_or_mask(history, changed):
    large_index(history)
    history.add("child", attachedToThreadId="root-001")
    checks = iter([False, True])
    point = history.scan(side=True, should_yield=lambda: next(checks))[-1].checkpoint
    assert point and point.branches == "02"
    if changed == "root":
        history.rows["root-000"]["preview"] = "a new preview"
    elif changed == "active":
        history.rows["root-000"]["archived"] = True
    elif changed == "branch":
        history.metadata["child"] = {"originator": "new source"}
    else:
        mask = {"mask": "00", "extra": "82", "odd": "2", "flip": "03"}[changed]
        point = point.model_copy(update={"branches": mask})
    after = history.scan(side=True, resume=point, should_yield=lambda: True)
    assert not any(p.resumed for p in after)
    assert after[-1].checkpoint and after[-1].checkpoint.position == (1, 0)


def test_large_partial_root_stays_detailed_after_mid_root_restart(history):
    large_index(history)
    add_turns(history, "root-000", 9)
    history.turns["root-000"][0]["status"] = "inProgress"
    point = history.scan(should_yield=lambda: True)[-1].checkpoint
    assert point and point.position == (0, 8)
    pages = history.scan(resume=point, should_yield=lambda: False)
    first = next(p.checkpoint for p in pages if p.checkpoint and p.checkpoint.count == 1)
    assert first.branches == "01"
    history.turns["root-000"][0]["status"] = "completed"
    after = history.scan(resume=first, should_yield=lambda: True)
    assert not any(p.resumed for p in after) and flatten(after)
