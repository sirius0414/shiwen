"""Restart an attached tree using synthetic active and archived RPC pages."""

from __future__ import annotations

from copy import deepcopy

import pytest
from test_codex_reader import (
    T0,
    T1,
    History,
    add_turns,
    enable_groups,
    flatten,
    turn,
)

from shiwen.client.codex import CodexUnavailable, authorize_codex, identity, reader
from shiwen.client.errors import ClientError
from shiwen.client.sources import ScanPoint


@pytest.fixture(params=[False, True], ids=("direct", "grouped"))
def tree(tmp_path, monkeypatch, request):
    wire = History(tmp_path)
    monkeypatch.setattr(identity, "connection", wire.connection)
    monkeypatch.setattr(reader, "connection", wire.connection)
    wire.binding = authorize_codex(wire.folder)
    if request.param:
        enable_groups(wire)
    wire.add("primary", updatedAt=1, archived=True)
    wire.add("alpha", attachedToThreadId="primary")
    wire.add("beta", attachedToThreadId="primary", archived=True)
    wire.add("grandchild", attachedToThreadId="beta")
    wire.add("another", attachedToThreadId="alpha", archived=True)
    wire.metadata["beta"] = {"forkedFromId": "primary"}
    add_turns(wire, "beta", 19)
    # The main thread's own turn is in the side index but must never be fetched.
    wire.turns["beta"].insert(0, turn("turn-primary"))
    wire.calls.clear()
    return wire


def step(wire, point=None):
    pages = wire.scan(side=True, resume=point, should_yield=lambda: True)
    assert pages[-1].yielded and pages[-1].checkpoint
    if point:
        assert pages[0].resumed and pages[0].checkpoint == point
        assert point.position < pages[-1].checkpoint.position
    return pages[-1].checkpoint, flatten(pages)


def bodies(wire):
    return [(p["threadId"], p["turnId"], p.get("cursor")) for p in wire.requested("thread/items/list")]


def test_resumes_attached_siblings_and_turns_without_reusing_their_bodies(tree):
    expected = flatten(tree.scan(side=True))
    calls = bodies(tree)
    tree.calls.clear()
    first, first_items = step(tree)
    assert first.position == (0, 1, 0) and first.children == 1
    assert [m.thread_id for m in first_items] == ["alpha", "alpha"]
    earlier, second_items = step(tree, first)
    assert earlier.position == (0, 1, 8) and len(second_items) == 14
    later, third_items = step(tree, earlier)
    assert later.position == (0, 1, 9) and len(third_items) == 2
    last = tree.scan(side=True, resume=later, should_yield=lambda: False)
    assert last[0].resumed and not last[-1].yielded and last[-1].status == "success"
    assert [p.checkpoint.position for p in last if p.checkpoint] == [
        (0, 1, 9),
        (0, 1, 16),
        (0, 2, 0),
        (0, 3, 0),
        (1, 0),
    ]
    assert first_items + second_items + third_items + flatten(last) == expected
    assert bodies(tree) == calls
    assert all(thread != "primary" and tid != "turn-primary" for thread, tid, _ in calls)
    for point in (first, earlier, later):
        assert ScanPoint.model_validate_json(point.model_dump_json()) == point
        for token in ("primary", "alpha", "beta", "grandchild", "cursor", str(tree.folder)):
            assert token not in point.model_dump_json()


def test_first_and_only_attachment_can_resume_before_any_root_or_child_finishes(tree):
    for key in ("alpha", "grandchild", "another"):
        del tree.rows[key]
    first, part = step(tree)
    assert first.position == (0, 0, 8)
    second, more = step(tree, first)
    assert second.position == (0, 0, 9)
    result = tree.scan(side=True, resume=second)
    assert result[0].resumed and result[-1].status == "success"
    assert part + more + flatten(result) == flatten(tree.scan(side=True))


def test_pausing_between_only_short_children_including_nested_and_archived(tree):
    tree.turns["beta"] = tree.turns["beta"][:2]
    expected = flatten(tree.scan(side=True))
    calls = bodies(tree)
    tree.calls.clear()
    point = None
    found = []
    for index in range(1, 4):
        point, messages = step(tree, point)
        assert point.position == (0, index, 0)
        found.extend(messages)
    last = tree.scan(side=True, resume=point, should_yield=lambda: True)
    assert last[0].resumed and not last[-1].yielded
    assert last[-2].checkpoint.position == (1, 0)
    assert found + flatten(last) == expected
    assert calls == bodies(tree)


