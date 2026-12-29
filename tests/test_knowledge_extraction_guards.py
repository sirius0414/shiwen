"""Conservative extraction from short claims and repeated reference material."""

from __future__ import annotations

import pytest

from shiwen.knowledge import (
    ContextTurn,
    Message,
    analyze_turn,
    context_reasons,
    may_refer,
    resolve_context,
)
from shiwen.knowledge.policy import allowed_for_practice, answer_alignment, answer_caution, claim_kind


def turn(prompt, *replies):
    return ContextTurn(
        Message(ref="prompt", role="user", text=prompt),
        tuple(Message(ref=f"reply-{n}", role="assistant", text=s) for n, s in enumerate(replies)),
    )


def extract(prompt, *replies):
    t = turn(prompt, *replies)
    (card,) = analyze_turn(t.question, t.answers).parts
    original = {m.ref: m.text for m in (t.question, *t.answers)}
    for piece in card.evidence:
        assert piece.quote == original[piece.ref][piece.start : piece.end]
    return card


@pytest.mark.parametrize(
    "first,reply,second,continuation",
    [
        (
            "How does sanding affect paint?",
            "A rough surface traps the coating.",
            "How does this method change drying time?",
            "A rough surface reduces drying time.",
        ),
        (
            "如何改变轮廓？",
            "余晖勾勒出浅色边缘。",
            "这种做法有什么用？",
            "轮廓边缘的对比有助于区分物体。",
        ),
    ],
)
def test_one_explicit_echo_can_link_a_reference_without_certifying_a_claim(
    first, reply, second, continuation
):
    earlier = turn(first, reply)
    current = Message(ref="follow", role="user", text=second)
    replies = (Message(ref="response", role="assistant", text=continuation),)
    before = analyze_turn(earlier.question, earlier.answers)
    assert before.parts[0].status == "uncertain"
    initial = analyze_turn(current, replies)
    (card,) = resolve_context(current, replies, initial, history=(earlier,)).parts
    assert card.status == "reference" and not card.reviewable
    assert [e.quote for e in card.evidence if e.usage == "context"] == [first, reply]
    assert [e.quote for e in card.evidence if e.usage == "support"] == [continuation]
    assert analyze_turn(earlier.question, earlier.answers) == before


@pytest.mark.parametrize(
    "prior,current",
    [
        (
            turn("How does sanding affect paint?", "A rough surface traps the coating."),
            "A breeze reduces drying time.",
        ),
        (
            turn("How does sanding affect paint?", "I cannot identify this surface."),
            "A rough surface reduces drying time.",
        ),
        (
            turn(
                "How does sanding affect paint?",
                "A rough surface traps the coating.",
                "A rough surface repels the coating.",
            ),
            "A rough surface reduces drying time.",
        ),
        (turn("What is a pulley?", "A surface is a boundary."), "A rough surface reduces drying time."),
    ],
)
def test_a_shared_term_alone_cannot_override_missing_ambiguous_or_mismatched_evidence(prior, current):
    question = Message(ref="follow", role="user", text="How does this method change drying time?")
    replies = (Message(ref="response", role="assistant", text=current),)
    initial = analyze_turn(question, replies)
    (card,) = resolve_context(question, replies, initial, history=(prior,)).parts
    assert not card.reviewable and not any(e.usage == "context" for e in card.evidence)


@pytest.mark.parametrize(
    "question,answer",
    [
        ("Why does the whistle change pitch?", "I can't tell from this clip."),
        ("How can I align the cut?", "I don't have enough information to answer."),
        ("When does the puppet bow?", "The notes do not specify when to bow."),
        ("何时熄灯？", "资料中没有说明熄灯的时间。"),
        ("What is a river delta?", "A minuet is a dance in triple time."),
        ("什么是水印？", "柳树是一种落叶乔木。"),
        ("How does a camera lens bend light?", "The network client retries the request."),
        ("为什么要缓存查询结果？", "火山形成新的地层。"),
    ],
)
def test_refusals_and_clear_changes_of_subject_do_not_become_exercises(question, answer):
    card = extract(question, answer)
    assert card.answer == answer and card.status == "uncertain" and not card.reviewable
    assert not card.conditions and not card.exceptions


@pytest.mark.parametrize(
    "question,answer",
    [
        ("What is a river delta?", "A river delta is a landform at a river mouth."),
        ("什么是水印？", "水印是一种可见或不可见的标记。"),
        ("Can the platform rise?", "The platform cannot rise."),
        ("Why do skates slide?", "A film of water reduces friction."),
    ],
)
def test_an_explicit_negative_or_indirect_explanation_remains_usable(question, answer):
    assert extract(question, answer).reviewable


@pytest.mark.parametrize(
    "a,b,other",
    [
        (
            "When dry the seal can turn",
            "but when dry the seal cannot turn",
            "but when wet the seal cannot turn",
        ),
        (
            "The marker flashes at noon",
            "yet the marker does not flash at noon",
            "yet the marker does not flash at night",
        ),
        (
            "The light is active in fog",
            "the light is inactive in fog",
            "the light is inactive in sunlight",
        ),
        ("入场后允许举起相机", "入场后禁止举起相机", "入场后禁止举起旗杆"),
        ("蓝灯亮时可以转动旋钮", "但蓝灯亮时不得转动旋钮", "但红灯亮时不得转动旋钮"),
    ],
)
@pytest.mark.parametrize("join", [", ", ". "])
def test_opposites_require_the_same_actor_action_and_scope(a, b, other, join):
    q = "What happens during the show?"
    note = extract(q, a + join + b + ".")
    assert note.status == "conflict" and not note.reviewable
    assert any(b in e.quote for e in note.evidence if e.usage == "support")
    assert extract(q, a + join + other + ".").status != "conflict"


def test_independent_triggers_are_not_dropped_to_find_a_contradiction():
    note = extract(
        "How does the compass move?",
        "If unlocked, the needle can move. If locked, the needle cannot move.",
    )
    assert note.status != "conflict"


