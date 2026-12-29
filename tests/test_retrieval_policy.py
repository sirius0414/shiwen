import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from shiwen.retrieval import Document, init_schema, put_vector, search, upsert


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as connection:
        init_schema(connection)
        yield connection


def lookup(db, query, **kwargs):
    return search(db, query, scope_ids=["coral"], **kwargs)


def record(db, title, **kwargs):
    doc = Document(
        "memo-a", "version", "coral", title, body="Synthetic reference", verified=True, **kwargs
    )
    upsert(db, doc)
    return doc


def test_explicit_alias_and_original_question_recall(db):
    doc = record(db, "如何从光谱识别元素？", aliases=("How are elements identified in a spectrum?",))
    for query in (doc.text, *doc.aliases):
        [hit] = lookup(db, query)
        assert hit.notify
        assert hit.reuse_answer == (query == doc.text)
        assert hit.relation == "same"
    [generic] = lookup(db, "元素")
    assert not generic.notify and not generic.reuse_answer


def test_insufficient_evidence_and_conflict_are_not_answer_sources(db):
    doc = record(db, "How is screen contrast measured?")
    upsert(db, replace(doc, verified=False))
    [unverified] = lookup(db, doc.text)
    assert unverified.notify and not unverified.reuse_answer
    upsert(db, replace(doc, blocked=True))
    [blocked] = lookup(db, doc.text)
    assert not blocked.notify and not blocked.reuse_answer
    assert blocked.relation == "needs_review" and "blocked" in blocked.differences
    upsert(db, replace(doc, body=""))
    assert not lookup(db, doc.text)[0].reuse_answer


def test_ambiguous_candidates_do_not_trigger_even_with_limit_one(db):
    doc = record(db, "如何校准天平读数？")
    upsert(db, replace(doc, doc_id="memo-b", body="A different reference"))
    hits = lookup(db, doc.text)
    assert len(hits) == 2 and not any(h.notify or h.reuse_answer for h in hits)
    [top] = lookup(db, doc.text, limit=1)
    assert not top.notify and not top.reuse_answer
    assert lookup(db, doc.text, exclude_ids=["memo-a"])[0].notify


@pytest.mark.parametrize(
    ("before", "after", "difference"),
    [
        ("预发环境的错误率如何监测？", "生产环境的错误率如何监测？", "environment"),
        ("How do I install the driver on Linux?", "How do I install the driver on Windows?", "object"),
        ("工具第二版支持相册同步吗？", "工具第三版支持相册同步吗？", "version"),
        ("邮件转发会保留签名。", "邮件转发不会保留签名。", "negation"),
        ("建议调整采样间隔为三秒。", "已经把采样间隔调整为三秒。", "conditions"),
        ("水温低是降雪的充分条件吗？", "降雪是水温低的充分条件吗？", "conditions"),
        ("记录频率是每五分钟一次。", "记录频率是每十五分钟一次。", "quantity"),
        (
            "The test profile supports exports.",
            "The test profile does not support exports.",
            "negation",
        ),
    ],
)
def test_similar_text_and_identical_vectors_do_not_override_conditions(db, before, after, difference):
    doc = record(db, before)
    put_vector(
        db,
        scope_id=doc.scope_id,
        doc_type=doc.doc_type,
        doc_id=doc.doc_id,
        revision=doc.revision,
        model="short",
        vector=[1, 2, 3],
    )
    [hit] = lookup(db, after, model="short", query_vector=[1, 2, 3])
    assert difference in hit.differences
    assert not hit.notify and not hit.reuse_answer


def test_duration_comparison_and_missing_qualification(db):
    doc = record(db, "观测周期为两分钟。")
    [same_duration] = lookup(db, "观测周期为120秒。")
    assert "quantity" not in same_duration.differences
    upsert(db, replace(doc, conditions="夜间观测"))
    [missing] = lookup(db, doc.text)
    assert "conditions" in missing.differences
    assert not missing.notify and not missing.reuse_answer


