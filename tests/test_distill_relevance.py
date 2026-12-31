"""Scope and evidence checks for manual extraction from saved exchanges."""

import json

import pytest
from test_connections import owner as owner  # noqa: PLC0414 - shared fixture
from test_connections import send
from test_distill import draft, reading
from test_distill_api import (
    ROOT,
    begin,
    confirm,
    library,
    member,
    populate_buckets,
    post,
    sample,
)
from test_distill_api import trial as trial  # noqa: PLC0414 - shared fixture
from test_distill_screening import records
from test_trial_reconnect import renew, setup_trial, simulate
from test_workflow_gateway import ANSWER, QUESTION, ROUTES, reply

from shiwen.distill import screening
from shiwen.distill.engine import Report, advance
from shiwen.distill.relevance import record_reason
from shiwen.distill.validation import validate
from shiwen.gateway import GatewayError, protocol

SAVED = {"material": "stored"}
GUIDE = "Open the map at https://example.invalid/chart or run the command below."
COMMAND = "~~~sh\nprintf sample\n~~~"
REFERENCE = "[Chart]([redacted])"


def select(*exchanges, excluded=lambda _: False, include=True):
    turns = screening.inspect(
        records(*exchanges), excluded=excluded, restored=lambda _: True, stored=True
    )
    return screening.pack(turns, ROUTES[0], "en", include_restored=include, stored=True)


@pytest.mark.parametrize(
    "q,a,reason",
    [
        ("明晚本地会下雨吗？", "预计有阵雨。", "current_status"),
        ("今天港口气温如何？", "今天十二度。", "current_status"),
        ("请查一下天气预报。", "多云。", "current_status"),
        ("现在几点了？", "下午三点。", "current_status"),
        ("任务完成了吗？", "还剩三步。", "current_status"),
        ("What is the weather like tomorrow?", "Clear.", "current_status"),
        ("How is the weather today?", "Mostly cloudy.", "current_status"),
        ("Did the build succeed?", "It did.", "current_status"),
        ("请帮我配置打印机。", "已安装并连接。", "one_off_task"),
        ("请安装驱动。", "我会先检查设备，然后开始安装。", "one_off_task"),
        ("Can you set up the test printer?", "Done.", "one_off_task"),
        ("帮我重启测试机", "已重启。" + "状态正常。" * 100, "one_off_task"),
        ("请把文件导出。", "已导出。", "one_off_task"),
        ("这套系统用的是哪个版本？", "当前是第八版。", "project_fact"),
        ("## Does this app use Quartz?", "Yes.", "project_fact"),
        ("谢谢你！", "不用谢。", "conversation_only"),
        ("Got it!", "Great.", "conversation_only"),
    ],
)
def test_one_off_records_do_not_produce_packets(q, a, reason):
    plan, book = select((q, a))
    assert not plan.lines and not plan.restored and book is None
    assert plan.decisions == (reason,)


@pytest.mark.parametrize(
    "q,a",
    [
        ("明天为什么会降温？", "有冷空气过境。"),
        ("如何判断明天天气的变化？", "可观察气压趋势。"),
        ("今天有雾吗？雾形成的原理是什么？", "潮湿空气冷却到露点时形成小水滴。"),
        ("请配置打印机，并解释工作原理。", "墨粉受热后定影。"),
        ("请帮我配置打印机。", "先接通设备，再检查驱动。"),
        ("运行时多态", "对象的实际类型决定方法实现。"),
        ("配置文件的作用", "可分离参数与代码。"),
        ("执行计划", "数据库会根据代价选择操作顺序。"),
        ("帮我介绍一下云的类型。", "可按高度分类。"),
        ("帮我理解这两个词。", "它们描述不同的运动方向。"),
        ("请你讲讲气压。", "空气施加在单位面积上的压力。"),
        ("How can I install a printer?", "Connect it and select a driver."),
        ("Please install a printer.", "First open Settings. Then add the printer."),
        ("Why is the weather different today?", "An approaching cold front."),
        ("Explain the role of this project in the build.", "The project emits a bundle."),
        ("What is a deployment pipeline?", "A sequence of build and release steps."),
        (
            "Does our project use Quartz?",
            "Yes. Check the dependency list because manifests identify packages.",
        ),
        ("请翻译一下，并说明两个词的区别。", "前者幅度更大。"),
    ],
)
def test_teaching_or_ambiguous_exchanges_remain_available_to_the_reader(q, a):
    assert record_reason(q, [a]) == ""