@pytest.mark.parametrize(
    "template,question,main,exception,condition",
    [
        (
            "Background note #{n} accompanies this chart.",
            "Why is the marker visible when the fog clears?",
            "The marker reflects light.",
            "An exception is the shaded path.",
            "The marker must face the observer.",
        ),
        (
            "附页编号{n}记录节点名称。",
            "为什么木架不易晃动？",
            "斜杆固定了框架。",
            "临时搭建的木架除外。",
            "木架需要干燥的支点。",
        ),
    ],
)
def test_consecutive_metadata_cannot_displace_the_main_clause(
    template, question, main, exception, condition
):
    lines = [template.format(n=n) for n in range(20, 92)]
    change = "\n".join([*lines, exception, main, condition])
    card = extract(question, change)
    assert card.answer == main and card.status != "conflict"
    assert card.conditions == (condition,) and card.exceptions == (exception,)


@pytest.mark.parametrize(
    "measure",
    [
        "Page 1 loads in {n} seconds.",
        "This operation takes {n} minutes.",
        "背景说明{n}秒后开始。",
    ],
)
def test_numbered_measurements_still_disagree(measure):
    lines = "\n".join(measure.format(n=n) for n in range(1, 5))
    card = extract("How does it work?", "A clock controls the start.\n" + lines)
    assert card.status == "conflict"


def test_different_page_numbers_can_have_different_load_times():
    lines = "\n".join(f"Page {n} loads in {n} seconds." for n in range(1, 5))
    card = extract("How does it work?", "A clock controls the start.\n" + lines)
    assert card.status != "conflict"


@pytest.mark.parametrize(
    "alternate",
    [
        "若缺少红纸，则需改由蓝纸替代。",
        "另有加演节目时，先排新节目。",
        "遇到凹凸面时，换用丝带。",
    ],
)
def test_alternate_trigger_and_action_are_retained_together(alternate):
    main = "通常将节目单印在红纸上。"
    note = extract("节目单怎样制作？", main + alternate)
    assert note.answer == main and note.exceptions == (alternate,) and not note.conditions


@pytest.mark.parametrize(
    "question",
    [
        "Why are the vibrations larger at the same speed as before?",
        "在敲钟之前拉动绳子，钟摆为何会改变方向？",
        "比较木盒和铁盒的重量，为什么它们差得这么多？",
    ],
)
def test_local_quantity_event_or_pair_needs_no_history(question):
    current = turn(question, "The geometry changes how the mass is distributed.")
    initial = analyze_turn(current.question, current.answers)
    assert not may_refer(question) and not context_reasons(current.question, current.answers, initial)
    if not question.isascii():
        assert initial.parts[0].status == "uncertain" and not initial.parts[0].reviewable
        local = "钟摆受到了绳子的拉力。" if "钟摆" in question else "铁盒和木盒的密度不同。"
        current = turn(question, local)
        initial = analyze_turn(current.question, current.answers)
        assert not context_reasons(current.question, current.answers, initial)
    assert initial.parts[0].status != "uncertain"


@pytest.mark.parametrize(
    "question",
    [
        "Should I keep the same speed as before?",
        "How can I repeat the same method as before?",
        "按之前的办法要准备多久？",
        "在交流之前你说的那个原因是什么？",
        "它们为什么会改变颜色？",
        "两只木盒都很重。它们有什么用？",
    ],
)
def test_an_external_reference_still_requires_history(question):
    current = turn(question, "The surface reflects more light.")
    assert may_refer(question)
    initial = analyze_turn(current.question, current.answers)
    [part] = resolve_context(current.question, current.answers, initial).parts
    assert part.status == "uncertain" and not part.reviewable


@pytest.mark.parametrize(
    "question,first,correction",
    [
        (
            "How long is a round?",
            "A round lasts 12 seconds.",
            "Correction: the previous answer should be 15 seconds.",
        ),
        ("每轮演示持续多久？", "每轮持续 20 秒。", "更正，上一条应为 30 秒。"),
    ],
)
def test_two_current_replies_anchor_a_direct_correction(question, first, correction):
    current = turn(question, first, correction)
    q, replies = current.question, current.answers
    prior = ContextTurn(
        Message(ref="prior", role="user", text="How long is the pause?"),
        (Message(ref="earlier", role="assistant", text="The pause lasts 8 seconds."),),
    )
    initial = analyze_turn(q, replies)
    [part] = initial.parts
    assert part.status == "conflict" and part.correction and not part.reviewable
    assert {e.ref for e in part.evidence if e.usage == "support"} == {"reply-0", "reply-1"}
    for history in ((), (prior,)):
        assert resolve_context(q, replies, initial, history=history) == initial
    # A second span in one message, a missing source or a changed quote cannot
    # establish that the correction belongs to the present question.
    for current_replies in (replies[1:], (replies[0].model_copy(update={"text": "New."}), replies[1])):
        [held] = resolve_context(q, current_replies, initial).parts
        assert held.subject != part.subject
    joined = (replies[0].model_copy(update={"text": first + " " + correction}),)
    merged = analyze_turn(q, joined)
    assert resolve_context(q, joined, merged).parts[0].subject != merged.parts[0].subject


@pytest.mark.parametrize(
    "question",
    [
        "把纸张叠成三角形，接下来应该把折痕标在哪里？",
        "把幕布摆好，点亮灯光，我应该站在哪一侧？",
        "将图纸放在桌上，标记应该写在哪里？",
    ],
)
def test_location_question_after_a_scenario_is_still_a_question(question):
    card = extract(question, "请在长边的中点标记。")
    assert card.question == question
    assert card.evidence[0].start == 0 and card.evidence[0].end == len(question)


@pytest.mark.parametrize(
    "task",
    [
        "把材料改成表格，应该保存到哪里？",
        "把图纸准备好，帮我看看应该放在哪里？",
        "把相片叠好，应该上传到哪个位置？",
        "把海报放在大厅入口，应该贴在这里。",
        "把标题改成“家在哪里？”",
        "将记录改成目录，发给我。",
    ],
)
def test_explicit_actions_do_not_turn_into_a_question(task):
    current = turn(task, "明白了。")
    result = analyze_turn(current.question, current.answers)
    assert result.kind == "request" and not result.parts


