"""Compare occurrences without conflating a new explanation with a new setting."""

import pytest
import test_lookup
from test_lookup import AT, capture
from test_retrieval_matches import vector

from shiwen import catalog, learning, matches, projection, retrieval
from shiwen.db import val

db = test_lookup.db

RIPPLES = (
    ("为什么水面波纹逐渐变弱？", "水面波纹的机械能逐渐转化为内能。"),
    ("水面波纹为何慢慢衰减？", "水分子在往复运动时相互摩擦，波纹能量逐渐减小。"),
)
POOLS = (
    (
        "Why do tidal pools require low tide?",
        "Tidal pools require low tide because deeper water covers the rocks.",
    ),
    (
        "Why can the rocks form tidal pools only during low tide?",
        "Only at low tide can tidal pools appear because the sea level drops.",
    ),
)


def record(db, turns, *, reverse=False):
    order = list(enumerate(turns))
    ids = {}
    for index, (question, answer) in reversed(order) if reverse else order:
        ids[index] = capture(
            db,
            thread=f"lesson-{index}",
            q=question,
            a=answer,
            sent=AT - 600 + index * 60,
            confirmed=False,
        )
    earlier, later = ids[0], ids[1]
    [pair] = catalog.question(db, later)["matches"]
    assert (pair["previous_id"], pair["current_id"]) == (earlier, later)
    assert (pair["previous_question"], pair["question"]) == (turns[0][0], turns[1][0])
    assert pair["decision"] is None and "forgot" not in pair["reason"].split(",")
    assert not val(db, "SELECT count(*) FROM review_attempts")
    return pair


@pytest.mark.parametrize("turns", [RIPPLES, POOLS])
@pytest.mark.parametrize("reverse", [True, False])
def test_causal_wording_preserves_the_two_sources_and_their_limitations(db, turns, reverse):
    pair = record(db, turns, reverse=reverse)
    assert (pair["relation"], pair["reason"]) == ("related", "rephrased")
    assert pair["current_knowledge_id"] != pair["previous_knowledge_id"]
    prior = list(db.execute("SELECT id,conditions,answer,status FROM versions ORDER BY id"))
    assert len(prior) == 2 and prior[0]["conditions"] != prior[1]["conditions"]
    for side in ("previous_id", "current_id"):
        projection.match_question(db, pair[side])
        assert catalog.question(db, pair[side])["matches"] == [pair]
    assert list(db.execute("SELECT id,conditions,answer,status FROM versions ORDER BY id")) == prior
    assert not val(db, "SELECT count(*) FROM review_attempts")


@pytest.mark.parametrize(
    ("original", "question", "answer"),
    [
        (
            RIPPLES[0],
            "再深入一点，为什么水面波纹有时没有逐渐变弱？",
            "外部风力可以持续输入能量。",
        ),
        (
            POOLS[0],
            "Explain in detail why tidal pools do not form at every low tide?",
            "The rocks may lack suitable depressions.",
        ),
    ],
)
def test_asking_for_a_counterexample_keeps_the_polarity_warning(db, original, question, answer):
    pair = record(db, (original, (question, answer)))
    assert pair["relation"] == "deeper"
    assert pair["reason"].split(",") == ["deeper", "negation"]


@pytest.mark.parametrize(
    ("opening", "relation", "reason"),
    [
        ("换个说法，", "related", "rephrased"),
        ("换个场景，", "different_context", "new_context"),
        ("换个问法，换到新环境后，", "different_context", "new_context"),
    ],
)
def test_rewording_and_switching_context_are_distinct(db, opening, relation, reason):
    question, answer = RIPPLES[1]
    pair = record(db, (RIPPLES[0], (opening + question, answer)))
    assert (pair["relation"], pair["reason"]) == (relation, reason)


