"""An extractive citation covers the same words from preview through validation."""

from __future__ import annotations

from dataclasses import replace

import pytest
from jsonschema import Draft202012Validator

from shiwen import worker
from shiwen.db import Problem
from shiwen.knowledge import Message, analyze_turn, model_requests, validate_proposal
from shiwen.knowledge.text import may_join_premise, part_key, prose_segments, questions

HARBOR = (
    "什么情况下可以登塔？",
    "这一页介绍一种港口布局。",
    "这一页介绍一种",
    "仅当楼梯开放时允许登塔。",
)
LAMP = (
    "When can the shade be moved?",
    "A summary of restoration notes.",
    "A summary of ",
    "Only when the lamp is cool, lift the shade.",
)


@pytest.mark.parametrize(
    "prefix,body",
    [
        ("When the flag rises", "how should the group respond?"),
        ("WHEN a page is full", "where can I write the next line?"),
        ("When we stop", "can the boat drift?"),
        ("2. When snow melts", "what happens to the level?"),
    ],
)
def test_a_setting_belongs_to_the_question_and_old_anchor_ids_are_reproducible(prefix, body):
    prompt = f"{prefix},  {body}"
    current = Message(ref="q", role="user", text=prompt)
    earlier = current.model_copy(update={"split_version": 1})
    assert may_join_premise(prompt)
    assert "split_version" not in earlier.model_dump() and "split_version" not in repr(earlier)
    _, (whole,) = questions(current)
    _, (first, second) = questions(earlier)
    assert whole.quote == prompt and (first.quote, second.quote) == (prefix, body)
    assert (first.start, first.end) == (0, len(prefix))
    assert (second.start, second.end) == (len(prefix) + 3, len(prompt))
    assert part_key(whole) not in {part_key(first), part_key(second)}
    for message, anchors in [(current, (whole,)), (earlier, (first, second))]:
        assert [card.part_id for card in analyze_turn(message).parts] == [part_key(e) for e in anchors]


@pytest.mark.parametrize(
    "text",
    [
        "When does the tide turn, how will it change the crossing?",
        "When is the bridge open, what does it cost?",
        "When to start, how to finish?",
        "When the parade, where is the meeting point?",
        "When should I water the fern and how much should I use?",
        "Where does the race start, when does it finish?",
    ],
)
def test_a_separate_time_question_still_has_its_own_anchor(text):
    prompt = Message(ref="q", role="user", text=text)
    assert len(questions(prompt)[1]) == 2
    assert questions(prompt) == questions(prompt.model_copy(update={"split_version": 1}))


def test_a_shared_premise_does_not_swallow_an_independent_question_or_transfer_approval():
    prompt = "When the engine is cold, how does the pump start and why does it stop?"
    current = Message(ref="q", role="user", text=prompt)
    earlier = current.model_copy(update={"split_version": 1})
    answers = (Message(ref="a", role="assistant", text="The pump starts with a lever."),)
    (new,) = model_requests(current, answers, locale="en")
    (old,) = model_requests(earlier, answers, locale="en")
    assert len(new.parts) == 2 and len(old.parts) == 3
    assert new.parts[-1] == old.parts[-1]
    assert new.sources == old.sources and old.request_id != new.request_id
    for first, second in ((old, new), (new, old)):
        consent = worker.generation_binding("en", worker.page_signatures((first,)), manual=True)
        with pytest.raises(Problem) as issue:
            worker.check_binding(consent, "en", worker.page_signatures((second,)))
        assert issue.value.code == "stale_version"


def material(case, extra=""):
    question, header, prefix, answer = case
    q = Message(ref="question-revision", role="user", text=question)
    body = (header + "\n") * 75 + prefix + answer + extra
    a = Message(ref="answer-revision", role="assistant", text=body)
    return q, a


def proposal(text, **updates):
    return {
        "items": [
            {
                "part": "p1",
                "question_quote": "",
                "decision": "propose",
                "answer": text,
                "support": ["s2"],
                "reason": [],
                "conditions": [],
                "exceptions": [],
                "topic": "",
                "domain": "",
                "scene": "",
                "aliases": [],
                "hint": "",
                **updates,
            }
        ]
    }


@pytest.mark.parametrize("case", [HARBOR, LAMP])
@pytest.mark.parametrize("conditions", [[], ["s2"]])
def test_preview_and_exact_support_retain_the_same_source_coordinates(case, conditions):
    q, a = material(case)
    _, header, prefix, rule = case
    (page,) = model_requests(q, (a,))
    assert list(page.occurrences) == list(prose_segments(a))
    assert page.sources[1].quote == prefix + rule
    first, second = page.payload["sources"]
    assert page.payload["candidates"] == {"conditions": ["s2"]}
    assert first["text"] == header and first["repetitions"] == 75
    assert second["ref"] == "s2" and second["text"] == rule
    span = page.source_map["s2"]
    assert span.quote == a.text[span.start : span.end] == rule
    assert span.start == a.text.index(rule) and span.end == len(a.text)
    assert rule not in str(page.schema) and prefix not in page.instructions
    result = proposal(rule, conditions=conditions)
    Draft202012Validator(page.schema).validate(result)
    (accepted,) = validate_proposal(page, result).parts
    (local,) = analyze_turn(q, (a,)).parts
    assert accepted.answer == local.answer == rule
    assert accepted.conditions == local.conditions and len(accepted.conditions) == 1
    assert accepted.evidence == local.evidence
    assert span in accepted.evidence
    assert any(e.usage == "context" and e.quote == prefix + rule for e in accepted.evidence)
    assert accepted.status == "reference" and not accepted.reviewable


@pytest.mark.parametrize("manual", [True, False])
def test_approval_must_cover_the_exact_excerpts_even_with_the_same_request_id(manual):
    q, a = material(HARBOR)
    (page,) = worker.generation_pages(worker.Packet(q, (a,), "zh-CN"))
    changed = replace(page, runs=())
    assert changed.request_id == page.request_id
    assert changed.payload["sources"][1]["text"] != page.payload["sources"][1]["text"]
    signed = worker.page_signatures((page,))
    old = worker.generation_binding("zh-CN", worker.page_signatures((changed,)), manual=manual)
    with pytest.raises(Problem) as error:
        worker.check_binding(old, "zh-CN", signed)
    assert error.value.code == "stale_version"
    worker.check_binding(worker.generation_binding("zh-CN", signed, manual=manual), "zh-CN", signed)


