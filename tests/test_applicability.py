"""A retained setting or restriction must belong to the actual question."""

import pytest
from test_knowledge_extraction_guards import extract

from shiwen.knowledge.applicability import limit_target, shared_setting
from shiwen.knowledge.policy import allowed_for_practice, answer_caution


@pytest.mark.parametrize(
    "setting,question",
    [
        ("图库已启用自动标记。", "怎么自动整理相册？"),
        ("展台已开启灯光显示。", "怎么调整屏幕亮度？"),
        ("可能已关闭分层显示。", "分层显示能否让图表更清楚？"),
        ("The studio has automatic previews enabled.", "How do I paint in this studio?"),
        ("The gallery has image labels enabled.", "Where can I find the image sensor?"),
        ("The scanner has automatic margins enabled.", "How does the scanner work in automatic mode?"),
        ("The gallery has images or previews enabled.", "How does the gallery show previews?"),
    ],
)
def test_generic_or_unrelated_terms_do_not_bind_settings(setting, question):
    assert not shared_setting(setting, question)


@pytest.mark.parametrize(
    "question,answer,allowed,excluded",
    [
        ("纸灯罩应如何封边？", "用棉纸沿边贴一圈。", "亚麻灯罩除外。", "纸灯罩除外。"),
        (
            "Which lining should I choose for felt pouches?",
            "Use a cotton lining.",
            "Except for leather pouches.",
            "Except for felt pouches.",
        ),
        (
            "How are backstage staff tagged?",
            "Use large cloth tags.",
            "Except for backstage staff near the lenses.",
            "Except for backstage staff.",
        ),
        (
            "For linen flags, which seam should I choose?",
            "Choose a double seam.",
            "Only for linen flags.",
            "Only for silk flags.",
        ),
        (
            "How should round buttons be packed?",
            "Pack them in boxes.",
            "Except for square buttons.",
            "Except for round buttons.",
        ),
    ],
)
def test_a_rule_for_a_different_item_does_not_become_practice(question, answer, allowed, excluded):
    offered = extract(question, answer + "\n" + allowed)
    assert offered.reviewable and offered.answer == answer
    blocked = extract(question, answer + "\n" + excluded)
    assert not blocked.reviewable and blocked.status == "uncertain"
    assert blocked.answer == answer
    restrictions = {"conditions": blocked.conditions, "exceptions": blocked.exceptions}
    assert excluded in (*blocked.conditions, *blocked.exceptions)
    assert any(e.quote == excluded and e.role == "assistant" for e in blocked.evidence)
    assert answer_caution(question, answer, **restrictions) == "circumstance"
    assert not allowed_for_practice(question, answer, blocked.kind, **restrictions)


@pytest.mark.parametrize(
    "question,answer,exception",
    [
        ("木夹除外，哪些夹子能固定封面？", "用小号弹簧夹固定。", "木夹除外。"),
        (
            "After replacing copper rings with wooden rings, how should I attach the wooden rings?",
            "Stitch them to the band.",
            "Except for copper rings.",
        ),
        ("Which brush should I use for clay or plaster?", "Use a wide brush.", "Except for clay."),
        (
            "How do I change the band for a lighter band?",
            "Undo the side clips.",
            "Except for a lighter band.",
        ),
    ],
)
def test_an_excluded_or_replaced_object_is_not_the_only_target(question, answer, exception):
    assert not limit_target(question)
    assert answer_caution(question, answer, exceptions=(exception,)) != "circumstance"


