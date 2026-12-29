"""Evidence required before offering or resolving a study prompt."""

import pytest

from shiwen.knowledge import Message, WikiEntry, analyze_turn, build_wiki


def note(question, answer, key="a"):
    prompt = Message(ref=f"{key}-u", role="user", text=question)
    reply = Message(ref=f"{key}-a", role="assistant", text=answer)
    [card] = analyze_turn(prompt, [reply]).parts
    for ref in card.evidence:
        source = prompt if ref.role == "user" else reply
        assert ref.quote == source.text[ref.start : ref.end]
    return WikiEntry(knowledge_id=key, version_id=f"{key}-v", candidate=card)


@pytest.mark.parametrize(
    "instruction,term",
    [
        ("先了解转调这一概念。", "转调"),
        ("指法的选择离不开对八度的认识。", "八度"),
        ("听第一小节之前，先搞清楚调式。", "调式"),
        ("前置概念是音级。", "音级"),
        ("理解和声的前提是懂得音程。", "音程"),
        ("看下半页，节拍这个概念得先弄清楚。", "节拍"),
        ("练习之前，你可以先把休止符的含义弄明白。", "休止符"),
        ("读懂这句的基础，是了解节奏型。", "节奏型"),
        ("This assumes prior knowledge of voicing.", "voicing"),
        ("You need to understand the idea of anacrusis.", "anacrusis"),
        ("First, make sure you know about voice leading.", "voice leading"),
        ("Before playing the passage, learn about articulation.", "articulation"),
        ("An understanding of overtones is necessary.", "overtones"),
        ("Relative pitch is a prerequisite for studying harmony.", "Relative pitch"),
        ("Prerequisite concept: contrary motion.", "contrary motion"),
        ("This text presumes you are familiar with phrasing.", "phrasing"),
        ("Before starting the lesson, study tonic accents.", "tonic accents"),
    ],
)
def test_educational_cues_extract_an_intact_proven_phrase(instruction, term):
    answer = instruction + ("按顺序弹每个音。" if "。" in instruction else " Play each note in order.")
    entry = note("How should I rehearse the new part?", answer)
    (gap,) = build_wiki([entry], locale="en").gaps
    assert gap.knowledge_id == entry.knowledge_id
    assert gap.target == term and term in gap.title
    assert any(ref.role == "assistant" and term in ref.quote for ref in entry.candidate.evidence)
    (zh,) = build_wiki([entry], locale="zh-CN").gaps
    assert zh.target == term and zh.id == gap.id and zh.reason != gap.reason
    assert not build_wiki([entry.model_copy(update={"status": "invalid"})]).gaps


@pytest.mark.parametrize(
    "claim",
    [
        "并非要先理解连奏。",
        "“先了解音色”是误解。",
        "我收回“必须先理解音色”的说法。",
        "以为必须先学习调式是错误的。",
        "The claim that you need to first understand notation is false.",
        "It is a misconception that you must first understand rhythm.",
        "You don't need to understand tempo first.",
        "You already understand scales.",
        "First understand pitch, which is optional.",
        "Does everyone need to first understand pitch?",
        "You must first understand meter, but that is a myth.",
        "In other classes you must first learn about meter.",
        "另一门课要求先理解调式。",
        "不需要先把渐慢的含义弄清。",
        "Before adjusting the strings, study the chart.",
    ],
)
def test_denials_attribution_and_questions_do_not_assign_lessons(claim):
    entry = note("What helps me play a short tune?", claim + " Play one note at a time.")
    assert not build_wiki([entry]).gaps


@pytest.mark.parametrize(
    "limit",
    [
        "The prerequisite is a threaded needle.",
        "A prerequisite for sewing is enough light.",
        "Prerequisite: sharp scissors.",
        "先要搞清楚布料是否干燥。",
        "你需要先知道现在的尺寸。",
    ],
)
def test_ordinary_materials_and_states_remain_conditions(limit):
    entry = note("How should I make this seam?", limit + " Align the edges.")
    assert limit in entry.candidate.conditions
    assert not build_wiki([entry]).gaps


def test_a_plain_requirement_label_depends_on_the_learning_context():
    answer = "Prerequisite: thread tension. Align the strands."
    concept = note("How can I understand the weave?", answer)
    operation = note("How do I set up a loom?", answer)
    assert concept.candidate.conditions == operation.candidate.conditions
    assert [gap.target for gap in build_wiki([concept]).gaps] == ["thread tension"]
    assert not build_wiki([operation]).gaps


def test_direct_reply_can_waive_a_requirement_from_elsewhere():
    question = "Do I need to know counterpoint?"
    answer = "No. Students in the advanced class must understand counterpoint."
    entry = note(question, answer)
    assert entry.candidate.answer == "No."
    assert entry.candidate.conditions
    assert not build_wiki([entry]).gaps


def test_a_quoted_word_or_a_pointer_to_material_is_not_an_explanation():
    source = note("How do I arrange this line?", "First understand kerning.")
    catalog = note("Where does “kerning” appear in the book?", "Look near the back.", "b")
    pointer = note("What is kerning?", "Please consult the glossary.", "c")
    assert not build_wiki([source, catalog, pointer]).relations
    assert build_wiki([source, catalog, pointer]).gaps == build_wiki([source]).gaps
    explained = note("What does “kerning” mean?", "It adjusts the spacing between letters.", "d")
    assert not build_wiki([source, explained]).gaps
    inline = note("Where is “kerning” used?", "Kerning is an adjustment between two glyphs.", "e")
    assert not build_wiki([source, inline]).gaps


def test_referencing_a_page_number_does_not_create_a_chinese_prerequisite_link():
    source = note("怎样安排一行字？", "先理解字距。")
    catalog = note("在哪一页能找到“字距”？", "可以翻到第五页。", "b")
    pointer = note("什么是字距？", "请参见印刷词典。", "c")
    assert build_wiki([source, catalog, pointer]).gaps == build_wiki([source]).gaps
    explanation = note("什么是“字距”？", "相邻两个字形之间的距离。", "d")
    assert not build_wiki([source, catalog, pointer, explanation]).gaps


@pytest.mark.parametrize(
    "body",
    [
        "先理解衬线，也就是字形笔画末端的装饰。按字形区分。",
        "所谓衬线，是指笔画末端的装饰。需要先理解衬线。按字形区分。",
        "First understand a serif. A serif is a stroke at the end of a letterform.",
        "First understand serif, which means a short finishing stroke.",
        "Begin by learning about kerning. By kerning I mean space adjustment between glyphs.",
        "The ligature connects multiple letters. First understand the concept of ligature.",
    ],
)
def test_supported_inline_definitions_prevent_an_extra_prompt(body):
    entry = note("How can I distinguish these two typefaces?", body)
    assert not build_wiki([entry]).gaps


def test_training_progress_needs_evidence_for_each_term():
    request = note(
        "How should I arrange a page of text?",
        "First understand tracking. Then you need to understand leading. Align the text.",
    )
    future = note("What is tracking?", "We will explain tracking later.", "b")
    definition = note("What is leading?", "Leading is the vertical space between lines.", "c")
    unresolved = build_wiki([request, future])
    assert {gap.target for gap in unresolved.gaps} == {"tracking", "leading"}
    narrowed = build_wiki([request, future, definition])
    assert [gap.target for gap in narrowed.gaps] == ["tracking"]
    assert [(link.from_id, link.to_id, link.kind) for link in narrowed.relations] == [
        ("a", "c", "prerequisite")
    ]
    withdrawn = definition.model_copy(update={"status": "conflict"})
    assert build_wiki([request, future, withdrawn]).gaps == unresolved.gaps


@pytest.mark.parametrize(
    "question,body,topic",
    [
        ("一幕光影如何折射角色的情感？", "灯光暗示主人公的心境。", "optics"),
        ("How does the light refract the character's emotions?", "This is a metaphor.", "optics"),
        ("Why is an index printed for this database?", "It lists the sections by page.", "indexes"),
    ],
)
def test_a_model_topic_with_figurative_or_ambiguous_evidence_is_insufficient(question, body, topic):
    entry = note(question, body)
    proposed = entry.candidate.model_copy(update={"origin": "model", "topic": topic})
    assert not build_wiki([entry.model_copy(update={"candidate": proposed})]).gaps


@pytest.mark.parametrize(
    "question,definition",
    [
        ("What is Line Spacing?", "Line spacing is the distance between adjacent baselines."),
        ("What is Line spacing?", "It describes the distance between adjacent baselines."),
        ("What is the concept of line spacing?", "It refers to the distance between baselines."),
        ("Which dimensions are used?", "Line spacing means the distance between adjacent baselines."),
        ("What are these annotations?", "Line spacing refers to the distance between baselines."),
    ],
)
def test_a_new_definition_resolves_a_prompt_across_sessions(question, definition):
    source = note("How do I set up a printed page?", "First understand line spacing.")
    explanation = note(question, definition, "b")
    (initial,) = build_wiki([source]).gaps
    assert initial.target == "line spacing"
    updated = build_wiki([source, explanation])
    assert not updated.gaps
    (link,) = updated.relations
    assert (link.from_id, link.to_id, link.kind) == ("a", "b", "prerequisite")
    assert build_wiki([source, explanation.model_copy(update={"status": "conflict"})]).gaps == (
        initial,
    )


@pytest.mark.parametrize(
    "question,definition",
    [
        ("什么叫作行距？", "相邻两行文字的基线之间的距离。"),
        ("什么叫做“行距”？", "上下两行文字基线之间的距离。"),
        ("行距这个概念是什么？", "相邻两行文字的基线之间的距离。"),
        ("行距的定义是什么？", "相邻两行文字的基线之间的距离。"),
        ("两行之间的标线有什么用？", "行距是指相邻两行文字基线之间的距离。"),
        ("看哪一个数值？", "这里的行距是两行文字的基线之间的距离。"),
    ],
)
def test_a_different_question_can_supply_the_definition(question, definition):
    source = note("怎样排列文字？", "先理解行距。")
    explanation = note(question, definition, "b")
    result = build_wiki([source, explanation])
    assert not result.gaps
    assert [(edge.from_id, edge.to_id) for edge in result.relations] == [("a", "b")]