@pytest.mark.parametrize(
    "change",
    [
        "archive",
        "new_child",
        "remove",
        "order",
        "earlier",
        "shorter",
        "same_child",
        "owner",
        "fork",
        "inherited",
        "edge",
        "descendant",
        "children",
        "turns",
        "past_end",
        "digest",
        "scope",
        "window",
        "exclusion",
    ],
)
def test_open_subtree_rechecks_authority_shape_and_prior_turns(tree, change):
    first, _ = step(tree)
    point, _ = step(tree, first)
    tree.calls.clear()
    options = {"side": True}
    if change == "archive":
        tree.rows["alpha"]["archived"] = True
    elif change == "new_child":
        tree.add("latest", attachedToThreadId="alpha")
    elif change == "remove":
        del tree.rows["grandchild"]
    elif change == "order":
        tree.turns["beta"].reverse()
    elif change == "earlier":
        tree.turns["alpha"][0]["completedAt"] += 1
    elif change == "shorter":
        del tree.turns["beta"][4:]
    elif change == "same_child":
        tree.turns["beta"][1]["completedAt"] += 1
    elif change == "owner":
        tree.metadata["primary"] = {"originator": "changed"}
    elif change == "fork":
        tree.metadata.pop("beta")
        tree.turns["beta"].pop(0)
    elif change == "inherited":
        tree.turns["primary"][0]["startedAt"] -= 1
    elif change == "edge":
        tree.rows["grandchild"]["attachedToThreadId"] = "alpha"
    elif change == "descendant":
        tree.metadata["grandchild"] = {"originator": "changed"}
    elif change == "children":
        point = point.model_copy(update={"children": 0})
    elif change == "turns":
        point = point.model_copy(update={"turns": 0})
    elif change == "past_end":
        point = point.model_copy(update={"children": 4})
    elif change == "digest":
        point = point.model_copy(update={"digest": "a" * 64})
    elif change == "scope":
        options["side"] = False
    elif change == "window":
        options["start"] = T0 - 1
    elif change == "exclusion":
        options["excluded_threads"] = frozenset({"another"})
    after = tree.scan(resume=point, **options)
    assert not any(p.resumed for p in after)
    assert flatten(after) == flatten(tree.scan(**options))
    if change != "scope":
        assert any(m.thread_id == "alpha" for m in flatten(after))


@pytest.mark.parametrize("change", ["account", "parent", "hidden", "fork"])
def test_revoked_or_ambiguous_edges_cannot_restore_or_read_any_body(tree, change):
    point, _ = step(tree)
    tree.calls.clear()
    if change == "account":
        tree.subject["userId"] = "different"
    elif change == "parent":
        tree.metadata["primary"] = {"isShared": True}
    elif change == "hidden":
        tree.rows["alpha"]["cwd"] = "foreign"
    elif change == "fork":
        tree.metadata["beta"]["forkedFromId"] = "hidden"
    pages = tree.scan(side=True, resume=point, excluded_threads=frozenset({"hidden"}))
    assert not any(p.resumed for p in pages)
    assert any(p.status in {"partial", "denied"} for p in pages)
    assert not bodies(tree)


def test_cut_among_empty_attachments_is_bound_to_the_exact_count(tree):
    for key in ("alpha", "beta", "grandchild"):
        tree.rows[key]["updatedAt"] = T0 - 1
    point, part = step(tree)
    assert point.children == 1 and not part
    fake = point.model_copy(update={"children": 2})
    pages = tree.scan(side=True, resume=fake, should_yield=lambda: True)
    assert not any(p.resumed for p in pages)
    assert pages[-1].checkpoint == point


def test_repeated_headers_in_a_previous_attachment_cannot_confirm_a_cut(tree):
    first, _ = step(tree)
    tree.turns["alpha"].append(deepcopy(tree.turns["alpha"][0]))
    result = tree.scan(side=True, resume=first)
    assert not any(p.resumed for p in result)
    assert any(p.code == "codex_page" for p in result)
    assert not any(p.checkpoint for p in result)