@pytest.mark.parametrize("usage", ["conditions", "exceptions"])
def test_heading_cannot_be_used_as_a_qualification_at_either_boundary(usage):
    q, a = material(LAMP)
    (page,) = model_requests(q, (a,))
    wrong = proposal(LAMP[-1], **{usage: ["s1"]})
    assert not Draft202012Validator(page.schema).is_valid(wrong)
    result = validate_proposal(page, wrong)
    assert not result.parts and result.issues == ("invalid_citation",)


def test_exact_span_neither_answers_for_the_model_nor_supplies_a_missing_ref():
    q, a = material(HARBOR)
    (page,) = model_requests(q, (a,))
    missing = proposal("", support=[], decision="need_context")
    result = validate_proposal(page, missing)
    assert result.status == "need_context" and not result.parts[0].answer
    for changed in (
        proposal(HARBOR[-1], support=[]),
        proposal(HARBOR[-1], support=["s1"]),
        proposal("仅当楼梯开放时允许登塔两次。"),
        proposal("仅当楼梯开放时不得登塔。"),
    ):
        assert not any(
            part.status in {"ready", "reference"} for part in validate_proposal(page, changed).parts
        )


@pytest.mark.parametrize(
    "title,prefix,body",
    [
        ("这是钟楼介绍。", "这是钟楼", "仅当有人值班时允许登塔。"),
        ("这是指南的第二章：楼梯。", "这是指南的第二章：", HARBOR[-1]),
        ("本页介绍钟楼。", "本页介绍", "仅当楼梯未封闭时允许登塔。"),
        ("本页介绍钟楼。", "本页介绍", "仅当楼梯开放时不允许登塔。"),
        ("本页介绍钟楼。", "本页介绍", "只有值班员在岗才可以。"),
        ("本页介绍钟楼。", "本页介绍", "仅当楼梯开放时允许登塔"),
        ("本页介绍钟楼。", "本页介绍", "仅当楼梯开放时允许登塔，但是大风时除外。"),
        ("This is a folding lamp manual.", "This is a folding lamp ", LAMP[-1]),
        ("This is a chapter on shades.", "This is a chapter ", LAMP[-1]),
        (LAMP[1], LAMP[2], "Only if the lamp is cool, lift the."),
        (LAMP[1], LAMP[2], "Only when the lamp is cool, the control panel."),
        (LAMP[1], LAMP[2], "Only if the lamp is cool, avoid the lever."),
        (LAMP[1], LAMP[2], "Only when the lamp is not hot, lift the shade."),
        (LAMP[1], LAMP[2], "Only if the lamp is cool, lift the shade"),
    ],
)
def test_ambiguous_titles_warnings_and_unfinished_clauses_stay_whole(title, prefix, body):
    q, a = material((LAMP[0] if body.isascii() else HARBOR[0], title, prefix, body))
    (page,) = model_requests(q, (a,))
    assert page.runs and page.payload["sources"][-1]["text"] == prefix + body
    assert page.source_map["s2"] == page.sources[1]
    (local,) = analyze_turn(q, (a,)).parts
    assert local.answer == prefix + body
    assert not any(e.usage == "support" and e.quote == body for e in local.evidence)


@pytest.mark.parametrize(
    "extra",
    [
        "\n更正，塔楼已经关闭。",
        "\n大风时不得登塔。",
        "\n" + HARBOR[2] + "仅当灯光亮起时允许登塔。",
        "\n楼梯的开放情况尚未确认。",
    ],
)
def test_no_automatic_excerpt_if_one_clear_complete_rule_is_not_established(extra):
    q, a = material(HARBOR, extra)
    (page,) = model_requests(q, (a,))
    assert page.runs and page.payload["sources"][1]["text"] == HARBOR[2] + HARBOR[3]
    assert list(page.source_map.values()) == list(page.sources)


def test_candidate_roles_are_local_hints_and_cannot_replace_evidence():
    q = Message(ref="q", role="user", text="When can the stencil be lifted?")
    first = "Only when the paint is dry, lift the stencil."
    second = "An exception is wet chalk."
    a = Message(ref="a", role="assistant", text=first + " " + second)
    (page,) = model_requests(q, [a], locale="en")
    assert page.payload["candidates"] == {"conditions": ["s1"], "exceptions": ["s2"]}
    assert "candidates" not in str(page.schema)
    # The provider is free to omit or question the hints. It cannot fabricate a ref.
    ordinary = proposal(first, support=["s1"])
    Draft202012Validator(page.schema).validate(ordinary)
    (card,) = validate_proposal(page, ordinary).parts
    assert card.conditions == ("Only when the paint is dry",) and card.exceptions == (second,)
    refusal = validate_proposal(page, proposal("", decision="need_context", support=[]))
    assert refusal.status == "need_context" and not refusal.parts[0].reviewable
    fake = proposal(first, support=["s1"], conditions=["s3"])
    assert validate_proposal(page, fake).issues == ("invalid_citation",)
    assert not Draft202012Validator(page.schema).is_valid(fake)


def test_candidate_roles_require_a_single_intact_attribution():
    q = Message(ref="q", role="user", text="When is the ribbon cut?")
    a = Message(ref="a", role="assistant", text="Only when the knot holds, cut the ribbon.")
    repeated = q.model_copy(update={"text": " ".join([q.text] * 7)})
    earlier = Message(ref="before", role="user", text="The ribbon is blue.")
    second = Message(ref="b", role="assistant", text="Cut the ribbon when the knot is ready.")
    (simple,) = model_requests(q, (a,))
    assert simple.payload["candidates"] == {"conditions": ["s1"]}
    batches = model_requests(repeated, (a,))
    assert len(batches) == 2 and len(batches[-1].parts) == 1
    for requests in (
        batches,
        model_requests(q, [a], context=(earlier,)),
        model_requests(q, [a, second]),
        model_requests(q, [a.model_copy(update={"complete": False})]),
        model_requests(q, [a.model_copy(update={"text": a.text + " Correction: wait instead."})]),
        model_requests(q, [a.model_copy(update={"text": a.text + " Note." * 70})]),
        model_requests(q, [a.model_copy(update={"text": a.text + " The result is unknown."})]),
    ):
        assert requests and all("candidates" not in page.payload for page in requests)
    assert "candidates" not in replace(simple, parent_request_id="previous").payload


