"""Extractive claims, scope statements and contrasts in fictional examples."""

from __future__ import annotations

import pytest

from shiwen.knowledge import Message, analyze_turn


def extract(question, *answers):
    prompt = Message(ref="question", role="user", text=question)
    replies = [
        Message(ref=f"reply-{i}", role="assistant", text=answer) for i, answer in enumerate(answers)
    ]
    [item] = analyze_turn(prompt, replies).parts
    original = {m.ref: m.text for m in (prompt, *replies)}
    for evidence in item.evidence:
        assert original[evidence.ref][evidence.start : evidence.end] == evidence.quote
    for usage, expected in (
        ("support", (item.answer,)),
        ("condition", item.conditions),
        ("exception", item.exceptions),
    ):
        quotes = {e.quote for e in item.evidence if e.usage == usage}
        assert set(expected) <= quotes
    return item


@pytest.mark.parametrize(
    "question, answer, scope, requirement, exception",
    [
        (
            "为什么把图例放在折页外侧？",
            "读图时可以直接查看符号含义。",
            "这种排版只适用于横向折页。",
            "这个方案要求外侧页面留有空白。",
            "装订成册的地图除外。",
        ),
        (
            "Why hang a sign on each end of a platform?",
            "Passengers arriving from either direction can read the station name.",
            "This only works on straight tracks.",
            "The design assumes an unobstructed view.",
            "The exception is a platform with a curved roof.",
        ),
    ],
)
def test_restrictions_keep_their_own_evidence(question, answer, scope, requirement, exception):
    for lines in ((answer, scope, requirement, exception), (exception, requirement, scope, answer)):
        result = extract(question, " ".join(lines))
        assert result.answer == answer and result.reviewable
        assert set(result.conditions) == {scope, requirement}
        assert result.exceptions == (exception,)
        assert not result.correction


@pytest.mark.parametrize(
    "question, claim, contrast",
    [
        ("为什么画纸要铺平？", "铺平后每一笔的粗细更均匀。", "薄宣纸和绢布除外。"),
        (
            "Why do the rails have a groove?",
            "It guides the wheel.",
            "An exception is a wheel on a swivel.",
        ),
        (
            "How does the timer work?",
            "A bell signals the end of a round.",
            "The night shift uses a light instead.",
        ),
    ],
)
def test_contrast_not_a_correction(question, claim, contrast):
    result = extract(question, claim + " " + contrast)
    assert result.answer == claim and result.reviewable and not result.correction
    assert result.exceptions == (contrast,)


def test_comparison_with_instead_of_is_a_single_claim():
    answer = "A dark surface absorbs light instead of reflecting it."
    item = extract("Why does a dark surface heat up?", answer)
    assert item.answer == answer and item.reviewable and not item.correction
    assert not item.exceptions


def test_a_changed_quantity_still_conflicts_when_followed_by_an_adverb():
    first = "The bell sounds for 3 seconds."
    for second in (
        "The bell sounds for 7 seconds instead.",
        "Correction, the bell sounds for 7 seconds instead.",
    ):
        item = extract("How long does the bell sound?", f"{first} {second}")
        assert item.status == "conflict" and not item.reviewable
        assert all(text in {e.quote for e in item.evidence} for text in [first, second])


@pytest.mark.parametrize("clause", ["不透明的金属板除外。", "The exception is a sheet of copper."])
def test_a_bare_exception_is_not_a_complete_explanation(clause):
    assert not extract("Why is the screen lit?", clause).reviewable


@pytest.mark.parametrize(
    "question, direct, aside, condition, exception",
    [
        (
            "为什么乐队要放低谱架？",
            "这样能让指挥看清手势。",
            "这是排练室的布置记录。",
            "乐谱不得遮挡视线。",
            "后排的打击乐组除外。",
        ),
        (
            "Why fit fins to the hull?",
            "They steady the boat.",
            "This is a paragraph of background notes.",
            "The design assumes shallow waves.",
            "An exception is an inflatable hull.",
        ),
    ],
)
def test_repeated_notes_do_not_displace_the_reason(question, direct, aside, condition, exception):
    body = "\n".join([aside] * 43 + [direct, condition, exception] + [aside] * 10)
    item = extract(question, body)
    assert item.answer == direct and item.reviewable
    assert condition in (*item.conditions, *item.exceptions)
    assert exception in item.exceptions
    assert aside not in (*item.conditions, *item.exceptions)
    assert item.reason != aside
    assert not extract(question, (aside + "\n") * 9).reviewable