@pytest.mark.parametrize(
    "target,other",
    [("mW", "MW"), ("pH", "ph"), ("Hz", "hz"), ("mAh", "mah"), ("LED", "led"), ("Pa", "pa")],
)
def test_unit_and_identifier_case_is_significant(target, other):
    source = note("How do I read the chart?", f"First understand {target}.")
    different = note(f"What is {other}?", f"{other} denotes a label on this chart.", "b")
    assert [prompt.target for prompt in build_wiki([source, different]).gaps] == [target]


@pytest.mark.parametrize(
    "question,reply",
    [
        ("什么叫作行距？", "稍后再讲行距。"),
        ("行距这个概念是什么？", "请参见排版手册。"),
        ("行距如何在书上定位？", "请翻到第八章。"),
        ("怎么查字典？", "行距是本章的一个术语。"),
        ("行距为什么被标黄？", "这是本节的一个提示。"),
    ],
)
def test_a_mention_does_not_close_a_prompt(question, reply):
    source = note("如何排一段文字？", "先理解行距。")
    mention = note(question, reply, "b")
    assert [g.target for g in build_wiki([source, mention]).gaps] == ["行距"]


@pytest.mark.parametrize(
    "reply",
    [
        "Is it the space between letters?",
        "I can’t provide a definition right now.",
        "Kerning is the title of the next lesson.",
        "Kerning is an entry on the last page of the glossary.",
        "It is a word on the last page.",
        "Kerning is not defined in this course.",
        "We will explain it in class.",
        "It appears on page 24 of the textbook.",
        "I do not know the answer.",
    ],
)
def test_pointers_deferrals_and_questions_do_not_answer_a_definition_request(reply):
    request = note("How do I arrange a line?", "First understand kerning.")
    other = note("What is kerning?", reply, "b")
    original = build_wiki([request])
    assert original.gaps
    after = build_wiki([request, other])
    assert original.gaps == after.gaps
    assert not after.relations


@pytest.mark.parametrize(
    "question,reply",
    [
        ("What is LINE SPACING?", "It is the distance between adjacent baselines."),
        ("什么是行距（line spacing）？", "相邻两行文字基线之间的距离。"),
        ("Could you explain line spacing (行距)?", "The distance between adjacent baselines."),
        ("如何排版？", "行距（line spacing）指的是两行文字基线之间的距离。"),
    ],
)
def test_only_the_named_definition_is_covered(question, reply):
    request = note(
        "How do I set up a page?",
        "First understand line spacing. Then learn the grid. First understand kerning.",
    )
    explanation = note(question, reply, "b")
    assert {g.target for g in build_wiki([request]).gaps} == {"line spacing", "kerning"}
    updated = build_wiki([request, explanation])
    assert [g.target for g in updated.gaps] == ["kerning"]
    assert [(edge.from_id, edge.to_id) for edge in updated.relations] == [("a", "b")]
    chinese = note("怎样排版？", "先理解行距。", "c")
    assert bool(build_wiki([chinese, explanation]).gaps) == ("行距" not in question + reply)


@pytest.mark.parametrize(
    "subject, label",
    [
        ("Test Suite", "test suite"),
        ("TEST SUITE", "test suite"),
        ("Hello-World", "hello-world"),
        ("read XML", "read XML"),
        ("MathML", "MathML"),
        ("mA", "mA"),
        ("US", "US"),
        ("AB CD", "AB CD"),
    ],
)
def test_display_case_normalization_preserves_units_and_code(subject, label):
    from shiwen.knowledge.concepts import study_key

    assert study_key(subject) == label


def held(question, answer, key="b"):
    from shiwen.knowledge import resolve_context

    q = Message(ref=f"{key}-u", role="user", text=question)
    a = Message(ref=f"{key}-a", role="assistant", text=answer)
    [card] = resolve_context(q, [a], analyze_turn(q, [a])).parts
    assert card.status == "uncertain" and not card.reviewable
    return WikiEntry(knowledge_id=key, version_id=f"{key}-v", candidate=card, status="review")


@pytest.mark.parametrize(
    "reply",
    [
        "它是两个相邻字形的距离吗？",
        "它是第八章第一页的标题。",
        "它是手册里提到的一个术语。",
        "它是另一个章节的名称。",
        "它是目录中的词条。",
        "它是一种字间距离吗。",
    ],
)
def test_a_held_non_answer_never_suppresses_a_prompt(reply):
    request = note("如何排列一段文字？", "先理解字距。")
    other = held("什么是字距？", reply)
    assert [gap.target for gap in build_wiki([request, other]).gaps] == ["字距"]
    assert not build_wiki([request, other]).relations


def test_a_held_reply_can_inform_a_suggestion_but_never_replace_an_accepted_source():
    request = note("如何排列一段文字？", "先理解行距。")
    other = held("什么是行距？", "它是相邻两行文字基线之间的距离。").model_copy(
        update={"updated_at": 10}
    )
    explanation = note("行距的定义是什么？", "两行文字的基线之间的距离。", "c")
    initial = build_wiki([request, other])
    assert not initial.gaps and not initial.relations
    assert all(other.candidate.answer not in topic.summary for topic in initial.topics)
    for stamp in [1, 20]:
        view = build_wiki([request, explanation.model_copy(update={"updated_at": stamp}), other])
        assert not view.gaps
        assert [(link.from_id, link.to_id) for link in view.relations] == [("a", "c")]
    for restricted in (
        other.model_copy(update={"status": "conflict"}),
        other.model_copy(update={"manual": True}),
        other.model_copy(update={"candidate": other.candidate.model_copy(update={"scope": "remote"})}),
    ):
        assert [g.target for g in build_wiki([request, restricted]).gaps] == ["行距"]


def test_a_context_hold_can_contain_separate_prerequisites_but_no_claim_or_relation():
    request = held(
        "Why does this curved surface bend light?",
        "The path changes. First understand diffraction. First understand dispersion.",
        "a",
    )
    explanation = note("What is dispersion?", "A change in wave velocity with frequency.", "b")
    assert {g.target for g in build_wiki([request]).gaps} == {"diffraction", "dispersion"}
    updated = build_wiki([request, explanation])
    assert [g.target for g in updated.gaps] == ["diffraction"]
    assert not updated.relations
    assert all(request.candidate.answer not in t.summary for t in updated.topics)


@pytest.mark.parametrize(
    "question",
    [
        "How does this compare to the previous one?",
        "How does this work?",
        "What does this mean?",
        "Why does this approach help?",
        "How does this relate to last time?",
        "How does this differ from the other example?",
    ],
)
def test_unresolved_subjects_are_not_requests_for_prerequisites(question):
    entry = held(question, "First understand torque.")
    assert not build_wiki([entry]).gaps


@pytest.mark.parametrize(
    "answer",
    [
        "First understand torque. That is a misconception.",
        "First understand torque. That is wrong. The field rotates.",
        "The field rotates. First understand torque. That is a myth.",
        "First understand torque. It is optional.",
        "先理解力矩。这是一个误区。观察转轴即可。",
    ],
)
def test_a_following_withdrawal_can_cancel_a_learning_instruction(answer):
    request = note("How does a motor work?", answer)
    assert not build_wiki([request]).gaps
    held_request = held("How does this motor work?", answer)
    assert not build_wiki([held_request]).gaps


def test_book_index_cannot_answer_a_question_about_database_lookup():
    request = note("如何优化数据库查询？", "先理解索引。使用索引可以加快查找。")
    for other in (
        held("什么是索引？", "它是工具书末尾的词条与页码对照表。"),
        note("什么是索引？", "索引是工具书末尾的词条与页码对照表。", "b"),
    ):
        with_book = build_wiki([request, other])
        assert "索引" in {g.target for g in with_book.gaps}
        assert not any(edge.kind == "prerequisite" for edge in with_book.relations)
    actual = note("什么是数据库中的索引？", "索引是辅助查找数据行的一种数据结构。", "c")
    assert "索引" not in {g.target for g in build_wiki([request, actual]).gaps}


def test_a_field_specific_explanation_needs_independent_context_in_the_first_answer():
    request = note(
        "Why is a binary tree useful?", "First understand a node. The data structure groups items."
    )
    branches = note("What is a node in a plant?", "A node is where leaves attach to the stem.", "b")
    trees = note(
        "What is a node in a binary tree?",
        "A node is a unit of a tree that can have two children.",
        "c",
    )
    initial = build_wiki([request])
    assert [g.target for g in initial.gaps] == ["node"]
    assert build_wiki([request, branches]).gaps == initial.gaps
    resolved = build_wiki([request, trees, branches.model_copy(update={"updated_at": 2})])
    assert not resolved.gaps
    assert [(edge.from_id, edge.to_id) for edge in resolved.relations] == [("a", "c")]


@pytest.mark.parametrize(
    "requested,reply",
    [
        ("What is tracking?", "A baseline is a reference for aligning glyphs."),
        ("What is tracking?", "Contrast is the difference between light and dark tones."),
        ("What is tracking?", "The spelling is correct."),
        ("What is tracking?", "The heading is printed in bold."),
        ("什么是 tracking？", "行距是两行字的基线之间的距离。"),
        ("什么是 tracking？", "今天我们讲第八章。"),
        ("What is tracking?", "The main problem is the alignment of the page."),
    ],
)
def test_a_definition_requires_a_response_about_the_requested_concept(requested, reply):
    origin = note("How do I set text?", "First understand tracking.")
    other = note(requested, reply, "b")
    assert [p.target for p in build_wiki([origin, other]).gaps] == ["tracking"]


def test_a_qualified_question_alone_cannot_overrule_an_explicitly_different_answer():
    source = note("How can I read the map?", "First understand scale.")
    incompatible = note("What is a scale on a map?", "A scale is a series of musical notes.", "b")
    assert [p.target for p in build_wiki([source, incompatible]).gaps] == ["scale"]
    correct = note(
        "In cartography, what is scale?", "The ratio of length on a map to actual length.", "c"
    )
    assert not build_wiki([source, incompatible, correct]).gaps