@pytest.mark.parametrize(
    "turns",
    [
        (
            ("为什么量筒读数发生变化？", "量筒读数在高温时发生变化，因为液体膨胀。"),
            ("量筒读数为什么改变？", "量筒读数在低温时发生变化，因为液体体积减小。"),
        ),
        (
            ("Why do bells ring in cold weather?", "Metal bells ring when struck by a clapper."),
            ("Why do bells ring in warm weather?", "Metal bells ring when struck by a clapper."),
        ),
        (
            ("Why do wax figures soften?", "Wax figures soften only if heated because the wax melts."),
            (
                "Why do wax figures lose their shape?",
                "Wax figures lose shape only if exposed to solvent because the wax dissolves.",
            ),
        ),
        (
            ("Why do wax figures soften?", "Wax melts. This applies only to outdoor displays."),
            ("Why do wax figures change shape?", "Wax melts. This applies only to indoor displays."),
        ),
        (
            ("Why does a cable adapter require plugs?", "It requires brass plugs because brass bends."),
            (
                "Why are plugs needed for a cable adapter?",
                "It requires steel plugs because steel resists wear.",
            ),
        ),
    ],
)
def test_explicit_setting_or_answer_restrictions_remain_visible(db, turns):
    pair = record(db, turns)
    assert pair["relation"] in {"different_context", "needs_review"}
    assert "conditions" in pair["reason"].split(",")


def test_an_explicit_new_version_wins_over_depth_and_missing_context(db):
    turns = (
        ("Why do ink levels change in version 4?", "The counter requires a reset."),
        ("Explain in detail why ink levels do not change in version 5?", "The counter is fixed."),
    )
    pair = record(db, turns)
    assert pair["relation"] == "different_context"
    assert {"version", "deeper", "negation"} <= set(pair["reason"].split(","))


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("为什么人们会忘记梦境？", "醒来后没有回忆梦境，相关线索会逐渐减弱。"),
        ("Why are childhood dreams forgotten?", "Memory traces fade over time."),
    ],
)
def test_a_discussion_of_forgetting_is_not_a_personal_report(db, question, answer):
    pair = record(db, [(question, answer)] * 2)
    assert (pair["relation"], pair["reason"]) == ("same", "same")


@pytest.mark.parametrize(
    ("first", "next_question"),
    [
        ("How did farms store grain in 1850?", "How did farms store grain in 1950?"),
        ("How do I trace a curve with a compass?", "How do I trace a curve with a stencil?"),
        ("How does water reach homes in Athens?", "How does water reach homes in Lisbon?"),
        ("夏季如何存放干果？", "冬季如何存放干果？"),
        ("在平原，桥墩怎么选址？", "在山地，桥墩怎么选址？"),
        ("使用炭笔怎么画阴影？", "使用粉笔怎么画阴影？"),
    ],
)
def test_replacing_a_setting_in_an_unchanged_question_is_a_comparison(db, first, next_question):
    pair = record(db, ((first, "No answer available."), (next_question, "No answer available.")))
    assert pair["relation"] == "different_context"
    assert "conditions" in pair["reason"].split(",")


@pytest.mark.parametrize(
    ("turns", "expected"),
    [
        (
            (
                ("什么是蒸腾作用？", "蒸腾作用是水分从叶面散失的过程。"),
                ("蒸腾作用如何影响叶片温度？", "水分在叶面蒸发时带走热量。"),
            ),
            "deeper",
        ),
        (
            (
                ("What is a sandbar?", "A sandbar is a submerged ridge of sediment."),
                (
                    "How does a sandbar form?",
                    "Sand settles when currents slow down. Repeated deposition forms a sandbar.",
                ),
            ),
            "deeper",
        ),
        (
            (
                ("Why do seeds float?", "Trapped air can make seeds buoyant."),
                (
                    "What happens to seeds if they absorb water?",
                    "Water may increase the density of seeds.",
                ),
            ),
            "deeper",
        ),
        (
            (
                ("How does a steam turbine work?", "Steam drives a rotor."),
                ("How do steam turbines work?", "Steam drives a rotor."),
            ),
            "related",
        ),
    ],
)
def test_a_new_predicate_or_a_change_of_inflection(db, turns, expected):
    pair = record(db, turns, reverse=True)
    assert pair["relation"] == expected
    assert pair["reason"] == ("deeper" if expected == "deeper" else "rephrased")


@pytest.mark.parametrize(
    ("first", "next_question"),
    [
        ("Why do people forget dates?", "I wonder why people forgot those dates?"),
        ("为什么人会忘记词义？", "我想知道为什么人会忘记词义？"),
        ("Why do divers explore warm water?", "Why do divers explore deeper water?"),
        ("Why do foxes chase rabbits?", "Why do rabbits chase foxes?"),
        ("How do forests change in winter?", "How do forests change during winter?"),
    ],
)
def test_word_overlap_does_not_prove_identity_or_a_personal_intent(db, first, next_question):
    pair = record(db, ((first, "No answer available."), (next_question, "No answer available.")))
    assert pair["relation"] in {"needs_review", "related"}
    assert "deeper" not in pair["reason"].split(",")