@pytest.mark.parametrize(
    "question, running, prefix, rule",
    [
        (
            "绘图仪启动的要求是什么？",
            "这一页介绍一种手工制图工具。",
            "这一页介绍一种",
            "仅当导轨平整时方可启动。",
        ),
        (
            "When can the ink be mixed?",
            "A page of background notes.",
            "A page of ",
            "Only when the vial is warm, mix the ink.",
        ),
    ],
)
def test_a_cut_running_header_keeps_the_full_original_span(question, running, prefix, rule):
    answer = (running + "\n") * 12 + prefix + rule + "\n" + (running + "\n") * 5
    new = extract(question, answer)
    assert new.answer == rule and len(new.conditions) == 1
    assert all(c in rule for c in new.conditions)
    assert any(e.usage == "context" and e.quote == prefix + rule for e in new.evidence)
    assert next(e for e in new.evidence if e.usage == "support").start == answer.index(rule)


@pytest.mark.parametrize("prefix", ["小幅版", "初稿版", "加厚纸板"])
def test_an_unrelated_qualified_subject_is_never_removed(prefix):
    answer = prefix + "仅在压板干燥时适用。"
    item = extract("哪些条件下可以使用压板？", "页眉内容。\n" * 15 + answer)
    assert item.answer == answer and item.conditions == (answer,)


def test_a_repeated_heading_cannot_strip_another_authors_text():
    body = "木质模型仅在室内展出。"
    item = extract("哪些条件下能展出模型？", "木质模型说明。\n" * 8, body)
    assert item.answer == body and item.conditions == (body,)


@pytest.mark.parametrize(
    "answer", ["纸袋的要求不同。", "The card describes the requirements of a contest."]
)
def test_a_mention_of_requirements_is_not_itself_a_prerequisite(answer):
    assert not extract("What is the note about?", answer).conditions


@pytest.mark.parametrize(
    "question,claim,scope",
    [
        ("为什么纸模会更牢固？", "缝隙中增加了支撑材料。", "前提是纸张挺直，折痕对齐，胶层均匀。"),
        ("为什么纸模会更牢固？", "缝隙中增加了支撑材料。", "这种折法仅适合薄纸。"),
        ("为什么纸模会更牢固？", "缝隙中增加了支撑材料。", "这种折法需要平整的纸面。"),
        (
            "Why photograph the relief?",
            "Images preserve shallow detail.",
            "The camera needs a level platform.",
        ),
        (
            "Why photograph the relief?",
            "Images preserve shallow detail.",
            "The method assumes steady light, a level surface, sharp focus.",
        ),
    ],
)
def test_a_list_of_prerequisites_survives_a_comma(question, claim, scope):
    item = extract(question, claim + " " + scope)
    assert item.answer == claim and item.conditions == (scope,)


@pytest.mark.parametrize(
    "note",
    [
        "装饰面板不需要另加底座。",
        "A frame does not require a separate stand.",
        "The frame doesn't need a separate stand.",
    ],
)
def test_a_waived_requirement_is_not_a_prerequisite(note):
    item = extract("Why use a wide frame?", "It can stand upright. " + note)
    assert note in item.exceptions and note not in item.conditions


@pytest.mark.parametrize(
    "heading,claim",
    [
        ("木质模型说明。", "木质模型仅在室内展出。"),
        ("复印机说明书。", "复印机只有通电才可使用。"),
        ("木质模型说明。", "木质模型仅当底座牢固时允许展出。"),
        (
            "Portable equipment — Manual.",
            "Portable equipment — Only when the battery is charged, start the motor.",
        ),
        (
            "A page of notes — Handbinding.",
            "A page of notes — Only if the print is dry, bind the pages.",
        ),
    ],
)
def test_a_shared_noun_at_the_start_does_not_prove_a_cut_heading(heading, claim):
    item = extract("适用条件是什么？", (heading + "\n") * 12 + claim)
    assert item.answer == claim
    assert all(claim.startswith(text) for text in item.conditions)
    assert not any(e.usage == "context" and e.quote == claim for e in item.evidence)


