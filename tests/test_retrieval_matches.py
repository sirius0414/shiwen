"""Chronology and evidence constraints for links between question occurrences."""

import secrets
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from shiwen import auth, catalog, projection, retrieval
from shiwen.api import create_app
from shiwen.db import day, digest, initialize_connection, insert, one, val

QUESTION = "为什么光圈会影响景深？"


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as connection:
        initialize_connection(connection)
        for sid in ("studio", "journal"):
            insert(
                connection,
                "scopes",
                id=sid,
                kind="chat",
                label="Study",
                account="test",
                workspace="field",
                project=sid,
                first_at=0,
                retention="body",
                allow_model=1,
            )
        yield connection


def add(
    db,
    key,
    n,
    text=QUESTION,
    *,
    scope="studio",
    thread=None,
    turn=None,
    complete=True,
    kind="question",
    run=True,
):
    ts = 1_700_000_000 + n * 86400
    insert(
        db,
        "messages",
        id=key,
        scope_id=scope,
        thread_id=thread or key,
        external_id="q-" + key,
        branch="",
        turn_id=turn or key,
        role="user",
        title="Lessons",
        kind=kind,
        head="r-" + key,
        received_at=1_800_000_000,
        sent_at=ts,
        precision="message",
        day=day(ts),
        status="ok",
    )
    insert(
        db,
        "revisions",
        id="r-" + key,
        message_id=key,
        revision=1,
        text=text,
        complete=complete,
        received_at=1_800_000_000,
    )
    projection.index_message(db, key)
    if run:
        projection.match_question(db, key)


def links(db):
    return {(r[0], r[1]) for r in db.execute("SELECT previous_id,current_id FROM matches")}


def vector(db, key, values=(1, 0), model="general"):
    doc = one(db, "SELECT * FROM search_documents WHERE doc_id=?", (key,))
    assert retrieval.put_vector(
        db,
        scope_id=doc["scope_id"],
        doc_id=key,
        doc_type="message",
        revision=doc["revision"],
        model=model,
        vector=values,
    )


def test_incremental_backfill_repairs_the_neighbors_without_losing_days(db):
    for n in (7, 4, 2, 6, 3, 1, 5):
        add(db, str(n), n)
    expected = {(str(n), str(n + 1)) for n in range(1, 7)}
    assert links(db) == expected
    original = {r[0] for r in db.execute("SELECT id FROM matches")}
    for n in (4, 1, 7):
        projection.match_question(db, str(n))
    assert links(db) == expected
    assert {r[0] for r in db.execute("SELECT id FROM matches")} == original
    db.execute("UPDATE messages SET head='replacement' WHERE id='4'")
    insert(
        db,
        "revisions",
        id="replacement",
        message_id="4",
        revision=2,
        text="How does a lunar eclipse occur?",
        complete=True,
        received_at=1_800_000_001,
    )
    projection.index_message(db, "4")
    projection.match_question(db, "4")
    assert links(db) == expected - {("3", "4"), ("4", "5")} | {("3", "5")}
    assert not val(db, "SELECT count(*) FROM review_attempts")


def test_old_occurrences_are_found_beyond_the_general_recall_window(db):
    for n in range(1, 125):
        add(db, str(n), n, run=False)
    projection.match_question(db, "3")
    assert links(db) == {("2", "3"), ("3", "4")}


@pytest.mark.parametrize(
    ("later", "reason"),
    [
        ("我忘了，" + QUESTION, "forgot"),
        ("请确认，" + QUESTION, "confirm"),
        ("进一步解释，" + QUESTION, "deeper"),
        ("我看不懂，" + QUESTION, "not_understood"),
        ("我不会应用，" + QUESTION, "application"),
        ("这个说法已经过时了，" + QUESTION, "obsolete"),
        ("我想补基础，" + QUESTION, "prerequisite"),
        ("只要操作步骤，" + QUESTION, "procedure"),
    ],
)
def test_the_later_turn_supplies_intent_even_if_it_arrives_first(db, later, reason):
    add(db, "new", 10, later)
    add(db, "old", 4)
    [record] = db.execute("SELECT * FROM matches").fetchall()
    assert record["current_id"] == "new" and record["previous_id"] == "old"
    assert reason in record["reason"].split(",")
    if reason == "deeper":
        assert record["relation"] == "deeper"
    assert record["decision"] is None


