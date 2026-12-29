import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from shiwen.retrieval import (
    Document,
    clear_vectors,
    delete,
    delete_rows,
    delete_scope,
    fts_available,
    init_schema,
    list_pending_vectors,
    put_vector,
    rebuild,
    search,
    upsert,
)


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        init_schema(connection)
        connection.commit()
        yield connection


def lookup(db, q, **kwargs):
    return search(db, q, scope_ids=["atlas"], **kwargs)


def attach(db, doc, values=(1, 0), model="space-a"):
    return put_vector(
        db,
        scope_id=doc.scope_id,
        doc_type=doc.doc_type,
        doc_id=doc.doc_id,
        revision=doc.revision,
        model=model,
        vector=values,
    )


def test_transaction_owner_controls_source_and_projection(db):
    db.execute("CREATE TABLE flags(x TEXT NOT NULL)")
    db.execute("INSERT INTO flags VALUES(?)", ("created",))
    init_schema(db)
    doc = Document("note-a", "message", "atlas", "修改光圈对景深的影响")
    assert upsert(db, doc)
    assert attach(db, doc)
    assert lookup(db, "景深")
    db.rollback()
    assert db.execute("SELECT x FROM flags").fetchone() is None
    assert not lookup(db, "景深")
    assert db.execute("SELECT count(*) FROM search_vectors").fetchone()[0] == 0


def test_contentless_rebuild_replacement_and_delete(db):
    doc = Document("v1", "version", "atlas", "焦距", body="画面中心标尺", aliases=["field of view"])
    assert upsert(db, doc)
    assert not upsert(db, doc)
    before = lookup(db, "标尺")
    assert before and lookup(db, "field of view")
    assert rebuild(db) == (1 if fts_available(db) else 0)
    assert lookup(db, "标尺") == before
    new = replace(doc, body="镜头成像范围", aliases=(), revision=2)
    assert upsert(db, new)
    assert not lookup(db, "标尺")
    assert not lookup(db, "field of view")
    assert lookup(db, "成像")
    if fts_available(db):
        db.execute("INSERT INTO search_terms(search_terms) VALUES('integrity-check')")
    assert delete(db, "v1", "version") == 1
    assert not lookup(db, "焦距")
    assert not delete(db, "v1")
    if fts_available(db):
        assert db.execute("SELECT count(*) FROM search_terms").fetchone()[0] == 0


@pytest.mark.parametrize("q", ["景", "景深", "距与景", "Ｆ／２．８", "f/2", "IMG_7", "C++", "３：２"])
def test_literal_han_identifiers_and_width_variants(db, q):
    doc = Document("a", "message", "atlas", "焦距与景深", "F/2.8，文件 IMG_712，C++，画幅 3:2")
    upsert(db, doc)
    assert lookup(db, q)[0].doc_id == "a"


def test_query_text_is_not_a_match_expression(db):
    upsert(db, Document("a", "message", "atlas", "Interstellar clouds", "Gas cloud sampling"))
    for q in ('""', "' OR 1=1 --", "(-*NEAR/*)", "allowed:s00", "    ", "*", "?", "合成“查询"):
        assert lookup(db, q) == []
    assert lookup(db, "gas")[0].doc_id == "a"


def test_scopes_exclusions_and_kinds_apply_before_candidate_limit(db):
    for number in range(130):
        forbidden = Document(str(number), "version", "denied", "焦距", "禁止引用")
        upsert(db, forbidden)
        attach(db, forbidden)
    doc = Document("allowed", "message", "atlas", "关于焦距的问题")
    upsert(db, doc)
    upsert(db, replace(doc, doc_type="version"))
    upsert(db, replace(doc, doc_id="hidden", text="焦距"))
    hits = lookup(
        db,
        "焦距",
        exclude_ids=["hidden"],
        doc_types={"message"},
        limit=1,
        query_vector=(1, 0),
        model="space-a",
    )
    assert [(h.doc_id, h.scope_id, h.doc_type) for h in hits] == [("allowed", "atlas", "message")]
    assert not lookup(db, "禁止引用", model="space-a", query_vector=(1, 0))
    assert not search(db, "焦距", scope_ids=[])
    assert not lookup(db, "焦距", doc_types=[])
    assert not lookup(db, "焦距", limit=0)
    with pytest.raises(TypeError):
        search(db, "焦距", scope_ids="atlas")