def test_open_first_child_after_other_roots_sorts_after_their_boundary(tree):
    tree.add("early")
    tree.rows["primary"]["archived"] = False
    tree.rows["primary"]["updatedAt"] = T1
    point, _ = step(tree)
    assert point.position == (1, 0) and "children" not in point.model_dump()
    del tree.rows["alpha"]
    next_point, _ = step(tree, point)
    assert next_point.position == (1, 0, 8)
    assert next_point.position < (2, 0)


@pytest.mark.parametrize("archived", [False, True])
def test_empty_prefix_root_rechecks_both_attachment_indexes_without_parent_timestamp_change(
    tree, archived
):
    for i in range(257):
        tree.add(f"empty-{i:03d}")
    point, items = step(tree)
    assert not items and point.count == 1 and point.branches == "00"
    tree.add("new-side", attachedToThreadId="empty-000", archived=archived)
    tree.calls.clear()
    after = tree.scan(side=True, resume=point, should_yield=lambda: True)
    assert not any(page.resumed for page in after)
    assert [m.thread_id for m in flatten(after)] == ["new-side", "new-side"]
    assert after[-1].checkpoint.branches == "01"
    reads = tree.requested("thread/list")
    assert {p["archived"] for p in reads if p.get("attachedToThreadId") == "empty-000"} == {
        False,
        True,
    }


def test_untrusted_compact_parent_cannot_release_a_new_child_preview(tree):
    for i in range(257):
        tree.add(f"empty-{i:03d}")
    point, _ = step(tree)
    tree.add("private", attachedToThreadId="empty-000")
    tree.metadata["empty-000"] = {"isShared": True}
    tree.calls.clear()
    pages = tree.scan(side=True, resume=point, should_yield=lambda: True)
    assert not any(page.resumed for page in pages)
    assert any(page.status == "partial" for page in pages)
    assert not any(p.get("attachedToThreadId") == "empty-000" for p in tree.requested("thread/list"))
    assert not bodies(tree)


def add_siblings(tree):
    for i in range(35):
        tree.add(
            f"sibling-{i:02d}",
            attachedToThreadId="primary",
            archived=i % 3 == 0,
            forkedFromId="primary" if i % 2 == 0 else None,
        )


def test_sibling_batches_preserve_individual_proofs_and_nested_order(tree):
    add_siblings(tree)
    tree.batch = None
    linear = tree.scan(side=True, should_yield=lambda: False)
    groups = enable_groups(tree)
    grouped = tree.scan(side=True, should_yield=lambda: False)
    assert grouped == linear
    assert any(
        len(body.get("includedThreadIds", [])) > 1 and body.get("attachedToThreadId") == "primary"
        for method, requests in groups
        if method == "thread/list"
        for body in requests
    )
    assert max(len(req) for _, req in groups) == 16
    for previous in (grouped, linear):
        point = next(p.checkpoint for p in previous if p.checkpoint and p.checkpoint.children == 26)
        groups.clear()
        tree.calls.clear()
        resumed = tree.scan(side=True, resume=point)
        assert resumed[0].resumed and resumed[-1].status == "success"
        if tree.batch:
            assert any(method == "thread/turns/list" and len(req) == 16 for method, req in groups)
        assert not any(tid == "sibling-00" for tid, _, _ in bodies(tree))
        assert flatten(resumed) == [
            m
            for m in flatten(linear)
            if m.thread_id
            in {
                "grandchild",
                "another",
                *(f"sibling-{i:02d}" for i in range(24, 35)),
            }
        ]
        tree.batch = None