def test_review_all_linked_replies_and_keep_an_independent_topic():
    request = "Please configure the scanner."
    lesson = "Scanners need drivers because operating systems use a common interface."
    plan, book = select(
        (request, "Done.", lesson), ("Is this app using Cedar?", "Yes."), (QUESTION, ANSWER)
    )
    assert plan.decisions == ("intact", "project_fact", "intact")
    assert [part.text for part in book.parts.values()] == [request, "Done.", lesson, QUESTION, ANSWER]


def test_a_receipt_can_ground_a_followup_but_cannot_be_promoted():
    first = ("请帮我配置显示器。", "已切换到扩展模式。")
    second = ("为什么要这样做？", "扩展模式为每块屏幕分配独立的桌面区域。")
    plan, book = select(first, second)
    assert plan.decisions == ("context_only", "intact")
    assert plan.restored == (1, 2)
    page = book.pages[0]
    assert all(p["context_only"] for p in page.payload["core"][0]["parts"])
    body = reading(page.payload, copy=True)
    stored = validate(page, body)
    assert [i["route"] for i in stored["items"]] == ["record", "candidate"]
    req = advance(book, {page.key: stored})
    assert [p["text"] for p in req.payload["direct"]] == list(second)
    assert [p["text"] for p in req.payload["context"]] == list(first)
    assert req.stored and all(p["context_only"] for p in req.payload["context"])
    blocked, no_book = select(first, second, excluded=lambda group: group[0]["text"] == first[0])
    assert blocked.decisions == ("source_excluded", "context_gap") and no_book is None


def test_record_exclusion_never_drops_a_correction_or_bridges_a_missing_reply():
    advice = ("How do bulbs grow?", "Plant them in the fall.")
    held, _ = select(advice, ("Correction: that only applies to tulips.",))
    assert held.decisions == ("context_gap", "no_reply")
    seen, _ = select(advice, ("Thanks.", "Correction: that only applies to tulips."))
    assert seen.decisions == ("intact", "intact")
    assert select(("Why?", "It works."))[1] is None
    assert select((QUESTION, "[redacted]"))[0].decisions == ("insufficient_evidence",)
    assert select(advice, include=False)[0].decisions == ("restored_protected",)


def test_saved_history_preserves_links_code_and_markers_without_copying_missing_values():
    a = f"{ANSWER}\n\n{GUIDE}\n\n{COMMAND}\n\n{REFERENCE}"
    plan, book = select((QUESTION, a))
    assert plan.decisions == ("intact",) and plan.lines[-1].text == a
    page = book.pages[0]
    assert not page.payload["eligible"]
    query = json.loads(protocol.generation(ROUTES[0], **page.arguments()).data)
    assert not query.get("tools")
    assert json.loads(query["messages"][-1]["content"]) == page.payload
    with pytest.raises(GatewayError, match="unsafe_input"):
        protocol.generation(ROUTES[0], **(page.arguments() | {"stored_exchange": False}))
    body = reading(page.payload, copy=True)
    body["items"][0]["why"] = "See the [redacted] source."
    req = advance(book, {page.key: validate(page, body)})
    assert req.stage == "draft" and req.stored
    source = draft(req.payload)
    bad = draft(req.payload, text="The answer is [redacted].")
    with pytest.raises(GatewayError, match="unsupported_claim"):
        validate(req, bad)
    assert validate(req, source)["status"] == "draft"