def test_a_following_withdrawal_is_local_to_its_own_learning_instruction():
    source = note(
        "How does a rotor work?",
        "First understand rotation. First understand torque. That is a misconception.",
    )
    assert [g.target for g in build_wiki([source]).gaps] == ["rotation"]


@pytest.mark.parametrize("reply", ["它是上一次读书时查过的词。", "它是上一节才提到的概念。"])
def test_a_reading_reference_does_not_define_a_term(reply):
    source = note("怎么排版？", "先理解字间距。")
    pointer = held("什么是字间距？", reply)
    assert [g.target for g in build_wiki([source, pointer]).gaps] == ["字间距"]


@pytest.mark.parametrize("term", ["中位数", "中间件", "中心距", "集中力", "里程表", "算术中项"])
def test_field_delimiters_inside_a_word_are_part_of_the_term(term):
    from shiwen.knowledge.study import definition_context

    assert definition_context(f"什么是{term}？") == (f"什么是{term}", None)


def test_a_definition_with_a_midword_location_character_closes_a_matching_prompt():
    request = note("如何比较两批数据？", "先理解中位数。比较排序后的位置。")
    explained = note("什么是中位数？", "中位数是有序序列中位于中央的数值。", "b")
    assert [g.target for g in build_wiki([request]).gaps] == ["中位数"]
    assert not build_wiki([request, explained]).gaps


@pytest.mark.parametrize(
    "detail",
    ["它是书里列出的一个词。", "它是相邻两行文字的基线之间的距离。", "它是每两组对象之间的固定间隔。"],
)
def test_a_held_generic_or_unrelated_definition_needs_a_setting_for_a_specific_request(detail):
    request = note("如何安排花园中的植株？", "先理解行距。这样能方便浇水。")
    reply = held("什么是行距？", detail)
    assert [g.target for g in build_wiki([request, reply]).gaps] == ["行距"]


def test_a_held_explanation_with_a_matching_setting_can_retire_a_prompt_only():
    request = note("如何安排菜园里的植株？", "先理解行距。这样能方便浇水。")
    reply = held("什么是行距？", "它是种植时相邻两行植株之间的距离。")
    assert [g.target for g in build_wiki([request]).gaps] == ["行距"]
    result = build_wiki([request, reply])
    assert not result.gaps and not result.relations


@pytest.mark.parametrize(
    "phrase,head,article",
    [
        (
            "change in velocity",
            "change",
            "Change in velocity is the difference between final and initial velocity.",
        ),
        ("force on a lever", "force", "Force on a lever is applied to a point along its arm."),
        ("writing for children", "writing", "Writing for children is intended for a young audience."),
        (
            "index in a database",
            "index",
            "An index in a database is a structure for finding stored records.",
        ),
    ],
)
def test_a_preposition_inside_a_study_term_does_not_erase_the_complete_phrase(phrase, head, article):
    source = note("How should I read the diagram?", f"First understand {phrase}. Compare the diagrams.")
    generic = note("How should I read the diagram?", f"First understand {head}. Compare the diagrams.")
    explanation = note(f"What is {phrase}?", article, "b")
    assert [gap.target for gap in build_wiki([source]).gaps] == [phrase]
    assert not build_wiki([source, explanation]).gaps
    assert [gap.target for gap in build_wiki([generic, explanation]).gaps] == [head]


def test_a_held_partial_match_does_not_override_the_rest_of_the_context():
    origin = note(
        "如何优化图书馆书籍数据库里的 SQL 查询计划？", "先理解索引。查询计划可以因此减少扫描的数据行。"
    )
    reply = held("什么是索引？", "它是列在书末的词条及其页码。")
    assert "索引" in {gap.target for gap in build_wiki([origin, reply]).gaps}


def test_a_space_before_the_chinese_predicate_is_not_part_of_the_english_term():
    origin = note("How can I hear a melody clearly?", "First understand harmony.")
    other = note("音乐里 harmony 是什么？", "harmony 指的是多个音组合发声形成的效果。", "b")
    assert not build_wiki([origin, other]).gaps
    assert len(build_wiki([origin, other]).relations) == 1


@pytest.mark.parametrize(
    "asked,given", [("mW", "MW"), ("mA", "MA"), ("pH", "PH"), ("Hz", "hz"), ("LED", "led")]
)
def test_inconsistent_unit_spelling_inside_a_single_answer_is_not_corroboration(asked, given):
    disputed = note(f"What is {asked}?", f"{given} is a label for a measured quantity.", "b")
    for key in (asked, given):
        source = note("How do I understand the chart?", f"First understand {key}.")
        assert [g.target for g in build_wiki([source, disputed]).gaps] == [key]


def test_unsupported_qualifier_does_not_skip_the_answer_subject_check():
    request = note("How do I read a chart?", "First understand change in velocity.")
    reply = note("What is change in velocity?", "Distance is the path length traveled.", "b")
    assert [g.target for g in build_wiki([request, reply]).gaps] == ["change in velocity"]


def test_two_explicit_fields_must_agree_even_when_both_use_the_same_term():
    source = note(
        "In textile conservation, why should I adjust the tension?",
        "First understand sizing. The threads can stretch.",
    )
    other = note(
        "What is sizing in retail?",
        "Sizing is the practice of assigning labels to garment measurements.",
        "b",
    )
    proper = note(
        "What is sizing in textile conservation?",
        "Sizing is a protective coating applied to fibres.",
        "c",
    )
    assert build_wiki([source, other]).gaps == build_wiki([source]).gaps
    assert not build_wiki([source, other]).relations
    updated = build_wiki([source, other, proper])
    assert not updated.gaps
    assert [(e.from_id, e.to_id) for e in updated.relations] == [("a", "c")]


def test_an_explicit_domain_can_be_outside_the_topic_catalog():
    source = note("在陶瓷修复中，为什么要记录器物的边缘？", "先理解口沿。记录边缘的形状。")
    proper = note("在陶瓷修复中，口沿指什么？", "口沿是器物最上端的边缘。", "b")
    other = note("在方言研究中，口沿指什么？", "口沿是某些地区用来形容口头习惯的词。", "c")
    assert [g.target for g in build_wiki([source, other]).gaps] == ["口沿"]
    choice = build_wiki([source, proper, other])
    assert [e.to_id for e in choice.relations] == ["b"] and not choice.gaps


def test_an_incidental_field_cannot_replace_the_main_subject_when_a_new_definition_arrives():
    source = note(
        "如何优化书籍数据库里的 SQL 查询计划？", "先理解索引。查询计划可以因此减少扫描的数据行。"
    )
    books = note("工具书中，索引是什么？", "索引是列在书末的词条及其页码。", "b")
    record = note("数据库中，索引是什么？", "索引是加快数据库查找的数据结构。", "c")
    for stamp in (1, 3):
        wrong = books.model_copy(update={"updated_at": stamp})
        assert "索引" in {g.target for g in build_wiki([source, wrong]).gaps}
        result = build_wiki([source, wrong, record.model_copy(update={"updated_at": 2})])
        assert "索引" not in {g.target for g in result.gaps}
        assert [e.to_id for e in result.relations if e.kind == "prerequisite"] == ["c"]


def test_homonyms_without_independent_evidence_are_options_and_never_confirmed_links():
    source = note("How do I prepare the next lesson?", "First understand a marker.")
    options = [
        note("What is a marker?", "A marker is an instrument with a felt tip.", "b"),
        note("How is a marker defined?", "A marker is a colored token on a board.", "c"),
        note("What does marker mean?", "A marker is a sign of a particular event.", "d"),
    ]
    options = [x.model_copy(update={"updated_at": i + 1}) for i, x in enumerate(options)]
    [original] = build_wiki([source]).gaps
    for locale in ("en", "zh-CN"):
        current = build_wiki([source, *options], locale=locale)
        [gap] = current.gaps
        assert gap.id == original.id and gap.target == original.target
        assert gap.possible_explanations == ("d", "c")
        assert not current.relations and "colored" not in gap.reason
        assert not build_wiki([source, *options], dismissed_gaps=[gap.id]).gaps
        assert (
            not build_wiki([source, options[2].model_copy(update={"status": "conflict"})])
            .gaps[0]
            .possible_explanations
        )
        assert (
            not build_wiki(
                [
                    source,
                    options[1].model_copy(
                        update={
                            "candidate": options[1].candidate.model_copy(update={"scope": "remote"})
                        }
                    ),
                ]
            )
            .gaps[0]
            .possible_explanations
        )


def test_shared_substantive_context_identifies_a_meaning_without_a_named_discipline():
    source = note(
        "How can a sailor stop a ship from drifting?",
        "First understand an anchor. The heavy metal object holds the ship on the seabed.",
    )
    irrelevant = note("What is an anchor?", "An anchor is the presenter of a television show.", "b")
    correct = note(
        "What is an anchor?", "An anchor is a device that grips the seabed to hold a ship.", "c"
    )
    assert [g.target for g in build_wiki([source, irrelevant]).gaps] == ["anchor"]
    result = build_wiki([source, correct, irrelevant])
    assert not result.gaps and [link.to_id for link in result.relations] == ["c"]


@pytest.mark.parametrize(
    "question,answer,term,definition",
    [
        (
            "Why can two services use one address?",
            "First understand port. The traffic is separated.",
            "port",
            "A port is a harbor providing services to ships.",
        ),
        (
            "Why do people see a color differently from others?",
            "First understand bias. Perception varies.",
            "bias",
            "Bias is a preference for some people over others.",
        ),
        (
            "How do we transmit sound in one region?",
            "First understand channel. Choose a frequency.",
            "channel",
            "A channel is a stretch of water in a coastal region.",
        ),
    ],
)
def test_a_single_shared_word_cannot_resolve_an_ambiguous_name(question, answer, term, definition):
    source = note(question, answer)
    other = note(f"What is {term}?", definition, "b")
    result = build_wiki([source, other])
    assert [gap.target for gap in result.gaps] == [term] and not result.relations