def test_a_rule_about_equipment_does_not_imply_software_development():
    q = Message(ref="q", role="user", text="When is the latch released?")
    a = Message(ref="a", role="assistant", text="Release the latch when the counter reaches zero.")
    (page,) = model_requests(q, [a])
    (card,) = validate_proposal(page, proposal(a.text, support=["s1"], topic="programming")).parts
    assert card.topic == "general"
    program = a.model_copy(update={"text": "The function call releases the latch."})
    (program_page,) = model_requests(q, [program])
    result = validate_proposal(
        program_page, proposal(program.text, support=["s1"], topic="programming")
    )
    assert result.parts[0].topic == "programming"


@pytest.mark.parametrize("answer", ["p1", "s1", "P2.", " S3。", "s64"])
def test_a_reference_label_and_an_answer_in_the_hint_do_not_form_a_claim(answer):
    q = Message(ref="q", role="user", text="How do I attach the fin?")
    claim = "Use the marked slot S3."
    a = Message(ref="a", role="assistant", text=claim)
    (page,) = model_requests(q, [a], locale="en")
    bad = proposal(answer, support=["s1"], hint=claim, reason=["s1"])
    report = validate_proposal(page, bad)
    assert report.status == "invalid" and report.issues == ("unsupported_claim",)
    assert not report.parts and len(report.pending) == 1
    good = validate_proposal(page, proposal(claim, support=["s1"]))
    assert good.parts[0].answer == claim


@pytest.mark.parametrize("duplicate", [False, True])
def test_only_an_identical_support_and_reason_interval_can_be_deduplicated(duplicate):
    q = Message(ref="q", role="user", text="Why does the fabric last longer?")
    claim = "The wax coating protects the fibers."
    reason = "Because it keeps moisture out."
    a = Message(ref="a", role="assistant", text=f"{claim} {reason}")
    (page,) = model_requests(q, [a], locale="en")
    support = ["s1"]
    selected = ["s1", "s2"] if duplicate else ["s1"]
    (card,) = validate_proposal(page, proposal(claim, support=support, reason=selected)).parts
    assert card.reason == reason
    assert [e.quote for e in card.evidence if e.usage == "reason"] == [reason]
    repeated = a.model_copy(update={"text": f"{claim} {claim}"})
    (page,) = model_requests(q, [repeated], locale="en")
    (card,) = validate_proposal(page, proposal(claim, support=support, reason=["s2"])).parts
    assert card.reason == claim
    assert next(e for e in card.evidence if e.usage == "reason").start == len(claim) + 1
    # An invalid repeated reference is still an error in the original proposal.
    invalid = validate_proposal(page, proposal(claim, support=support, reason=["s1", "s1"]))
    assert invalid.issues == ("invalid_citation",)


@pytest.mark.parametrize(
    "prefix,question,answer",
    [
        ("Returning to the sundial.", "What casts the shadow?", "The gnomon casts the shadow."),
        ("说回青花瓷。", "花纹怎样显色？", "窑内高温使颜料显色。"),
    ],
)
def test_local_topic_resumption_preserves_offsets_and_stays_out_of_generation(prefix, question, answer):
    q = Message(ref="q", role="user", text=f"  {prefix}  {question}")
    a = Message(ref="a", role="assistant", text=answer)
    (page,) = model_requests(q, [a])
    for visible in (page.instructions, page.schema, page.payload):
        assert prefix not in str(visible)
    (local,) = analyze_turn(q, [a]).parts
    (model,) = validate_proposal(page, proposal(answer, support=["s1"])).parts
    assert model.part_id == local.part_id
    for card in (local, model):
        assert card.question == question and not card.reviewable
        assert card.evidence[0].start == q.text.index(question)
        (context,) = [e for e in card.evidence if e.usage == "condition"]
        assert context.quote == prefix == q.text[context.start : context.end]
        assert context.role == "user" and context.ref == q.ref
        assert card.conditions == (prefix,) and not page.declared
        assert all(e.role == "assistant" for e in page.sources)


@pytest.mark.parametrize(
    "case",
    [
        ("转盘何时启动？", "展台转盘使用方法。", "展台转盘", "仅当固定件锁紧时允许启动。"),
        (
            "When can the lens be moved?",
            "The front lens — Storage.",
            "The front lens — ",
            "Only when the shutter is closed, move the lens.",
        ),
    ],
)
def test_a_shared_subject_cannot_be_dropped_to_create_a_second_claim(case):
    q, a = material(case)
    (page,) = model_requests(q, [a])
    (local,) = analyze_turn(q, [a]).parts
    _, _, subject, rule = case
    assert local.answer == page.source_map["s2"].quote == subject + rule
    assert local.status == "reference" and not local.reviewable
    exact = validate_proposal(page, proposal(local.answer, conditions=["s2"]))
    assert exact.parts[0].answer == local.answer and not exact.parts[0].reviewable
    changed = validate_proposal(page, proposal(rule, conditions=["s2"]))
    assert changed.status == "invalid" and not changed.parts
    assert changed.issues == ("unsupported_claim",)


@pytest.mark.parametrize(
    "question,main,limit,alternative",
    [
        (
            "When do we place the brushes?",
            "Place the brushes inside the lower case.",
            "Only when the tips are dry, place the brushes.",
            "If the case is full, use a tray instead.",
        ),
        (
            "遮光帘什么时候能推开？",
            "遮光帘应推开到右侧挡块处。",
            "仅当投影结束时才可推开。",
            "若还有材料待放映，则保留原位。",
        ),
    ],
)
def test_an_abbreviated_time_limit_cannot_replace_the_action_it_qualifies(
    question, main, limit, alternative
):
    q = Message(ref="q", role="user", text=question)
    a = Message(ref="a", role="assistant", text=f"{main} {limit} {alternative}")
    (page,) = model_requests(q, [a])
    (local,) = analyze_turn(q, [a]).parts
    assert local.answer == main and local.conditions and local.exceptions == (alternative,)
    assert page.payload["candidates"] == {"conditions": ["s2"], "exceptions": ["s3"]}
    partial = proposal(limit, support=["s2"], conditions=["s2"], exceptions=["s3"])
    result = validate_proposal(page, partial)
    assert not result.parts and result.issues == ("unsupported_claim",)
    full = proposal(main, support=["s1"], conditions=["s2"], exceptions=["s3"])
    (valid,) = validate_proposal(page, full).parts
    assert valid.answer == main and valid.evidence == local.evidence
    alone = a.model_copy(update={"text": limit})
    (one,) = model_requests(q, [alone])
    report = validate_proposal(one, proposal(limit, support=["s1"], conditions=["s1"]))
    assert report.parts[0].answer == limit