@pytest.mark.parametrize("decision", ["mute", "wrong"])
def test_rejected_pairs_survive_reprocessing_and_undo(db, decision):
    add(db, "one", 1)
    add(db, "two", 2)
    key = val(db, "SELECT id FROM matches")
    db.execute("UPDATE matches SET decision=?,decided_at=5", (decision,))
    add(db, "three", 3)
    projection.match_question(db, "one")
    projection.match_question(db, "two")
    assert links(db) == {("one", "two")}
    assert val(db, "SELECT decision FROM matches WHERE id=?", (key,)) == decision
    db.execute("UPDATE matches SET decision=NULL,decided_at=NULL")
    projection.match_question(db, "two")
    assert links(db) == {("one", "two"), ("two", "three")}


def test_incomplete_hidden_repeated_turn_and_untrusted_text_cannot_be_candidates(db):
    add(db, "known", 1, thread="same", turn="shared")
    add(db, "same-turn", 2, thread="same", turn="shared")
    add(db, "not-complete", 3, complete=False)
    add(db, "other-scope", 4, scope="journal")
    add(db, "request", 5, kind="request")
    add(db, "foreign", 6, text=QUESTION + " [redacted]")
    assert not links(db)
    db.execute("INSERT INTO exclusions(id,scope_id,thread_id) VALUES('x','studio','same')")
    add(db, "latest", 7)
    assert not links(db)
    assert val(db, "SELECT count(*) FROM messages") == 7


def test_unknown_order_and_a_shared_thread_title_do_not_create_a_relation(db):
    add(db, "known", 1)
    add(db, "equal", 1)
    add(db, "unrelated", 3, "What is the orbit of Neptune?")
    add(db, "changed", 5, run=False)
    db.execute("UPDATE messages SET precision='unknown', day=NULL WHERE id='changed'")
    projection.match_question(db, "changed")
    assert not links(db)


def test_an_environment_change_is_a_comparison_not_a_repeat(db):
    add(db, "old", 3, "Linux 的显示器应该如何校准？")
    add(db, "new", 4, "Windows 的显示器应该如何校准？")
    pair = one(db, "SELECT * FROM matches")
    assert pair["relation"] == "different_context"
    assert "object" in pair["reason"].split(",")
    assert pair["decision"] is None


def test_same_space_neighbors_suggest_only_a_link_and_obey_revocation(db):
    add(db, "old", 1)
    add(db, "new", 2, "Why does a narrow aperture bring more of a photograph into focus?")
    add(db, "elsewhere", 1, scope="journal")
    assert not links(db)
    vector(db, "new")
    vector(db, "elsewhere")
    projection.match_question(db, "new", model="general")
    assert not links(db)
    vector(db, "old")
    projection.match_question(db, "old", model="general")
    pair = one(db, "SELECT * FROM matches")
    assert pair and pair["relation"] == "related" and pair["reason"] == "semantic"
    assert links(db) == {("old", "new")}
    assert pair["decision"] is None
    assert not val(db, "SELECT count(*) FROM review_attempts")
    vector(db, "new", model="new-space")
    projection.match_question(db, "new")
    assert not links(db)
    projection.match_question(db, "new", model="general")
    assert links(db) == {("old", "new")}
    db.execute("UPDATE scopes SET allow_model=0 WHERE id='studio'")
    projection.match_question(db, "new", model="general")
    assert not links(db)


def test_ambiguous_or_stale_vectors_cannot_create_a_suggestion(db):
    add(db, "first", 1, "How can a microscope be calibrated?")
    add(db, "second", 2, "Why do shadows move?")
    add(db, "last", 3)
    for key in ("first", "second", "last"):
        vector(db, key)
    projection.match_question(db, "last")
    assert not links(db)
    db.execute("UPDATE search_vectors SET revision='outdated'")
    assert not retrieval.neighbors(db, scope_id="studio", doc_type="message", doc_id="last")


@pytest.fixture
def browser(tmp_path):
    now = 1_700_000_000 + 8 * 86400
    app = create_app(tmp_path / "study.db", worker=False, web_dir=tmp_path / "none", clock=lambda: now)
    service = app.state.service
    token = secrets.token_urlsafe(20)
    with service.database.session(write=True) as db:
        insert(db, "sessions", digest=digest("session", token), expires_at=now + 86400)
        for scope in ("studio", "journal"):
            insert(
                db,
                "scopes",
                id=scope,
                kind="chat",
                label=scope,
                account="test",
                workspace="field",
                project=scope,
                first_at=0,
                retention="body",
                allow_model=1,
            )
    with TestClient(app, headers={"X-Shiwen": "1"}) as client:
        client.cookies.set(auth.COOKIE, token)
        yield service, client