@pytest.mark.parametrize("defect", ["wrong_index", "swap", "missing", "foreign", "parent", "fork"])
def test_damaged_sibling_group_cannot_authorize_child_listings_or_advance(tree, defect):
    add_siblings(tree)
    enable_groups(tree)
    send = tree.batch

    def change(method, requests):
        replies = deepcopy(send(method, requests))
        if method == "thread/list" and defect == "wrong_index" and requests[0].get("includedThreadIds"):
            replies[0]["data"][0]["attachedToThreadId"] = "other"
        if method == "thread/read" and requests[0]["threadId"].startswith("sibling-"):
            if defect == "swap":
                replies.reverse()
            elif defect == "missing":
                replies.pop()
            elif defect == "foreign":
                replies[-1]["thread"]["isShared"] = True
            elif defect == "parent":
                tree.metadata["primary"] = {"workspaceType": "team"}
            elif defect == "fork":
                key = requests[0]["threadId"]
                tree.metadata[key] = {"forkedFromId": "hidden"}
                replies[0]["thread"].update(tree.metadata[key])
        return replies

    tree.batch = change
    pages = tree.scan(side=True, excluded_threads=frozenset({"hidden"}), should_yield=lambda: True)
    assert any(p.status in {"partial", "denied"} for p in pages)
    assert not any(p.checkpoint or p.messages for p in pages)
    assert not tree.requested("thread/turns/list")
    assert not any(
        p.get("attachedToThreadId", "").startswith("sibling-") for p in tree.requested("thread/list")
    )


def test_sibling_grant_lost_between_group_headers_and_descendant_previews(tree):
    add_siblings(tree)
    groups = enable_groups(tree)

    def revoke():
        if groups and groups[-1][0] == "thread/read":
            raise ClientError("grant_changed")

    with pytest.raises(ClientError, match="grant_changed"):
        tree.scan(side=True, verify_callback=revoke, should_yield=lambda: True)
    assert not tree.requested("thread/turns/list")
    assert not any(
        p.get("attachedToThreadId", "").startswith("sibling-") for p in tree.requested("thread/list")
    )


def test_deep_chain_reaches_existing_ancestry_limit_without_reading_any_content(tree):
    parent = "grandchild"
    for i in range(40):
        key = f"nested-{i}"
        tree.add(key, attachedToThreadId=parent)
        parent = key
    pages = tree.scan(side=True, should_yield=lambda: False)
    assert any(p.code == "codex_partial" for p in pages)
    assert not any(p.messages or p.checkpoint for p in pages)
    assert not any(p.get("attachedToThreadId") == "nested-31" for p in tree.requested("thread/list"))


@pytest.mark.parametrize("broken", ["alpha0", "alpha1", "beta1"])
def test_persistent_turn_list_failure_never_starves_later_groups(tmp_path, monkeypatch, broken):
    wire = History(tmp_path)
    monkeypatch.setattr(identity, "connection", wire.connection)
    monkeypatch.setattr(reader, "connection", wire.connection)
    wire.binding = authorize_codex(wire.folder)
    enable_groups(wire)
    for key in ("alpha", "beta", "gamma", "omega"):
        wire.add(key)
        for n in range(2):
            wire.add(f"{key}{n}", attachedToThreadId=key)
    original = wire.call

    def fail(method, params, **kwargs):
        if method == "thread/turns/list" and params["threadId"] == broken:
            raise CodexUnavailable("codex_page", "partial")
        return original(method, params, **kwargs)

    wire.call = fail
    point = None
    collected = []
    gaps = []
    for _ in range(10):
        pages = wire.scan(side=True, resume=point, should_yield=lambda: True)
        if point:
            assert pages[0].resumed and pages[0].checkpoint == point
        collected.extend(flatten(pages))
        gaps.extend(page.code for page in pages if page.status != "success")
        if not pages[-1].yielded:
            break
        current = pages[-1].checkpoint
        assert current and (not point or current.position > point.position)
        point = current
    assert not pages[-1].yielded and gaps == ["codex_page"]
    assert {m.thread_id for m in collected} >= {"gamma0", "gamma1", "omega0", "omega1"}
    assert len({m.message_id for m in collected}) == len(collected)
    assert pages[-2].checkpoint.count == 3 and pages[-2].checkpoint.incomplete_roots == 1


@pytest.mark.parametrize("edge", ["", 0, False, []])
def test_falsy_malformed_fork_cannot_trigger_previews_of_a_grouped_root(tree, edge):
    enable_groups(tree)
    tree.add("untrusted")
    tree.add("peer")
    tree.add("private", attachedToThreadId="untrusted")
    tree.metadata["untrusted"] = {"forkedFromId": edge}
    pages = tree.scan(side=True, should_yield=lambda: False)
    assert any(page.code == "codex_format" for page in pages)
    assert not any(p.get("attachedToThreadId") == "untrusted" for p in tree.requested("thread/list"))
    assert not any(m.thread_id == "private" for m in flatten(pages))