@pytest.mark.parametrize("refs", [["s2"], ["s1", "s2"], ["s2", "s1"]])
@pytest.mark.parametrize(
    "question,claim,other",
    [
        (
            "How should I colour the envelope?",
            "Colour the envelope with a broad brush.",
            "Colour the hat with a broad brush.",
        ),
        (
            "计时器如何从起点到终点？",
            "从起点到终点沿直线移动。",
            "从终点到起点沿直线移动。",
        ),
    ],
)
def test_the_claim_a_proposal_uses_must_match_even_if_another_quote_would_fit(
    refs, question, claim, other
):
    q = Message(ref="q", role="user", text=question)
    a = Message(ref="a", role="assistant", text=f"{claim} {other}")
    (page,) = model_requests(q, [a])
    (local,) = analyze_turn(q, [a]).parts
    assert local.answer == claim
    attempt = proposal(other, support=refs)
    Draft202012Validator(page.schema).validate(attempt)
    rejected = validate_proposal(page, attempt)
    assert not rejected.parts and rejected.issues == ("unsupported_claim",)
    (candidate,) = validate_proposal(page, proposal(claim, support=["s1"])).parts
    assert candidate.answer == claim and candidate.reviewable
    (evidence,) = [e for e in candidate.evidence if e.usage == "support"]
    assert a.text[evidence.start : evidence.end] == claim


@pytest.mark.parametrize(
    "question,other,caveat",
    [
        (
            "How does the front axle turn?",
            "The back axle turns to the right.",
            "Only when the driver signals.",
        ),
        ("蓝灯什么时候变暗？", "黄灯在幕布升起时变暗。", "乐队已经入场的情况除外。"),
    ],
)
def test_a_qualification_cannot_validate_an_unrelated_answer(question, other, caveat):
    q = Message(ref="q", role="user", text=question)
    a = Message(ref="a", role="assistant", text=f"{other} {caveat}")
    (page,) = model_requests(q, [a])
    (claim,) = validate_proposal(page, proposal(other, support=["s1"])).parts
    assert claim.answer == other
    assert claim.status == "uncertain" and not claim.reviewable and not claim.hint
    assert caveat in (*claim.conditions, *claim.exceptions)


@pytest.mark.parametrize(
    "question,answer,eligible",
    [
        ("什么是 HTTP 缓存？", "HTTP caching stores a response for reuse.", True),
        ("How does URL encoding work?", "URL 编码将字符转换为允许传输的形式。", True),
        ("How does a cable car work?", "弦的振动会传给琴身。", False),
        ("为什么要对齐琴键？", "The string is tied to a nail.", False),
    ],
)
def test_switching_scripts_keeps_the_quotation_but_requires_a_link_for_practice(
    question, answer, eligible
):
    q = Message(ref="q", role="user", text=question)
    a = Message(ref="a", role="assistant", text=answer)
    (page,) = model_requests(q, [a])
    (local,) = analyze_turn(q, [a]).parts
    (suggestion,) = validate_proposal(page, proposal(answer, support=["s1"])).parts
    for candidate in (local, suggestion):
        assert candidate.answer == answer
        assert candidate.status == ("ready" if eligible else "uncertain")
        assert candidate.reviewable is eligible
        (source,) = [e for e in candidate.evidence if e.usage == "support"]
        assert source.quote == answer == a.text[source.start : source.end]


@pytest.mark.parametrize(
    "question,main",
    [
        (
            "How do we move the model?",
            "Except when it rains, in which case the model stays inside, we move it by trolley.",
        ),
        (
            "How do I stack the boards?",
            "Except if a board is damp, when it must be dried, stack the boards in pairs.",
        ),
    ],
)
def test_a_relative_clause_inside_an_exception_does_not_qualify_the_regular_action(question, main):
    condition = "This method applies only to the first batch."
    q = Message(ref="q", role="user", text=question)
    a = Message(ref="a", role="assistant", text=f"{main} {condition}")
    (page,) = model_requests(q, [a])
    (local,) = analyze_turn(q, [a]).parts
    (candidate,) = validate_proposal(page, proposal(main, support=["s1"])).parts
    for card in (local, candidate):
        assert card.answer == main and card.conditions == (condition,)
        assert card.exceptions == (main,) and not card.reviewable
        for source in card.evidence:
            original = q.text if source.role == "user" else a.text
            assert source.quote == original[source.start : source.end]
    rejected = validate_proposal(page, proposal(condition, support=["s2"]))
    assert rejected.issues == ("unsupported_claim",) and not rejected.parts


@pytest.mark.parametrize("reversed_claim", [False, True])
def test_nearby_setup_requires_preview_and_cannot_act_as_answer_evidence(reversed_claim):
    question = "Which bracket holds the rear pulley?"
    fact = "The rear pulley uses the lower bracket."
    reply = "The rear pulley uses the upper bracket." if reversed_claim else fact
    prompt = Message(ref="q", role="user", text=fact + " " + question)
    response = Message(ref="a", role="assistant", text=reply)
    (page,) = model_requests(prompt, [response], locale="en")
    assert [v.quote for v in page.declared] == [fact]
    assert [v.quote for v in page.parts] == [question]
    assert [(s.role, s.usage) for s in page.sources] == [("user", "context"), ("assistant", "support")]
    assert page.payload["sources"][0]["text"] == fact
    # Reconstruct the previous preview with the same question and no extra text.
    earlier = replace(page, declared=(), sources=page.sources[1:])
    prior = worker.generation_binding("en", worker.page_signatures((earlier,)), manual=True)
    with pytest.raises(Problem) as issue:
        worker.check_binding(prior, "en", worker.page_signatures((page,)))
    assert issue.value.code == "stale_version"
    invalid = proposal(fact, support=["s1"])
    assert not Draft202012Validator(page.schema).is_valid(invalid)
    assert not validate_proposal(page, invalid).parts
    (raw,) = analyze_turn(prompt, [response], locale="en").parts
    (model,) = validate_proposal(page, proposal(reply)).parts
    for card in (raw, model):
        assert card.conditions == (fact,)
        assert card.reviewable is not reversed_claim
        assert [(e.role, e.quote) for e in card.evidence if e.usage == "support"] == [
            ("assistant", reply)
        ]
        for e in card.evidence:
            assert (prompt if e.role == "user" else response).text[e.start : e.end] == e.quote


