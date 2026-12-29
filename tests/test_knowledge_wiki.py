from __future__ import annotations

import pytest

from shiwen.knowledge import Message, WikiEntry, analyze_turn, build_wiki


def entry(key, question, answer, *, status="pending", version="v1", modified=0):
    prompt = Message(ref=f"{key}-u", role="user", text=question)
    response = Message(ref=f"{key}-a", role="assistant", text=answer)
    part = analyze_turn(prompt, [response] if answer else []).parts[0]
    return WikiEntry(
        knowledge_id=key, version_id=version, candidate=part, status=status, updated_at=modified
    )


def test_reading_projection_does_not_change_after_replay_or_language_change():
    lens = entry(
        "lens", "How does refraction work?", "A ray bends because the speed changes.", modified=64
    )
    second = entry("focus", "What is the focal length?", "A focal length is a distance.", modified=65)
    en = build_wiki([lens, second], locale="en")
    zh = build_wiki([second, lens, lens], locale="zh-CN")
    assert len(en.topics) == len(zh.topics) == 1
    assert en.topics[0].updated_at == 65
    assert en.topics[0].id == zh.topics[0].id == "optics"
    assert set(en.topics[0].knowledge_ids) == {"lens", "focus"}
    assert en.topics[0].title != zh.topics[0].title
    assert en.gaps[0].id == zh.gaps[0].id
    assert en.gaps[0].title != zh.gaps[0].title
    assert en == build_wiki([second, lens], locale="en")
    assert en.gaps[0].title not in en.topics[0].summary
    assert en.gaps[0].knowledge_id == lens.knowledge_id


def test_suggestions_are_dismissible_and_do_not_imply_deficiency():
    first = entry("l", "Why does refraction happen?", "A ray bends because the speed changes.")
    wiki = build_wiki([first], locale="en", namespace="a")
    assert len(wiki.gaps) == 1
    assert "available conversations" in wiki.gaps[0].reason
    other = build_wiki([first], locale="en", namespace="b")
    assert wiki.gaps[0].id != other.gaps[0].id
    suppressed = build_wiki([first], locale="en", dismissed_gaps=[wiki.gaps[0].id], namespace="a")
    assert not suppressed.gaps and suppressed.topics == wiki.topics
    assert not build_wiki([]).gaps


def test_unsupported_mentions_do_not_close_an_unanswered_goal():
    prompt = entry("r", "光线为何发生折射？", "介质不同会导致光速变化。")
    mention = entry("m", "什么是光谱？", "这份记录只列出了色散这个词，没有给出解释。")
    no_answer = entry("n", "什么是色散？", "")
    resolved = entry("s", "什么是色散？", "不同波长传播速度不同，导致折射角度不同。")
    before = build_wiki([prompt])
    assert len(before.gaps) == 1 and before.gaps[0].target == "dispersion"
    assert build_wiki([prompt, no_answer, mention]).gaps == before.gaps
    assert not build_wiki([prompt, resolved]).gaps
    assert build_wiki([prompt, resolved.model_copy(update={"status": "conflict"})]).gaps == before.gaps


def test_explicit_prerequisite_outside_the_builtin_topics():
    note = entry("notes", "How do I read a nautical chart?", "First understand contour lines.")
    result = build_wiki([note], locale="en")
    assert len(result.gaps) == 1
    assert "contour lines" in result.gaps[0].title
    meaning = entry("map", "What are contour lines?", "They connect locations of equal elevation.")
    assert not build_wiki([note, meaning]).gaps


def test_cross_topic_analogy_needs_both_active_sources():
    first = entry("a", "Why stagger cache expiry?", "Staggering expiration spreads the workload.")
    second = entry("b", "How does retry jitter work?", "Random backoff spreads requests over time.")
    result = build_wiki([first, second], locale="en")
    assert len(result.topics) == 2 and len(result.relations) == 1
    link = result.relations[0]
    assert {link.from_id, link.to_id} == {"a", "b"} and link.kind == "analogy"
    assert link.reason and link.boundary and not link.confirmed
    assert not build_wiki([first]).relations
    assert not build_wiki([first, second], dismissed_links=[link.id]).relations
    for status in ("conflict", "updated", "invalid", "stale", "missing"):
        reduced = build_wiki([first, second.model_copy(update={"status": status})])
        assert not reduced.relations
        assert reduced.topics[0].knowledge_ids == ("a",)
        assert all(second.candidate.answer not in topic.summary for topic in reduced.topics)