@pytest.mark.parametrize(
    ("first", "later"),
    [
        ("Why do cats chase birds?", "Explain in detail why birds chase cats?"),
        ("How do trains travel from Rome to Milan?", "How do trains travel from Milan to Rome?"),
        ("为什么气温会影响风速？", "请详细解释为什么风速会影响气温？"),
        ("怎么从松林骑车到湖边？", "怎么从湖边骑车到松林？"),
    ],
)
def test_reversing_the_participants_or_direction_requires_review(db, first, later):
    pair = record(db, ((first, "No data."), (later, "No data.")))
    assert (pair["relation"], pair["reason"]) == ("needs_review", "needs_review")


@pytest.mark.parametrize(
    ("first", "later"),
    [
        ("Could you please show me how to build a shelter?", "Could you please show me how to sew?"),
        ("What is the best way to prepare a speech?", "What is the best way to prepare a meal?"),
        ("麻烦你告诉我为何柳树开花？", "麻烦你告诉我为何大雁迁徙？"),
        (
            "How do I copy a diagram without changing the caption?",
            "How can I keep the caption intact when copying a poster?",
        ),
    ],
)
def test_an_opening_or_an_action_without_a_shared_object_is_not_enough(db, first, later):
    for index, question in enumerate((first, later)):
        capture(db, thread=str(index), q=question, a="No data.", confirmed=False, sent=AT - 600 + index)
    assert val(db, "SELECT count(*) FROM messages WHERE role='user' AND kind='question'") == 2
    assert not val(db, "SELECT count(*) FROM matches")