@pytest.mark.parametrize(
    "intro",
    [
        "The bracket appears on a chart. ",
        "The rear pulley uses the lower bracket. A separate session follows. ",
        "> The rear pulley uses the lower bracket.\n",
        "The rear pulley uses the lower bracket.\n    \n     \n",
    ],
)
def test_a_distant_or_unrelated_statement_does_not_expand_model_material(intro):
    prompt = Message(ref="q", role="user", text=intro + "Which bracket holds the rear pulley?")
    answer = Message(ref="a", role="assistant", text="The rear pulley uses the lower bracket.")
    (page,) = model_requests(prompt, [answer], locale="en")
    assert not page.declared and all(e.role == "assistant" for e in page.sources)
    assert not analyze_turn(prompt, [answer]).parts[0].conditions


@pytest.mark.parametrize("constraint", ["Only for the large spool.", "Except for the small spool."])
def test_a_model_omitting_a_scope_restriction_cannot_enable_practice(constraint):
    prompt = Message(ref="q", role="user", text="How do I attach the small spool?")
    answer = "Attach it with the provided pin."
    response = Message(ref="a", role="assistant", text=answer + " " + constraint)
    (page,) = model_requests(prompt, [response], locale="en")
    (card,) = validate_proposal(page, proposal(answer, support=["s1"])).parts
    assert not card.reviewable and card.status == "uncertain"
    assert constraint in (*card.conditions, *card.exceptions)


@pytest.mark.parametrize("unit,attached", [("box", True), ("package", False)])
def test_counting_setup_requires_the_requested_unit_and_item(unit, attached):
    setup = "Three boxes hold eighteen beads in total."
    prompt = Message(ref="q", role="user", text=setup + f" How many beads per {unit}?")
    response = Message(ref="a", role="assistant", text=f"There are six beads per {unit}.")
    (page,) = model_requests(prompt, [response], locale="en")
    (card,) = analyze_turn(prompt, [response], locale="en").parts
    assert bool(page.declared) == attached
    assert bool(card.conditions) == attached
    if attached:
        assert page.declared[0].quote == card.conditions[0] == setup
    assert not card.reviewable


@pytest.mark.parametrize(
    "statement,question,attached",
    [
        ("A crate holds twelve marble tiles.", "How heavy are the marble tiles?", True),
        ("A crate holds twenty-one marble tiles.", "How heavy are the marble tiles?", True),
        ("A crate holds a marble tile.", "How heavy is the marble tile?", False),
        ("One crate stores a marble tile.", "How heavy is the marble tile?", False),
        ("A crate holds two marble tiles.", "Is there marble on the tiles?", False),
        ("A crate holds twelve pebbles and a marble tile.", "How heavy is the marble tile?", False),
        ("书房有三枚小铜章。", "小铜章总重如何推算？", True),
        ("书房有两枚小铜章盒。", "小铜章总重如何推算？", False),
        ("书房有小铜章。", "小铜章总重如何推算？", False),
        ("书房有十枚铜章。", "铜章总重如何推算？", False),
    ],
)
def test_count_words_need_two_anchors_on_the_same_contiguous_item(statement, question, attached):
    prompt = Message(ref="q", role="user", text=statement + " " + question)
    response = Message(
        ref="a", role="assistant", text="No data." if question.isascii() else "暂无数据。"
    )
    (page,) = model_requests(prompt, [response])
    (card,) = analyze_turn(prompt, [response]).parts
    expected = (statement,) if attached else ()
    assert tuple(e.quote for e in page.declared) == card.conditions == expected
    assert card.question == question
    assert all(prompt.text[e.start : e.end] == e.quote for e in page.declared)


@pytest.mark.parametrize(
    "shift,question,reply,expected",
    [
        ("Back to the crane.", "How does it rise?", "The crane rises on a screw.", "ready"),
        ("Back to the crane.", "How does it rise?", "The lift rises on a screw.", "uncertain"),
        ("Back to the crane.", "How does it rise?", "The crane hook rises on a chain.", "reference"),
        ("Switching to the drum.", "How does it roll?", "The drum rolls down the slope.", "ready"),
        ("Changing the subject.", "How does it roll?", "The drum rolls down the slope.", "uncertain"),
        ("说回风筝。", "它如何上升？", "风筝依靠气流上升。", "ready"),
        ("说回风筝。", "它如何上升？", "吊篮依靠绳索上升。", "uncertain"),
        ("换个话题。", "它如何上升？", "吊篮依靠绳索上升。", "uncertain"),
    ],
)
def test_topic_changes_keep_only_local_anchors_for_both_paths(shift, question, reply, expected):
    from shiwen.knowledge import ContextTurn, context_reasons, resolve_context
    from shiwen.knowledge.compare import setup_quotes

    older = ContextTurn(
        Message(ref="old", role="user", text="What is friction?"),
        (Message(ref="prior", role="assistant", text="Friction resists relative motion."),),
    )
    prompt = Message(ref="q", role="user", text=shift + " " + question)
    response = Message(ref="a", role="assistant", text=reply)
    (page,) = model_requests(prompt, [response])
    assert not page.declared and shift not in str(page.payload)
    assert not any(e.role == "user" for e in page.sources)
    local = analyze_turn(prompt, [response])
    proposed = validate_proposal(page, proposal(reply, support=["s1"]))
    for result in (local, proposed):
        assert not context_reasons(prompt, [response], result)
        reconciled = resolve_context(prompt, [response], result, history=(older,))
        assert reconciled == result
        (card,) = reconciled.parts
        assert card.status == expected and card.reviewable == (expected == "ready")
        assert setup_quotes(card) == card.conditions == (shift,)
        assert card.subject == local.parts[0].subject
        assert card.question == question and card.answer == reply
        assert {e.ref for e in card.evidence} == {"q", "a"}
        assert [(e.ref, e.quote) for e in card.evidence if e.usage == "support"] == [("a", reply)]
        assert [(e.start, e.end) for e in card.evidence if e.usage == "condition"] == [(0, len(shift))]