@pytest.mark.parametrize("line", ["横线", "斜线", "数轴线", "辅助线", "曲线", "分数线"])
def test_a_geometric_placement_does_not_introduce_a_deployment_scope(line):
    from shiwen.knowledge.policy import scope_of

    assert scope_of(f"请在{line}上方作标记。") == "unspecified"
    assert scope_of(f"找到{line}上的点。") == "unspecified"
    assert scope_of(f"在{line}上画出交点。线上服务暂时关闭。") == "production"
    assert scope_of("其实线上需要先检查版本。") == "production"


@pytest.mark.parametrize(
    "question,first,second",
    [
        ("Can guests take a seat?", "Guests may sit here.", "Guests must never sit here."),
        ("Can the sign change?", "New labels are permitted.", "New labels are forbidden."),
        ("能带水壶吗？", "观众可以全程携带水壶。", "观众全程不得携带水壶。"),
    ],
)
def test_prohibitions_are_disputed_even_when_the_modal_changes(question, first, second):
    card = extract(question, f"{first} {second}")
    assert card.status == "conflict" and not card.reviewable
    assert {e.quote for e in card.evidence if e.usage == "support"} == {first, second}


@pytest.mark.parametrize(
    "question,first,second",
    [
        ("Can guests take a seat?", "Guests may sit here.", "Guests must never sit there."),
        ("Can the sign change?", "New labels are permitted.", "Old labels are forbidden."),
        ("能带水壶吗？", "观众可以全程携带水壶。", "领队全程不得携带水壶。"),
    ],
)
def test_prohibitions_still_depend_on_actor_action_and_scope(question, first, second):
    assert extract(question, f"{first} {second}").status != "conflict"


@pytest.mark.parametrize(
    "question,template,main,condition,exception",
    [
        (
            "How can I make a frame?",
            "Catalog item {n} depicts a {word} on a ship.",
            "Join the boards with wooden pegs.",
            "Use this method only for soft wood.",
            "If the wood is wet, use a clamp instead.",
        ),
        (
            "怎样固定绳子？",
            "图册第{n}页展示了{word}的照片。",
            "把两端系在立柱上。",
            "只适用于短绳。",
            "遇到强风则暂停操作。",
        ),
    ],
)
def test_consecutive_objects_with_repeating_descriptions_are_not_measurements(
    question, template, main, condition, exception
):
    names = ("crane", "boat", "bell") if question.isascii() else ("绳结", "网兜", "木板")
    numbered = [template.format(n=i, word=names[i % 3]) for i in range(11, 101)]
    for lines in ([main, *numbered], [*numbered, main]):
        card = extract(question, "\n".join([*lines, condition, exception]))
        assert card.answer == main and card.status != "conflict"
        assert card.conditions == (condition,) and card.exceptions == (exception,)
        assert len(card.evidence) == 4
    # The same object with conflicting counts is still a dispute.
    conflicting = [template.format(n=4, word=f"{i} steps") for i in range(1, 8)]
    assert extract(question, "\n".join([main, *conflicting])).status == "conflict"


def test_fronted_caveat_and_named_scope_constrain_different_actions():
    first = "例外是边缘破碎的纸张，必须先修补。"
    claim = "对于完整的纸张，应先压平。"
    result = extract("怎样准备剪纸材料？", first + claim)
    assert result.answer == claim and result.conditions == ("对于完整的纸张",)
    assert result.exceptions == (first,)
    en = "Except for silk, which stays in a sleeve, fold the scarves in half."
    limit = "Only use this method with clean fabric."
    card = extract("How do we fold the scarves?", en + " " + limit)
    assert card.answer == en and card.exceptions == (en,) and card.conditions == (limit,)
    assert not card.reviewable


def test_the_short_action_in_a_time_limit_does_not_replace_the_destination():
    first = "白色纸箱应搬到走廊的置物架上。"
    when = "只有通道清空时才可搬到。"
    exception = "若另有安排，则维持原位置。"
    result = extract("白色纸箱什么时候能搬走？", first + when + exception)
    assert result.answer == first and result.conditions == (when,)
    assert result.exceptions == (exception,)


@pytest.mark.parametrize(
    "question,answer",
    [
        ("Who wrote the play?", "I cannot identify the author from this text."),
        ("How many characters appear?", "That is not specified in the passage."),
        ("Where does the orchestra sit?", "A kite has a paper tail."),
        ("谁是作者？", "抱歉，这个问题我答不上来。"),
        ("应该在哪里取号？", "观众可以在屋顶欣赏星星。"),
    ],
)
def test_an_explicitly_missing_or_unrelated_answer_is_not_practice(question, answer):
    result = extract(question, answer)
    assert result.status == "uncertain" and not result.reviewable
    assert not result.conditions and not result.exceptions


@pytest.mark.parametrize(
    "question,matching,mismatch",
    [
        (
            "What color is the curtain?",
            "A deep shade of burgundy.",
            "The curtain is made of wool.",
        ),
        (
            "What is the diameter of the reel?",
            "Just under a metre.",
            "The reel weighs ten pounds.",
        ),
        (
            "When does the shop open?",
            "It is at 10 am on Mondays.",
            "The shop is in a warehouse.",
        ),
        (
            "Where do I place the papers?",
            "Inside the small basket.",
            "The violinist plays in an orchestra.",
        ),
        (
            "What is a paperweight?",
            "A heavy object for holding pages down.",
            "A typewriter is a machine with keys.",
        ),
        ("主帆是什么颜色？", "橘红色，带有细条纹。", "主帆是三角形的。"),
        ("水平仪的长度是多少？", "四十厘米左右。", "水平仪的重量是五百克。"),
        ("灯泡采用什么材料？", "透明耐热的玻璃。", "灯泡放在仓库外面。"),
        ("如何缝合两层衬布？", "先对齐边缘再用棉线固定。", "电梯每天开放十小时。"),
        ("布景放在哪一侧？", "靠近出口的一端。", "灯光师负责调整亮度。"),
    ],
)
def test_a_matching_short_answer_and_an_unrelated_assertion_remain_distinct(
    question, matching, mismatch
):
    answer = extract(question, matching)
    assert answer.answer == matching and answer.status in {"ready", "reference"}
    unrelated = extract(question, mismatch)
    assert unrelated.answer == mismatch and unrelated.status == "uncertain"
    assert not unrelated.reviewable