def test_a_leading_context_takes_precedence_over_a_location_later_in_the_question():
    source = note(
        "In ecology, why do different species live in a single forest?",
        "First understand niche. Nearby species use different resources.",
    )
    other = note("What is a niche in ecology?", "A niche is the role and habitat of an organism.", "b")
    assert not build_wiki([source, other]).gaps


def test_equal_support_for_distinct_named_fields_keeps_both_explanations_for_comparison():
    source = note(
        "How do I compare the two charts?",
        "Compare the map with the sheet music. First understand scale.",
    )
    music = note("What is a scale in music?", "A scale is a set of ordered musical notes.", "b")
    map_note = note(
        "What is a scale on a map?", "A scale is the ratio between map and ground distances.", "c"
    )
    for latest, earlier in ((music, map_note), (map_note, music)):
        current = build_wiki([source, earlier, latest.model_copy(update={"updated_at": 2})])
        [gap] = current.gaps
        assert gap.target == "scale"
        assert set(gap.possible_explanations) == {"b", "c"}
        assert not current.relations


@pytest.mark.parametrize("word", ["他", "我", "它", "那", "先", "好", "谁", "X", "5"])
def test_a_placeholder_does_not_create_a_single_character_prompt(word):
    source = note("怎样读懂这一段文字？", f"先理解{word}。从头开始逐字阅读。")
    assert not build_wiki([source]).gaps


@pytest.mark.parametrize(
    "wording",
    ["平面几何中的弧是什么？", "平面几何里所说的弧指什么？", "弧在平面几何里指的是什么？"],
)
def test_one_character_needs_an_explicit_learning_cue_and_answer(wording):
    source = note("在平面几何中，如何计算扇形面积？", "先理解弧。量出圆心角的大小。")
    expected = note(wording, "弧是圆上两个端点之间的连续部分。", "b")
    other = note("在电学中，弧指什么？", "弧是气体放电产生的明亮通道。", "c")
    [gap] = build_wiki([source, other]).gaps
    assert gap.target == "弧" and not gap.possible_explanations
    resolved = build_wiki([source, other, expected])
    assert not resolved.gaps
    assert [link.to_id for link in resolved.relations if link.kind == "prerequisite"] == ["b"]


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("在几何中，什么是弧？", "角是由两条射线组成的几何图形。"),
        ("在几何中，什么是弧？", "圆上的一段曲线。"),
        ("在几何中，什么是弧长？", "弧是一段圆周曲线。"),
        ("在几何中，弧是什么？", "弧是下一节课的标题。"),
    ],
)
def test_an_incidental_character_is_not_an_explanation(question, answer):
    source = note("在几何中，如何测量圆周的一部分？", "先理解弧。量出圆心角。")
    other = note(question, answer, "b")
    assert [g.target for g in build_wiki([source, other]).gaps] == ["弧"]


def test_a_parent_field_cannot_bridge_two_explicit_qualifiers():
    source = note(
        "In English grammar, why do certain words change with tense?",
        "First understand aspect. Verbs describe actions over time.",
    )
    other = note("What is aspect in Chinese grammar?", "Aspect describes how an action unfolds.", "b")
    general = note("What is aspect in grammar?", "Aspect describes how an action unfolds.", "c")
    exact = note("What is aspect in English grammar?", "Aspect signals the progress of an action.", "d")
    assert [g.target for g in build_wiki([source, other]).gaps] == ["aspect"]
    assert not build_wiki([source, general]).gaps
    result = build_wiki([source, general, exact, other])
    assert [link.to_id for link in result.relations if link.kind == "prerequisite"] == ["d"]


def test_different_statements_with_equal_evidence_remain_for_review_in_any_order():
    source = note(
        "In linguistics, what can change the meaning of a sentence?", "First understand tone."
    )
    first = note(
        "In linguistics, what is tone?", "Tone is a pitch pattern that distinguishes words.", "b"
    )
    second = note("What is tone in linguistics?", "Tone is the speaker's attitude in discourse.", "c")
    for later, earlier in ((first, second), (second, first)):
        for stamp in (0, 12):
            view = build_wiki([source, earlier, later.model_copy(update={"updated_at": stamp})])
            assert not [link for link in view.relations if link.kind == "prerequisite"]
            assert set(view.gaps[0].possible_explanations) == {"b", "c"}
    duplicate = first.model_copy(update={"knowledge_id": "e", "version_id": "v-e"})
    assert not build_wiki([source, duplicate, first]).gaps


@pytest.mark.parametrize(
    ("question", "answer", "concept"),
    [
        (
            "把一只音叉靠近另一只音叉，为什么它们会同时发声？",
            "振动通过空气传递到另一只音叉。需要先理解共振。",
            "共振",
        ),
        (
            "Why can a string sound higher at the same tension as before?",
            "Shortening the string increases its frequency. First understand pitch.",
            "pitch",
        ),
    ],
)
def test_an_independent_instruction_in_a_held_comparison_informs_only_the_reminder(
    question, answer, concept
):
    source = held(question, answer, "a")
    view = build_wiki([source])
    assert [g.target for g in view.gaps] == [concept]
    assert not view.relations
    assert all(source.candidate.answer not in t.summary for t in view.topics)


@pytest.mark.parametrize(
    ("question", "answer", "followup", "definition"),
    [
        (
            "在力学中，如何分析物体的加速度？",
            "先理解力。结合速度变化判断方向。",
            "在力学中，力是什么？",
            "力是物体之间相互的作用。",
        ),
        (
            "如何优化数据库查询？",
            "先理解索引。减少查找范围。",
            "什么是数据库中的索引？",
            "索引是一种按键值排序的结构。",
        ),
        (
            "In music, how do I tune a violin?",
            "First understand pitch. Adjust the tension.",
            "What is pitch in music?",
            "Pitch is the audible frequency of a sound wave.",
        ),
    ],
)
def test_related_vocabulary_can_explain_an_explicit_field(question, answer, followup, definition):
    source = note(question, answer)
    other = note(followup, definition, "b")
    assert build_wiki([source]).gaps
    assert not build_wiki([source, other]).gaps


def test_an_answer_explicitly_switching_subjects_cannot_rely_on_a_related_domain():
    source = note("In music, why tune a violin?", "First understand pitch. Adjust the tension.")
    other = note("What is pitch in music?", "In acoustics, pitch is a property of sound waves.", "b")
    assert [item.target for item in build_wiki([source, other]).gaps] == ["pitch"]


def test_a_repeated_statement_cannot_force_a_choice_by_filling_a_shortlist():
    source = note("在木工中，如何测量板材？", "先理解公差。量完后检查尺寸。")
    first = note("在木工中，公差的定义是什么？", "公差是尺寸的允许偏差。", "b")
    other = note("在木工中，公差是什么？", "公差是允许的尺寸变动范围。", "c")
    copies = [other.model_copy(update={"knowledge_id": f"x{i}", "updated_at": i}) for i in range(1, 25)]
    result = build_wiki([source, first, *copies])
    [gap] = result.gaps
    assert set(gap.possible_explanations) == {"b", "x24"}
    assert not any(edge.kind == "prerequisite" for edge in result.relations)


@pytest.mark.parametrize(
    "question",
    [
        "请解释木工中的公差。",
        "请解释一下木工中的公差。",
        "请定义木工中的公差。",
        "请问，什么是木工中的公差？",
    ],
)
def test_polite_definition_requests_preserve_an_explicit_context(question):
    source = note("在木工中，如何测量板材？", "先理解公差。量完后检查尺寸。")
    explanation = note(question, "公差是允许的尺寸变动范围。", "b")
    assert not build_wiki([source, explanation]).gaps


@pytest.mark.parametrize(
    "wording", ["Define", "Please define", "Could you please explain", "Can you describe"]
)
def test_a_polite_prefix_keeps_the_field_at_the_end(wording):
    source = note("In carpentry, how do I measure a plank?", "First understand tolerance.")
    explanation = note(
        f"{wording} tolerance in carpentry.", "Tolerance is the allowed variation in dimensions.", "b"
    )
    assert not build_wiki([source, explanation]).gaps


def test_dismissal_is_bound_to_the_environment_as_well_as_the_term():
    source = note("How can I check the response?", "First understand a timeout.")
    clone = source.model_copy(
        update={
            "knowledge_id": "b",
            "version_id": "b-v",
            "candidate": source.candidate.model_copy(update={"scope": "production"}),
        }
    )
    [dismissed] = build_wiki([source]).gaps
    [other] = build_wiki([source, clone], dismissed_gaps=[dismissed.id]).gaps
    assert other.knowledge_id == "b" and other.target == dismissed.target


def test_variables_do_not_exclusively_belong_to_computing():
    source = note("在数学中，怎样理解坐标图？", "先理解函数。观察横坐标与纵坐标。")
    definition = note("数学中的函数是什么？", "函数是变量之间的确定对应关系。", "b")
    assert [g.target for g in build_wiki([source]).gaps] == ["函数"]
    assert not build_wiki([source, definition]).gaps


def test_two_shared_clues_outrank_recent_partial_definitions_and_preserve_a_tie():
    source = note(
        "Why can a handle rotate?",
        "A bronze sleeve surrounds the pin. First understand pivot.",
    )
    first = note("What is a pivot?", "A pivot is a fitting with a bronze sleeve.", "b")
    other = note("What is a pivot?", "A pivot is the bronze shaft inside a sleeve.", "c")
    newer = [
        note(
            "What is a pivot?", f"A pivot is a {word} support for fixture {i}.", f"{word}{i}"
        ).model_copy(update={"updated_at": i + 1})
        for i in range(30)
        for word in ("bronze", "sleeve")
    ]
    for definitions in (newer, list(reversed(newer))):
        partial = build_wiki([source, *definitions])
        assert [gap.target for gap in partial.gaps] == ["pivot"]
        one = build_wiki([source, first, *definitions])
        assert not one.gaps
        assert [link.to_id for link in one.relations if link.kind == "prerequisite"] == ["b"]
        for at in (0, 40):
            tied = build_wiki(
                [source, first, *definitions, other.model_copy(update={"updated_at": at})]
            )
            [gap] = tied.gaps
            assert set(gap.possible_explanations) == {"b", "c"}
            assert not any(link.kind == "prerequisite" for link in tied.relations)