@pytest.mark.parametrize("reversed_order", [True, False])
@pytest.mark.parametrize(
    "question,action,exception,ask_exception",
    [
        ("长柄画笔怎样收纳？", "将画笔放进笔筒。", "不适用于短柄画笔。", "这项做法有哪些例外？"),
        (
            "How should I store a long brush?",
            "Place the brush in a holder.",
            "These instructions are not applicable to short brushes.",
            "Which brushes are not suitable for this method?",
        ),
    ],
)
def test_a_standalone_exclusion_does_not_replace_the_requested_action(
    reversed_order, question, action, exception, ask_exception
):
    prompt = Message(ref="ask", role="user", text=question)
    lines = (exception, action) if reversed_order else (action, exception)
    response = Message(ref="reply", role="assistant", text="\n".join(lines))
    (page,) = model_requests(prompt, [response])
    (local,) = analyze_turn(prompt, [response]).parts
    (accepted,) = validate_proposal(
        page, proposal(action, support=["s2" if reversed_order else "s1"])
    ).parts
    for item in (local, accepted):
        assert item.answer == action and item.exceptions == (exception,)
        assert [(e.quote, e.start) for e in item.evidence if e.usage == "support"] == [
            (action, response.text.index(action))
        ]
        assert [(e.quote, e.start) for e in item.evidence if e.usage == "exception"] == [
            (exception, response.text.index(exception))
        ]
    incorrect = validate_proposal(page, proposal(exception, support=["s1" if reversed_order else "s2"]))
    assert incorrect.issues == ("unsupported_claim",) and not incorrect.parts
    (contrast,) = analyze_turn(prompt.model_copy(update={"text": ask_exception}), [response]).parts
    assert contrast.answer == exception


@pytest.mark.parametrize(
    "question,reply",
    [
        ("短柄画笔该怎样收纳？", "不适用于短柄画笔，请把短柄画笔装入布袋。"),
        (
            "How should I store the brush?",
            "This does not apply to a wet brush, so hang it to dry instead.",
        ),
    ],
)
def test_a_remedy_in_the_same_sentence_stays_in_the_answer(question, reply):
    prompt = Message(ref="ask", role="user", text=question)
    answer = Message(ref="reply", role="assistant", text=reply)
    (card,) = analyze_turn(prompt, [answer]).parts
    assert card.answer == reply
    assert [e.quote for e in card.evidence if e.usage == "support"] == [reply]


@pytest.mark.parametrize("limit_first", [False, True])
@pytest.mark.parametrize(
    "question,action,condition,exception",
    [
        (
            "When developing photos in a studio, how should I dry the prints?",
            "Hang the prints on a line.",
            "Only in the studio.",
            "Except for proofs.",
        ),
        (
            "When the ink dries, where should I store the prints?",
            "Place the prints in a drawer.",
            "Only after the ink dries.",
            "Except for proofs.",
        ),
        (
            "How should I dry the prints when working in a studio?",
            "Hang the prints on a line.",
            "Only in the studio.",
            "Except for proofs.",
        ),
        (
            "在画室晾晒作品时，应该怎样摆放画框？",
            "将画框放到架子上。",
            "仅适用于画室。",
            "金属画框除外。",
        ),
    ],
)
def test_a_setting_does_not_turn_an_action_into_a_question_about_its_conditions(
    limit_first, question, action, condition, exception
):
    prompt = Message(ref="prompt", role="user", text=question)
    lines = (condition, action, exception) if limit_first else (action, condition, exception)
    response = Message(ref="response", role="assistant", text="\n".join(lines))
    (page,) = model_requests(prompt, [response])
    (local,) = analyze_turn(prompt, [response]).parts
    (accepted,) = validate_proposal(
        page, proposal(action, support=["s2" if limit_first else "s1"])
    ).parts
    for item in (local, accepted):
        assert item.question == question and item.part_id == local.part_id
        assert (
            item.answer == action
            and item.conditions == (condition,)
            and item.exceptions == (exception,)
        )
        for source in item.evidence:
            original = question if source.role == "user" else response.text
            assert source.quote == original[source.start : source.end]
    rejected = validate_proposal(page, proposal(condition, support=["s1" if limit_first else "s2"]))
    assert not rejected.parts and rejected.issues == ("unsupported_claim",)


@pytest.mark.parametrize("report_first", [True, False])
@pytest.mark.parametrize(
    "question,report,later,definition",
    [
        (
            "在音乐中，什么是和弦？",
            "和弦是这节课需要学习的概念。",
            "还有一点说明。",
            "和弦是由多个音按一定音程关系构成的和声组合。",
        ),
        (
            "What is a stanza?",
            "A stanza is a term we need to learn.",
            "Here is another point.",
            "A stanza is a group of lines forming a unit in a poem.",
        ),
    ],
)
def test_citing_a_lesson_note_does_not_displace_a_definition(
    report_first, question, report, later, definition
):
    prompt = Message(ref="q", role="user", text=question)
    for extra in ("", later, definition):
        source = [report]
        if extra:
            source.insert(int(report_first), extra)
        response = Message(ref="a", role="assistant", text="\n".join(source))
        (page,) = model_requests(prompt, [response])
        (local,) = analyze_turn(prompt, [response]).parts
        chosen = definition if extra == definition else report
        ref = f"s{source.index(chosen) + 1}"
        (accepted,) = validate_proposal(page, proposal(chosen, support=[ref])).parts
        for card in (local, accepted):
            assert card.answer == chosen
            assert card.reviewable == (chosen == definition)
            assert [(e.start, e.quote) for e in card.evidence if e.usage == "support"] == [
                (response.text.index(chosen), chosen)
            ]
        if extra:
            incorrect = later if extra == later else report
            issue = validate_proposal(
                page, proposal(incorrect, support=[f"s{source.index(incorrect) + 1}"])
            )
            assert not issue.parts and issue.issues == ("unsupported_claim",)