@pytest.mark.parametrize(
    "question,reply",
    [
        ("What is eye relief?", "A distance from the lens to the observer."),
        ("Why does a reflector work?", "A reflective surface redirects the beam."),
        ("When is the parade?", "It is at the end of the year."),
        ("Where does the shuttle stop?", "At the red sign by the stairs."),
        ("What material is the handle made of?", "It is white oak."),
        ("怎样处理上色后的纸张？", "建议在亮处自然晾干。"),
        ("什么是底釉？", "附着在粗陶表面的玻璃质薄层。"),
        ("开始编曲需要了解什么？", "你需要先对和声有基本的了解。"),
        ("开始编曲需要了解什么？", "首先要学习的概念是和声。"),
    ],
)
def test_implicit_subjects_and_descriptive_replies_can_be_related(question, reply):
    assert extract(question, reply).status in {"ready", "reference"}


@pytest.mark.parametrize(
    "question,answer,other",
    [
        (
            "How should we wrap the parcel?",
            "Wrap the parcel in kraft paper.",
            "Wrap the vase in kraft paper.",
        ),
        (
            "What does the upper pulley do?",
            "The upper pulley changes the direction of pull.",
            "The lower pulley changes the direction of pull.",
        ),
        (
            "How do I go from the garden to the pier?",
            "Go from the garden to the pier along the stream.",
            "Go from the pier to the garden along the stream.",
        ),
        (
            "What is the purpose of the screen?",
            "It blocks the wind.",
            "The screen weighs six pounds.",
        ),
        ("如何整理书架？", "按照作者姓名整理书架。", "按照作者姓名整理档案。"),
        ("黄线什么时候移动？", "黄线在倒计时开始时移动。", "黑线在倒计时开始时移动。"),
        ("如何从东岸前往西岸？", "从东岸前往西岸可乘渡船。", "从西岸前往东岸可乘渡船。"),
        ("木垫有什么用途？", "防止陶器磕碰工作台。", "木垫的边框是绿色。"),
    ],
)
def test_real_claim_has_to_supply_the_target_object_and_order(question, answer, other):
    good = extract(question, answer)
    assert good.reviewable and good.answer == answer
    assert allowed_for_practice(question, answer, good.kind)
    for reply in (other, other + (" Only on weekdays." if other.isascii() else "只限工作日。")):
        note = extract(question, reply)
        assert note.answer == other
        assert note.status == "uncertain" and not note.reviewable
        assert not allowed_for_practice(question, other, good.kind)


@pytest.mark.parametrize(
    "question,answer",
    [
        ("Why use a clamp here?", "To prevent sideways movement."),
        ("为什么要套护套？", "减少磨损。"),
        ("怎样挂好布帘？", "按孔钩住布帘。"),
        ("How do I orient the vane?", "Turn it clockwise."),
        ("How does a wider base help?", "A wide base spreads the load."),
    ],
)
def test_direct_action_and_short_indirect_explanation_can_still_be_practiced(question, answer):
    assert answer_alignment(question, answer) == "support"
    assert extract(question, answer).reviewable


@pytest.mark.parametrize(
    "question,answer",
    [
        ("What colour is the outer tube?", "It is deep purple."),
        ("Which shape is the arch?", "An arch with a pointed top."),
        ("What is the joint made of?", "The joint is made of steel."),
        ("支柱是什么颜色？", "深褐色，底部是白色。"),
        ("卡扣采用什么材料？", "卡扣采用柔性材料制成。"),
    ],
)
def test_an_explicit_attribute_is_a_reference_even_with_an_older_kind(question, answer):
    assert claim_kind(question, answer) == "fact"
    assert extract(question, answer).status == "reference"
    assert not allowed_for_practice(question, answer, "principle")


def test_a_mechanism_needs_its_own_connection_to_the_relevant_field():
    question = "How can an application use a cache?"
    unrelated = "A canopy blocks most of the rain."
    assert extract(question, unrelated).status == "uncertain"
    assert extract(question, "It stores recent results for reuse.").reviewable


def test_independent_reference_material_cannot_vouch_for_an_exercise():
    note = extract(
        "How does a paddle wheel move?",
        "First understand rotation. A narrow stream flows beside the mill.",
    )
    assert note.status == "reference" and not note.reviewable
    assert note.conditions == ("First understand rotation.",)


@pytest.mark.parametrize(
    "question,good,wrong",
    [
        (
            "How should players fasten a numbered token?",
            "Players fasten their numbered tokens with a pin.",
            "Players fasten numbered flags with a pin.",
        ),
        (
            "Which holders work for oval shapes?",
            "Use a padded holder for each oval shape.",
            "Use a padded holder for each circular shape.",
        ),
        (
            "Why did the troupe cancel its morning show?",
            "The troupe cancelled the show because the roof was leaking.",
            "The troupe stages its morning show inside the school.",
        ),
        (
            "What is the duration of the demonstration?",
            "The demonstration lasts eleven minutes.",
            "The demonstration requires seventeen chairs.",
        ),
        ("组装时长如何计算？", "组装时长按实际工时计算。", "组装时长记录在表格的第 3 列。"),
        ("为什么滑轮要加挡板？", "挡板防止绳子滑出槽口。", "涂料开封后须放回柜子。"),
    ],
)
def test_the_requested_role_is_not_a_shared_action_or_circumstance(question, good, wrong):
    supported = extract(question, good)
    assert supported.answer == good and supported.status in {"ready", "reference"}
    held = extract(question, wrong)
    assert held.answer == wrong and held.status == "uncertain" and not held.reviewable


def test_noun_modifiers_can_survive_in_a_postposed_complement():
    note = extract(
        "How do I find the thread length?",
        "The measurement gives the full length of the thread.",
    )
    assert note.status == "ready"


def test_an_ambiguous_modifier_keeps_a_learning_reference_without_enabling_practice():
    note = extract(
        "How does a polished surface look?",
        "First understand texture. A smoother surface reflects more light.",
    )
    assert note.status == "reference" and not note.reviewable
    assert note.conditions == ("First understand texture.",)