@pytest.mark.parametrize(
    ("query", "reason"),
    [
        ("我忘了观测月相的方法", "forgot"),
        ("请确认观测月相的方法", "confirm"),
        ("详细解释观测月相的方法", "deeper"),
        ("在新环境观测月相的方法", "new_context"),
        ("我看不懂观测月相的方法", "not_understood"),
        ("如何应用观测月相的方法", "application"),
        ("观测月相的方法已经过时", "obsolete"),
        ("帮我修改观测月相的方法", "procedure"),
        ("观测月相的方法需要哪些前置知识", "prerequisite"),
        ("直接给观测月相的方法", "urgent"),
        ("观测月相的方法", "unknown"),
    ],
)
def test_intent_is_only_a_query_classification(db, query, reason):
    record(db, "观测月相的方法")
    before = db.total_changes
    [hit] = lookup(db, query)
    assert hit.intent == reason
    if reason not in {"forgot", "unknown"}:
        assert not hit.notify and not hit.reuse_answer
    assert db.total_changes == before


def test_large_text_index_covers_chunk_boundaries_and_last_line(db):
    content = ("3" * 8191) + "测量误差" + ("光" * 40000) + "落日时刻"
    record(db, content)
    for query in ("测量", "落日时刻"):
        [hit] = lookup(db, query)
        assert not hit.notify and not hit.reuse_answer


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("What does the unit mW represent?", "What does the unit MW represent?"),
        ("应使用 a³ 还是 b³ 计算体积？", "应使用 a3 还是 b3 计算体积？"),
        ("校准点的温度为 -8 度是否合理？", "校准点的温度为 +8 度是否合理？"),
        ("筛选星等 ≤ 3 的目标", "筛选星等 ≥ 3 的目标"),
        ("A station receives data from a beacon", "A beacon receives data from a station"),
        ("为文件分组时包含条件一和条件二", "为文件分组时包含条件一或条件二"),
        ("从 4 毫秒切换到 7 毫秒", "从 7 毫秒切换到 4 毫秒"),
        ("How do I call fetchItem in Swift?", "How do I call fetchitem in Swift?"),
    ],
)
def test_retrieval_normalization_cannot_prove_equivalence(db, old, new):
    record(db, old)
    [hit] = lookup(db, new)
    assert not hit.notify and not hit.reuse_answer
    assert hit.relation != "same"


def test_recognized_question_prefix_allows_a_clue_but_no_automatic_answer(db):
    record(db, "怎样测量镜头的焦距？")
    [clue] = lookup(db, "我忘了，怎样测量镜头的焦距？")
    assert clue.notify and clue.intent == "forgot" and not clue.reuse_answer
    [exact] = lookup(db, "怎样测量镜头的焦距?")
    assert exact.notify and exact.reuse_answer


def test_message_title_is_a_search_alias_not_evidence_of_a_repeat(db):
    upsert(db, Document("a", "message", "coral", "光度如何换算？", aliases=("如何测量距离？",)))
    [alias] = lookup(db, "如何测量距离？")
    assert not alias.notify and not alias.reuse_answer


def test_short_topic_aliases_and_case_collisions_stay_searchable_only(db):
    record(db, "How do I measure mV?", aliases=("标尺测量", "How do I measure MV?"))
    for query in ("标尺测量", "How do I measure MV?"):
        [hit] = lookup(db, query)
        assert not hit.notify and not hit.reuse_answer


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("我没忘记曝光的方法，只是想确认光圈设置。", "confirm"),
        ("并非要我再来确认，而是我没理解成像原理。", "not_understood"),
        ("无需重讲操作步骤，我忘了背后的原因。", "forgot"),
        ("我不想听基础知识，想进一步看光路图。", "deeper"),
        ("不是我看不懂，是我不会应用。", "application"),
        ("我并没有忘记拍照方法。", "unknown"),
        ("I haven’t forgotten the details. I just want to verify the exposure.", "confirm"),
        ("I have not forgotten the reason.", "unknown"),
        ("I don't need to confirm this, I forgot what the numbers mean.", "forgot"),
        ("I don't understand the lighting setup.", "not_understood"),
        ("I don't know how to apply this in a dark room.", "application"),
        ("I am not confused but I need a deeper explanation.", "deeper"),
    ],
)
def test_declined_or_negated_intent_is_not_a_positive_signal(query, expected):
    from shiwen.retrieval.policy import intent
    from shiwen.retrieval.terms import folded

    assert intent(folded(query)) == expected