def test_a_loop_variable_establishes_a_computing_context():
    source = note("为什么数组的下标不连续？", "每次向后移动两格。先理解步长。")
    walk = note("步长是什么？", "步长是走路时两次落脚之间的距离。", "b")
    loop = note("步长是什么？", "步长是每轮循环变量的增量。", "c")
    assert [gap.target for gap in build_wiki([source, walk]).gaps] == ["步长"]
    result = build_wiki([source, walk, loop])
    assert not result.gaps
    assert [link.to_id for link in result.relations if link.kind == "prerequisite"] == ["c"]


def test_evidence_bands_agree_with_an_exhaustive_comparison():
    from itertools import product

    from shiwen.knowledge.study import DefinitionIndex
    from shiwen.knowledge.wiki import article_note

    template = article_note(note("What is a marker?", "A marker is an object placed on a trail."))

    def compare(source, item):
        if source.knowledge_id == item.knowledge_id:
            return -1
        if source.study_frame and item.study_frame:
            if source.study_frame == item.study_frame:
                return 5
            return 4 if source.study_parent == item.study_frame else -1
        left, right = set(source.study_fields), set(item.study_fields)
        shared = left & right
        if item.definition_fields:
            return 4 if left.intersection(item.definition_fields[1:]) else -1
        if left and right and not shared or not item.usable and left != right:
            return -1
        common = set(source.study_words).intersection(item.study_words)
        if len(common) >= 2 or common and shared:
            return 3
        if shared and (left <= right or right.issubset(source.study_detail)):
            return 2
        return 0

    fields = [(), ("land",), ("paths",), ("land", "paths"), ("drawing",)]
    words = [(), ("walk",), ("walk", "woods"), ("woods", "brook"), ("loads",)]
    frames = ["", "trail", "forest", "wetland"]
    constraints = [None, ("forest", "land"), ("wetland", "paths"), ("other",)]
    index = DefinitionIndex()
    notes = []
    for i, (f, w, heading, constraint, usable) in enumerate(
        product(fields, words, frames, constraints, (True, False))
    ):
        row = template.model_copy(
            update={
                "knowledge_id": f"k{i}",
                "study_frame": heading,
                "study_fields": f,
                "study_words": w,
                "definition_fields": constraint,
                "usable": usable,
            }
        )
        notes.append(row)
        index.add(row)
        if i == 100:
            index.lookup(row, "marker")
    for i, (f, w, frame) in enumerate(product(fields, words, frames)):
        source = template.model_copy(
            update={
                "knowledge_id": f"k{i}",
                "study_frame": frame,
                "study_parent": "forest" if frame == "trail" else "",
                "study_fields": f,
                "study_detail": f[:1],
                "study_words": w,
            }
        )
        levels = index._levels(source, "marker")
        expected = [0] * 6
        for j, row in enumerate(notes):
            score = compare(source, row)
            if score >= 0:
                expected[5 - score] |= 1 << j
        assert levels == tuple(expected)
        assert levels == index._levels(source, "marker")


def test_rare_context_words_use_space_in_proportion_to_occurrences():
    from shiwen.knowledge.study import _Postings

    table = _Postings()
    for position in range(320):
        table.add("frequent", position)
    table.add("rare", 59000)
    table.add("rare", 60000)
    assert table.mask("rare") == (1 << 59000) | (1 << 60000)
    assert table.rows["rare"] == [59000, 60000]
    assert table.mask("frequent") == (1 << 320) - 1
    assert isinstance(table.rows["frequent"], int)
    table.add("frequent", 500)
    assert table.mask("frequent") == ((1 << 320) - 1) | (1 << 500)


@pytest.mark.parametrize("term", ["change in velocity", "Change in Velocity"])
def test_full_phrase_matching_folds_display_capitals_before_resolving_a_tie(term):
    source = note("How do I read a diagram?", f"First understand {term}. Compare the diagrams.")
    lower = note(
        "What is change in velocity?", "It is the difference between final and initial values.", "b"
    )
    capital = note("Define Change in Velocity.", "It is total distance divided by elapsed time.", "c")
    for candidate in (lower, capital):
        view = build_wiki([source, candidate])
        assert not view.gaps
        assert [r.to_id for r in view.relations if r.kind == "prerequisite"] == [candidate.knowledge_id]
    together = build_wiki([source, lower, capital])
    [gap] = together.gaps
    assert set(gap.possible_explanations) == {"b", "c"}
    assert not any(link.kind == "prerequisite" for link in together.relations)


def test_one_independent_clue_orders_candidates_without_closing_the_gap():
    source = note("How do I follow a trail?", "First understand a marker.")
    related = note("What is a marker?", "A marker is a sign along a trail.", "b")
    unrelated = note("What is a marker?", "A marker is an instrument with a felt tip.", "c")
    different = note("What is a marker?", "A marker is a token on a board.", "d")
    view = build_wiki(
        [
            source,
            related,
            related.model_copy(update={"knowledge_id": "e", "version_id": "ve", "updated_at": 2}),
            unrelated.model_copy(update={"updated_at": 4}),
            different.model_copy(update={"updated_at": 8}),
        ]
    )
    [gap] = view.gaps
    assert gap.possible_explanations == ("e", "d")
    assert not view.relations


@pytest.mark.parametrize("spacing", [31, 32, 33, 64, 317])
def test_sparse_mask_budget_is_shared_by_terms_and_has_no_effect_on_results(spacing):
    import sys

    from shiwen.knowledge.study import DefinitionIndex, MaskBudget

    positions = [i * spacing - 1 for i in range(1, 21)]
    expected = sum(1 << i for i in positions)
    limit = sys.getsizeof(expected)
    pool = MaskBudget(remaining=limit)
    first, second = DefinitionIndex(budget=pool), DefinitionIndex(budget=pool)
    for postings in (first.phrases, first.words, second.frames, second.statements):
        for i in positions:
            postings.add("context", i)
        assert postings.mask("context") == expected
        assert postings.mask("context") == expected
    assert pool.remaining == (limit if spacing <= 32 else 0)
    assert first.phrases.rows["context"] == expected
    for postings in (first.words, second.frames, second.statements):
        assert postings.rows["context"] == (expected if spacing <= 32 else positions)
    assert DefinitionIndex().budget.remaining == 2 * 1024 * 1024


def test_sparse_singletons_and_oversized_masks_do_not_spend_projection_budget():
    import sys

    from shiwen.knowledge.study import DefinitionIndex, MaskBudget

    term = DefinitionIndex(budget=MaskBudget(remaining=1024))
    for i in range(1000):
        term.words.add(i, 50000 + i)
        assert term.words.mask(i) == 1 << (50000 + i)
    for i in range(9):
        term.words.add("far", 50000 + i)
    assert term.words.mask("far") == 511 << 50000
    assert term.budget.remaining == 1024
    assert all(isinstance(x, list) for x in term.words.rows.values())
    for i in range(9):
        term.statements.add("near", 1000 + i)
    data = term.statements.mask("near")
    assert term.budget.remaining == 1024 - sys.getsizeof(data)
    assert term.statements.mask("near") is data
    assert term.budget.remaining == 1024 - sys.getsizeof(data)


@pytest.mark.parametrize(
    "question,answer,definition,related,unrelated",
    [
        (
            "How do I keep threads apart on a loom?",
            "Each slot separates the yarn. First understand a reed.",
            "What is a reed?",
            "A reed is a comb fitted to a loom.",
            "A reed is a vibrating strip in a clarinet.",
        ),
        (
            "怎样拉开旧柜子的抽屉？",
            "在抽屉前面留出握持的位置。先理解拉手。",
            "拉手是什么意思？",
            "拉手是装在抽屉上的小把柄。",
            "拉手是两个人牵住彼此手掌的动作。",
        ),
    ],
)
def test_focused_question_requires_evidence_for_each_optional_reference(
    question, answer, definition, related, unrelated
):
    source = note(question, answer)
    weak = note(definition, related, "b")
    other = note(definition, unrelated, "c")
    [original] = build_wiki([source]).gaps
    for locale in ("en", "zh-CN"):
        for stamp in (0, 60):
            noise = other.model_copy(update={"updated_at": stamp})
            [unchanged] = build_wiki([source, noise], locale=locale).gaps
            assert unchanged.id == original.id and not unchanged.possible_explanations
            view = build_wiki(
                [source, noise, weak.model_copy(update={"updated_at": 30})], locale=locale
            )
            [pending] = view.gaps
            assert pending.id == original.id and pending.possible_explanations == ("b",)
            assert not any(edge.kind == "prerequisite" for edge in view.relations)


@pytest.mark.parametrize(
    "question,answer,definition,weak,strong",
    [
        (
            "How do I draw a hedge on paper?",
            "Closely spaced strokes give it texture. First understand hatching.",
            "What is hatching?",
            "Hatching is a way of depicting shade on a page.",
            "Hatching is a way of depicting shade on a page with parallel strokes.",
        ),
        (
            "How can I describe the capacity of this gauge?",
            "The highest and lowest readings bound an interval. First understand span.",
            "What is a span?",
            "A span is the length between the highest and lowest pitches.",
            "A span is the interval between the maximum and minimum measurable signals.",
        ),
        (
            "怎样从记录表读出一周内的温度波动？",
            "比较最高和最低读数的差值。先理解温差。",
            "什么是温差？",
            "温差是两个时刻最高和最低测量结果之差。",
            "温差是最冷时刻与最热时刻两次数值的差值。",
        ),
    ],
)
def test_descriptive_relation_must_be_backed_by_an_independent_word(
    question, answer, definition, weak, strong
):
    source = note(question, answer)
    partial = note(definition, weak, "b")
    fuller = note(definition, strong, "c")
    view = build_wiki([source, partial])
    assert not any(e.kind == "prerequisite" for e in view.relations)
    [gap] = view.gaps
    assert gap.possible_explanations == ("b",)
    for latest, earlier in ((partial, fuller), (fuller, partial)):
        view = build_wiki([source, earlier, latest.model_copy(update={"updated_at": 8})])
        assert not view.gaps
        assert [e.to_id for e in view.relations if e.kind == "prerequisite"] == ["c"]


