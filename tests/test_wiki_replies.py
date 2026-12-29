"""An earlier open question is usable only while all of its sources are visible."""

import sqlite3
from contextlib import closing

import pytest
from test_end_to_end import DAY, START, messages, ok, run

from shiwen import wiki
from shiwen.db import insert, register_functions

QUESTION = "In joinery, what is a tenon?"
ANSWER = "A tenon is a projection cut to fit a matching mortise."
PRIVATE = "example@example.invalid"


def _pair(name, question=QUESTION, answer=PRIVATE, offset=0):
    pair = messages(name, at=START + offset)
    pair[0]["text"], pair[1]["text"] = question, answer
    return pair


def _send(service, device, label, packet):
    ok(service.post(device, "ingest", **service.batch(label, packet)))
    service.drain()


def _gaps(service):
    page = ok(service.client.get("/api/wiki"))
    assert "_open_version" not in str(page)
    return page["gaps"]


def _postponed(service, device, *, question=QUESTION, repeat=False):
    pair = _pair("initial", question)
    _send(service, device, "first", pair[:1])
    [original] = _gaps(service)
    packet = _pair("other", question, offset=180) if repeat else pair[1:]
    _send(service, device, "later", packet)
    return original


@pytest.mark.parametrize("repeat", [False, True])
@pytest.mark.parametrize("question", [QUESTION, "在装帧中，什么是书脊？"])
def test_redaction_can_preserve_an_existing_question_but_not_introduce_one(tmp_path, repeat, question):
    with run(tmp_path / "initial.sqlite") as service:
        device = service.device("training", "sync")
        _send(service, device, "both", _pair("together", question))
        assert not _gaps(service)
    with run(tmp_path / "delayed.sqlite") as service:
        device = service.device("training", "sync")
        original = _postponed(service, device, question=question, repeat=repeat)
        assert _gaps(service) == [original]
        answer = ANSWER if question == QUESTION else "书脊是书页装订后形成的连接面。"
        _send(service, device, "explained", _pair("later", question, answer, 600))
        assert not _gaps(service)
        ok(service.client.post("/api/rebuild", json={"kind": "knowledge"}))
        service.drain()
        assert not _gaps(service)


@pytest.mark.parametrize("decision", ["later", "known", "dismiss"])
def test_a_late_redaction_keeps_the_owners_decision_and_deadline(tmp_path, decision):
    with run(tmp_path / "decision.sqlite") as service:
        device = service.device("training", "sync")
        pair = _pair("initial")
        _send(service, device, "first", pair[:1])
        [before] = _gaps(service)
        path = "/api/gaps/" + before["id"]
        ok(service.client.post(path, json={"decision": decision}))
        _send(service, device, "reply", pair[1:])
        service.clock[0] += 7 * DAY - 1
        assert not _gaps(service)
        service.clock[0] += 1
        assert _gaps(service) == ([before] if decision == "later" else [])
        ok(service.client.post(path, json={"decision": None}))
        assert _gaps(service) == [before]


@pytest.fixture
def previous(tmp_path):
    path = tmp_path / "delayed.sqlite"
    with run(path) as service:
        original = _postponed(service, service.device("training", "sync"), repeat=True)
        sid, at = service.sid, service.clock[0]
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        with closing(sqlite3.connect(path)) as disk:
            disk.backup(db)
        db.row_factory = sqlite3.Row
        register_functions(db)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN")
        yield db, sid, at, original


@pytest.mark.parametrize(
    "loss", ["evidence", "version", "authorization", "new_head", "partition", "mirror"]
)
def test_the_cache_cannot_keep_an_inaccessible_old_question(previous, loss):
    db, sid, at, original = previous
    current, old = db.execute(
        "SELECT v.id,v.supersedes FROM knowledge k JOIN versions v ON v.id=k.active_id"
    ).fetchone()
    first, last = db.execute("SELECT id FROM messages WHERE role='user' ORDER BY sent_at")
    assert wiki.gaps(db, at, "en", scope_id=sid)[0]["id"] == original["id"]
    if loss == "version":
        db.execute("DELETE FROM versions WHERE id=?", (old,))
    elif loss == "evidence":
        db.execute("DELETE FROM evidence WHERE version_id=?", (old,))
    elif loss == "authorization":
        db.execute("UPDATE scopes SET first_at=? WHERE id=?", (START + 1, sid))
    elif loss == "new_head":
        insert(
            db,
            "revisions",
            id="later",
            message_id=first[0],
            revision=2,
            text="New topic",
            complete=1,
            received_at=at,
        )
        db.execute("UPDATE messages SET head='later' WHERE id=?", (first[0],))
    elif loss == "partition":
        insert(db, "exclusions", id="hide", scope_id=sid, thread_id="initial")
    else:
        db.execute("UPDATE messages SET mirror_key='shared' WHERE role='user'")
        insert(db, "mirror_owners", mirror_key="shared", message_id=last[0])
    for force in (None, False, True):
        if force is not None:
            wiki.refresh(db, force=force)
        db.execute("PRAGMA query_only=ON")
        changes = db.total_changes
        assert db.execute("SELECT version_id FROM active_versions").fetchone()[0] == current
        for locale in ("en", "zh-CN"):
            assert not wiki.gaps(db, at, locale, scope_id=sid)
            assert not wiki.project(db, at, locale, scope_id=sid)["gaps"]
            assert not wiki.browse(db, at, locale, scope_id=sid)["gaps"]
        assert db.total_changes == changes
        db.execute("PRAGMA query_only=OFF")