@pytest.mark.parametrize("decision", ["mute", "wrong", "scenario"])
def test_owner_correction_and_undo_apply_to_existing_days_and_future_backfill(browser, decision):
    service, client = browser
    with service.database.session(write=True) as db:
        for n in (1, 2, 4, 5, 6, 7):
            add(db, str(n), n)
        add(db, "else", 1, scope="journal")
        add(db, "over", 7, scope="journal")
        key = val(db, "SELECT id FROM matches WHERE current_id='2'")
    endpoint = "/api/matches/" + key
    assert client.post(endpoint, json={"decision": decision}).status_code == 200
    with service.database.session(write=True) as db:
        add(db, "3", 3)
        assert ("else", "over") in links(db)
        assert not val(db, "SELECT count(*) FROM review_attempts")
    details = client.get("/api/questions/2").json()
    assert next(m for m in details["matches"] if m["id"] == key)["decision"] == decision
    if decision == "wrong":
        rejected = next(m for m in details["matches"] if m["id"] == key)
        assert rejected["relation"] == "needs_review" and rejected["reason"] == "unknown"
    today = client.get("/api/today").json()
    found = [m for m in today["matches"] if m["current_id"] == "7"]
    if decision == "scenario":
        assert (
            found
            and found[0]["relation"] == "different_context"
            and found[0]["reason"] == "new_context"
        )
    else:
        assert found == []
    page = client.post("/api/questions", json={"scope_id": "studio", "query": QUESTION}).json()
    assert page["total"] == 7
    assert all(set(item["search_match"]) == {"relation", "differences"} for item in page["items"])
    assert client.post(endpoint, json={"decision": None}).status_code == 200
    with service.database.session() as db:
        assert links(db) == {("else", "over")} | {(str(n), str(n + 1)) for n in range(1, 7)}
        assert not val(db, "SELECT count(*) FROM matches WHERE decision IS NOT NULL")
        assert not val(db, "SELECT count(*) FROM matches WHERE relation='different_context'")
    found = [m for m in client.get("/api/today").json()["matches"] if m["current_id"] == "7"]
    assert len(found) == 1 and found[0]["previous_id"] == "6"


@pytest.mark.parametrize(
    "choice",
    [
        "forgot",
        "confirm",
        "deeper",
        "not_understood",
        "application",
        "obsolete",
        "procedure",
        "prerequisite",
    ],
)
def test_decision_replays_are_idempotent_and_do_not_grade(browser, choice):
    service, client = browser
    with service.database.session(write=True) as db:
        add(db, "early", 3)
        add(db, "late", 7, "我忘了，" + QUESTION)
        key = val(db, "SELECT id FROM matches")
    endpoint = "/api/matches/" + key
    initial = service.clock()
    assert client.post(endpoint, json={"decision": choice}).status_code == 200
    service.clock = lambda: initial + 100
    assert client.post(endpoint, json={"decision": choice}).status_code == 200
    [repeat] = client.get("/api/questions/late").json()["matches"]
    assert repeat["reason"] == choice and repeat["decision"] == choice
    with service.database.session() as db:
        assert val(db, "SELECT decided_at FROM matches") == initial
        assert not val(db, "SELECT count(*) FROM review_attempts")
        assert not val(db, "SELECT count(*) FROM review_cards")
    assert client.post(endpoint, json={"decision": None}).status_code == 200
    [repeat] = client.get("/api/questions/early").json()["matches"]
    assert repeat["reason"] == "forgot" and repeat["decision"] is None