@pytest.mark.parametrize(
    "question,answer,code",
    [
        (
            "How should I get from the shop to the ferry at night?",
            "From the ferry, walk to the shop by the quay.",
            "direction",
        ),
        ("如何从北坡到南坡收集岩石？", "从南坡到北坡沿山脊行走。", "direction"),
        (
            "Where do I place the ink, not the paper?",
            "Place the paper in the top drawer.",
            "object",
        ),
        ("先说左轮，右轮暂不考虑，怎么装？", "先在右轮涂抹润滑剂。", "object"),
        ("What is the function of the clamp?", "It measures eight inches.", "property"),
        ("为什么要给纸板打孔？", "This simple model has two wheels.", "language"),
        ("How do I fit the sliding door?", "This rule applies only to the main room.", "circumstance"),
        ("怎样识别标记？", "上述方法仅适用于工作日。", "circumstance"),
        ("Why does the chair swivel?", "Penguins gather along the cliffs.", "unlinked"),
        ("What supports the upper level?", "A narrow wooden beam.", "partial"),
    ],
)
def test_review_cues_do_not_replace_a_quote_or_suggest_a_grade(question, answer, code):
    note = extract(question, answer)
    assert answer_caution(question, answer) == code
    assert not note.reviewable and not note.hint
    assert note.answer == answer and not note.reason
    assert note.status == ("reference" if code == "partial" else "uncertain")
    assert not allowed_for_practice(question, answer, note.kind)


def test_no_warning_is_manufactured_for_an_absent_answer_or_an_ordinary_reference():
    assert answer_caution("What is a dial?", "") is None
    assert answer_caution(" ", "A dial is marked with hours.") is None
    assert answer_caution("What colour is the dial?", "It is blue.") is None


def test_a_translation_request_can_keep_a_bilingual_reference_without_a_language_anchor():
    question, reply = "What is the local term for a gable?", "山墙是屋顶两端的墙体。"
    note = extract(question, reply)
    assert note.status == "reference" and not note.reviewable
    assert note.answer == reply and answer_caution(question, reply) == "language"


@pytest.mark.parametrize(
    "question,answer",
    [
        ("Why is the night sky different each evening?", "Earth rotates about its axis."),
        ("Why does the planet have a day cycle?", "The planet rotates about its axis."),
        ("What is refraction?", "Light bends at a boundary."),
    ],
)
def test_a_preposition_after_a_verb_cannot_start_an_independent_subject(question, answer):
    assert answer_caution(question, answer) is None
    assert extract(question, answer).reviewable


@pytest.mark.parametrize(
    "question,right,swapped",
    [
        (
            "If the spool turns 9 times, how does the wooden gauge move?",
            "If the spool turns 9 times, the wooden gauge moves up 7 inches.",
            "If the spool turns 7 times, the wooden gauge moves up 9 inches.",
        ),
        (
            "如果旋钮转动 8 圈，浮标如何移动？",
            "如果旋钮转动 8 圈，浮标上升 4 厘米。",
            "如果旋钮转动 4 圈，浮标上升 8 厘米。",
        ),
        (
            "After 2 minutes, how should I turn the page?",
            "After 120 seconds, turn the page using its tab.",
            "After 15 seconds, turn the page using its tab.",
        ),
        (
            "How should I turn the page after 2 minutes?",
            "After 120 seconds, turn the page using its tab.",
            "Before 2 minutes, turn the page using its tab.",
        ),
        (
            "翻转 3 次后，如何拧紧瓶盖？",
            "翻转 3 次后，顺时针拧紧瓶盖。",
            "翻转 2 次后，顺时针拧紧瓶盖。",
        ),
    ],
)
def test_condition_values_cannot_be_borrowed_from_an_outcome(question, right, swapped):
    assert extract(question, right).reviewable
    wrong = extract(question, swapped)
    assert wrong.answer == swapped and not wrong.reviewable
    assert wrong.status == "uncertain"
    assert answer_caution(question, swapped) in {"circumstance", "direction"}


@pytest.mark.parametrize(
    "question,answer,valid,other,excludes",
    [
        (
            "How do I fold the striped pennant?",
            "Fold along the dotted line.",
            "Only for the striped pennant.",
            "Only for the plain pennant.",
            "Except for the striped pennant.",
        ),
        ("长绳应该怎样收纳？", "沿着线轴整齐缠绕。", "仅适用于长绳。", "仅适用于短绳。", "长绳除外。"),
    ],
)
def test_an_exclusive_limit_or_exception_can_overrule_a_matching_action(
    question, answer, valid, other, excludes
):
    right = extract(question, answer + "\n" + valid)
    assert right.answer == answer and right.reviewable
    assert allowed_for_practice(question, answer, right.kind, conditions=(valid,))
    for text, kwargs in [(other, {"conditions": (other,)}), (excludes, {"exceptions": (excludes,)})]:
        wrong = extract(question, answer + "\n" + text)
        assert wrong.answer == answer and wrong.status == "uncertain" and not wrong.reviewable
        assert not allowed_for_practice(question, answer, right.kind, **kwargs)
        assert answer_caution(question, answer, **kwargs) == "circumstance"
    assert allowed_for_practice(question, answer, right.kind)
    assert answer_caution(question, answer) is None


@pytest.mark.parametrize(
    "setup,answer",
    [
        ("The blue sail is not on the upper hook.", "The blue sail is on the upper hook."),
        ("The blue sail does not touch the wheel.", "The blue sail touches the wheel."),
        ("The blue sail hangs on the upper hook.", "The blue sail hangs on the lower hook."),
    ],
)
def test_adjacent_source_denial_or_attribute_change_is_not_an_exercise(setup, answer):
    question = "Which hook holds the blue sail?" if "hook" in setup else "Which sail touches the wheel?"
    card = extract(setup + " " + question, answer)
    assert card.question == question and card.answer == answer
    assert card.conditions == (setup,) and card.status == "uncertain" and not card.reviewable
    assert [(e.role, e.usage, e.quote) for e in card.evidence if e.usage == "condition"] == [
        ("user", "condition", setup)
    ]


def test_a_quoted_choice_cannot_reverse_a_named_restriction():
    prompt = "A label says ‘Use chalk for the contour.’ Which tool draws the contour?"
    assert extract(prompt, "The contour should use chalk.").status == "reference"
    assert extract(prompt, "The contour should use charcoal.").status == "uncertain"