def test_topic_only_repetition_does_not_create_specific_analogy():
    first = entry("a", "What is a cache entry?", "A cache stores data for later access.")
    second = entry("b", "What is a retry?", "A retry is a repeated operation.")
    assert not build_wiki([first, second]).relations


def test_a_revised_topic_does_not_change_an_independent_topic():
    first = entry(
        "optic", "Why does refraction occur?", "The speed of light differs across media.", modified=8
    )
    second = entry("audio", "声波是什么？", "声波是由介质振动传递的波。", modified=9)
    newer = entry("audio", "声波是什么？", "声波是由介质振动形成的机械波。", version="v2", modified=12)
    old_wiki = build_wiki([first, second])
    new_wiki = build_wiki([first, newer])
    assert {t.id: t for t in old_wiki.topics}["optics"] == {t.id: t for t in new_wiki.topics}["optics"]
    assert old_wiki.topics[0].summary != new_wiki.topics[0].summary
    with pytest.raises(ValueError, match="multiple_active_versions"):
        build_wiki([newer, second])


def test_unresolved_answers_are_hidden_from_topic_summary():
    note = entry("a", "Why is the photo underexposed?", "It was the shutter speed.", status="conflict")
    (article,) = build_wiki([note]).topics
    assert article.knowledge_ids == ("a",)
    assert note.candidate.answer not in article.summary


def test_open_topic_uses_exact_term_and_preserves_language_boundaries():
    a = entry("a", "什么是拓印？", "将纹样转印到纸面，可以保留表面的细节。")
    b = entry("b", "拓印如何定位？", "沿两条标记边对齐可以减少纸张偏移。")
    c = entry("c", "What is marbling?", "A floating pattern is transferred to a sheet.")
    zh = build_wiki([a, b, c])
    en = build_wiki([a, b, c], locale="en")
    assert {t.title: t.knowledge_ids for t in zh.topics} == {"拓印": ("a", "b"), "marbling": ("c",)}
    assert [t.id for t in zh.topics] == [t.id for t in en.topics]
    assert [t.title for t in zh.topics] == [t.title for t in en.topics]


def test_link_a_grounded_prerequisite_then_reopen_on_conflict_or_loss():
    chart = entry(
        "a", "How do I interpret relief shading?", "This requires an understanding of elevation."
    )
    prerequisite = entry(
        "b", "What is elevation?", "Elevation describes height relative to a reference."
    )
    (gap,) = build_wiki([chart], locale="en").gaps
    assert gap.knowledge_id == "a" and "elevation" in gap.title
    result = build_wiki([chart, prerequisite], locale="en")
    assert not result.gaps
    (edge,) = result.relations
    assert edge.from_id == "a" and edge.to_id == "b" and edge.kind == "prerequisite"
    restored = build_wiki([chart, prerequisite.model_copy(update={"status": "conflict"})], locale="en")
    assert restored.gaps == (gap,) and not restored.relations
    mention = entry("m", "What is elevation?", "It is only mentioned here without further explanation.")
    assert build_wiki([chart, mention], locale="en").gaps == (gap,)


def test_a_condition_can_prompt_without_inventing_an_explanation():
    original = "The stamp can be reused. Only if the ink is dry."
    stamp = entry("stamp", "How do I reuse the stamp?", original)
    (gap,) = build_wiki([stamp], locale="en").gaps
    assert "Only if the ink is dry." in gap.title
    explained = entry("stamp", "How do I reuse the stamp?", original + " This prevents ink transfer.")
    assert not build_wiki([explained], locale="en").gaps


def test_open_question_stops_prompting_when_same_subject_is_answered():
    q = "How does a rain gauge work?"
    missing = entry("m", q, "", status="missing")
    unresolved = build_wiki([missing])
    (gap,) = unresolved.gaps
    assert gap.title == q and gap.topic_id == unresolved.topics[0].id
    answer = entry("a", q, "A funnel directs rain into a graduated tube.")
    assert not build_wiki([missing, answer]).gaps
    assert not build_wiki([entry("today", "Where is my ticket today?", "", status="missing")]).gaps
    assert not build_wiki([entry("secret", "Where is my password?", "", status="missing")]).gaps