def test_owner_refresh_uses_existing_vectors_only_and_preserves_explicit_feedback(browser, monkeypatch):
    service, client = browser

    def unexpected(*args, **kwargs):
        pytest.fail("local history refresh must not involve a model")

    monkeypatch.setattr(service.gateway, "embed", unexpected)
    monkeypatch.setattr(service.gateway, "generate", unexpected)
    with service.database.session(write=True) as db:
        add(db, "old", 1)
        add(db, "new", 7, "Why does a small aperture extend the zone of sharp focus?")
        add(db, "hidden", 2, scope="journal")
        for mid in ("old", "new", "hidden"):
            vector(db, mid)
        assert not links(db)
    endpoint = "/api/questions/new/rematch"
    assert client.post(endpoint, json={"scope_id": "journal"}).status_code == 422
    response = client.post(endpoint, json={})
    assert response.status_code == 200, response.text
    assert response.json() == client.get("/api/questions/new").json()
    [pair] = response.json()["matches"]
    assert pair["previous_id"] == "old" and "semantic" in pair["reason"].split(",")
    assert client.post("/api/matches/" + pair["id"], json={"decision": "confirm"}).status_code == 200
    with service.database.session(write=True) as db:
        db.execute("UPDATE scopes SET allow_model=0 WHERE id='studio'")
        retrieval.clear_vectors(db, scope_id="studio")
    [same] = client.post(endpoint, json={}).json()["matches"]
    assert same["decision"] == "confirm" and same["id"] == pair["id"]
    assert client.post("/api/matches/" + pair["id"], json={"decision": None}).status_code == 200
    assert client.post(endpoint, json={}).json()["matches"] == []
    with service.database.session() as db:
        assert not val(db, "SELECT count(*) FROM review_attempts")
        assert not val(db, "SELECT count(*) FROM jobs")


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE messages SET dirty=1 WHERE id='old'",
        "UPDATE messages SET role='assistant' WHERE id='old'",
        "UPDATE messages SET kind='request' WHERE id='old'",
        "UPDATE messages SET precision='unknown' WHERE id='old'",
        "UPDATE messages SET day=NULL WHERE id='old'",
        "UPDATE messages SET sent_at=(SELECT sent_at FROM messages WHERE id='new') WHERE id='old'",
        "UPDATE messages SET head='r-new' WHERE id='old'",
        "UPDATE messages SET scope_id='journal' WHERE id='old'",
        "UPDATE revisions SET complete=0 WHERE message_id='old'",
        "UPDATE revisions SET text='A newly replaced source' WHERE message_id='old'",
        "UPDATE scopes SET first_at=1700300000 WHERE id='studio'",
        "UPDATE search_documents SET blocked=1 WHERE doc_id='old'",
        "INSERT INTO exclusions(id,scope_id,thread_id) VALUES('x','studio','old')",
    ],
)
def test_match_read_and_write_recheck_both_sources(browser, change):
    service, client = browser
    with service.database.session(write=True) as db:
        add(db, "old", 1)
        add(db, "new", 7)
        key = val(db, "SELECT id FROM matches")
        db.execute(change)
    assert client.get("/api/questions/new").json()["matches"] == []
    assert client.get("/api/today").json()["matches"] == []
    res = client.post("/api/matches/" + key, json={"decision": "forgot"})
    assert res.status_code == 404
    with service.database.session() as db:
        assert val(db, "SELECT decision FROM matches") is None


def test_owner_refresh_denies_anonymous_excluded_and_invalid_questions(browser):
    service, client = browser
    with service.database.session(write=True) as db:
        add(db, "request", 1, kind="request")
        add(db, "ok", 2)
        add(db, "excluded", 3)
        db.execute("INSERT INTO exclusions(id,scope_id,thread_id) VALUES('x','studio','excluded')")
    for mid, status in [("ok", 200), ("excluded", 404), ("absent", 404), ("request", 409)]:
        assert client.post("/api/questions/" + mid + "/rematch", json={}).status_code == status
    client.cookies.clear()
    assert client.post("/api/questions/ok/rematch", json={}).status_code == 401
    assert client.post("/api/questions", json={"query": QUESTION}).status_code == 401


def test_removed_vectors_hide_automatic_semantic_edges_before_the_next_job(db):
    add(db, "early", 2)
    add(db, "late", 7, "What causes the depth of field to change?")
    vector(db, "early")
    vector(db, "late")
    projection.match_question(db, "late")
    assert len(catalog.question(db, "late")["matches"]) == 1
    db.execute("UPDATE search_vectors SET revision='outdated'")
    assert catalog.question(db, "late")["matches"] == []


def test_wrong_pair_does_not_mute_a_new_explicit_scene(db):
    add(db, "one", 1)
    add(db, "two", 2)
    db.execute("UPDATE matches SET decision='wrong',decided_at=1800000000")
    add(db, "three", 3)
    assert links(db) == {("one", "two")}
    db.execute("UPDATE messages SET manual=json_object('scene',?) WHERE id='three'", ("Field work",))
    projection.match_question(db, "three")
    pair = one(db, "SELECT * FROM matches WHERE current_id='three'")
    assert pair["relation"] == "needs_review" and "new_context" in pair["reason"].split(",")
    db.execute("UPDATE messages SET manual=json_object('scene',?) WHERE id='two'", ("Studio",))
    projection.match_question(db, "three")
    assert val(db, "SELECT relation FROM matches WHERE current_id='three'") == "different_context"


def test_changed_source_does_not_apply_a_prior_mute_to_unrelated_wording(db):
    add(db, "one", 1)
    add(db, "two", 2)
    db.execute("UPDATE matches SET decision='mute',decided_at=1800000000")
    replacement = "What makes a sundial show the time?"
    insert(
        db,
        "revisions",
        id="updated",
        message_id="one",
        revision=2,
        text=replacement,
        complete=1,
        received_at=1_800_000_100,
    )
    db.execute("UPDATE messages SET head='updated' WHERE id='one'")
    projection.index_message(db, "one")
    projection.match_question(db, "one")
    [prior] = catalog.question(db, "two")["matches"]
    assert prior["decision"] == "mute" and prior["relation"] == "needs_review"
    add(db, "three", 3, replacement)
    assert ("one", "three") in links(db)


