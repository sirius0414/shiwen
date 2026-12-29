"""Visibility, rank and pagination for the browser's filtered catalog."""

import sqlite3
from contextlib import closing

import pytest

from shiwen import catalog, knowledge, library, projection, retrieval
from shiwen.db import initialize_connection, val

TERM = "仪器校准"


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as connection:
        initialize_connection(connection)
        connection.execute("""INSERT INTO scopes(id,kind,label,account,workspace,project,first_at,retention)
                         VALUES('optics','codex','Optics','workshop','project','light',1,'body')""")
        yield connection


def index_message(db, n, *, old=False, text=TERM):
    mid = f"ask-{n}"
    rid = f"source-{n}"
    db.execute(
        """INSERT INTO messages(id,scope_id,thread_id,external_id,branch,turn_id,role,title,
                    received_at,sent_at,precision,head,domain,status,day)
           VALUES(?,'optics',?,?,'','','user','',?,?,'message',?,?,?,?)""",
        (
            mid,
            mid,
            mid,
            n + 1,
            n + 1,
            rid,
            "Physics" if old else "Lab",
            "ok" if old else "queued",
            "2024-01-01" if old else "2024-01-02",
        ),
    )
    db.execute("INSERT INTO revisions VALUES(?,?,1,?,1,?)", (rid, mid, text, n + 1))
    projection.index_message(db, mid)
    return mid


def test_message_filters_apply_before_the_ranked_window(db):
    target = index_message(db, 0, old=True, text=TERM + "的依据是什么？")
    for i in range(1, 1005):
        index_message(db, i)
    for facet in ({"domain": "Physics"}, {"status": "ok"}, {"day": "2024-01-01"}):
        response = catalog.browse(db, catalog.Filter(query=TERM, **facet), "message")
        assert response["total"] == 1 and not response["limited"]
        assert response["items"][0]["id"] == target
    no_match = catalog.browse(db, catalog.Filter(query=TERM, source="chat"), "message")
    assert no_match["items"] == [] and not no_match["limited"]


def test_paging_reports_only_actual_truncation_and_keeps_the_same_order(db):
    for i in range(1000):
        index_message(db, i)

    def page(offset, limit):
        return catalog.browse(db, catalog.Filter(query=TERM, offset=offset, limit=limit), "message")

    initial = page(0, 5)
    assert initial["total"] == 1000 and not initial["limited"]
    assert initial["items"][0]["id"] == "ask-999"
    index_message(db, 1000)
    first = page(0, 100)
    tail = page(900, 100)
    assert first["total"] == tail["total"] == 1000
    assert first["limited"] and tail["limited"]
    assert first["items"][0]["id"] == "ask-1000"
    assert tail["items"][-1]["id"] == "ask-1"
    assert not page(1000, 100)["items"]
    full = catalog.browse(db, catalog.Filter(offset=1000), "message")
    assert full["total"] == 1001 and not full["limited"]
    assert full["items"][0]["id"] == "ask-0"


def test_version_facet_keys_refer_to_the_active_version_not_the_topic(db):
    q = TERM + "的意义是什么？"
    mid = index_message(db, 0, text=q)
    reply = "因为校准能够减少测量偏差。"
    db.execute(
        """INSERT INTO messages(id,scope_id,thread_id,external_id,branch,turn_id,role,title,
                received_at,sent_at,precision,head,parent_id)
                VALUES('answer','optics',?,'reply','','','assistant','',2,2,'message','response',?)""",
        (mid, mid),
    )
    db.execute("INSERT INTO revisions VALUES('response','answer',1,?,1,2)", (reply,))
    library.apply(
        db,
        mid,
        knowledge.analyze_turn(
            knowledge.Message(ref="source-0", role="user", text=q),
            [knowledge.Message(ref="response", role="assistant", text=reply)],
        ),
        3,
    )
    kid, version = db.execute("SELECT id,active_id FROM knowledge").fetchone()
    library.edit(db, kid, version, {"status": "confirmed"}, 4)
    topic = projection.wiki(db, 5, "en")["topics"][0]["id"]
    domain = val(db, "SELECT domain FROM active_versions")
    for i in range(1005):
        retrieval.upsert(db, retrieval.Document(str(i), "version", "optics", TERM, occurred_at=i + 5))
    for facet in ({"domain": domain}, {"status": "confirmed"}, {"topic_id": topic}):
        result = catalog.browse(db, catalog.Filter(query=TERM, **facet), "version", at=5)
        assert result["total"] == 1 and not result["limited"]
        assert result["items"][0]["id"] == kid
        assert result["items"][0]["version_id"] == version
        assert set(result["items"][0]["search_match"]) == {"relation", "differences"}
    empty = catalog.browse(db, catalog.Filter(query=TERM, topic_id="missing"), "version", at=5)
    assert not empty["items"] and empty["total"] == 0