@pytest.mark.parametrize(
    "question,correct,reversed_roles,rephrased",
    [
        (
            "场记要把记录表交给导演，如何办理？",
            "场记把记录表交给导演。",
            "导演将记录表交给场记。",
            "导演从场记手中签收记录表。",
        ),
        (
            "音响师应该如何向指挥报告进度？",
            "音响师向指挥报告进度。",
            "指挥向音响师报告进度。",
            "指挥听取音响师的进度报告。",
        ),
        (
            "如何把录音从采集端传到播放端？",
            "选择采集端为来源，播放端为接收端。",
            "选择播放端为来源，采集端为接收端。",
            "播放端接收由采集端传来的录音。",
        ),
        (
            "How should the librarian hand the catalogue to the visitor?",
            "The librarian hands the visitor a catalogue.",
            "The visitor hands the librarian a catalogue.",
            "The catalogue is handed to the visitor by the librarian.",
        ),
        (
            "How does the conductor signal to the drummer?",
            "The conductor waves to the drummer.",
            "The drummer signals to the conductor.",
            "The drummer sees the conductor wave.",
        ),
        (
            (
                "The librarian must pass the register to the custodian. "
                "How should we arrange the register transfer from the librarian?"
            ),
            "The librarian gives the register to the custodian.",
            "The custodian gives the register to the librarian.",
            "The custodian receives the register from the librarian.",
        ),
    ],
)
def test_a_transfer_uses_the_actual_roles_in_each_citation(
    question, correct, reversed_roles, rephrased
):
    user = Message(ref="q", role="user", text=question)
    for text in (correct, reversed_roles, rephrased):
        answer = Message(ref="a", role="assistant", text=text)
        (page,) = model_requests(user, [answer])
        (local,) = analyze_turn(user, [answer]).parts
        (source,) = (k for k, v in page.source_map.items() if v.role == "assistant" and v.quote == text)
        (proposal_card,) = validate_proposal(page, proposal(text, support=[source])).parts
        for card in (local, proposal_card):
            assert card.answer == text
            assert card.reviewable == (text != reversed_roles)
            if text == reversed_roles:
                assert card.status == "uncertain"
            if question != card.question:
                (premise,) = page.declared
                assert (
                    premise.quote in card.conditions
                    and premise.quote == user.text[premise.start : premise.end]
                )
                assert any(
                    e.role == "user" and e.usage == "condition" and e.quote == premise.quote
                    for e in card.evidence
                )


@pytest.mark.parametrize(
    "prefix,question,correct,contrary,reason",
    [
        (
            "整理票根不得使用胶水。",
            "怎样整理票根？",
            "不用胶水，换用透明套收纳。",
            "用胶水整理票根。",
            "circumstance",
        ),
        (
            "厨师把菜单交给店长。",
            "如何从厨师手中收到菜单？",
            "店长从厨师手中接收菜单。",
            "店长把菜单交给厨师。",
            "direction",
        ),
        (
            "I have ruled out arranging by shape.",
            "How should I arrange the tiles?",
            "Arrange the tiles by finish.",
            "Arrange the tiles by shape.",
            "circumstance",
        ),
        (
            "Neither cutter works.",
            "How can I trim the board with a cutter fault?",
            "Use a hand saw to trim the board.",
            "Use one of the two cutters to trim the board.",
            "circumstance",
        ),
    ],
)
def test_a_local_limit_is_checked_even_after_a_generation_checkpoint(
    prefix, question, correct, contrary, reason
):
    from shiwen.knowledge import aggregate_proposals
    from shiwen.knowledge.policy import answer_caution

    prompt = prefix + (" " if question.isascii() else "") + question
    user = Message(ref="q", role="user", text=prompt)
    for text in (correct, contrary):
        answer = Message(ref="r", role="assistant", text=text)
        (page,) = model_requests(user, [answer])
        older = replace(page, topic_context=None)
        assert page.payload == older.payload and page.schema == older.schema
        assert page.instructions == older.instructions and not page.declared
        assert prefix not in str(page.payload) and set(page.source_map) == {"s1"}
        assert worker.page_signatures((page,)) == worker.page_signatures((older,))
        draft = proposal(text, support=["s1"])
        checkpoint = validate_proposal(older, draft)
        assert checkpoint == validate_proposal(page, draft)
        assert not validate_proposal(page, proposal(prefix, support=["s1"])).parts
        (restored,) = aggregate_proposals((page,), (checkpoint,)).parts
        (plain,) = analyze_turn(user, [answer]).parts
        for card in (plain, restored):
            assert card.question == question and card.answer == text
            assert card.conditions == (prefix,)
            (limit,) = (e for e in card.evidence if e.usage == "condition")
            assert limit.role == "user" and limit.ref == user.ref
            assert prefix == limit.quote == prompt[limit.start : limit.end]
            assert card.reviewable == (text == correct)
            assert answer_caution(question, text, conditions=card.conditions) == (
                reason if text == contrary else None
            )
        if text == contrary:
            assert restored.status == "reference"
            assert not restored.hint


@pytest.mark.parametrize(
    "prompt",
    [
        "整理票根不得使用胶水。\n\n怎样整理票根？",
        "整理票根不得使用胶水。怎样整理标签？",
        "We ruled out arranging by shape. How can I arrange the tiles?",
        "I ruled out arranging by shape. How can I arrange them by shape instead?",
        "The blue kettle is unavailable. How can I heat the red kettle?",
        "Neither cutter works. How can I trim the board with a spare knife?",
    ],
)
def test_local_limits_require_the_same_task_and_a_single_immediate_setup(prompt):
    user = Message(ref="q", role="user", text=prompt)
    answer = Message(ref="r", role="assistant", text="Select a hand tool.")
    (page,) = model_requests(user, [answer])
    assert page.topic_context is None


def test_the_same_local_phrase_needs_assistant_evidence_even_in_an_older_receipt():
    from shiwen.knowledge import aggregate_proposals

    limit = "We have ruled out arranging by shape."
    prompt = Message(ref="q", role="user", text=limit + " How should we arrange the tiles?")
    unsupported = Message(ref="r", role="assistant", text="Arrange the tiles by shape.")
    (page,) = model_requests(prompt, [unsupported])
    old = replace(page, topic_context=None)
    draft = proposal(limit, support=["s1"])
    receipt = validate_proposal(old, draft)
    assert receipt.parts and not receipt.parts[0].reviewable
    verified = validate_proposal(page, draft)
    assert verified.status == "invalid"
    resumed = aggregate_proposals((page,), (receipt,))
    assert not resumed.parts and resumed.issues == verified.issues == ("unsupported_claim",)
    assert resumed.status == "invalid"
    same_words = Message(ref="r", role="assistant", text=limit)
    (page,) = model_requests(prompt, [same_words])
    receipt = validate_proposal(page, draft)
    merged = aggregate_proposals((page,), (receipt,))
    assert merged.parts
    assert any(
        e.ref == "r" and e.usage == "support" and e.quote == limit for e in merged.parts[0].evidence
    )