def test_saved_command_is_evidence_but_cannot_change_request_roles_or_reference_offsets():
    question = "What does this shell example do? [redacted]\n" + COMMAND
    answer = "The command prints sample text.\n" + COMMAND
    _, book = select((question, answer))
    page = book.pages[0]
    assert not page.payload["eligible"]
    original = reading(page.payload)
    original["items"][0]["focus"] = "How to run the command"
    req = advance(book, {page.key: validate(page, original)})
    query = json.loads(protocol.generation(ROUTES[0], **req.arguments()).data)
    assert [m["role"] for m in query["messages"]] == ["system", "user"]
    text = json.loads(query["messages"][-1]["content"])["direct"]
    assert [p["text"] for p in text] == [question, answer]
    answer_claim = draft(req.payload, text=answer)
    result = validate(req, answer_claim)
    assert result["claims"][0]["evidence"][0]["end"] == len(answer)
    answer_claim["claims"][0]["evidence"][0]["quote"] = "A different command."
    with pytest.raises(GatewayError, match="unsupported_claim"):
        validate(req, answer_claim)


@pytest.mark.parametrize("q", ["这个脚本有什么作用？", "What does this command do?"])
def test_a_local_example_can_resolve_a_reference_without_rewriting_the_question(q):
    assert select((q, ANSWER))[1] is None
    assert select((q + "\n~~~sh\n[redacted]\n~~~", ANSWER))[1] is None
    assert select((q + "\n~~~sh\nprintf sample", ANSWER))[1] is None
    for code in (COMMAND, "\x60printf sample\x60"):
        prompt = q + "\n" + code
        plan, book = select((prompt, ANSWER))
        assert plan.decisions == ("intact",) and book.by_turn[1][0].text == prompt
        other = q + " Compare it with the previous approach.\n" + code
        assert select((other, ANSWER))[0].decisions == ("context_gap",)


def test_only_non_teaching_records_surface_reasons_without_sending(trial):
    with trial.flow.db.session(write=True) as db:
        db.execute("UPDATE revisions SET text=? WHERE text=?", ("Please open the map.", QUESTION))
        db.execute("UPDATE revisions SET text=? WHERE text=?", ("Done.", ANSWER))
    result = post(trial, "/preview", trial.options | SAVED | {"mode": "all"}, 409)
    assert result["code"] == "trial_empty"
    assert result["current"]["held"] == result["current"]["skipped"] == {"one_off_task": 1}
    assert not trial.flow.calls
    assert trial.web.get(ROOT).json()["batch"] is None


def test_dependent_background_cannot_appear_without_its_followup():
    data = records(("Open the map.", "Done."), ("Why?", ANSWER))
    turns = screening.inspect(
        data, excluded=lambda _: False, restored=lambda q: q == "msg1_0", stored=True
    )
    plan, book = screening.pack(turns, ROUTES[0], "en", include_restored=False, stored=True)
    assert not book and plan.decisions == ("one_off_task", "restored_protected")


def test_supplements_repacked_pages_and_synthesis_use_the_same_material():
    plan, book = select((QUESTION, GUIDE + " " + "Long sample. " * 760 + REFERENCE))
    assert plan.lines and len(book.pages) > 1
    first = book.pages[0]
    assert len(first.payload["core"]) >= 2
    for req in [*book.pages, *book.halve(first)]:
        assert (
            req.stored
            and len(protocol.generation(ROUTES[0], **req.arguments()).data) + 256 == req.upper
        )
    results = {}
    for index, req in enumerate(book.pages):
        obj = reading(req.payload, "record")
        if index == 0:
            obj["items"][-1].update(route="missing_context", why="Which chart?")
        results[req.key] = validate(req, obj)
    supplement = advance(book, results)
    assert not isinstance(supplement, Report) and supplement.stage == "context" and supplement.stored
    assert supplement.payload["background"]
    protocol.generation(ROUTES[0], **supplement.arguments())


def test_foreground_saved_material_is_bound_to_preview_and_both_real_gateway_steps(trial):
    flow = trial.flow
    text = ANSWER + "\n" + GUIDE + "\n" + COMMAND + "\n" + REFERENCE
    with flow.db.session(write=True) as db:
        db.execute("UPDATE revisions SET text=? WHERE text=?", (text, ANSWER))
    before = library(flow)
    post(trial, "/preview", trial.options, 409)
    batch = sample(trial, **SAVED)
    assert batch["material"] == "stored" and not batch["held"]
    detail = post(trial, "/group", member(batch))
    assert detail["parts"][-1]["text"] == text
    post(trial, "/start", confirm(batch), 409)
    assert not flow.calls

    def respond(_, packet):
        source = packet["core"][0]["parts"] if "core" in packet else packet["direct"]
        assert [p["text"] for p in source] == [QUESTION, text]
        return reply(reading(packet) if "core" in packet else draft(packet))

    flow.respond = respond
    action = begin(trial, batch, **SAVED)
    view = post(trial, "/next", action)
    assert view["state"] == "active"
    post(trial, "/pause", {"batch": batch["id"]})
    paused = trial.web.get(ROOT).json()["batch"]
    assert paused["material"] == "stored"
    done = post(trial, "/next", begin(trial, paused, **SAVED))
    assert done["groups"][0]["totals"] == {"draft": 1}
    assert len(flow.calls) == 2 and library(flow) == before