def test_search_comparisons_are_scoped_hints_without_internal_scores(db):
    question = "Linux 平台校准显示器需要哪些步骤？"
    key = index_message(db, 0, text=question)
    index_message(db, 1, text=question)
    db.execute("INSERT INTO exclusions(id,scope_id,thread_id) VALUES('x','optics','ask-1')")

    def search(query):
        result = catalog.browse(db, catalog.Filter(query=query), "message")
        assert result["total"] == 1 and not result["limited"]
        [found] = result["items"]
        assert found["id"] == key
        return found.get("search_match")

    assert search("") is None
    assert search(question) == {"relation": "same", "differences": []}
    assert search("我忘了，" + question) == {"relation": "related", "differences": []}
    assert search(question.replace("Linux", "Windows")) == {
        "relation": "different_context",
        "differences": ["object"],
    }
    assert search(question.lower())["relation"] != "same"
    assert not val(db, "SELECT count(*) FROM review_attempts")


def test_stale_projection_is_not_a_visible_search_candidate(db):
    index_message(db, 0)
    db.execute("UPDATE revisions SET text='Revised wording'")
    result = catalog.browse(db, catalog.Filter(query=TERM), "message")
    assert result == {"items": [], "total": 0, "limited": False, "semantic": "off"}


def test_unavailable_results_do_not_leak_through_truncation(db):
    for i in range(1005):
        retrieval.upsert(db, retrieval.Document(str(i), "message", "optics", TERM, occurred_at=i + 5))
    result = catalog.browse(db, catalog.Filter(query=TERM), "message")
    assert result == {"items": [], "total": 0, "limited": False, "semantic": "off"}


def test_web_vectors_use_current_time_grant_while_owner_retains_local_read_access(db):
    db.execute("UPDATE scopes SET allow_model=1")
    original = index_message(db, 1, text="早年的彩虹")
    recent = index_message(db, 9, text="星图")
    for mid, vector in ((original, [1.0, 0.0]), (recent, [0.8, 0.6])):
        revision = val(db, "SELECT revision FROM search_documents WHERE doc_id=?", (mid,))
        assert retrieval.put_vector(
            db,
            scope_id="optics",
            doc_id=mid,
            doc_type="message",
            revision=revision,
            model="test",
            vector=vector,
        )
    query = catalog.Filter(scope_id="optics", query="unrelated")
    semantic = ([1.0, 0.0], "test", "active")

    def items():
        result = catalog.browse(db, query, "message", semantic)
        return result["semantic"], [item["id"] for item in result["items"]]

    assert items() == ("active", [original, recent])
    db.execute("UPDATE scopes SET first_at=10")
    assert items() == ("active", [recent])
    assert catalog.question(db, original)["text"] == "早年的彩虹"
    assert catalog.browse(db, catalog.Filter(query="彩虹"), "message")["total"] == 1
    db.execute("UPDATE messages SET day=NULL WHERE id=?", (recent,))
    assert items() == ("unavailable", [])
    assert not catalog.vector_scopes(db, query, "test", "message")


def test_an_unrelated_day_cannot_authorize_a_query_embedding(db):
    db.execute("UPDATE scopes SET allow_model=1")
    key = index_message(db, 9, text="星图")
    revision = val(db, "SELECT revision FROM search_documents WHERE doc_id=?", (key,))
    assert retrieval.put_vector(
        db,
        scope_id="optics",
        doc_id=key,
        doc_type="message",
        revision=revision,
        model="test",
        vector=[1, 0],
    )
    for day, permitted in (("2024-01-02", ["optics"]), ("2024-01-01", [])):
        query = catalog.Filter(scope_id="optics", query="map", day=day)
        assert catalog.vector_scopes(db, query, "test", "message") == permitted
    db.execute("UPDATE search_vectors SET embedding='abcdefgh'")
    query = catalog.Filter(scope_id="optics", query="map")
    assert not catalog.vector_scopes(db, query, "test", "message")