@pytest.mark.parametrize(
    ("later", "aligned"),
    [
        ("How can I keep the caption intact when copying a diagram in a notebook?", True),
        ("How can I keep the label intact when copying a diagram in a notebook?", False),
        ("How can I keep the caption intact when copying a poster in a notebook?", False),
        ("How can I keep the caption intact when editing a diagram in a notebook?", False),
        ("How can I not keep the caption intact when copying a diagram in a notebook?", False),
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_preserving_the_same_object_requires_a_matching_task(db, later, aligned, reverse):
    prompts = ["How do I copy a diagram in a notebook without changing the caption?", later]
    if reverse:
        prompts.reverse()
    pair = record(db, [(q, "No data.") for q in prompts])
    if aligned:
        assert (pair["relation"], pair["reason"]) == ("related", "rephrased")
    else:
        assert pair["relation"] == "needs_review"
        assert "negation" in pair["reason"]


@pytest.mark.parametrize(
    ("first", "later"),
    [
        (
            "Under a clear sky, why does the road cool after sunset?",
            "Under a cloudy sky, why can the road cool after sunset?",
        ),
        ("在玻璃上，怎么画出一条直线？", "在木板上，怎样画出一条直线？"),
        ("陶土经过自然风干后，重量怎么测量？", "陶土经过高温烧制后，重量怎么测量？"),
    ],
)
def test_context_can_change_along_with_the_main_clauses_wording(db, first, later):
    pair = record(db, ((first, "No data."), (later, "No data.")))
    assert pair["relation"] == "different_context"
    assert "conditions" in pair["reason"]


@pytest.mark.parametrize("decision", ["scenario", "wrong", "mute", "confirm", "deeper"])
def test_rematching_keeps_owner_decisions_until_undo(db, decision):
    pair = record(db, POOLS)
    db.execute("UPDATE matches SET decision=?,decided_at=? WHERE id=?", (decision, AT, pair["id"]))
    matches.after_feedback(db, pair, decision)
    for side in ("current_id", "previous_id"):
        projection.match_question(db, pair[side])
    [kept] = catalog.question(db, pair["current_id"])["matches"]
    assert (kept["id"], kept["decision"]) == (pair["id"], decision)
    db.execute("UPDATE matches SET decision=NULL,decided_at=NULL WHERE id=?", (pair["id"],))
    matches.after_feedback(db, kept, None)
    assert catalog.question(db, pair["current_id"])["matches"] == [pair]
    assert not val(db, "SELECT count(*) FROM review_attempts")


@pytest.mark.parametrize(
    ("first", "later"),
    [
        (
            "A stone arch spans a small river. How tall is the arch?",
            "A stone arch spans a small river. Why does the arch stay upright?",
        ),
        (
            "桌上放着一个正在加热的蓝色茶壶。沸点是多少？",
            "桌上放着一个正在加热的蓝色茶壶。为什么壶盖会跳动？",
        ),
        (
            "During a rehearsal in a large concert hall, why do the strings drift out of tune?",
            "During a rehearsal in a large concert hall, how many rows of seats are there?",
        ),
    ],
)
@pytest.mark.parametrize("reverse", [True, False])
def test_shared_setup_remains_searchable_without_indicating_another_ask(db, first, later, reverse):
    turns = list(enumerate((first, later)))
    ids = {}
    for index, question in reversed(turns) if reverse else turns:
        ids[index] = capture(
            db, thread=str(index), q=question, a="No data.", confirmed=False, sent=AT - 600 + index
        )
    assert catalog.question(db, ids[1])["matches"] == []
    hits = retrieval.search(
        db,
        later,
        scope_ids=["lab"],
        doc_types=["message"],
        exclude_ids=[ids[1]],
        selection=matches.delivery_selection(db, ["lab"], "message"),
    )
    assert any(hit.doc_id == ids[0] and not hit.reuse_answer and not hit.notify for hit in hits)

    db.execute("UPDATE scopes SET allow_model=1 WHERE id='lab'")
    for key in ids.values():
        vector(db, key)
    projection.match_question(db, ids[1], model="general")
    [suggestion] = catalog.question(db, ids[1])["matches"]
    assert suggestion["relation"] == "needs_review"
    assert suggestion["reason"] == "needs_review,semantic"
    db.execute("UPDATE scopes SET allow_model=0 WHERE id='lab'")
    assert catalog.question(db, ids[1])["matches"] == []
    projection.match_question(db, ids[1], model="general")
    assert not val(db, "SELECT count(*) FROM matches")
    assert not val(db, "SELECT count(*) FROM review_attempts")


@pytest.mark.parametrize(
    ("first", "later", "expected"),
    [
        (
            "The beaker contains fresh water. How fast does the ice melt?",
            "The beaker contains salt water. How fast does the ice melt?",
            "different_context",
        ),
        (
            "温室中的植物每天浇水一次。如何测量叶片面积？",
            "温室中的植物每天浇水两次。如何测量叶片面积？",
            "different_context",
        ),
        (
            "Why does the small bell ring at sunrise?",
            "Why does the small bell chime at dusk?",
            "different_context",
        ),
        (
            "A hiker moves at constant speed. How long does the trip take?",
            "A hiker moves at constant speed. Can you derive the trip duration from distance?",
            "deeper",
        ),
        (
            "一个矩形的长和宽已知。周长如何求得？",
            "一个矩形的长和宽已知。能用边长推导周长的表达式吗？",
            "deeper",
        ),
        (
            "A campfire burns in a clearing. Why does smoke rise?",
            "A campfire burns in a clearing. What causes smoke to drift upwards?",
            "needs_review",
        ),
        (
            "一列火车沿铁轨匀速行驶。如何计算剩余里程？",
            "一列火车沿铁轨匀速行驶。还剩下多少公里？",
            "needs_review",
        ),
        (
            "What do the two large knobs adjust?",
            "What are the two large knobs made of?",
            "needs_review",
        ),
    ],
)
def test_comparing_the_target_separately_from_its_premise(db, first, later, expected):
    pair = record(db, ((first, "No data."), (later, "No data.")), reverse=True)
    assert pair["relation"] == expected
    assert "rephrased" not in pair["reason"]


@pytest.mark.parametrize(
    ("first", "later", "recalled"),
    [
        (
            "If the tray contains three identical cups, how much water fits?",
            "The tray contains three identical cups. Can you derive the total water volume of the identical cups?",
            True,
        ),
        (
            "If the tray contains three identical cups, how much water fits?",
            "The tray contains five identical cups. Can you derive the total water volume of the identical cups?",
            False,
        ),
        (
            "已知池中水深三米，池底的压强如何计算？",
            "池中水深三米。能用浮力推导池中水深与压强的关系吗？",
            True,
        ),
        (
            "已知池中水深十三米，池底的压强如何计算？",
            "池中水深三米。能用浮力推导池中水深与压强的关系吗？",
            False,
        ),
        (
            (
                "The food cart travels down the road, moving at a constant speed. "
                "After the first mile, what is the travel time of the food cart?"
            ),
            (
                "The food cart travels down the road, after the first mile moving at a constant speed. "
                "Can you derive the travel time of the food cart?"
            ),
            True,
        ),
    ],
)
def test_derivation_cites_the_original_premise_without_waiving_its_warning(db, first, later, recalled):
    pair = record(db, ((first, "No data."), (later, "No data.")), reverse=True)
    assert pair["relation"] == ("deeper" if recalled else "different_context")
    assert pair["reason"] == "deeper,conditions"
    assert pair["current_knowledge_id"] != pair["previous_knowledge_id"]
    if not recalled:
        return
    db.execute(
        "UPDATE versions SET manual=1 WHERE id IN (SELECT version_id FROM parts WHERE message_id=?)",
        (pair["current_id"],),
    )
    projection.match_question(db, pair["current_id"])
    [manual] = catalog.question(db, pair["current_id"])["matches"]
    assert manual["relation"] in {"needs_review", "different_context"}
    assert "conditions" in manual["reason"]
    assert not val(db, "SELECT count(*) FROM review_attempts")


@pytest.mark.parametrize("count", ["three", "3"])
@pytest.mark.parametrize("reverse", [True, False])
def test_derivation_keeps_the_users_quoted_count_visible_when_practicing(db, count, reverse):
    given = f"The tray contains {count} identical cups."
    question = "Can you derive the total water volume of the identical cups?"
    answer = "The total water volume equals the volume per cup multiplied by the number of cups."
    pair = record(
        db,
        (
            (f"If the tray contains {count} identical cups, how much water fits?", answer),
            (f"{given} {question}", answer),
        ),
        reverse=reverse,
    )
    assert (pair["relation"], pair["reason"]) == ("deeper", "deeper,conditions")
    assert (
        val(
            db,
            """SELECT substr(r.text,e.start+1,e.end-e.start) FROM evidence e
           JOIN revisions r ON r.id=e.revision_id JOIN messages m ON m.head=r.id
           JOIN parts p ON p.version_id=e.version_id AND p.message_id=m.id
           WHERE m.id=? AND m.role='user' AND e.usage='condition'""",
            (pair["current_id"],),
        )
        == given
    )
    review = learning.practice(db, pair["current_knowledge_id"], AT)
    assert given in review["prompt"] and question in review["prompt"]
    assert answer not in review["prompt"]
    assert not val(db, "SELECT count(*) FROM review_attempts WHERE grade IS NOT NULL")


@pytest.mark.parametrize(
    ("opening", "given"),
    [
        ("twenty", "20"),
        ("12", "12.0"),
        ("12.025", "12.0250"),
    ],
)
def test_equivalent_counts_support_a_derivation_without_rewriting_the_source(db, opening, given):
    first = (
        f"The spool holds {opening} meters of copper wire. What is the resistance of the copper wire?"
    )
    later = f"The spool holds {given} meters of copper wire. Can you show the calculation for copper wire resistance?"
    pair = record(db, ((first, "No data."), (later, "No data.")))
    assert (pair["relation"], pair["reason"]) == ("deeper", "deeper,conditions")
    assert pair["current_knowledge_id"] != pair["previous_knowledge_id"]


@pytest.mark.parametrize(
    ("first", "later"),
    [
        ("容器中的水深十三米。水底压强怎么求？", "容器中的水深13米。能给出水底压强的计算公式吗？"),
        ("传送带运行三秒。传送带运送的路程如何计算？", "传送带运行3秒。能推导传送带运送的路程吗？"),
        (
            "A small motor runs for 3 seconds. How far does the motor travel?",
            "A small motor runs for 3.0 seconds. Can you derive the distance the motor travels?",
        ),
    ],
)
def test_only_the_quantity_representation_changes(db, first, later):
    pair = record(db, ((first, "No data."), (later, "No data.")))
    assert pair["relation"] == "deeper"
    assert "deeper" in pair["reason"] and "version" not in pair["reason"]


@pytest.mark.parametrize(
    ("first", "later"),
    [
        (
            "The switch is on. How fast will the rotor spin?",
            "The switch is off. What is the rotor speed?",
        ),
        (
            "The circuit is open. Will the coil heat up?",
            "The circuit is closed. Can you derive the coil temperature?",
        ),
        ("阀门开启。管道流量会怎么变化？", "阀门关闭。管道流量如何变化？"),
        ("传送带运行一秒。传送带运送的路程如何计算？", "传送带运行1000秒。能推导传送带运送的路程吗？"),
        (
            "已知传送带运行三秒，传送带移动的距离是多少？",
            "传送带运行三分钟。能推导传送带移动的距离吗？",
        ),
        (
            "The color scale reads 20. What does the color scale reading mean?",
            "The color scale reads 20%. Can you derive the color scale reading?",
        ),
        (
            "The scale reads 20 kg. How should I interpret the scale reading?",
            "The scale reads 20 g. What does the scale reading mean?",
        ),
        (
            "The reservoir holds 12 liters. How much water fills the reservoir?",
            "The reservoir holds 12.1 liters. Can you derive the reservoir capacity?",
        ),
    ],
)
def test_explicit_state_or_measurement_changes_take_precedence(db, first, later):
    pair = record(db, ((first, "No data."), (later, "No data.")), reverse=True)
    assert pair["relation"] == "different_context"
    assert "conditions" in pair["reason"]


@pytest.mark.parametrize(
    ("first", "later"), [("002", "2"), ("1e3", "1000"), ("2.0b", "2b"), ("3+4", "7"), ("1/2", "0.5")]
)
def test_an_identifier_or_expression_is_not_normalized_as_a_count(db, first, later):
    prompts = (
        (f"The panel shows {first} bars. How many bars does the panel show?", "No data."),
        (f"The panel shows {later} bars. Can you derive the panel readout in bars?", "No data."),
    )
    pair = record(db, prompts)
    assert pair["relation"] in {"different_context", "needs_review"}
    assert "rephrased" not in pair["reason"]


@pytest.mark.parametrize(
    ("earlier", "current", "same"),
    [
        (
            "The cart travels for two seconds at 4 meters per second.",
            "The cart travels for 2 seconds at 4.0 meters per second.",
            True,
        ),
        (
            "The cart travels for two seconds at 4 meters per second.",
            "The cart travels for 4 seconds at 2 meters per second.",
            False,
        ),
        (
            "The cart accelerates uniformly. The cart travels for three seconds.",
            "The cart accelerates uniformly. The cart travels for 3 seconds.",
            True,
        ),
        (
            "The cart travels for 2.5s at a constant speed.",
            "The cart travels for 2.50 s at a constant speed.",
            True,
        ),
        ("The cart goes 3 meters per second.", "The cart goes 3 kilometers per second.", False),
    ],
)
def test_givens_must_retain_their_positions_and_units(db, earlier, current, same):
    a = earlier + " How far does the cart travel?"
    b = current + " Can you derive the distance the cart travels?"
    pair = record(db, ((a, "No data."), (b, "No data.")), reverse=True)
    assert pair["relation"] == ("deeper" if same else "different_context")
    assert "conditions" in pair["reason"] or same


@pytest.mark.parametrize(
    ("first", "later"),
    [
        ("How do I sort a list of colors?", "Can you show me the steps to sort a list of colors?"),
        ("What is the formula for kinetic energy?", "Can you give the formula for kinetic energy?"),
        ("动能的公式是多少？", "能给出动能的公式吗？"),
        (
            "How do I calculate the length of the rope?",
            "Can you explain how to calculate the length of the rope?",
        ),
        (
            "How do I measure the length of a rope?",
            "Do not derive anything. How do I measure the length of a rope?",
        ),
    ],
)
def test_repeating_a_procedure_or_formula_request_does_not_prove_depth(db, first, later):
    pair = record(db, ((first, "No data."), (later, "No data.")))
    assert pair["relation"] != "deeper"
    assert "deeper" not in pair["reason"]


@pytest.mark.parametrize("shift", [-1, 1, 0.5, 1_000_000])
def test_only_the_current_verbatim_setup_immediately_before_the_question_counts(db, shift):
    intro = "The cart accelerates uniformly. "
    given = "The cart travels for 3 seconds."
    question = "Can you derive the distance the cart travels?"
    mid = capture(db, q=f"{intro}{given} {question}", a="No data.", confirmed=False)
    assert matches._read(db, mid).setup == "the cart travels for 3 seconds"
    assert (
        db.execute(
            """UPDATE evidence SET start=start+?,end=end+?
           WHERE revision_id=(SELECT head FROM messages WHERE id=?) AND usage='condition'
             AND start=? AND end=?""",
            (shift, shift, mid, len(intro), len(intro + given)),
        ).rowcount
        == 1
    )
    item = matches._read(db, mid)
    assert not item.setup
    assert item.conditions == {"conditions:" + given}
    assert not val(db, "SELECT count(*) FROM review_attempts")