def test_saved_restored_material_requires_window_specific_approval(trial):
    populate_buckets(trial.flow)
    batch = post(
        trial, "/preview", trial.options | SAVED | {"include_restored": True, "mode": "all", "count": 1}
    )
    assert batch["groups"][0]["protected"] == 1
    assert post(trial, "/group", member(batch))["approvals"] == {}
    post(trial, "/start", confirm(batch, **SAVED), 403)
    post(trial, "/start", confirm(batch, **SAVED, restored_turns=2), 403)
    post(trial, "/start", confirm(batch, restored_turns=1), 409)
    assert not trial.flow.calls
    trial.flow.respond = lambda _, p: reply(reading(p, "record"))
    first = post(trial, "/next", begin(trial, batch, restored_turns=1, **SAVED))
    assert first["state"] == "paused" and first["reason"] == "next_window"
    post(trial, "/start", confirm(batch, restored_turns=1, **SAVED), 409)
    assert first["material"] == "stored" and len(trial.flow.calls) == 1


def test_caches_are_separate_and_scope_revocation_still_takes_effect(trial):
    flow = trial.flow
    flow.respond = lambda _, p: reply(reading(p, "record"))
    batch = sample(trial, **SAVED)
    first = post(trial, "/next", begin(trial, batch, **SAVED))
    assert first["state"] == "complete"
    post(trial, "/discard", {"batch": batch["id"], "forget": False})
    filtered = sample(trial)
    assert filtered["groups"][0]["steps"] == 0
    post(trial, "/start", confirm(filtered, **SAVED), 409)
    post(trial, "/discard", {"batch": filtered["id"], "forget": False})
    again = sample(trial, **SAVED)
    assert again["groups"][0]["steps"] == 1
    flow.patch(allow_model=False)
    post(trial, "/start", confirm(again, **SAVED), 409)
    assert len(flow.calls) == 1


def test_reconnecting_preserves_material_and_requires_fresh_batch_consent(owner):
    saved, strict = setup_trial(owner, 1, restored=True)
    post(owner, "/discard", {"batch": strict["id"]})
    batch = post(
        owner,
        "/preview",
        {
            **SAVED,
            "language": "en",
            "scopes": [owner.flow.scope],
            "expected_revision": saved["revision"],
            "include_restored": True,
            "count": 1,
        },
    )
    owner.env.gateway.credentials.revoke()
    send(owner, "/reconnect", renew(owner, saved))
    current = owner.web.get(ROOT).json()["batch"]
    assert current["material"] == "stored"
    assert current["id"] == batch["id"] and current["preview_id"] != batch["preview_id"]
    post(owner, "/start", confirm(batch, restored_turns=1, **SAVED), 409)
    post(owner, "/start", confirm(current, **SAVED), 403)
    assert not owner.calls
    simulate(owner)
    complete = post(owner, "/next", begin(owner, current, restored_turns=1, **SAVED))
    assert complete["state"] == "complete" and len(owner.calls) == 1


@pytest.mark.parametrize(
    "extra", [{"background": True}, {"operation": "verify"}, {"expected_revision": None}]
)
def test_background_and_verification_cannot_select_trial_material(trial, extra):
    kwargs = {
        "task_id": "fictional",
        "authorize": lambda: True,
        "expected_revision": trial.options["expected_revision"],
        **select((QUESTION, GUIDE))[1].pages[0].arguments(),
    }
    with pytest.raises(GatewayError, match="invalid_config"):
        trial.flow.gateway.generate(**(kwargs | extra))
    assert not trial.flow.calls
