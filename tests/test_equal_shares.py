"""Reject only a contradiction in a directly attributable fixed value or equal share."""

import pytest
from test_knowledge_model_spans import proposal

from shiwen.knowledge import Message, analyze_turn, model_requests, validate_proposal
from shiwen.knowledge.distribution import assess


@pytest.mark.parametrize(
    "question,right,wrong",
    [
        ["如何把24张卡片平均分给6个小组？", "给每个小组分配4张卡片。", "给每个小组分配5张卡片。"],
        [
            "24张卡片平均分给6个小组，应该怎么分配卡片？",
            "每个小组分配到4张卡片。",
            "每个小组分配到5张卡片。",
        ],
        ["我有24张卡片。怎样把卡片平均分给6个小组？", "每个小组分到4张卡片。", "每个小组分到5张卡片。"],
        [
            "How do I divide 24 cards equally among 6 teams?",
            "Give each team four cards.",
            "Give each team five cards.",
        ],
        [
            "I have 24 cards. How can I distribute the cards equally among six teams?",
            "Give each team 4 cards.",
            "Give each team 5 cards.",
        ],
        [
            "How should I divide 2 liters of water equally among 4 cups?",
            "Pour 500 milliliters of water into each cup.",
            "Pour 500 liters of water into each cup.",
        ],
        [
            "The width of a page is fixed at 5 centimeters. How should I set the width of a page?",
            "Set the width of a page to 50 millimeters.",
            "Set the width of a page to 5 meters.",
        ],
        [
            "画布宽度固定为5厘米。怎样设置画布宽度？",
            "将画布宽度设置为50毫米。",
            "将画布宽度设置为5米。",
        ],
    ],
)
def test_direct_constraints_apply_to_both_local_and_proposed_practice(question, right, wrong):
    q = Message(ref="q", role="user", text=question)
    for text, allowed in ((right, True), (wrong, False)):
        a = Message(ref="a", role="assistant", text=text)
        (page,) = model_requests(q, (a,))
        refs = [key for key, item in page.source_map.items() if item.role == "assistant"]
        (suggested,) = validate_proposal(page, proposal(text, support=refs)).parts
        (local,) = analyze_turn(q, (a,)).parts
        for part in (local, suggested):
            assert part.reviewable is allowed
            assert part.answer == text
            for source in part.evidence:
                actual = q.text if source.ref == "q" else a.text
                assert actual[source.start : source.end] == source.quote


@pytest.mark.parametrize("size", [2, 7, 10, 31])
@pytest.mark.parametrize("pieces", [1, 5, 32, 137])
def test_check_is_invariant_to_the_scale_of_the_distribution(size, pieces):
    q = f"How do I distribute {size * pieces} buttons evenly among {size} boxes?"
    zh = f"如何把{size * pieces}枚纽扣平均分给{size}个纸盒？"
    for value in (pieces, pieces + 1):
        result = None if value == pieces else "mismatch"
        assert assess(q, f"Put {value} buttons in each box.", ()) == result
        assert assess(zh, f"每个纸盒分到{value}枚纽扣。", ()) == result


@pytest.mark.parametrize(
    "question,answer",
    [
        (
            "How do I divide twenty-four counters equally among six players?",
            "Each player gets two counters.",
        ),
        ("怎样把二十四张贴纸平均分给三个小队？", "每个小队分得四张贴纸。"),
        (
            "How can I distribute 1.5 kilograms of sugar evenly among 3 bowls?",
            "Put 50 grams of sugar in each bowl.",
        ),
        (
            "How should I divide 12 meters of rope into four equal parts?",
            "Each part has 30 centimeters of rope.",
        ),
        ("如何把6升水均分到3个水桶？", "每个水桶装入200毫升水。"),
    ],
)
def test_contradictory_share_requires_explicit_items_and_recipients(question, answer):
    assert assess(question, answer, ()) == "mismatch"


@pytest.mark.parametrize(
    "question,answer",
    [
        ("How do I divide 24 cards among 6 teams?", "Give each team 5 cards."),
        ("How do I divide 24 equal cards among 6 teams?", "Give each team 5 equal cards."),
        ("How do I divide 24 cards evenly among 6 teams?", "Give each team 5 tokens."),
        ("How do I divide 24 cards evenly among 6 teams?", "Give each player 5 cards."),
        (
            "How do I divide 24 cards evenly among 6 teams?",
            "Give each team 5 cards and collect one back.",
        ),
        (
            "How do I divide 7 meters of rope equally among 3 teams?",
            "Give each team about 2.3 meters of rope.",
        ),
        ("How do I distribute 24 cards equally among 6 teams?", "Do not give each team five cards."),
        ("How do I split 24-30 cards equally among 6 teams?", "Give each team 5 cards."),
        (
            "How do I divide 1.5 kilograms of sugar equally among 3 bowls?",
            "Put 500 grams of sugar in each bowl.",
        ),
        ("如何把24枚纽扣平均分给6个小组？", "每个小组先分到5枚纽扣。"),
        ("如何把24枚纽扣平均分给6个小组？", "每个小组分到5张卡片。"),
        ("怎样把剩下的24张卡片平均分给6个小组？", "每个小组分到5张卡片。"),
        ("怎样把24张卡片平均分给6个小组？", "每个家庭分到5张卡片。"),
    ],
)
def test_distinct_roles_uncertain_values_and_multistep_answers_do_not_establish_mismatch(
    question, answer
):
    assert assess(question, answer, ()) is None


@pytest.mark.parametrize(
    "answer,result",
    [
        ("Set the margin to 30 millimeters.", "setting"),
        ("Set the margin to 0.03 meters.", "setting"),
        ("Set the margin to 3 meters.", "mismatch"),
        ("Set the margin to 3 seconds.", "mismatch"),
        ("Set the line length to 3 meters.", None),
        ("The margin is 3 meters long.", None),
    ],
)
def test_same_setting_in_comparable_units_only(answer, result):
    assert (
        assess("How do I set the margin?", answer, ("The margin is fixed at 3 centimeters.",)) == result
    )