def test_a_masked_revision_never_crosses_an_invisible_intermediate_claim(tmp_path):
    path = tmp_path / "updates.sqlite"
    with run(path) as service:
        original = _postponed(service, service.device("training", "sync"), repeat=True)
        [item] = ok(service.client.post("/api/knowledge", json={}))["items"]
        intermediate = item["version_id"]
        route = "/api/knowledge/" + item["id"]
        for condition in ("Dry wood", "Wet wood"):
            item = ok(
                service.client.patch(
                    route, json={"version_id": item["version_id"], "conditions": condition}
                )
            )
            assert _gaps(service) == [original]
        at, sid = service.clock[0], service.sid
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        with closing(sqlite3.connect(path)) as disk:
            disk.backup(db)
        db.row_factory = sqlite3.Row
        register_functions(db)
        db.execute("PRAGMA foreign_keys=ON")
        for change in ("hidden", "lost", "invalid", "other"):
            db.execute("SAVEPOINT before_update")
            if change == "hidden":
                insert(
                    db,
                    "exclusions",
                    id="hidden",
                    scope_id=sid,
                    knowledge_key=f"mirror-version:{intermediate}:source",
                )
            elif change == "lost":
                db.execute(
                    "DELETE FROM evidence WHERE version_id=? AND usage='support'", (intermediate,)
                )
            elif change == "invalid":
                db.execute("UPDATE versions SET candidate='{' WHERE id=?", (intermediate,))
            else:
                db.execute(
                    "UPDATE versions SET answer='A complete answer.' WHERE id=?", (intermediate,)
                )
            assert not wiki.gaps(db, at, "en", scope_id=sid)
            wiki.refresh(db, force=True)
            assert not wiki.gaps(db, at, "en", scope_id=sid)
            db.execute("ROLLBACK TO before_update")
            db.execute("RELEASE before_update")
            assert [gap["id"] for gap in wiki.gaps(db, at, "en", scope_id=sid)] == [original["id"]]


def test_limited_read_skips_expired_evidence_before_counting_the_next_item(previous):
    from test_wiki import _add

    db, sid, at, original = previous
    _add(db, "second", "How do I prepare a printed proof?", "", sid=sid, at=100)
    wiki.refresh(db)
    [kept, next_gap] = wiki.gaps(db, at, "en", scope_id=sid)
    assert kept["id"] == original["id"] and next_gap["knowledge_id"] == "second"
    db.execute(
        """DELETE FROM evidence WHERE version_id=(
            SELECT supersedes FROM versions WHERE knowledge_id=? AND status='pending'
        )""",
        (original["knowledge_id"],),
    )
    assert wiki.gaps(db, at, "en", scope_id=sid, limit=1) == [next_gap]
    assert not wiki.gaps(db, at, "en", knowledge_ids={original["knowledge_id"]})


def test_a_complete_edit_ends_the_unanswered_history_even_if_it_is_later_masked(tmp_path):
    with run(tmp_path / "edition.sqlite") as service:
        original = _postponed(service, service.device("training", "sync"))
        assert _gaps(service) == [original]
        [item] = ok(service.client.post("/api/knowledge", json={}))["items"]
        for text in (ANSWER, PRIVATE):
            item = ok(
                service.client.patch(
                    "/api/knowledge/" + item["id"],
                    json={"version_id": item["version_id"], "answer": text},
                )
            )
            assert not _gaps(service)


@pytest.mark.parametrize("previous_version", [None, 13, 14])
def test_a_small_selection_keeps_the_order_after_index_recreation(previous, previous_version):
    from test_wiki import _add

    from shiwen.db import initialize_connection

    db, sid, at, original = previous
    db.commit()
    db.execute("DROP INDEX wiki_suggestions_source")
    if previous_version is not None:
        db.execute("ALTER TABLE messages DROP COLUMN split_version")
        db.execute(f"PRAGMA user_version={previous_version}")
    initialize_connection(db)
    assert [r[2] for r in db.execute("PRAGMA index_info(wiki_suggestions_source)")] == ["source_id"]
    db.execute("BEGIN")
    for index in range(34):
        _add(db, f"sample-{index}", f"How do I align plate {index}?", "", sid=sid, at=100 + index)
    wiki.refresh(db, force=True)
    all_gaps = wiki.gaps(db, at, "en", scope_id=sid, limit=50)
    assert len(all_gaps) == 35
    for size in (1, 32, 33):
        selected = {f"sample-{i}" for i in range(size - 1)} | {original["knowledge_id"]}
        expected = [gap for gap in all_gaps if gap["knowledge_id"] in selected]
        assert wiki.gaps(db, at, "en", scope_id=sid, knowledge_ids=selected, limit=4) == expected[:4]
    assert not wiki.gaps(db, at, "en", scope_id=sid, knowledge_ids={"absent"}, limit=1)