def test_copular_predicate_is_retained_as_context_instead_of_manufacturing_an_alias():
    from shiwen.knowledge.wiki import article_note

    reply = note("什么是割边？", "割边是无向图中表示删除后连通分量增加的边。", "b")
    row = article_note(reply)
    assert row.concept_terms == ("割边",)
    assert "graphs" in row.study_fields
    lesson = note("如何找出依赖关系图中仅有一条路径经过的连线？", "先理解割边。")
    view = build_wiki([lesson, reply])
    assert not view.gaps
    assert [e.to_id for e in view.relations if e.kind == "prerequisite"] == ["b"]


def test_unknown_subject_does_not_gain_an_explicit_field_from_an_object_name():
    lesson = note(
        "Why does my dependency diagram have disconnected components?",
        "Not all pairs are linked. First understand a bridge.",
    )
    crossing = note("What is a bridge?", "A bridge is a structure carrying a road over a river.", "b")
    [gap] = build_wiki([lesson, crossing]).gaps
    assert not gap.possible_explanations
    matching = note("什么是 bridge？", "bridge 是无向图中移除后会增加连通分量数的一条边。", "c")
    view = build_wiki([lesson, crossing, matching])
    assert not view.gaps
    assert [e.to_id for e in view.relations if e.kind == "prerequisite"] == ["c"]


@pytest.mark.parametrize(
    "question,instruction,first,second",
    [
        (
            "How do I start the new lesson?",
            "First understand a bow. Review the examples.",
            ("In archery, what does a bow refer to?", "A bow is a flexible device for firing arrows."),
            ("What does a bow in music mean?", "A bow is a stick holding hair stretched across it."),
        ),
        (
            "我应该怎样预习？",
            "先理解重音。再复习例题。",
            ("请问，语音学中的重音具体指什么？", "重音是词中读得较突出的音节。"),
            ("在音乐中，重音怎么解释？", "音乐中的重音是乐句中被刻意强调的音。"),
        ),
    ],
)
def test_a_lesson_without_a_field_can_offer_qualified_meanings_for_comparison(
    question, instruction, first, second
):
    source = note(question, instruction)
    left, right = note(*first, "b"), note(*second, "c")
    [original] = build_wiki([source]).gaps
    for latest, earlier in ((left, right), (right, left)):
        for status in ("confirmed", "conflict"):
            pair = [earlier, latest.model_copy(update={"status": status, "updated_at": 1})]
            view = build_wiki([source, *pair])
            [gap] = view.gaps
            assert gap.id == original.id
            expected = {earlier.knowledge_id}
            if status == "confirmed":
                expected.add(latest.knowledge_id)
            assert set(gap.possible_explanations) == expected
            assert not any(edge.kind == "prerequisite" for edge in view.relations)
            assert not build_wiki([source, *pair], dismissed_gaps=[original.id]).gaps


@pytest.mark.parametrize(
    "lesson,direction,question,answer,other",
    [
        (
            "In knitting, how can I size a sweater?",
            "First understand gauge.",
            "What does gauge in knitting refer to?",
            "A knitting gauge is the number of stitches per unit width.",
            "A railway gauge is the separation between two rails.",
        ),
        (
            "在编织中，如何确定毛衣的尺寸？",
            "先理解密度。",
            "在编织中，密度表示什么？",
            "编织中的密度是单位长度内的针数。",
            "在物理学中，密度是单位体积的质量。",
        ),
    ],
)
def test_repeated_field_in_an_answer_must_match_the_exact_question(
    lesson, direction, question, answer, other
):
    source = note(lesson, direction)
    correct = note(question, answer, "b")
    mismatch = note(question, other, "c")
    bad = build_wiki([source, mismatch])
    [gap] = bad.gaps
    assert not gap.possible_explanations and not bad.relations
    proper = build_wiki([source, mismatch, correct])
    assert not proper.gaps
    assert [edge.to_id for edge in proper.relations if edge.kind == "prerequisite"] == ["b"]


@pytest.mark.parametrize(
    "question,description,phrase",
    [
        (
            "What is a word processor?",
            "A word processor is a tool for drafting text.",
            "word processor",
        ),
        ("What is a term paper?", "A term paper is a written assignment.", "term paper"),
    ],
)
def test_lexical_modifiers_are_part_of_the_concept(question, description, phrase):
    from shiwen.knowledge.wiki import article_note

    explanation = note(question, description, "b")
    assert article_note(explanation).concept_terms == (phrase,)
    head = phrase.split()[-1]
    request = note("How do I start the next lesson?", f"First understand {head}.")
    [gap] = build_wiki([request, explanation]).gaps
    assert not gap.possible_explanations


@pytest.mark.parametrize(
    "lesson,direction,explanation,answer,other",
    [
        (
            "In dance, how should I arrange these steps?",
            "First understand position.",
            "What is a dance position?",
            "A dance position is a specific placement of the feet and body.",
            "In baseball, what should I learn before practice?",
        ),
        (
            "在雕塑中，如何突出作品的体积感？",
            "先理解轮廓。",
            "什么是雕塑轮廓？",
            "雕塑轮廓是形体与背景之间的可见界线。",
            "在制图中，如何标注一块土地的形状？",
        ),
    ],
)
def test_compound_needs_an_independently_named_exact_modifier(
    lesson, direction, explanation, answer, other
):
    original = note(lesson, direction)
    definition = note(explanation, answer, "b")
    different = note(other, direction, "c")
    free = note("How do I prepare for the lesson?", direction, "d")
    for with_context in ([], [original]):
        result = build_wiki([definition, different, free, *with_context])
        gaps = {gap.knowledge_id: gap.possible_explanations for gap in result.gaps}
        assert gaps == {"c": (), "d": ()}
        assert [e.to_id for e in result.relations if e.kind == "prerequisite"] == (
            ["b"] if with_context else []
        )


def test_a_matching_compound_title_cannot_override_the_definition_in_another_discipline():
    source = note("In music, what should I study next?", "First understand a key.")
    wrong = note("What is a music key?", "A music key is a lookup field in a database.", "b")
    view = build_wiki([source, wrong])
    [gap] = view.gaps
    assert not gap.possible_explanations and not view.relations


@pytest.mark.parametrize(
    "source,reply,one,two",
    [
        (
            "Which idea comes first?",
            "First understand a pulse. The passage provides no additional background.",
            ("What is a pulse in music?", "A pulse is the steady beat underlying a piece."),
            ("In electronics, what is meant by a pulse?", "A pulse is a brief change in voltage."),
        ),
        (
            "接下来从哪里开始学习？",
            "先理解节拍。意思要看具体领域。",
            ("在音乐中，节拍一词有什么含义？", "节拍一词是指重复出现的强弱拍组合。"),
            ("在生产管理中，节拍的本义是什么？", "节拍表示每生产一个产品所允许的时间。"),
        ),
    ],
)
def test_undetermined_subject_can_be_compared_without_claiming_coverage(source, reply, one, two):
    request = note(source, reply)
    first, second = note(*one, "b"), note(*two, "c")
    view = build_wiki([request, first, second])
    [gap] = view.gaps
    assert set(gap.possible_explanations) == {"b", "c"}
    assert not any(edge.kind == "prerequisite" for edge in view.relations)


@pytest.mark.parametrize(
    "question,direction,request_line,proper,unrelated",
    [
        (
            "In jewelry, how should I choose a gem?",
            "First understand opal.",
            "What is an opal?",
            "In jewelry, an opal is a gemstone that diffracts light.",
            "In jewelry, a clasp is a device that fastens a chain.",
        ),
        (
            "在版画中，如何制作金属版？",
            "先理解蚀刻。",
            "什么是蚀刻？",
            "蚀刻在版画中表示使用腐蚀剂处理金属版面的工艺。",
            "在版画中，套色是按顺序印出几种颜色的工艺。",
        ),
    ],
)
def test_reply_field_is_checked_without_losing_the_actual_subject(
    question, direction, request_line, proper, unrelated
):
    source = note(question, direction)
    other = note(request_line, unrelated, "b")
    relevant = note(request_line, proper, "c")
    [only] = build_wiki([source, other]).gaps
    assert not only.possible_explanations
    resolved = build_wiki([source, other, relevant])
    assert not resolved.gaps
    assert [r.to_id for r in resolved.relations if r.kind == "prerequisite"] == ["c"]


@pytest.mark.parametrize(
    "request_line,direction,question,reply,term",
    [
        (
            "In botany, how do I begin?",
            "Learn grafting first.",
            "In botany, what is joining a cutting to another plant called?",
            "Joining a cutting to another rooted plant is called grafting.",
            "grafting",
        ),
        (
            "在天文学中，怎样理解天体间的遮挡？",
            "先掌握掩星的概念。",
            "在天文学中，月球遮住遥远恒星的现象叫什么？",
            "一个较近的天体遮挡远处天体的现象称为掩星。",
            "掩星",
        ),
    ],
)
def test_name_at_end_requires_a_substantive_description_and_naming_question(
    request_line, direction, question, reply, term
):
    source = note(request_line, direction)
    [gap] = build_wiki([source]).gaps
    assert gap.target == term
    only_name = note(question, term + ".", "b")
    assert [g.target for g in build_wiki([source, only_name]).gaps] == [term]
    complete = build_wiki([source, note(question, reply, "c")])
    assert not complete.gaps
    assert [r.to_id for r in complete.relations if r.kind == "prerequisite"] == ["c"]