@pytest.mark.parametrize(
    ("question", "answer", "topic"),
    [
        ("Why do prisms bend light?", "The refractive index is different.", "optics"),
        ("如何调整快门速度？", "放慢快门可以改变记录时间。", "optics"),
        ("星轨为何沿弧线移动？", "地球自转让星空产生视运动。", "astronomy"),
        (
            "When is the moon visible?",
            "It depends on its position relative to the observer.",
            "astronomy",
        ),
        ("What is a glacier?", "A glacier is a moving mass of ice.", "earth"),
        ("什么是方言？", "方言是区域内使用的语言变体。", "language"),
        ("What is narrative voice?", "The voice is the perspective telling a story.", "writing"),
        ("为什么陶瓷会开裂？", "收缩不均会形成应力。", "art"),
        ("How does kneading affect dough?", "It aligns the gluten network.", "food"),
        ("怎样判断盆栽是否需要浇水？", "先观察土壤含水情况。", "garden"),
    ],
)
def test_broad_subjects_preserve_context(question, answer, topic):
    card = entry("q", question, answer).candidate
    assert card.topic == topic


def test_a_term_in_the_answer_does_not_by_itself_define_it():
    first = entry("t", "How do I align a relief map?", "First understand contour lines.")
    second = entry("b", "What does this legend include?", "The legend lists contour lines.")
    aliases = second.candidate.model_copy(update={"aliases": ("contour lines",)})
    result = build_wiki([first, second.model_copy(update={"candidate": aliases})], locale="en")
    assert len(result.gaps) == 1 and not result.relations


def test_same_limit_with_explicit_explanation_closes_boundary_prompt():
    initial = entry("a", "How do I reuse the stamp?", "Place the stamp back. Only if the ink is dry.")
    explanation = entry("b", "Why should I wait?", "Only if the ink is dry. This prevents smudging.")
    assert len(build_wiki([initial]).gaps) == 1
    assert not build_wiki([initial, explanation]).gaps


@pytest.mark.parametrize(
    "question,answer",
    [
        ("如何辨认岩石？", "不需要先掌握晶体结构。"),
        ("配色如何影响观感？", "观感并不依赖于颜料的价格。"),
        ("How do I mix these colors?", "You do not need to first understand optics."),
        ("How can I read a map?", "You need no prerequisite knowledge."),
        ("水车如何转动？", "需要先了解水流。水流提供水车转动的动力。"),
        (
            "How do I read a drum score?",
            "First understand tempo. Tempo measures the speed of the beat.",
        ),
    ],
)
def test_negated_or_already_explained_prerequisites_are_not_gaps(question, answer):
    assert not build_wiki([entry("score", question, answer)]).gaps


def test_preparation_alone_cannot_be_a_practice_answer():
    q = "如何定位恒星？"
    pre = "先了解地平坐标系。"
    limit = entry("a", q, pre)
    assert not limit.candidate.reviewable
    assert "地平坐标系" in build_wiki([limit]).gaps[0].title
    body = "用高度角和方位角表示恒星的方向。"
    full = entry("a", q, pre + body)
    assert full.candidate.answer == body
    assert pre in full.candidate.conditions and full.candidate.reviewable
    assert {e.quote for e in full.candidate.evidence} == {q, pre, body}


@pytest.mark.parametrize(
    "topic,question,answer",
    [
        ("indexes", "纸质图册的索引是什么？", "索引按首字母列出名称和页码。"),
        ("indexes", "链表的索引是如何计算的？", "沿着节点指针依次前进。"),
        ("indexes", "列表的索引应该怎么理解？", "用数字表示元素的位置。"),
        ("indexes", "What is a book index?", "An index lists subjects with their page numbers."),
        ("retry", "为什么竞赛答题失败后可以重试？", "重试可以让参赛者重新检查题意。"),
        ("optics", "散文中的自然景物如何折射出社会生活？", "作者用花园比喻社会关系。"),
    ],
)
def test_a_model_category_cannot_create_a_technical_gap_without_context(topic, question, answer):
    note = entry("glossary", question, answer)
    assert note.candidate.topic != topic
    wrong = note.candidate.model_copy(update={"origin": "model", "topic": topic})
    assert not build_wiki([note.model_copy(update={"candidate": wrong})]).gaps