@pytest.mark.parametrize(
    "prompt",
    [
        "请详细推导总长度与丝带段数的关系。",
        "Please derive the formula for pressure.",
    ],
)
def test_a_derivation_is_a_question_and_keeps_its_own_span(prompt):
    item = turn(prompt)
    result = analyze_turn(item.question)
    assert result.kind == "question" and result.parts[0].question == prompt


@pytest.mark.parametrize(
    "prompt", ["请详细推导生成报告所需的公式。", "Please derive the formula for a script."]
)
def test_a_derivation_for_an_artifact_stays_a_request(prompt):
    item = turn(prompt)
    result = analyze_turn(item.question)
    assert result.kind == "request" and not result.parts


@pytest.mark.parametrize(
    "setup,question,answer",
    [
        (
            "The instrument is a flute.",
            "Why does it have holes?",
            "The flute has holes for changing its pitch.",
        ),
        ("这件乐器是一支长笛。", "它为什么有音孔？", "长笛的音孔有助于改变音调。"),
    ],
)
def test_an_explicit_local_subject_does_not_borrow_the_previous_answer(setup, question, answer):
    prompt = Message(ref="current", role="user", text=setup + " " + question)
    replies = (Message(ref="now", role="assistant", text=answer),)
    previous = turn("What is a compass?", "A compass is an instrument for finding direction.")
    result = analyze_turn(prompt, replies)
    assert not context_reasons(prompt, replies, result)
    assert resolve_context(prompt, replies, result, history=(previous,)) == result
    (card,) = result.parts
    assert card.question == question and card.answer == answer and card.conditions == (setup,)
    assert card.status == "reference" and not card.reviewable
    assert {e.ref for e in card.evidence} == {"current", "now"}


def test_a_different_answer_subject_or_competing_local_names_are_not_resolved_by_a_pronoun():
    question = "Why does it have holes?"
    first = "The instrument is a flute."
    reply = "The button has holes for attaching thread."
    card = extract(first + " " + question, reply)
    assert not card.reviewable and card.status == "uncertain"
    ambiguous = turn("The instrument is a flute or an oboe. " + question, reply)
    result = analyze_turn(ambiguous.question, ambiguous.answers)
    assert not result.parts[0].conditions
    assert context_reasons(ambiguous.question, ambiguous.answers, result) == ("reference",)
    assert not resolve_context(ambiguous.question, ambiguous.answers, result).parts[0].reviewable


@pytest.mark.parametrize("path", ["在直线上滑行", "沿着这条曲线上平移", "在一条斜线上移动"])
def test_motion_on_a_geometric_line_is_not_a_deployment(path):
    from shiwen.knowledge.policy import scope_of

    assert scope_of(path) == "unspecified"
    assert scope_of(path + "。线上服务仍可用。") == "production"
    assert scope_of("今早一直线上值班。") == "production"


@pytest.mark.parametrize(
    "correction",
    [
        "Correction: the blue sail hangs on the middle hook.",
        "One more condition: only if the group agrees.",
    ],
)
def test_a_user_amendment_preserves_the_original_prompt_limit_but_no_assistant_support(correction):
    setup = "The blue sail hangs on the upper hook."
    earlier = turn(setup + " Which hook holds the blue sail?", setup + " Only for evening practice.")
    original = analyze_turn(earlier.question, earlier.answers).parts[0]
    now = Message(ref="amendment", role="user", text=correction)
    (card,) = resolve_context(now, (), analyze_turn(now), history=(earlier,)).parts
    assert card.status == "conflict" and card.correction and not card.reviewable
    assert card.knowledge_key == original.knowledge_key and card.answer == correction
    assert card.conditions[0] == setup
    assert "Only for evening practice." not in card.conditions
    assert [
        (e.ref, e.start, e.end, e.usage) for e in card.evidence if e.quote == setup and e.role == "user"
    ] == [(earlier.question.ref, 0, len(setup), "condition")]
    assert {e.usage for e in card.evidence if e.role == "assistant"} == {"context"}
    assert not any(e.usage == "support" for e in card.evidence)
    if correction.startswith("One more"):
        assert any(e.usage == "condition" and e.ref == now.ref for e in card.evidence)


@pytest.mark.parametrize(
    "statement,question,answer",
    [
        (
            "The lantern swings gently.",
            "Why does the lantern sway?",
            "A gust of wind makes the lantern sway.",
        ),
        (
            "The wooden dial is turning slowly.",
            "How does the wooden dial stop?",
            "A pin stops the wooden dial.",
        ),
        ("吊灯持续摆动。", "吊灯如何停止？", "用绳索固定吊灯。"),
        ("风筝反复翻转。", "为什么风筝会摇摆？", "风力变化使风筝摇摆。"),
    ],
)
def test_the_same_actor_can_supply_an_adjacent_activity_setting(statement, question, answer):
    card = extract(statement + " " + question, answer)
    assert card.question == question and card.answer == answer
    assert card.conditions == (statement,)
    (limit,) = [piece for piece in card.evidence if piece.usage == "condition"]
    assert (limit.role, limit.start, limit.end) == ("user", 0, len(statement))


@pytest.mark.parametrize(
    "statement,question",
    [
        ("The lantern looks lovely.", "Why does the lantern sway?"),
        ("The lantern swings gently.", "Why does the lantern hook break?"),
        ("The lantern swings gently.", "How does the new lantern move?"),
        ("吊灯持续摆动。", "为什么吊灯支架会滑落？"),
        ("吊灯通体透亮。", "吊灯如何停止？"),
    ],
)
def test_an_adjective_or_a_subject_prefix_is_not_an_activity_setting(statement, question):
    from shiwen.knowledge.rules import user_context

    user = Message(ref="user", role="user", text=statement + " " + question)
    assert not user_context(user)