def test_scope_removal_does_not_touch_independent_documents(db):
    for scope_id in ("atlas", "borealis"):
        for kind in ("message", "version"):
            doc = Document("common", kind, scope_id, "镜头畸变")
            upsert(db, doc)
            assert attach(db, doc)
    assert delete(db, "common", scope_id="borealis", doc_type="message") == 1
    assert delete_scope(db, "atlas") == 2
    assert lookup(db, "镜头") == []
    [hit] = search(db, "镜头", scope_ids=["atlas", "borealis"])
    assert hit.scope_id == "borealis" and hit.doc_type == "version"
    assert db.execute("SELECT count(*) FROM search_vectors").fetchone()[0] == 1
    assert delete(db, "common") == 1
    assert db.execute("SELECT count(*) FROM search_vectors").fetchone()[0] == 0


def test_missing_fts5_uses_scope_filtered_lexical_fallback():
    class NoFTS(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if "CREATE VIRTUAL TABLE search_terms" in sql:
                raise sqlite3.OperationalError("no such module: fts5")
            return super().execute(sql, *args, **kwargs)

    with closing(sqlite3.connect(":memory:", factory=NoFTS)) as connection:
        init_schema(connection)
        assert not fts_available(connection)
        upsert(connection, Document("a", "message", "atlas", "梯度下降"))
        upsert(connection, Document("b", "message", "elsewhere", "gradient"))
        [hit] = lookup(connection, "gradient")
        assert hit.doc_id == "a"
        assert not hit.notify and not hit.reuse_answer
        assert delete_scope(connection, "atlas") == 1
        assert not lookup(connection, "gradient")


def test_stale_vectors_rejected_and_identical_updates_reused(db):
    doc = Document("a", "message", "atlas", "月球轨道", revision="r1")
    upsert(db, doc)
    denied = replace(doc, scope_id="elsewhere")
    blocked = replace(doc, doc_id="b", blocked=True)
    upsert(db, denied)
    upsert(db, blocked)
    pending = {"scope_ids": ["atlas"], "model": "space-a"}
    assert list_pending_vectors(db, **pending) == [doc]
    assert attach(db, doc)
    assert not attach(db, blocked)
    assert not upsert(db, doc)
    upsert(db, replace(doc, verified=True))
    assert list_pending_vectors(db, **pending) == []
    assert len(list_pending_vectors(db, scope_ids=["atlas"], model="space-b")) == 1
    updated = replace(doc, revision="r2", body="轨道倾角")
    upsert(db, updated)
    assert not attach(db, doc)
    assert list_pending_vectors(db, **pending) == [updated]
    assert not lookup(db, "Saturn", model="space-a", query_vector=(1, 0))
    assert attach(db, updated)
    assert attach(db, updated, model="space-b")
    assert clear_vectors(db, scope_id="elsewhere") == 0
    assert clear_vectors(db, model="space-b") == 1
    assert clear_vectors(db, scope_id="atlas", model="space-a") == 1
    assert not clear_vectors(db)


@pytest.mark.parametrize(
    "vector", [[], [0.0, 0.0], [True], [float("inf")], [float("nan")], ["1"], [1.0] * 16385]
)
def test_vector_validation_and_lexical_degradation(db, vector):
    doc = Document("m", "message", "atlas", "光学成像")
    upsert(db, doc)
    with pytest.raises(ValueError):
        attach(db, doc, values=vector)
    assert lookup(db, "成像", model="space-a", query_vector=vector)


def test_exact_cosine_and_space_isolation(db):
    docs = [
        Document(label, "version", "atlas", text, verified=True, body="recorded")
        for label, text in (("a", "红外感光"), ("b", "星等估测"), ("c", "角速度"))
    ]
    for doc, vector in zip(docs, ((-1, 0), (8, 6), (0, 3)), strict=True):
        upsert(db, doc)
        attach(db, doc, vector)
    with pytest.raises(ValueError, match="dimension"):
        attach(db, docs[0], (1, 2, 3))
    assert not lookup(db, "magnitude", model="space-b", query_vector=(0, 1))
    assert not lookup(db, "magnitude", model="space-a", query_vector=(1, 2, 3))
    hits = lookup(db, "magnitude", model="space-a", query_vector=(0, 10))
    assert [x.doc_id for x in hits] == ["c", "b"]
    assert hits[0].score > hits[1].score > 0
    assert all(not x.notify and not x.reuse_answer for x in hits)
    assert lookup(db, "红外", model="space-a", query_vector=(0, 1))[0].doc_id == "a"


def test_partial_update_rolls_back_search_and_embedding(db):
    doc = Document("memo", "message", "atlas", "成像范围")
    upsert(db, doc)
    attach(db, doc)
    db.commit()
    db.execute("""CREATE TRIGGER reject_update BEFORE UPDATE ON search_documents
                  BEGIN SELECT RAISE(ABORT,'controlled failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="controlled failure"):
        upsert(db, replace(doc, text="光圈大小", revision="2"))
    assert lookup(db, "成像")
    assert not lookup(db, "光圈")
    assert lookup(db, "irrelevant", query_vector=(1, 0), model="space-a")


@pytest.mark.parametrize("retained", [0, 1, 850])
def test_bulk_scope_cleanup_preserves_eligible_vectors_and_terms(db, retained):
    doc = Document("a", "message", "atlas", "焦距标尺")
    for i in range(130):
        row = replace(doc, doc_id=str(i))
        upsert(db, row)
        attach(db, row)
    for i in range(retained):
        row = replace(doc, doc_id=str(i), scope_id="kept", text="摄影测光表")
        upsert(db, row)
        attach(db, row)
    assert delete_scope(db, "atlas") == 130
    assert db.execute("SELECT count(*) FROM search_vectors").fetchone()[0] == retained
    assert not search(db, "焦距", scope_ids=["kept", "atlas"])
    assert bool(search(db, "测光", scope_ids=["kept"])) == bool(retained)
    if fts_available(db):
        db.execute("INSERT INTO search_terms(search_terms) VALUES('integrity-check')")
        assert db.execute("SELECT count(*) FROM search_terms").fetchone()[0] == retained


def test_recreated_fts_is_repopulated_from_authorized_projection(db):
    if not fts_available(db):
        pytest.skip("FTS5 unavailable")
    upsert(db, Document("a", "message", "atlas", "月相变化"))
    db.execute("DROP TABLE search_terms")
    init_schema(db)
    assert fts_available(db)
    assert lookup(db, "月相")[0].doc_id == "a"


def test_scope_and_document_filters_handle_unicode_and_grammar_tokens(db):
    scope_id = '示例 "one" OR (-*):x'
    doc = Document("特殊", "message", scope_id, "星等")
    upsert(db, doc)
    upsert(db, replace(doc, doc_id="denied", scope_id="other"))
    [hit] = search(db, "星等", scope_ids=[scope_id])
    assert hit.scope_id == scope_id and hit.doc_id == doc.doc_id


def test_a_blocked_projection_releases_vectors_and_stops_semantic_matching(db):
    doc = Document("k", "version", "atlas", "月球轨道", revision="r1")
    upsert(db, doc)
    assert attach(db, doc)
    assert lookup(db, "satellite", model="space-a", query_vector=(1, 0))
    upsert(db, replace(doc, blocked=True))
    assert db.execute("SELECT count(*) FROM search_vectors").fetchone()[0] == 0
    assert not lookup(db, "satellite", model="space-a", query_vector=(1, 0))
    assert not attach(db, doc)
    upsert(db, doc)
    assert list_pending_vectors(db, scope_ids=["atlas"], model="space-a") == [doc]


def test_an_expired_ranking_budget_never_returns_partial_order(db):
    upsert(db, Document("a", "message", "atlas", "月球轨道"))
    with pytest.raises(TimeoutError):
        lookup(db, "月球", deadline=0)
    assert lookup(db, "月球")


@pytest.mark.parametrize("selected", [2, 128, 1050])
def test_subsets_delete_transactionally_from_a_cursor(db, selected):
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    for i in range(1100):
        doc = Document(str(i), "version", "atlas", "红外" if i < selected else "可见光")
        upsert(db, doc)
        assert attach(db, doc)
    db.execute("CREATE TEMP TABLE rm_index(id INTEGER PRIMARY KEY)")
    db.execute("INSERT INTO rm_index SELECT row_id FROM search_documents WHERE text='红外'")
    with pytest.raises(ValueError):
        delete_rows(db, [1, False])
    assert lookup(db, "红外")
    assert delete_rows(db, (row[0] for row in db.execute("SELECT id FROM rm_index"))) == selected
    assert not lookup(db, "红外")
    assert lookup(db, "可见光")
    assert db.execute("SELECT count(*) FROM search_vectors").fetchone()[0] == 1100 - selected
    assert db.execute("SELECT count(*) FROM temp.search_removing").fetchone()[0] == 0
    assert not delete_rows(db, [])
    assert db.in_transaction
    if fts_available(db):
        db.execute("INSERT INTO search_terms(search_terms) VALUES('integrity-check')")


def test_subsets_reject_unscoped_row_ids(db):
    with pytest.raises(ValueError):
        delete_rows(db, [1])


def test_candidate_subset_precedes_lexical_and_vector_limits(db):
    for i in range(130):
        doc = Document(str(i), "message", "atlas", "怎么校准仪器？")
        upsert(db, doc)
        assert attach(db, doc)
    chosen = {"include_ids": ["124", "128"], "exclude_ids": ["124"], "limit": 1}
    assert lookup(db, "怎么校准仪器？", **chosen)[0].doc_id == "128"
    assert lookup(db, "spectrum", query_vector=(1, 0), model="space-a", **chosen)[0].doc_id == "128"
    assert not lookup(db, "校准", include_ids=[])
    assert not lookup(db, "校准", include_ids=["180"])
    with pytest.raises(TypeError):
        lookup(db, "校准", include_ids="128")


def test_row_refresh_tolerates_missing_postings_and_preserves_vectors(db):
    from shiwen.retrieval import refresh_rows

    if not fts_available(db):
        pytest.skip("FTS5 unavailable")
    docs = [
        Document(str(i), "message", "atlas", "观测" + word)
        for i, word in enumerate(("星云", "轨道", "经纬度"))
    ]
    for doc in docs:
        upsert(db, doc)
        assert attach(db, doc)
    keys = [r[0] for r in db.execute("SELECT row_id FROM search_documents ORDER BY row_id")]
    db.execute("INSERT INTO search_terms(search_terms) VALUES('delete-all')")
    assert not lookup(db, "星云")
    assert refresh_rows(db, [keys[0], keys[0], keys[1], 999999]) == 2
    assert lookup(db, "星云") and lookup(db, "轨道")
    assert not lookup(db, "经纬度")
    assert refresh_rows(db, keys[1:]) == 2
    assert all(lookup(db, word) for word in ("星云", "轨道", "经纬度"))
    assert db.execute("SELECT count(*) FROM search_vectors").fetchone()[0] == 3
    assert db.in_transaction
    db.execute("INSERT INTO search_terms(search_terms) VALUES('integrity-check')")


def test_secure_deletion_across_committed_segments(db, monkeypatch):
    from shiwen.retrieval import index

    if not fts_available(db):
        pytest.skip("FTS5 unavailable")
    monkeypatch.setattr(index, "_LEGACY_SECURE_DELETE", True)
    for i in range(2):
        for kind in ("message", "version"):
            upsert(db, Document(str(i), kind, "atlas", "记录" + str(i), body="样本" + str(i)))
        db.commit()
    assert delete(db, "0") == 2
    db.commit()
    assert [r[0] for r in db.execute("PRAGMA integrity_check")] == ["ok"]
    db.execute("INSERT INTO search_terms(search_terms) VALUES('integrity-check')")
    assert {h.doc_id for h in lookup(db, "记录")} == {"1"}
    assert delete_scope(db, "atlas") == 2
    db.commit()
    assert [r[0] for r in db.execute("PRAGMA integrity_check")] == ["ok"]
    upsert(db, Document("later", "message", "atlas", "另一记录"))
    db.commit()
    upsert(db, Document("later", "message", "atlas", "替换记录"))
    db.commit()
    assert [r[0] for r in db.execute("PRAGMA integrity_check")] == ["ok"]


def test_scope_windows_are_applied_before_ranking_and_current_authority_after(db):
    from shiwen.retrieval import Selection, neighbors

    db.execute("CREATE TABLE granted(scope_id TEXT,id TEXT)")
    for key, stamp in (
        ("new", 10),
        ("current", 13),
        ("expired", 9),
        ("unknown", None),
        ("revoked", 11),
    ):
        doc = Document(key, "message", "atlas", "orchid", occurred_at=stamp)
        upsert(db, doc)
        assert attach(db, doc)
        if key != "revoked":
            db.execute("INSERT INTO granted VALUES('atlas',?)", (key,))
    for scopes in ((("atlas", 10),), (("atlas", 10), ("other", 15))):
        window = Selection("granted", "id", scopes)
        assert [h.doc_id for h in lookup(db, "orchid", selection=window)] == ["current", "new"]
        hits = lookup(
            db,
            "unknown words",
            vector_selection=window,
            vector_scope_ids=["atlas"],
            model="space-a",
            query_vector=[1, 0],
        )
        assert {h.doc_id for h in hits} == {"current", "new"}
        assert [
            k
            for k, _ in neighbors(
                db, scope_id="atlas", doc_id="new", doc_type="message", selection=window
            )
        ] == ["current"]
        assert not neighbors(
            db, scope_id="atlas", doc_id="expired", doc_type="message", selection=window
        )
    with pytest.raises(ValueError):
        Selection("not a view", "id", (("atlas", 1),))


def test_empty_scope_intersections_fail_closed_even_for_neighbor_queries(db):
    from shiwen.retrieval import Selection, neighbors

    doc = Document("sample", "message", "atlas", "orchid", occurred_at=10)
    upsert(db, doc)
    assert attach(db, doc)
    # Revoked access must short-circuit before trying to resolve a source view.
    closed = Selection("removed", "id", ())
    assert lookup(db, "orchid", selection=closed) == []
    assert not neighbors(db, scope_id="atlas", doc_id=doc.doc_id, doc_type="message", selection=closed)
    opening = Selection("removed", "id", (("atlas", 0),))
    assert not search(db, "orchid", scope_ids=[], selection=opening)
    assert not lookup(db, "orchid", include_ids=[], selection=opening)


def test_malformed_vector_storage_can_be_rebuilt_without_blocking_literal_search(db):
    doc = Document("sample", "message", "atlas", "orchid", occurred_at=10)
    upsert(db, doc)
    assert attach(db, doc)
    # A legacy SQLite BLOB column may hold text of the expected length.
    db.execute("UPDATE search_vectors SET embedding='abcdefgh'")
    options = {"query_vector": [1, 0], "model": "space-a"}
    assert not lookup(db, "flower", **options)
    assert [h.doc_id for h in lookup(db, "orchid", **options)] == ["sample"]
    pending = list_pending_vectors(db, scope_ids=["atlas"], model="space-a")
    assert [item.doc_id for item in pending] == ["sample"]
    assert attach(db, doc)
    assert [h.doc_id for h in lookup(db, "flower", **options)] == ["sample"]


@pytest.mark.parametrize(
    "single,many",
    [
        ("stencil", "stencils"),
        ("gallery", "galleries"),
        ("sketch", "sketches"),
        ("brush", "brushes"),
        ("process", "processes"),
        ("archive", "archives"),
    ],
)
@pytest.mark.parametrize("use_fts", [False, True])
def test_word_number_is_only_a_recall_signal(db, single, many, use_fts):
    for scope in ("atlas", "elsewhere"):
        for word in (single, many):
            doc = Document(word, "version", scope, word, body="Study note", verified=True)
            upsert(db, doc)
    if not use_fts:
        db.execute("DELETE FROM search_format")
    for direct, variant in ((single, many), (many, single)):
        literal, related = lookup(db, direct)
        assert (literal.doc_id, related.doc_id) == (direct, variant)
        assert literal.score > related.score > 0
        assert related.relation != "same"
        assert not related.notify and not related.reuse_answer
        assert not related.terms


def test_inflections_do_not_change_identifiers_or_displace_literal_terms():
    from shiwen.retrieval.terms import features, inflected_matches, query_tokens

    for token in ("field_names", "field.names", "analysis", "part32", "示例", "C++", "name/key"):
        parsed = features(token)
        assert query_tokens(parsed) == parsed.tokens
    long = features(" ".join(f"doc{n}" for n in range(70)) + " stencils")
    assert query_tokens(long) == long.tokens[:64]
    assert inflected_matches(frozenset(["rush", "rushes"]), frozenset(["rushes"])) == 0