@pytest.mark.parametrize(
    "question,answer,goal",
    [
        ("为什么数据库索引能提高查询速度？", "索引减少读取的记录数量。", "tree-range"),
        (
            "Why use an index in a database?",
            "An index reduces the number of records read by a query.",
            "tree-range",
        ),
        ("为什么请求重试宜采用指数退避？", "退避能降低过载时的请求频率。", "idempotency"),
        ("怎样解释光的折射？", "光从空气进入玻璃时传播方向发生变化。", "dispersion"),
    ],
)
def test_contextualized_suggestions_still_offer_positive_followups(question, answer, goal):
    assert build_wiki([entry("apply", question, answer)]).gaps[0].target == goal


@pytest.mark.parametrize(
    "locale,rows",
    [
        (
            "zh-CN",
            [
                ("什么是水彩？", "水彩是以水调和颜料的绘画方式。"),
                ("如何保留水彩的纸白？", "建议在着色前留出反光区域。"),
                ("水彩如何叠色？", "在底色尚未干透时，第二层颜料会晕开。"),
                ("水彩干后是什么样？", "我观察到颜色变浅。"),
                ("水彩如何调出深色？", "不确定哪一种混色方法合适。"),
            ],
        ),
        (
            "en",
            [
                ("What is a glacier?", "A glacier is a moving mass of ice."),
                ("How do I measure a glacier?", "I suggest marking several points before measuring."),
                ("When does a glacier melt?", "If the surface receives enough heat, melting occurs."),
                ("How quickly did the glacier move?", "We measured a shift of 18 centimeters."),
                ("Why did the glacier move?", "I cannot determine the cause."),
            ],
        ),
    ],
)
def test_article_sections_follow_the_questions_and_never_fill_missing_answers(locale, rows):
    notes = [entry(str(i), q, a, modified=i) for i, (q, a) in enumerate(rows)]
    (first,) = build_wiki(notes[:1], locale=locale).topics
    assert [s.kind for s in first.sections] == ["principles"]
    assert notes[0].candidate.answer not in first.summary
    assert notes[0].candidate.question not in first.summary
    assert first.summary
    (topic,) = build_wiki(notes, locale=locale).topics
    assert topic.knowledge_ids == ("4", "3", "2", "1", "0")
    assert [(s.kind, s.knowledge_ids) for s in topic.sections] == [
        ("principles", ("0",)),
        ("methods", ("1",)),
        ("scenarios", ("2",)),
        ("observations", ("3",)),
        ("open", ("4",)),
    ]
    assert all(item.candidate.answer not in topic.summary for item in notes)
    assert topic.sections[0].title == ("Concepts and principles" if locale == "en" else "概念与原理")
    old = notes[0].model_copy(update={"status": "conflict"})
    (disputed,) = build_wiki([old, *notes[1:]], locale=locale).topics
    assert [s.kind for s in disputed.sections] == ["methods", "scenarios", "observations", "open"]
    assert disputed.sections[-1].knowledge_ids == ("4", "0")
    assert disputed.sections[2] == topic.sections[3]
    assert disputed == build_wiki([old, *notes[1:], notes[1]], locale=locale).topics[0]


def test_same_question_under_different_conditions_is_read_together_and_remains_separate():
    question = "水彩如何叠色？"
    wet = entry("a", question, "在纸面还有水分时，第二层颜料会向外扩散。", modified=1)
    edge = entry("b", "水彩如何处理边缘？", "在纸面干燥时，可以使用干净的画笔。", modified=2)
    dry = entry("c", question, "在纸面已经干燥时，第二层颜料会留下较清晰的边缘。", modified=3)
    assert dry.candidate.kind != "observation"
    (topic,) = build_wiki([wet, edge, dry]).topics
    assert topic.knowledge_ids == ("c", "b", "a")
    (group,) = topic.sections
    assert group.kind == "scenarios" and group.knowledge_ids == ("c", "a", "b")
    assert wet.candidate.conditions[0] in topic.summary
    assert dry.candidate.conditions[0] in topic.summary
    assert edge.candidate.conditions[0] not in topic.summary
    assert dry.candidate.answer not in topic.summary
    (fewer,) = build_wiki([edge, dry]).topics
    assert wet.candidate.conditions[0] not in fewer.summary


