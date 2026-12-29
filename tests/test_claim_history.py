"""Corrections remain attached across ingestion order, re-extraction and later repeats."""

from __future__ import annotations

import pytest
from test_end_to_end import ok, run
from test_library_resolution import EARLY, Q, _rebuild, _send, _turn

from shiwen import library
from shiwen.backup.tables import validate_relations
from shiwen.db import rows, val

CASES = [
    (Q, EARLY, "Correction: the previous answer should be 70 seconds."),
    (
        "种子观察课的记录纸用哪一种？",
        "观察课使用浅蓝色的记录纸。",
        "更正，观察课应用米色记录纸，之前说的浅蓝色不对。",
    ),
]


def _claims(words):
    first, amend = _turn(True)
    first[0]["text"], first[1]["text"], amend[0]["text"] = words
    repeated = [row | {"thread_id": "recap", "sent_at": row["sent_at"] + 300} for row in first]
    return first, amend, repeated


def _confirm(session):
    with session.client.app.state.service.database.session(write=True) as db:
        [entry] = rows(db, "SELECT * FROM active_versions")
        library.edit(
            db, entry["knowledge_id"], entry["version_id"], {"status": "confirmed"}, session.clock[0]
        )
        return entry


def _frozen(session, expected):
    with session.client.app.state.service.database.session() as db:
        validate_relations(db)
        active = rows(
            db,
            "SELECT knowledge_id,version_id,status,ask_count,eligible FROM active_versions ORDER BY knowledge_id",
        )
        assert all(not row["eligible"] for row in active)
        [current] = active
        assert current["status"] == "conflict" and current["ask_count"] == expected
        assert val(db, "SELECT count(DISTINCT knowledge_id) FROM parts") == 1
        assert val(db, "SELECT count(DISTINCT message_id) FROM parts") == expected
        assert val(db, "SELECT count(DISTINCT answer) FROM versions WHERE status='conflict'") == 2
        return current, val(db, "SELECT count(*) FROM versions")


@pytest.mark.parametrize("words", CASES)
@pytest.mark.parametrize("order", ["first", "last", "together", "late"])
@pytest.mark.parametrize("pinned", [True, False])
def test_same_question_cannot_restore_an_answer_during_a_dispute(tmp_path, words, order, pinned):
    with run(tmp_path / "claims.sqlite") as session:
        reader = session.device("Course", "sync")
        first, amend, other = _claims(words)
        if order == "first":
            _send(session, reader, "other", other)
        if order != "together":
            _send(session, reader, "source", first)
        elif pinned:
            _send(session, reader, "other", other)
        if pinned:
            _confirm(session)
        if order == "last":
            _send(session, reader, "other", other)
        _send(session, reader, "change", first + amend if order == "together" else amend)
        if order == "late" or (order == "together" and not pinned):
            _send(session, reader, "other", other)
        before = _frozen(session, 2)
        for _ in range(2):
            _rebuild(session)
            assert _frozen(session, 2) == before
        assert not ok(session.client.get("/api/today"))["reviews"]


@pytest.mark.parametrize("words", CASES)
@pytest.mark.parametrize("action", ["reveal", "independent"])
def test_submitted_or_open_review_does_not_transfer_to_a_new_claim(tmp_path, words, action):
    with run(tmp_path / "claims.sqlite") as session:
        reader = session.device("Course", "sync")
        first, amend, _ = _claims(words)
        _send(session, reader, "source", first)
        previous = _confirm(session)
        [attempt] = ok(session.client.get("/api/today"))["reviews"]
        _send(session, reader, "change", amend)
        current, count = _frozen(session, 1)
        assert current["knowledge_id"] == previous["knowledge_id"] and count == 2
        assert (
            session.client.post(
                "/api/review/" + attempt["id"], json={"action": action, "version": attempt["version"]}
            ).status_code
            == 409
        )
        with session.client.app.state.service.database.session() as db:
            assert val(db, "SELECT count(*) FROM review_attempts WHERE grade IS NOT NULL") == 0
        assert (
            session.client.patch(
                "/api/knowledge/" + current["knowledge_id"],
                json={"version_id": current["version_id"], "status": "confirmed"},
            ).status_code
            == 409
        )