@pytest.mark.parametrize(
    "question,answer,other,forbidden",
    [
        (
            "How do I store a folded map?",
            "Place the map in its sleeve.",
            "Flat maps are not suitable for this method.",
            "Folded maps are not suitable for this method.",
        ),
        (
            "How should I clean a copper tray?",
            "Brush the tray gently.",
            "Except for wooden trays.",
            "Except for copper trays.",
        ),
        ("在展厅里如何摆放花盆？", "把花盆摆在墙角。", "走廊除外。", "展厅除外。"),
        (
            "Where should visitors stand during a concert?",
            "Stand on the steps.",
            "Except during a rehearsal.",
            "Except during a concert.",
        ),
        (
            "Which labels should I use for transit cards?",
            "Place a cloth label on the card.",
            "This does not apply to ticket books.",
            "This does not apply to transit cards.",
        ),
        ("如何给新生办理借书证？", "持学生证到服务台登记。", "教职工除外。", "新生除外。"),
        (
            "How should I distribute maps to guides?",
            "Hand out maps at the gate.",
            "Except for guests.",
            "Except for guides.",
        ),
    ],
)
def test_explicit_location_time_or_recipient_can_withhold_a_claim(question, answer, other, forbidden):
    assert answer_caution(question, answer, exceptions=(other,)) != "circumstance"
    assert answer_caution(question, answer, exceptions=(other, forbidden)) == "circumstance"
    blocked = extract(question, answer + "\n" + forbidden)
    assert not blocked.reviewable
    assert forbidden in blocked.exceptions
    assert blocked.answer == answer


@pytest.mark.parametrize(
    "question,exception",
    [
        ("Which exceptions apply to green notebooks?", "Except for green notebooks."),
        ("如何给新生办理借书证？", "新生家长除外。"),
        ("有哪些例外不适用于周末？", "周末除外。"),
        ("Where should I stand after the dance?", "Except during the dance."),
        ("Which label should be used for cooking oil?", "Except for oil."),
        ("How do I attach labels to boxes in the new hall?", "Except for the hall."),
    ],
)
def test_a_qualification_must_cover_the_complete_object(question, exception):
    from shiwen.knowledge.applicability import excluded_scope

    assert not excluded_scope(question, limit_target(question), exception)


@pytest.mark.parametrize(
    "question,reply,condition,other,excluded",
    [
        (
            "仓库的彩色灯罩应该如何收纳？",
            "把灯罩放在软垫上。",
            "仅适用于仓库。",
            "白色灯罩除外。",
            "彩色灯罩除外。",
        ),
        (
            "How do I file the auditor’s travel forms?",
            "Place the forms in the binder.",
            "Only for the auditor.",
            "Except for claim forms.",
            "Except for travel forms.",
        ),
        (
            "Which desk helps artists during the fair?",
            "Visit the west desk.",
            "Only during the fair.",
            "Except for visitors.",
            "Except for artists.",
        ),
        (
            "How should I store paper maps in the reading room?",
            "Place maps in flat drawers.",
            "Only in the reading room.",
            "Except for wall maps.",
            "Except for paper maps.",
        ),
    ],
)
def test_a_matched_place_or_time_does_not_cancel_an_exception(
    question, reply, condition, other, excluded
):
    for exception, allowed in ((other, True), (excluded, False)):
        part = extract(question, f"{reply}\n{condition}\n{exception}")
        assert part.answer == reply
        assert part.conditions == (condition,)
        assert part.exceptions == (exception,)
        assert part.reviewable is allowed
        assert {e.quote for e in part.evidence if e.role == "assistant"} >= {
            reply,
            condition,
            exception,
        }


@pytest.mark.parametrize(
    "question",
    [
        "用布封套替代库房的纸袋时，布封套应该如何扎紧？",
        "库房的纸袋换成布封套以后，布封套怎么扎紧？",
        "不再使用库房的纸袋，布封套怎么扎紧？",
        "After replacing the store’s paper bags with sleeves, how should I close the sleeves?",
        "Unlike the store's paper bags, how do I close sleeves?",
        "How do I close sleeves instead of the store's paper bags?",
    ],
)
def test_only_the_current_object_of_a_substitution_can_match(question):
    from shiwen.knowledge.applicability import excluded_scope

    old, new = (
        ("纸袋除外。", "布封套除外。")
        if "纸袋" in question
        else ("Except for paper bags.", "Except for sleeves.")
    )
    assert not excluded_scope(question, limit_target(question), old)
    assert excluded_scope(question, limit_target(question), new)


def test_more_specific_request_is_compatible_with_a_broader_limit():
    q = "Which pen works on small metal labels?"
    answer = "Use a wax pen."
    assert answer_caution(q, answer, conditions=("Only for metal labels.",)) is None
    assert answer_caution(q, answer, conditions=("Only for paper labels.",)) == "circumstance"