def test_guide_does_not_move_a_keyword_into_an_unrelated_section_or_repeat_an_answer():
    principle = entry(
        "beam", "Why does a lens change the light path?", "A lens refracts incoming rays."
    )
    method = entry("focus", "摄影如何对焦？", "可以先在明亮处选择对焦点。")
    mixed = method.candidate.model_copy(update={"topic": principle.candidate.topic})
    for locale in ("zh-CN", "en"):
        (topic,) = build_wiki(
            [principle, method.model_copy(update={"candidate": mixed})], locale=locale
        ).topics
        assert topic.summary.index("lens") < topic.summary.index("摄影")
        assert topic.summary.count("lens") == topic.summary.count("摄影") == 1
        assert principle.candidate.answer not in topic.summary
        assert method.candidate.answer not in topic.summary


def test_a_follow_up_retains_only_the_explicitly_bound_earlier_question():
    from shiwen.knowledge import ContextTurn, resolve_context
    from shiwen.knowledge.wiki import article_note

    earlier = ContextTurn(
        Message(ref="previous", role="user", text="How does a pinhole camera work?"),
        (
            Message(
                ref="previous-answer", role="assistant", text="A small hole projects an inverted image."
            ),
        ),
    )
    question = Message(ref="later", role="user", text="When does it work best?")
    replies = [Message(ref="later-answer", role="assistant", text="It works best with strong light.")]
    result = analyze_turn(question, replies)
    current = resolve_context(question, replies, result, history=[earlier]).parts[0]
    note = WikiEntry(knowledge_id="k", version_id="v", candidate=current)
    reading = article_note(note).reading
    assert reading.context_question == earlier.question.text
    assert reading.verbatim and reading.source_count == 4
    assert current.question == question.text and current.answer == replies[0].text
    absent = resolve_context(question, replies, result, history=[]).parts[0]
    unknown = article_note(note.model_copy(update={"candidate": absent})).reading
    assert unknown.section == "open" and not unknown.context_question


def test_rewording_that_was_reviewed_is_separate_from_verbatim_evidence():
    from shiwen.knowledge.wiki import article_note

    source = entry("glass", "What is a glacier?", "A glacier is a moving mass of ice.")
    edited = source.candidate.model_copy(
        update={"origin": "model", "answer": "A glacier moves under gravity."}
    )
    item = source.model_copy(update={"candidate": edited, "status": "confirmed"})
    passage = article_note(item).reading
    assert not passage.verbatim and passage.origin == "model"
    assert not passage.definition
    manual = article_note(item.model_copy(update={"manual": True})).reading
    assert not manual.verbatim and manual.origin == "manual"


def test_an_embedded_fragment_or_a_nonassistant_cannot_be_called_a_verbatim_answer():
    from shiwen.knowledge.wiki import article_note

    original = entry("frame", "What is visible?", "The layered panel does not show a frame.")
    card = original.candidate
    short = card.model_copy(update={"answer": "a frame.", "origin": "model"})
    assert not article_note(original.model_copy(update={"candidate": short})).reading.verbatim
    forged = card.model_copy(
        update={
            "evidence": tuple(
                span.model_copy(update={"role": "user"}) if span.usage == "support" else span
                for span in card.evidence
            )
        }
    )
    unsupported = article_note(original.model_copy(update={"candidate": forged}))
    assert not unsupported.usable and unsupported.reading.section == "open"


def test_a_manual_change_of_modality_is_reflected_without_modifying_the_source_answer():
    from shiwen.knowledge.wiki import article_note

    original = entry("gear", "How do I set up the display?", "I suggest trying a soft light.")
    assert original.candidate.kind == "advice"
    revised = original.candidate.model_copy(
        update={"answer": "We measured the intensity of the light."}
    )
    item = original.model_copy(update={"status": "confirmed", "manual": True, "candidate": revised})
    passage = article_note(item).reading
    assert passage.kind == "observation" and passage.section == "observations"
    assert passage.origin == "manual" and not passage.verbatim
    assert original.candidate.kind == "advice" and original.candidate.answer.startswith("I suggest")