@pytest.mark.parametrize(
    "question,claim,scope,other",
    [
        (
            "为什么转盘沿顺时针方向旋转？",
            "这样便于读取刻度。",
            "只有面向操作者才采用这种读数方式。",
            "背对操作者时改读外圈刻度。",
        ),
        (
            "为什么插花要剪短花枝？",
            "缩短花枝便于固定。",
            "这种方法仅适用于矮瓶。",
            "长颈瓶另行处理。",
        ),
        (
            "Why do climbing plants curl around a stake?",
            "Curling holds the stem upright.",
            "This applies to young stems only.",
            "For a mature vine, the roots anchor the stem.",
        ),
        (
            "Why does the tram travel east?",
            "It follows the city loop.",
            "This is limited to outbound service.",
            "The inbound tram follows the opposite path.",
        ),
    ],
)
def test_named_alternative_keeps_its_subject(question, claim, scope, other):
    card = extract(question, f"{claim} {scope} {other}")
    assert card.answer == claim and card.conditions == (scope,)
    assert card.exceptions == (other,)


@pytest.mark.parametrize(
    "explanation",
    [
        "For example, a carpenter uses another clamp.",
        "For this reason the joint holds.",
        "In the same workshop, a spare brace supports the shelf.",
        "In a workshop, the glue has time to set.",
        "In other words, the frame needs time to cure.",
    ],
)
def test_an_illustration_or_continuation_is_not_an_exception(explanation):
    text = "The brace holds the joint steady. This only works in a workshop. "
    card = extract("Why use a brace?", text + explanation)
    assert not card.exceptions


def test_switches_of_setting_do_not_cross_reply_boundaries():
    question = "Why use a long paddle?"
    claim = "It reaches the river bed."
    second = "For a canoe, a low seat also helps."
    assert not extract(question, claim + " This only works in a boat.", second).exceptions
    assert not extract(question, claim + " " + second).exceptions
    assert not extract(question, claim + " It is not limited to boats. " + second).conditions


@pytest.mark.parametrize(
    "question,claim,other",
    [
        ("为什么台灯用圆底座？", "底座能均匀分散重量。", "若桌面倾斜，不得放置台灯。"),
        ("怎样保护琴身？", "先把琴装进硬盒。", "布面琴盒例外，要在内侧垫棉布。"),
        ("怎样画地形图？", "用棕色绘制等高线。", "只有冰川区域改用蓝色。"),
        (
            "Why use a tray?",
            "A wider base keeps the tray stable.",
            "If the table tilts, do not use the tray.",
        ),
        (
            "How can I brace the post?",
            "Fit a cross brace.",
            "For soft ground only, use a mat instead.",
        ),
    ],
)
def test_an_exception_retains_its_trigger_and_action(question, claim, other):
    card = extract(question, claim + " " + other)
    assert card.answer == claim and not card.conditions
    assert card.exceptions == (other,)


def test_a_direct_negative_instruction_can_have_a_condition():
    instruction = "If the table tilts, do not use the tray."
    card = extract("When should I put the tray away?", instruction)
    assert card.answer == instruction
    assert card.conditions == ("If the table tilts",)
    assert instruction in card.exceptions


def test_provisos_of_a_positive_action_are_not_reversed():
    claim = "A round base distributes the weight."
    card = extract(
        "Why use a round base?",
        claim + " If the shelf is wide, use the base, but never cover the feet.",
    )
    assert card.conditions == ("If the shelf is wide",)
    assert card.exceptions == ("but never cover the feet.",)
    card = extract("为什么使用圆形底座？", "底座能均匀分散重量。限制条件是桌面平整。")
    assert card.conditions == ("限制条件是桌面平整。",)
    assert not card.exceptions


def test_document_versions_and_explicit_corrections_are_distinct():
    card = extract(
        "Why add an index?",
        "An index helps locate poems. This applies only to the revised edition.",
    )
    assert card.reviewable and not card.correction
    correction = extract(
        "How many poems are there?",
        "The volume contains 30 poems. I revised the count to 32 poems.",
    )
    assert correction.correction and correction.status == "conflict"