@pytest.mark.parametrize(
    "question,answer,alias",
    [
        (
            "What is a sundial?",
            "A sundial, also called a shadow clock, is a device using shadows to tell the time.",
            "shadow clock",
        ),
        (
            "What is an LED?",
            "A light emitting diode (LED) is an electronic device that emits light.",
            "light emitting diode",
        ),
        ("什么是向日葵？", "向日葵，又叫葵花，是一种一年生草本植物。", "葵花"),
        ("单位 kPa 表示什么？", "kPa 是千帕的符号，表示一千帕斯卡。", "千帕"),
        (
            "What does the symbol kHz denote?",
            "kHz is the symbol for kilohertz, equal to one thousand hertz.",
            "kilohertz",
        ),
    ],
)
def test_secondary_names_need_verbatim_evidence_in_a_definition(question, answer, alias):
    from shiwen.knowledge.wiki import article_note

    entry = note(question, answer)
    assert alias in article_note(entry).concept_terms
    assert alias in entry.candidate.answer


@pytest.mark.parametrize(
    "question,answer,unsupported",
    [
        ("What is a sundial?", "A sundial, also called a shadow clock.", "shadow clock"),
        ("What is a sundial?", "A sundial is not a shadow clock.", "shadow clock"),
        ("What is a liquid crystal display?", "A liquid crystal display (LDC) uses crystals.", "LDC"),
        ("What is a kiln?", "A sundial, also called a shadow clock, is a timepiece.", "kiln"),
        ("什么是向日葵？", "向日葵，又叫葵花。", "葵花"),
    ],
)
def test_missing_definitions_and_guessed_aliases_are_not_evidence(question, answer, unsupported):
    from shiwen.knowledge.wiki import article_note

    assert unsupported not in article_note(note(question, answer)).concept_terms


def test_explanatory_apposition_has_to_explain_the_term():
    prompt = "How do I adjust my stride?"
    detail = note(prompt, "First understand cadence, which is a rate of steps per minute.")
    label = note(prompt, "First understand cadence, which is a prerequisite for the exercise.")
    assert not build_wiki([detail]).gaps
    assert [g.target for g in build_wiki([label]).gaps] == ["cadence"]


def test_known_field_of_compound_still_needs_one_other_word_in_common():
    source = note(
        "How can I record daily rain in a database?",
        "Keep observations in separate rows. First understand schema.",
    )
    partial = note("What is a database schema?", "A database schema is a catalog of SQL tables.", "b")
    unqualified = note(
        "What is a database schema?", "A database schema defines tables for observations.", "d"
    )
    linked = note(
        "What is a database schema?", "A database schema defines SQL tables for observations.", "c"
    )
    [gap] = build_wiki([source, partial, unqualified]).gaps
    assert not gap.possible_explanations
    resolved = build_wiki([source, partial, linked])
    assert [r.to_id for r in resolved.relations if r.kind == "prerequisite"] == ["c"]


@pytest.mark.parametrize(
    "question",
    [
        "What is the meaning of a notch in carpentry?",
        "What is the definition of a notch in carpentry?",
        "What is meant by a notch in carpentry?",
    ],
)
def test_meaning_of_an_object_does_not_consume_a_later_field(question):
    source = note("In carpentry, where should I start?", "First understand a notch.")
    definition = note(question, "A notch is a small cut in the edge of a piece of wood.", "b")
    result = build_wiki([source, definition])
    assert not result.gaps
    assert [edge.to_id for edge in result.relations if edge.kind == "prerequisite"] == ["b"]


def test_head_before_an_object_keeps_that_qualifier():
    source = note("In a telescope, where should I begin?", "First understand aperture.")
    same = note(
        "What is the aperture of a telescope?", "An aperture is a light gathering opening.", "b"
    )
    other = note("What is the aperture of a shell?", "An aperture is the opening of the shell.", "c")
    [unchanged] = build_wiki([source, other]).gaps
    assert not unchanged.possible_explanations
    view = build_wiki([source, same, other])
    assert not view.gaps
    assert [edge.to_id for edge in view.relations if edge.kind == "prerequisite"] == ["b"]


@pytest.mark.parametrize(
    "prompt,target",
    [
        ("This assumes a working knowledge of perspective.", "perspective"),
        ("The first concept to study is 'hatching'.", "hatching"),
        ("First understand the term “shade” to follow the exercise.", "shade"),
        ("You should understand what the horizon means.", "horizon"),
        ("Begin with a good understanding of line weight.", "line weight"),
        ("Before continuing, make sure you understand tone.", "tone"),
        ("先把“笔触”一词弄明白。", "笔触"),
        ("你需要先对构图有一定的认识。", "构图"),
        ("先学习『线』。", "线"),
        ("请先理解‘点’。", "点"),
        ("首先应学习的术语是暗部。", "暗部"),
        ("先要了解“透视”这个概念，才能学会画室内场景。", "透视"),
    ],
)
def test_learning_objects_keep_only_the_quoted_noun(prompt, target):
    entry = note("How should I learn sketching?", prompt)
    [gap] = build_wiki([entry]).gaps
    assert gap.target == target
    assert any(target in e.quote for e in entry.candidate.evidence if e.role == "assistant")


@pytest.mark.parametrize(
    "claim",
    [
        "You do not need a basic understanding of shading.",
        "An understanding of brushwork is not necessary.",
        "The first concept to study is not crosshatching.",
        "First understand what the frame costs.",
        "没必要先掌握排线的意思。",
        "先弄清楚还剩几支铅笔。",
        "这节课无需先对构图有一定的了解。",
        "先把画笔收好。",
    ],
)
def test_background_templates_need_an_affirmative_concept(claim):
    source = note("How do I begin with a new canvas?", claim)
    assert not build_wiki([source]).gaps


@pytest.mark.parametrize(
    "name,definition,alias",
    [
        (
            "What is a clef?",
            "A clef (also known as a key sign) is a mark indicating pitch.",
            "key sign",
        ),
        ("什么是等高线？", "等高线（又名等高曲线）是连接海拔相同的各点的曲线。", "等高曲线"),
    ],
)
def test_same_language_parenthetical_name_is_supported_by_a_predicate(name, definition, alias):
    from shiwen.knowledge.wiki import article_note

    entry = note(name, definition)
    assert alias in article_note(entry).concept_terms
    assert alias in entry.candidate.answer


@pytest.mark.parametrize(
    "reply",
    [
        "A prism is the name of a concept.",
        "Prism is a term to learn first.",
        "A prism is mentioned in the introduction.",
        "A prism (also known as a triangular block).",
        "First understand a prism.",
        "First understand dispersion.",
    ],
)
def test_a_lesson_heading_or_study_direction_does_not_discharge_a_definition(reply):
    source = note("In optics, where should I begin?", "First understand a prism.")
    other = note("In optics, what is a prism?", reply, "b")
    view = build_wiki([source, other])
    [gap] = [g for g in view.gaps if g.target == "prism"]
    assert gap.knowledge_id == source.knowledge_id
    assert not gap.possible_explanations
    assert not any(link.kind == "prerequisite" for link in view.relations)


@pytest.mark.parametrize(
    "reply",
    [
        "韵脚是本课的一个词。",
        "韵脚留到下一节讨论。",
        "开头一段提到了韵脚。",
        "韵脚是后面课程的先修知识。",
        "韵脚（又称韵字）。",
        "先熟悉韵脚。",
    ],
)
def test_mentions_preserve_the_original_chinese_reminder(reply):
    source = note("在诗歌中，如何分析押韵？", "先理解韵脚。")
    other = note("在诗歌中，韵脚是什么？", reply, "b")
    original = build_wiki([source])
    result = build_wiki([source, other])
    assert original.gaps == result.gaps
    assert not any(link.kind == "prerequisite" for link in result.relations)


@pytest.mark.parametrize(
    "question,instruction,prompt,wrong,right",
    [
        (
            "In freight, how should a parcel travel from the dock to the depot?",
            "First understand a shuttle.",
            "In freight, what is a shuttle?",
            "A shuttle is a service from the depot to the dock.",
            "A shuttle is a service from the dock to the depot.",
        ),
        (
            "在交通中，怎样从车站到码头？",
            "先理解接驳车。",
            "在交通中，接驳车是什么？",
            "接驳车是从码头到车站。",
            "接驳车是从车站到码头。",
        ),
        (
            "In construction, how do I choose a sealant for exterior use only?",
            "First understand primer.",
            "In construction, what is primer?",
            "Primer is a first coat for interior use only.",
            "Primer is a first coat for exterior use only.",
        ),
        (
            "在包装中，仅限冷藏使用的材料如何处理？",
            "先理解内衬。",
            "在包装中，内衬是什么？",
            "内衬是保护物品的内部材料。仅限常温使用。",
            "内衬是保护物品的内部材料。仅限冷藏使用。",
        ),
    ],
)
def test_explicit_conflict_vetoes_the_same_named_field(question, instruction, prompt, wrong, right):
    source = note(question, instruction)
    other = note(prompt, wrong, "b")
    proper = note(prompt, right, "c")
    blocked = build_wiki([source, other])
    assert tuple(g for g in blocked.gaps if g.knowledge_id == "a") == build_wiki([source]).gaps
    assert not any(r.kind == "prerequisite" for r in blocked.relations)
    for incoming in ([other, proper], [proper, other]):
        result = build_wiki([source, *incoming])
        assert not any(g.knowledge_id == "a" for g in result.gaps)
        assert [r.to_id for r in result.relations if r.kind == "prerequisite"] == ["c"]


def test_an_alternative_object_is_not_an_alias():
    from shiwen.knowledge.wiki import article_note

    item = note("What is a mallet?", "A mallet (or a hammer) is a tool used to strike a surface.")
    assert "hammer" not in article_note(item).concept_terms