@pytest.mark.parametrize(
    "question,explicit_denial,change,unrelated",
    [
        (
            "The cart moves quickly. How does the cart move?",
            "The cart does not move.",
            "The cart moves slowly.",
            "The cart is stationary.",
        ),
        ("吊灯持续摆动。吊灯如何摆动？", "吊灯不会摆动。", "吊灯间歇摆动。", "吊灯挂在大厅中央。"),
    ],
)
def test_an_action_denial_and_an_unverified_manner_have_distinct_evidence(
    question, explicit_denial, change, unrelated
):
    denied = extract(question, explicit_denial)
    assert denied.status == "uncertain" and not denied.reviewable
    for answer in (change, unrelated):
        card = extract(question, answer)
        assert card.answer == answer and card.status == "reference" and not card.reviewable


def test_an_independent_count_slot_is_strict_and_not_a_measurement():
    from shiwen.knowledge.quantities import ordered_quantities, small_count

    assert all(small_count(str(i)) == i for i in range(100))
    for value, candidates in {
        0: ("零", "zero"),
        1: ("一", "ONE"),
        2: ("两", "二", "two"),
        10: ("十", "ten"),
        15: ("十五", "fifteen"),
        20: ("二十", "twenty"),
        42: ("四十二", "forty two", "forty-two"),
        78: ("七十八", "seventy-eight"),
        99: ("九十九", "ninety-nine"),
    }.items():
        assert all(small_count(candidate) == value for candidate in candidates)
    for label in (
        "",
        " 1",
        "01",
        "00",
        "100",
        "+2",
        "−2",
        "-1",
        "2.0",
        "a",
        "an",
        "each",
        "III",
        "first",
        "1st",
        "not one",
        "one hundred",
        "anothertwo",
        "tenfold",
        "four liters",
        "two-by-two",
        "ninety -- two",
        "twenty zero",
        "a dozen",
        "one and two",
        "俩",
        "两个",
        "第九",
        "第一",
        "一对",
        "一十",
        "二〇",
        "两十",
        "负二",
        "三升",
        "十二三",
        "二百",
    ):
        assert small_count(label) is None
    assert ordered_quantities("three leaves") == ordered_quantities("三升") == ()


@pytest.mark.parametrize(
    "prefix,question,matched,other",
    [
        (
            "Back to the crane",
            "how does it rise?",
            "The crane rises on a screw.",
            "The lift rises on a screw.",
        ),
        ("关于风筝", "它如何上升？", "风筝依靠气流上升。", "吊篮依靠绳索上升。"),
    ],
)
def test_inline_topic_keeps_the_entire_original_question_and_ignores_an_unrelated_neighbor(
    prefix, question, matched, other
):
    earlier = turn("What is friction?", "Friction resists relative motion.")
    phrase = prefix + (", " if prefix.isascii() else "，") + question
    current = Message(ref="now", role="user", text=phrase)
    for reply in (matched, other):
        answers = (Message(ref="direct", role="assistant", text=reply),)
        raw = analyze_turn(current, answers)
        assert not context_reasons(current, answers, raw)
        (card,) = resolve_context(current, answers, raw, history=(earlier,)).parts
        assert card.question == card.evidence[0].quote == phrase
        assert not card.conditions and {e.ref for e in card.evidence} == {"now", "direct"}
        assert card.reviewable == (reply == matched)
        if reply == other:
            assert card.status == "uncertain"


@pytest.mark.parametrize("gap", [" ", "\n", "\n\n", " " * 9])
def test_only_the_adjacent_topic_can_be_a_user_condition(gap):
    label = "Returning to the loom."
    question = "How does it move?"
    sentence = "A different matter is settled. " + label + gap + question
    card = extract(sentence, "The loom moves with a lever.")
    assert card.question == question
    assert card.conditions == ((label,) if gap in {" ", "\n"} else ())
    assert not any("settled" in e.quote for e in card.evidence)


@pytest.mark.parametrize(
    "statement,question,reply",
    [
        ("货车装有8个箱子。", "请推导箱子的总重量。", "箱子的总重量等于每箱重量乘以箱数。"),
        (
            "A fan makes 200 turns each minute.",
            "Please show how to calculate how many turns the fan makes.",
            "Multiply the fan speed by the number of minutes.",
        ),
    ],
)
def test_a_request_for_a_calculation_method_keeps_the_current_question_boundary(
    statement, question, reply
):
    card = extract(statement + " " + question, reply)
    assert card.question == question and card.conditions == (statement,)
    assert card.answer == reply and card.status in {"ready", "reference"}


@pytest.mark.parametrize(
    "instruction",
    [
        "请计算并上传货物的总重量。",
        "请推导文件的总长度。",
        "请推导设备的平均功率并提交报告。",
        "Please show how to calculate the total cost and email the result.",
        "Please show how to calculate the size of a file.",
        "Please calculate the amount on the receipt.",
    ],
)
def test_an_instruction_to_perform_work_does_not_become_a_derivation_question(instruction):
    item = turn(instruction)
    result = analyze_turn(item.question)
    assert result.kind == "request" and not result.parts


@pytest.mark.parametrize(
    "question,working,only_result",
    [
        ("圆柱体积的公式是什么？", "圆柱体积等于底面积乘以高。", "圆柱体积为五升。"),
        ("请推导圆柱体积的公式。", "圆柱体积等于底面积乘以高。", "圆柱体积与底面积有关。"),
        (
            "请逐步推导截面面积的公式。",
            "先求截面的长和宽，再将两者相乘得到面积。",
            "截面面积等于长乘以宽。",
        ),
        (
            "What is the formula for energy?",
            "Energy is power multiplied by elapsed time.",
            "The energy is eight joules.",
        ),
        (
            "Please derive the formula for energy.",
            "Energy is power multiplied by elapsed time.",
            "The energy is stable.",
        ),
        (
            "Please derive the average pace of a runner step by step.",
            "First total the time, then divide by distance to get the average pace.",
            "The average pace is time divided by distance.",
        ),
    ],
)
def test_a_value_is_not_a_formula_and_a_formula_is_not_a_worked_process(question, working, only_result):
    ready = extract(question, working)
    assert ready.reviewable and ready.answer == working
    summary = extract(question, only_result)
    assert summary.status == "reference" and not summary.reviewable and summary.answer == only_result
    assert answer_caution(question, only_result) == "partial"
    assert not allowed_for_practice(question, only_result, ready.kind)