def test_visible_question_origins_do_not_disclose_an_excluded_mirror(db):
    add(db, "visible", 2)
    add(db, "copy", 2, scope="journal")
    db.execute("UPDATE messages SET mirror_key='same'")
    db.executemany(
        "INSERT INTO observations VALUES(?,?,?,?)",
        [("r-visible", "source", "Camera", 1), ("r-copy", "mirror", "Mirror", 2)],
    )
    assert [r["device_label"] for r in catalog.question(db, "visible")["origins"]] == [
        "Camera",
        "Mirror",
    ]
    db.execute("INSERT INTO exclusions(id,scope_id,thread_id) VALUES('x','journal','copy')")
    assert catalog.question(db, "visible")["origins"] == [{"device_label": "Camera", "seen_at": 1}]


def test_paused_model_scope_stops_stored_vector_matching(db):
    add(db, "a", 1)
    add(db, "b", 2, "What makes a photograph look sharp?")
    vector(db, "a")
    vector(db, "b")
    projection.match_question(db, "b")
    assert len(catalog.question(db, "b")["matches"]) == 1
    db.execute("UPDATE scopes SET paused=1 WHERE id='studio'")
    assert catalog.question(db, "b")["matches"] == []
    projection.match_question(db, "b")
    assert not links(db)


def test_automatic_link_refresh_does_not_rewrite_an_unchanged_row(db):
    add(db, "a", 1)
    add(db, "b", 2)
    add(db, "c", 3)
    previous = db.total_changes
    projection.match_question(db, "b")
    assert db.total_changes == previous


def test_manual_refresh_skips_earlier_and_undated_history_after_grant_change(browser):
    service, client = browser
    with service.database.session(write=True) as db:
        add(db, "earlier", 1)
        add(db, "middle", 2)
        add(db, "new", 3)
        for key in ("earlier", "middle", "new"):
            vector(db, key)
        db.execute("UPDATE scopes SET first_at=1700172800 WHERE id='studio'")
        db.execute("UPDATE messages SET day=NULL WHERE id='middle'")
    assert client.get("/api/questions/earlier").status_code == 200
    for key in ("earlier", "middle"):
        response = client.post("/api/questions/" + key + "/rematch", json={})
        assert response.status_code == 409
    assert client.post("/api/questions/new/rematch", json={}).json()["matches"] == []
    assert client.get("/api/questions/earlier").json()["matches"] == []


def test_correction_seeks_sources_before_expanding_authorization_views(db):
    from shiwen import matches

    add(db, "original", 1)
    add(db, "followup", 2)
    for i in range(900):
        add(db, f"other-{i}", 3 + i, f"How should specimen {i} be numbered?", run=False)
    pair = one(db, catalog.MATCH + " WHERE t.current_id='followup'")
    db.execute("UPDATE matches SET decision='wrong',decided_at=1800000000")
    # Limit SQLite virtual-machine work, independent of the speed of this CPU.
    # Starting from every message and rescanning titles for each is quadratic.
    calls = 0

    def guard():
        nonlocal calls
        calls += 1
        return int(calls > 1000)

    db.set_progress_handler(guard, 1000)
    try:
        matches.after_feedback(db, pair, "wrong")
    finally:
        db.set_progress_handler(None, 0)
    assert links(db) == {("original", "followup")}


@pytest.mark.parametrize("reverse", [True, False])
def test_history_supported_by_distinct_literal_and_inflected_terms(db, reverse):
    prompts = [
        "Why adjust watercolour layers before drying?",
        "How can we plan a watercolour layer for an uneven surface?",
    ]
    for index in [1, 0] if reverse else [0, 1]:
        add(db, f"q{index}", index + 1, prompts[index])
    assert links(db) == {("q0", "q1")}
    row = one(db, "SELECT relation,reason,decision FROM matches")
    assert row["relation"] != "same"
    assert row["decision"] is None and "forgot" not in row["reason"]
    assert not val(db, "SELECT count(*) FROM review_attempts")


def test_inflection_and_polite_framing_do_not_establish_continuity(db):
    add(db, "a", 1, "Please explain camera filters in landscape photography?")
    add(db, "b", 2, "Please outline a filter for pond maintenance?")
    assert not links(db)