@pytest.mark.parametrize(
    "occurrence",
    [
        "Capo is highlighted in the margin of my textbook.",
        "A capo is the word on the second line of the card.",
        "Our tutor mentioned a capo twice.",
        "I circled the word capo before lunch.",
        "Capo was copied by a classmate.",
        "A capo is one of the terms you should master first.",
        "A capo is an important word in this course.",
        "Capo is on page eight.",
        "Capo is the word I chose for the team challenge.",
        "Capo is mentioned three times.",
        "I still need to ask someone what capo means.",
    ],
)
def test_textual_occurrence_cannot_replace_a_missing_definition(occurrence):
    source = note("In music, what should I study next?", "First understand a capo.")
    neutral = note("How can I get ready for class?", "First understand a capo.")
    indirect = note("In music, what is a capo?", occurrence, "b")
    direct = note("In music, what is a capo?", "A capo is a clamp for guitar strings.", "c")
    for request in (source, neutral):
        original = build_wiki([request])
        assert len(original.gaps) == 1
        for candidates in ([indirect, request], [request, indirect]):
            view = build_wiki(candidates)
            assert view.gaps == original.gaps
            assert not view.relations
    resolved = build_wiki([source, direct, indirect])
    assert not resolved.gaps
    assert [r.to_id for r in resolved.relations if r.kind == "prerequisite"] == ["c"]


@pytest.mark.parametrize(
    "occurrence",
    [
        "拍号是印在页码旁边的词。",
        "拍号写在这张图的旁边。",
        "我今天记下了拍号这个词。",
        "老师在课堂上提过拍号。",
        "我们小组把拍号圈出来了。",
        "拍号是先要熟悉的重要名词。",
        "拍号是课前需要记住的词语。",
        "拍号在第四行最左侧。",
        "拍号是大家选出的词。",
        "拍号在那段话只出现两次。",
        "我还得请教老师拍号是什么意思。",
    ],
)
def test_printed_or_memorized_term_does_not_supply_a_chinese_meaning(occurrence):
    source = note("在音乐中，怎样读懂节奏？", "先理解拍号。")
    neutral = note("如何预习？", "先理解拍号。")
    indirect = note("在音乐中，拍号是什么意思？", occurrence, "b")
    for request in (source, neutral):
        before = build_wiki([request])
        assert len(before.gaps) == 1
        view = build_wiki([request, indirect])
        assert view.gaps == before.gaps
        assert not view.relations


@pytest.mark.parametrize(
    "question,answer,term",
    [
        (
            "What is a side note?",
            "A side note is a comment printed in the margin of a page.",
            "side note",
        ),
        (
            "What is a chapter heading?",
            "A chapter heading is a title at the beginning of a chapter.",
            "chapter heading",
        ),
        (
            "What is a determiner?",
            "A determiner is a word that comes before a noun to identify its reference.",
            "determiner",
        ),
        ("什么是眉题？", "眉题是排在每一页上方的简短标题。", "眉题"),
        ("什么是旁注？", "旁注是排在页面侧边的注释。", "旁注"),
        ("什么是专名？", "专名是用来指称某个特定对象的词。", "专名"),
        ("什么是栏题？", "栏题是位于专栏顶部的短标题。", "栏题"),
        ("什么是边注？", "边注是位于页边空白处的批注。", "边注"),
        ("What is a shelf?", "A shelf is a flat board placed above the bottom of a cupboard.", "shelf"),
        (
            "What is a subheading?",
            "A subheading is a smaller heading placed below the main heading.",
            "subheading",
        ),
    ],
)
def test_general_description_of_position_can_explain_a_printing_term(question, answer, term):
    from shiwen.knowledge.wiki import article_note

    assert term in article_note(note(question, answer)).concept_terms


@pytest.mark.parametrize(
    "question,definition,report,term",
    [
        (
            "什么是循环节？",
            "循环节是按固定次序反复出现的一组数字。",
            "循环节在我的习题中出现三次。",
            "循环节",
        ),
        (
            "What is a motif?",
            "A motif is a pattern that appears several times in a composition.",
            "Motif appears several times in the introduction.",
            "motif",
        ),
    ],
)
def test_distinguish_a_repeating_structure_from_a_word_count(question, definition, report, term):
    from shiwen.knowledge.wiki import article_note

    assert term in article_note(note(question, definition)).concept_terms
    assert not article_note(note(question, report)).concept_terms


@pytest.mark.parametrize(
    "source,instruction,question,answer,term",
    [
        (
            "How can I get ready for class?",
            "First understand a latch.",
            "In cabinet design, what does a latch mean?",
            "A cabinet latch is a fitting that holds a door closed.",
            "latch",
        ),
        (
            "How should I prepare for class?",
            "First understand a rim.",
            "What is a bicycle's rim?",
            "The rim of a bicycle is the outer ring of a wheel.",
            "rim",
        ),
        (
            "如何开始下一个练习？",
            "先理解支架。",
            "在机械制图中，支架是什么？",
            "机械中的支架是承受载荷的部件。",
            "支架",
        ),
        (
            "如何开始下一个练习？",
            "先理解支架。",
            "机械的支架是什么？",
            "机械的支架是承受载荷的部件。",
            "支架",
        ),
    ],
)
def test_qualified_senses_are_available_for_comparison_only(
    source, instruction, question, answer, term
):
    from shiwen.knowledge.wiki import article_note

    origin = note(source, instruction)
    other = note(question, answer, "b")
    projected = article_note(other)
    assert projected.comparison_terms == (term,) and term not in projected.concept_terms
    [prior] = build_wiki([origin]).gaps
    for data in ([other, origin], [origin, other]):
        for locale in ("zh-CN", "en"):
            result = build_wiki(data, locale=locale)
            [gap] = result.gaps
            assert (gap.target, gap.id) == (term, prior.id)
            assert gap.possible_explanations == ("b",)
            assert not result.relations
    held = other.model_copy(update={"status": "invalid"})
    assert build_wiki([origin, held]).gaps == (prior,)
    different = other.candidate.model_copy(update={"scope": "other"})
    assert build_wiki([origin, other.model_copy(update={"candidate": different})]).gaps == (prior,)


@pytest.mark.parametrize(
    "question,answer,term",
    [
        (
            "In trunk design, what does a latch mean?",
            "A cabinet latch is a fitting that holds a door closed.",
            "latch",
        ),
        ("What is a letter opener?", "A letter opener is a blade for cutting envelopes.", "opener"),
        ("What is a wagon's rim?", "The rim of a bicycle is the outer ring of a wheel.", "rim"),
        ("What is a key?", "A key key is the most important item.", "key"),
        ("在机械制图中，支架是什么？", "车辆中的支架是承受载荷的部件。", "支架"),
        ("机械的支架是什么？", "车辆的支架是承受载荷的部件。", "支架"),
        ("机械的支架是什么？", "机械的支架是第七页的标题。", "支架"),
        ("如何安装支架？", "机械中的支架是承受载荷的部件。", "支架"),
    ],
)
def test_weak_options_need_independent_agreement_of_head_and_modifier(question, answer, term):
    from shiwen.knowledge.wiki import article_note

    assert term not in article_note(note(question, answer)).comparison_terms


def test_a_weak_sense_cannot_displace_or_extend_a_specific_assignment():
    source = note("In cabinet design, what should I learn?", "First understand a latch.")
    weak = note(
        "In cabinet design, what does a latch do?", "A cabinet latch holds the door closed.", "b"
    )
    real = note("In cabinet design, what is a latch?", "A latch is a fastener for a door.", "c")
    assert build_wiki([source, weak]).gaps == build_wiki([source]).gaps
    actual = build_wiki([source, weak, real])
    assert not actual.gaps
    assert [(r.from_id, r.to_id) for r in actual.relations] == [("a", "c")]


def test_manual_changes_need_fresh_evidence_to_supply_an_extra_sense():
    from shiwen.knowledge.wiki import article_note

    requested = note(
        "In cabinet design, what does a latch do?", "A cabinet latch holds the door closed."
    )
    assert article_note(requested).comparison_terms == ("latch",)
    for update in (
        {"question": "In cabinet design, what is the function of a latch?"},
        {"answer": "A cabinet latch holds a door firmly in place."},
    ):
        changed = requested.candidate.model_copy(update=update)
        assert not article_note(requested.model_copy(update={"candidate": changed})).comparison_terms


@pytest.mark.parametrize(
    ("question", "answer", "defined", "candidate", "needed"),
    [
        ("光学中，什么是焦距？", "焦距是镜头光学中心与焦点之间的距离。", "焦距", "", ""),
        ("在织布机上，梭子有什么作用？", "梭子用于带动纬线穿过经线之间的空隙。", "", "梭子", ""),
        ("什么是谷粒？", "需要先理解种皮。", "", "", "种皮"),
        ("In chemistry, what is a flask?", "A flask is a vessel with a narrow neck.", "flask", "", ""),
        ("What does a mast do?", "A mast supports the sails of a vessel.", "", "mast", ""),
        (
            "Why should I cool clay slowly?",
            "First understand thermal stress. Gradual cooling makes cracking less likely.",
            "",
            "",
            "thermal stress",
        ),
    ],
)
def test_definition_and_comparison_share_one_read_without_mixing_roles(
    question, answer, defined, candidate, needed
):
    from shiwen.knowledge.concepts import comparison_terms, explained_terms, labels, prerequisites
    from shiwen.knowledge.definitions import study_definitions

    card = note(question, answer).candidate
    terms = labels(card)
    needs = prerequisites(card)
    verified, field, options = study_definitions(card, terms, needs)
    assert needs == ((needed,) if needed else ())
    assert verified == ((defined,) if defined else ())
    assert options == ((candidate,) if candidate else ())
    assert bool(field) is bool(defined)
    assert explained_terms(card, terms) == (verified, field)
    assert comparison_terms(card, verified) == options


@pytest.mark.parametrize("role", ["user", "assistant"])
def test_comparison_requires_both_original_quotes_on_each_read(role):
    from shiwen.knowledge.concepts import labels
    from shiwen.knowledge.definitions import study_definitions

    card = note("What does a mast do?", "A mast supports the sails of a vessel.").candidate
    terms = labels(card)
    assert study_definitions(card, terms, ()) == ((), None, ("mast",))
    partial = card.model_copy(update={"evidence": tuple(e for e in card.evidence if e.role != role)})
    assert study_definitions(partial, terms, ()) == ((), None, ())
    assert study_definitions(card, terms, ()) == ((), None, ("mast",))