@pytest.mark.parametrize(
    "question,answer",
    [
        ("圆柱体积的公式是什么？", "圆锥的体积等于底面积乘以高再除以三。"),
        ("请推导圆柱体积的公式。", "圆柱体积不等于底面积乘以高。"),
        (
            "What is the formula for the area of a disc?",
            "The area of a rectangle is length times width.",
        ),
        ("What is the formula for velocity?", "Velocity is 80 km/h."),
        ("What is the formula for the rate of rotation?", "The wheel rotates four times per minute."),
        (
            "Please show how to calculate the fraction of orange slices.",
            "The orange slices are divided into bags.",
        ),
    ],
)
def test_a_measurement_a_denial_or_another_objects_formula_does_not_suffice(question, answer):
    item = extract(question, answer)
    assert item.answer == answer and not item.reviewable


@pytest.mark.parametrize(
    "method,formula,reasoning,promise,complete",
    [
        (
            "请详细推导速度和时间的关系。",
            "请详细推导时间的公式。",
            "路程等于速度乘以时间，移项可得时间公式。",
            "移项可得时间公式。",
            "路程等于速度乘以时间，移项可得时间等于路程除以速度。",
        ),
        (
            "Please derive the relationship between speed and time in detail.",
            "Please derive the formula for time in detail.",
            "Speed is distance divided by time, rearranging gives the time formula.",
            "Rearranging gives the time formula.",
            "Speed is distance divided by time, rearranging gives time as distance divided by speed.",
        ),
    ],
)
def test_a_transformation_needs_a_relation_and_cannot_promise_the_final_expression(
    method, formula, reasoning, promise, complete
):
    assert extract(method, reasoning).reviewable
    assert not extract(method, promise).reviewable
    assert not extract(formula, reasoning).reviewable
    assert extract(formula, complete).reviewable


@pytest.mark.parametrize(
    "question",
    [
        "When should I store the prints?",
        "Under what conditions should I store the prints?",
        "How can I tell when the prints are ready for storage?",
        "When the weather is cold, when should I store the prints?",
        "When the weather is cold, how can I tell when the prints are ready for storage?",
    ],
)
def test_time_can_be_the_target_of_the_question_even_after_a_setting(question):
    limit = "Only after the ink dries."
    answer = extract(question, "Store the prints in a drawer.\n" + limit + "\nExcept for proofs.")
    assert answer.answer == limit and answer.conditions == (limit,)


@pytest.mark.parametrize("word", ["什么时候", "何种情况下", "何时"])
def test_a_time_request_in_a_chinese_action_question_remains_a_time_request(word):
    limit = "仅在晾干后。"
    answer = extract(
        f"在画室作画时，{word}应该收起画框？", "把画框放入橱柜。" + limit + "金属画框除外。"
    )
    assert answer.answer == limit and answer.conditions == (limit,)


@pytest.mark.parametrize(
    "question,answer",
    [
        ("书脊是什么？", "书脊是书本装订的一侧，通常印有书名。"),
        ("什么是脚注？", "脚注是印在页面底部的说明文字。"),
        (
            "What is a byline?",
            "A byline is text that appears on the first page of an article and identifies its author.",
        ),
        ("What is a heading?", "A heading is a title printed above a section of text."),
        ("What is the first word of the poem?", "The word water is printed on the first page."),
    ],
)
def test_describing_a_position_can_define_a_concept_or_answer_a_location_question(question, answer):
    card = extract(question, answer)
    assert card.reviewable and card.answer == answer


@pytest.mark.parametrize(
    "question,note,definition",
    [
        ("什么是句号？", "后文会介绍句号。", "句号是表示一句话结束的标点符号。"),
        (
            "What is a melody?",
            "A melody is explained later.",
            "A melody is a sequence of notes perceived as a single line.",
        ),
    ],
)
def test_a_promise_to_explain_is_not_an_explanation(question, note, definition):
    original = extract(question, note)
    assert not original.reviewable and original.answer == note
    assert extract(question, note + "\n" + definition).answer == definition


@pytest.mark.parametrize(
    "question,permitted,excluded",
    [
        ("不用铆钉，如何固定布带？", "用棉线缝合布带两端。", "将铆钉压入布带中部。"),
        ("怎样在不停机的情况下记录读数？", "直接记录显示屏读数。", "停机后记录读数。"),
        ("不使用钉板，怎样整理资料？", "用文件夹整理资料。", "用钉板整理资料。"),
        (
            "How should I dry the fabric without using an iron?",
            "Hang the fabric on a line.",
            "Use an iron on the fabric.",
        ),
        (
            "How do I adjust the lamp without plugging it in?",
            "Turn the adjustment knob by hand.",
            "Plug it in before adjusting it.",
        ),
        (
            "How can I mix the clay without adding water?",
            "Add oil to soften the clay.",
            "Add water to the clay.",
        ),
    ],
)
def test_the_excluded_operation_requires_a_positive_use_of_the_same_object(
    question, permitted, excluded
):
    assert extract(question, permitted).reviewable
    rejected = extract(question, excluded)
    assert rejected.status == "uncertain" and not rejected.reviewable
    assert answer_caution(question, excluded) == "circumstance"
    assert not allowed_for_practice(question, excluded, rejected.kind)


@pytest.mark.parametrize(
    "question,answer",
    [
        ("不用电钻，如何挂起挂画？", "把电钻放进工具箱，改用挂钩。"),
        ("不用红笔，如何修改手稿？", "不要用红笔，改用铅笔圈出错字。"),
        ("师傅如何向徒弟请教手法？", "徒弟向师傅示范手法。"),
        ("How can I smooth the paper without an iron?", "Use an iron ruler to flatten the paper."),
        (
            "How can I arrange the flowers without cutting the stems?",
            "Cut the ribbon and bind the stems.",
        ),
        ("How should a pilot send a route to the navigator?", "The navigator listens to the pilot."),
        (
            "How can a doctor send a form to the clerk?",
            "The clerk receives the form from the doctor, then returns a receipt.",
        ),
    ],
)
def test_recipients_alternatives_and_storage_are_not_reversals(question, answer):
    assert extract(question, answer).reviewable
    assert answer_caution(question, answer) is None