def test_a_changed_anchor_cannot_orphan_a_required_local_premise():
    from shiwen.knowledge import aggregate_proposals

    question = "How should we arrange the tiles?"
    user = Message(ref="q", role="user", text="We have ruled out arranging by shape. " + question)
    answer = Message(ref="r", role="assistant", text="Arrange the tiles by finish.")
    (page,) = model_requests(user, [answer])
    receipt = validate_proposal(
        page, proposal(answer.text, question_quote=question[:-1], support=["s1"])
    )
    assert receipt.parts and receipt.parts[0].evidence[0] != page.anchors[0]
    merged = aggregate_proposals((page,), (receipt,))
    assert merged.status == "invalid" and merged.issues == ("invalid_question_quote",)
    assert not merged.parts and merged.pending == (part_key(page.anchors[0]),)


@pytest.mark.parametrize(
    "question,action,qualifier,eligible",
    [
        ("如何打印美术图册？", "点击图册页底部的打印按钮。", "", True),
        ("如何打印美术图册？", "点击展览图册页底部的打印按钮。", "", False),
        ("如何打印美术图册？", "点击图册页底部的分享按钮。", "", False),
        ("如何打印美术图册？", "点击图册页底部的打印预览按钮。", "", False),
        ("如何打印美术图册？", "展览图册使用打印按钮。", "", False),
        ("如何打印美术图册？", "点击图册页底部的打印按钮。", "仅适用于草稿状态。", False),
        (
            "在草稿状态下，如何打印美术图册？",
            "点击图册页底部的打印按钮。",
            "仅适用于草稿状态。",
            True,
        ),
        (
            "在草稿状态下，如何打印美术图册？",
            "点击图册页底部的打印按钮。",
            "仅适用于归档状态。",
            False,
        ),
        (
            "在离线状态下，怎样保存课堂笔记？",
            "单击笔记页顶部的保存按钮。",
            "仅适用于离线状态。",
            True,
        ),
        (
            "在离线状态下，怎样保存课堂笔记？",
            "单击笔记页顶部的保存按钮。",
            "仅适用于在线状态。",
            False,
        ),
        (
            "在离线状态下，怎样保存课堂笔记？",
            "单击笔记页顶部的保存按钮。",
            "仅适用于离线状态。移动端除外。",
            False,
        ),
        (
            "How do I print the photo album?",
            "Click the Print button at the bottom of the album page.",
            "",
            True,
        ),
        (
            "How do I print the photo album?",
            "Click the Print button at the bottom of the stamp album page.",
            "",
            False,
        ),
        (
            "How do I print the photo album?",
            "Click the Share button at the bottom of the album page.",
            "",
            False,
        ),
        ("How can I share my concert notes?", "Tap the Share icon on the notes page.", "", True),
        ("How can I share my concert notes?", "Tap the Hide icon on the notes page.", "", False),
    ],
)
def test_a_control_requires_the_requested_page_label_and_setting(question, action, qualifier, eligible):
    from shiwen.knowledge import aggregate_proposals

    ask = Message(ref="q", role="user", text=question)
    answer = Message(ref="a", role="assistant", text=action + qualifier)
    (page,) = model_requests(ask, [answer])
    (plain,) = analyze_turn(ask, [answer]).parts
    receipt = validate_proposal(page, proposal(action, support=["s1"]))
    (restored,) = aggregate_proposals((page,), (receipt,)).parts
    for card in (plain, restored):
        assert card.answer == action and card.reviewable == eligible
        assert "".join((*card.conditions, *card.exceptions)) == qualifier
        assert all(
            e.quote == answer.text[e.start : e.end] for e in card.evidence if e.role == "assistant"
        )


@pytest.mark.parametrize("setting", ["When offline", "2. When working online", "When in edit mode"])
def test_brief_settings_have_versioned_anchors_and_distinct_approval(setting):
    prompt = f"{setting}, how do I save my notes and where can I find the folder?"
    question = Message(ref="source", role="user", text=prompt)
    earlier = question.model_copy(update={"split_version": 2})
    _, (joined, last) = questions(question)
    _, (premise, body, old_last) = questions(earlier)
    assert (premise.quote, body.quote) == (setting, "how do I save my notes")
    assert (joined.start, joined.end) == (premise.start, body.end)
    assert joined.quote == f"{setting}, how do I save my notes"
    assert last == old_last
    answer = (Message(ref="answer", role="assistant", text="Use the save button on the notes page."),)
    (before,) = model_requests(earlier, answer, locale="en")
    (after,) = model_requests(question, answer, locale="en")
    assert before.sources == after.sources and before.request_id != after.request_id
    assert len(before.parts) == 3 and len(after.parts) == 2
    assert "split_version" not in str(after.payload)
    consent = worker.generation_binding("en", worker.page_signatures((before,)), manual=True)
    with pytest.raises(Problem, match="stale_version"):
        worker.check_binding(consent, "en", worker.page_signatures((after,)))


@pytest.mark.parametrize(
    "instruction",
    [
        "请把标签改成“怎么折纸？”并保存。",
        "将按钮改成「如何选色？」",
        "把标题改成『为什么要登记？』",
        'Change the label to "Why now?"',
        "Please update the text to 'How do I save my notes?'",
        "Set the field to `How do I go back?`",
    ],
)
def test_embedded_questions_do_not_turn_an_edit_into_a_prompt(instruction):
    query = "为什么雨后会有彩虹？"
    assert questions(Message(ref="q", role="user", text=instruction)) == ("request", ())
    text = instruction + "\n" + query
    kind, (item,) = questions(Message(ref="q", role="user", text=text))
    assert kind == "question" and item.quote == query
    assert (item.start, item.end) == (len(instruction) + 1, len(text))
    assert text[item.start : item.end] == query


@pytest.mark.parametrize(
    "prompt",
    [
        "把茶叶分装到纸袋里后，怎样封口？",
        "将茶叶放入纸袋后，接下来我应该怎样封口？",
        "把纸张折好后，哪种封口更稳？",
    ],
)
def test_a_completed_activity_can_introduce_a_single_question(prompt):
    current = Message(ref="q", role="user", text=prompt)
    for version in [1, 2]:
        assert questions(current.model_copy(update={"split_version": version})) == ("request", ())
    kind, (part,) = questions(current)
    assert kind == "question" and part.quote == prompt


@pytest.mark.parametrize(
    "text",
    [
        "2. When working indoors, how do I save my notes?",
        "将茶叶分装好，接下来我应该怎样封口？",
    ],
)
def test_already_whole_questions_reuse_their_previous_anchors(text):
    current = Message(ref="q", role="user", text=text)
    _, (item,) = questions(current)
    assert item.quote == text
    assert questions(current.model_copy(update={"split_version": 2})) == questions(current)