@pytest.mark.parametrize(
    "question,invalid,other",
    [
        ("给图书室的壁画刷涂料时，如何避免留下痕迹？", "壁画除外。", "画框除外。"),
        ("擦掉剧场的灯罩表面灰尘后，怎样更换贴纸？", "灯罩除外。", "灯座除外。"),
        ("如何给已有预约的听众分配席位？", "已有预约的听众除外。", "没有预约的听众除外。"),
        ("How do I send the team's survey forms?", "Except for survey forms.", "Except for forms."),
    ],
)
def test_an_excluded_recipient_or_object_needs_both_boundaries(question, invalid, other):
    from shiwen.knowledge.applicability import excluded_scope

    target = limit_target(question)
    assert excluded_scope(question, target, invalid)
    assert not excluded_scope(question, target, other)


@pytest.mark.parametrize(
    "question,limit,blocked",
    [
        ("在离线状态下，怎样记录读书进度？", "仅适用于断网状态。", False),
        ("在联网状态下，怎样记录读书进度？", "仅适用于在线状态。", False),
        ("怎样在断网时记录读书进度？", "仅适用于在线状态。", True),
        ("怎样在编辑模式下查看目录？", "仅适用于只读模式。", True),
        ("如何启用联网模式？", "仅适用于离线。", False),
        ("如何给已有预约的听众分配席位？", "仅适用于没有预约的听众。", True),
        ("如何给没有预约的听众分配席位？", "仅适用于已有预约的讲师。", False),
        ("How should I enter without a ticket?", "Only for visitors with a ticket.", True),
        ("How can I sign in with a pass?", "Only for visitors without a pass.", True),
        ("How do I enter with a child without a pass?", "Only for visitors with a pass.", False),
        ("How can I read an offline file?", "Only when online.", False),
        ("How do I save notes when offline?", "Only when online.", True),
        ("How do I switch from offline to online?", "Only when online.", False),
        ("Which cover should I use for a short paper label?", "Only for blue paper labels.", False),
        ("Which case should I use for a small metal tag?", "Only for paper tags.", True),
        ("Which pen should I use for a small metal tag?", "Only for metal tags.", False),
        ("Which pen should I use for a small metal tag?", "Only for large paper tickets.", False),
        ("Which stand should I use for a plain flag?", "Only for striped flags.", True),
        ("How do I sign a form in edit mode?", "Only in read-only mode.", True),
    ],
)
def test_exclusive_limits_need_clear_values_on_the_same_dimension(question, limit, blocked):
    from shiwen.knowledge.premises import incompatible_scope

    assert incompatible_scope(limit_target(question), (limit,), (), question=question) is blocked


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize(
    "extra,eligible",
    [
        ("仅适用于课堂笔记。", True),
        ("仅适用于在线状态。", False),
        ("仅适用于已有通行证的访客。", False),
    ],
)
def test_each_setting_has_to_match_before_a_control_can_be_used_for_practice(reverse, extra, eligible):
    question = "在离线状态下，怎样保存课堂笔记？"
    action = "点击笔记页底部的保存按钮。"
    terms = ("仅适用于离线状态。", extra)
    clauses = terms[::-1] if reverse else terms
    part = extract(question, action + "".join(clauses))
    assert part.answer == action
    assert part.reviewable is eligible
    assert set(part.conditions) == set(terms)


@pytest.mark.parametrize(
    "condition,exception,conflict",
    [
        ("仅适用于初赛。", "初赛除外。", True),
        ("仅适用于初赛。", "决赛除外。", False),
        ("Only for indoor events.", "Except for indoor events.", True),
        ("Only for indoor events.", "Except for indoor evening events.", False),
    ],
)
def test_inclusion_and_exception_can_cancel_without_a_named_target(condition, exception, conflict):
    from shiwen.knowledge.premises import incompatible_scope

    assert (
        incompatible_scope("", (condition,), (exception,), question="How should I register?")
        is conflict
    )
