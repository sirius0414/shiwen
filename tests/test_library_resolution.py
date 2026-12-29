"""A reviewed scenario owns its answer, even with two replies to one question."""

from __future__ import annotations

from contextlib import closing
from secrets import token_urlsafe

import pytest
from test_end_to_end import START, messages, ok, run

from shiwen import backup, catalog, devices, learning, library, worker
from shiwen.backup.tables import validate_relations
from shiwen.contracts import ScopePatch
from shiwen.db import Database, rows, val
from shiwen.knowledge import analyze_turn

Q = "How does the practice lamp mark the end of a round?"
EARLY = "The lamp flashes every 40 seconds to mark the end of a round."
LATE = "Correction: the lamp flashes every 70 seconds to mark the end of a round."
LABEL = "Group rehearsal"


def _turn(shared: bool):
    prompt, reply = messages("stage")
    prompt["text"] = Q
    reply["text"] = EARLY
    latest = reply | {"message_id": "second", "text": LATE, "sent_at": START + 150}
    if shared:
        return [prompt, reply], [latest]
    return [prompt, reply], [
        prompt | {"thread_id": "practice", "sent_at": START + 140},
        latest | {"thread_id": "practice"},
    ]


def _send(s, device, batch, entries):
    ok(s.post(device, "ingest", **s.batch(batch, entries)))
    s.drain()


def _split(s, *, active, shared=True, grade=False):
    device = s.device("Stage", "sync")
    first, second = _turn(shared)
    if grade:
        _send(s, device, "one", first)
        [review] = ok(s.client.get("/api/today"))["reviews"]
        ok(
            s.client.post(
                "/api/review/" + review["id"],
                json={"action": "independent", "version": review["version"]},
            )
        )
        _send(s, device, "two", second)
    else:
        _send(s, device, "both", [*first, *second])
    database = s.client.app.state.service.database
    with database.session() as db:
        choices = rows(
            db,
            """SELECT v.id,v.answer,v.knowledge_id,k.active_id FROM versions v
                   JOIN knowledge k ON k.id=v.knowledge_id WHERE v.status='conflict'""",
        )
    assert len(choices) == 2 and {row["answer"] for row in choices} == {EARLY, LATE}
    choice = next(v for v in choices if (v["id"] == v["active_id"]) == active)
    url = "/api/knowledge/" + choice["knowledge_id"] + "/resolve"
    payload = {
        "action": "split",
        "scope": LABEL,
        "version_id": choice["id"],
        "expected_version_id": choice["active_id"],
    }
    detached = ok(s.client.post(url, json=payload))
    assert s.client.post(url, json=payload).status_code == 409
    assert detached["scope"] == LABEL and detached["answer"] == choice["answer"]
    assert detached["status"] == "confirmed"
    return database, device, choice["knowledge_id"], detached["id"]


def _snapshot(db, now):
    validate_relations(db)
    assert not db.execute("PRAGMA foreign_key_check").fetchall()
    return {
        "current": rows(
            db,
            """SELECT knowledge_id AS id,version_id,scope,answer,status,ask_count,eligible
                   FROM active_versions ORDER BY knowledge_id""",
        ),
        "versions": rows(
            db, "SELECT id,knowledge_id,answer,scope,status,anchor_id FROM versions ORDER BY id"
        ),
        "attribution": rows(
            db, "SELECT id,question,message_id,knowledge_id,version_id FROM parts ORDER BY id"
        ),
        "evidence": rows(db, "SELECT * FROM evidence ORDER BY version_id,revision_id,start,end,usage"),
        "grades": rows(
            db,
            """SELECT id,knowledge_id,version_id,grade FROM review_attempts
                   WHERE grade IS NOT NULL ORDER BY id""",
        ),
        "timeline": {
            kid: [q["id"] for q in catalog.knowledge(db, kid, now)["questions"]]
            for (kid,) in db.execute("SELECT id FROM knowledge ORDER BY id")
        },
    }


def _rebuild(s):
    ok(s.client.post("/api/rebuild", json={"kind": "knowledge"}))
    s.drain()


@pytest.mark.parametrize("shared", [True, False])
@pytest.mark.parametrize("active", [True, False])
@pytest.mark.parametrize("grade", [True, False])
def test_each_answer_retains_one_occurrence_and_never_acquires_its_siblings_grades(
    tmp_path, shared, active, grade
):
    with run(tmp_path / "owner.sqlite") as s:
        database, _, original, detached = _split(s, active=active, shared=shared, grade=grade)
        with database.session() as db:
            before = _snapshot(db, s.clock[0])
            assert len(before["current"]) == len(before["attribution"]) == 2
            assert len(before["versions"]) == 3
            assert {v["id"] for v in before["current"]} == {original, detached}
            assert {v["answer"] for v in before["current"]} == {EARLY, LATE}
            assert all(v["ask_count"] == 1 for v in before["current"])
            assert (before["timeline"][original] == before["timeline"][detached]) == shared
            for row in before["current"]:
                evidence = rows(
                    db,
                    """SELECT DISTINCT r.text FROM evidence e JOIN revisions r ON r.id=e.revision_id
                          JOIN messages m ON m.id=r.message_id WHERE e.version_id=? AND m.role='assistant'""",
                    (row["version_id"],),
                )
                assert evidence == [{"text": row["answer"]}]
            assert [r["knowledge_id"] for r in before["grades"]] == ([original] if grade else [])
            if shared:
                detail = catalog.question(db, before["timeline"][original][0])
                assert {p["scope"] for p in detail["parts"]} == {"unspecified", LABEL}
                assert {p["knowledge_id"] for p in detail["parts"]} == {original, detached}
        for _ in range(2):
            _rebuild(s)
            with database.session() as db:
                assert not val(db, "SELECT 1 FROM jobs WHERE state='failed'")
                assert _snapshot(db, s.clock[0]) == before


def _check_portable_copy(tmp_path, s, before, original):
    now = s.clock[0]
    database = s.client.app.state.service.database
    archive = tmp_path / "stage.swb"
    password = token_urlsafe(26)
    with closing(database.connect()) as db:
        info = backup.create_backup(db, archive, password, now=now)
        assert info["counts"]["separations"] == 1
    restored = Database(tmp_path / "portable.sqlite")
    restored.initialize()
    with closing(restored.connect()) as db:
        backup.restore_backup(db, archive, password, now=now)
    with restored.session(write=True) as db:
        assert not val(db, "SELECT 1 FROM active_versions")
        devices.patch_scope(db, s.sid, ScopePatch(enabled=True, paused=False), now)
        (mid,) = before["timeline"][original]
        result, context = worker.reconcile(db, mid, worker.prepare(db, mid))
        library.apply(db, mid, result, now, local=context)
        assert _snapshot(db, now) == before


@pytest.mark.parametrize("active", [False, True])
def test_independent_evidence_grades_and_aliases_survive_encrypted_backup(tmp_path, active):
    with run(tmp_path / "owner.sqlite") as s:
        database, _, original, detached = _split(s, active=active, grade=True)
        now = s.clock[0]
        with database.session(write=True) as db:
            attempt = learning.practice(db, detached, now)
            learning.act(db, attempt["id"], "miss", now)
            before = _snapshot(db, now)
        assert {(v["knowledge_id"], v["grade"]) for v in before["grades"]} == {
            (original, "independent"),
            (detached, "miss"),
        }
        _check_portable_copy(tmp_path, s, before, original)


def test_a_narrow_approved_replay_cannot_drop_the_unmentioned_answer(tmp_path):
    with run(tmp_path / "owner.sqlite") as s:
        database, _, original, _ = _split(s, active=True)
        with database.session(write=True) as db:
            before = _snapshot(db, s.clock[0])
            (mid,) = before["timeline"][original]
            packet = worker.prepare(db, mid)
            for reply in packet.answers:
                result = analyze_turn(packet.question, [reply], locale=packet.locale)
                library.apply(db, mid, result, s.clock[0], model=True)
                assert _snapshot(db, s.clock[0]) == before


def test_revising_one_detached_source_holds_only_the_affected_scenario(tmp_path):
    with run(tmp_path / "owner.sqlite") as s:
        database, device, original, detached = _split(s, active=True)
        with database.session() as db:
            before = _snapshot(db, s.clock[0])
            own = next(v for v in before["current"] if v["id"] == detached)
            other = next(v for v in before["current"] if v["id"] == original)
        first, second = _turn(True)
        reply = next(v for v in first + second if v["text"] == own["answer"])
        _send(
            s,
            device,
            "revision",
            [
                reply
                | {
                    "revision": 2,
                    "text": "Correction: the lamp flashes every 90 seconds to mark the end of a round.",
                }
            ],
        )
        _rebuild(s)
        with database.session() as db:
            after = _snapshot(db, s.clock[0])
            assert len(after["current"]) == 2
            assert other in after["current"]
            revised = next(v for v in after["current"] if v["id"] == detached)
            assert revised["scope"] == LABEL and revised["status"] == "conflict"
            assert "90 seconds" in revised["answer"]
            assert not revised["eligible"] and revised["ask_count"] == 1


@pytest.mark.parametrize("split_old", [True, False])
@pytest.mark.parametrize("renew_prompt", [True, False])
def test_an_edited_message_retains_its_historical_claim_without_teaching_it(
    tmp_path, split_old, renew_prompt
):
    with run(tmp_path / "practice.sqlite") as s:
        device = s.device("Practice", "sync")
        first, second = _turn(True)
        _send(s, device, "one", first)
        [review] = ok(s.client.get("/api/today"))["reviews"]
        ok(
            s.client.post(
                "/api/review/" + review["id"],
                json={"action": "independent", "version": review["version"]},
            )
        )
        original = first[1] | {"revision": 2, "text": second[0]["text"]}
        changed = [first[0] | {"revision": 2}, original] if renew_prompt else [original]
        _send(s, device, "two", changed)
        database = s.client.app.state.service.database
        with database.session(write=True) as db:
            kid = val(db, "SELECT id FROM knowledge")
            detail = catalog.knowledge(db, kid, s.clock[0])
            old, current = sorted(detail["versions"], key=lambda v: not v["historical"])
            assert old["historical"] and not current["historical"]
            assert old["answer"] == EARLY and current["answer"] == LATE
            choice = old if split_old else current
            detached = library.resolve(
                db, kid, detail["version_id"], choice["id"], "split", LABEL, s.clock[0]
            )
            expected = _snapshot(db, s.clock[0])
            assert expected["timeline"][kid] == expected["timeline"][detached]
            assert len(expected["attribution"]) == 2
            [previous] = [v for v in expected["current"] if v["answer"] == EARLY]
            [present] = [v for v in expected["current"] if v["answer"] == LATE]
            assert previous["id"] == (detached if split_old else kid)
            assert previous["status"] == "stale" and not previous["eligible"]
            assert present["status"] == ("pending" if split_old else "confirmed")
            assert previous["ask_count"] == present["ask_count"] == 1
            assert expected["grades"][0]["version_id"] == old["id"]
            for row, revision in ((previous, 1), (present, 2)):
                support = [
                    tuple(r)
                    for r in db.execute(
                        """SELECT r.revision,r.text FROM revisions r JOIN evidence e ON e.revision_id=r.id
                         WHERE e.usage='support' AND e.version_id=?""",
                        (row["version_id"],),
                    )
                ]
                assert support == [(revision, row["answer"])]
        for _ in range(2):
            _rebuild(s)
            with database.session() as db:
                assert _snapshot(db, s.clock[0]) == expected
        _check_portable_copy(tmp_path, s, expected, kid)


def test_three_answers_can_be_separated_without_inventing_additional_messages(tmp_path):
    with run(tmp_path / "rounds.sqlite") as s:
        device = s.device("Rounds", "sync")
        first, second = _turn(True)
        third = second[0] | {
            "message_id": "third",
            "sent_at": START + 155,
            "text": "Correction: the lamp flashes every 90 seconds to mark the end of a round.",
        }
        _send(s, device, "all", [*first, *second, third])
        database = s.client.app.state.service.database
        with database.session(write=True) as db:
            for label in ("Acoustic", "String section"):
                ((original, active),) = db.execute(
                    "SELECT knowledge_id,version_id FROM active_versions WHERE status='conflict'"
                )
                library.resolve(db, original, active, active, "split", label, s.clock[0])
            before = _snapshot(db, s.clock[0])
            assert len(before["current"]) == 3
            assert {v["answer"] for v in before["current"]} == {EARLY, LATE, third["text"]}
            assert all(v["ask_count"] == 1 for v in before["current"])
            assert len({q for questions in before["timeline"].values() for q in questions}) == 1
        _rebuild(s)
        with database.session() as db:
            assert _snapshot(db, s.clock[0]) == before


def test_manual_text_on_either_side_survives_a_content_identical_revision(tmp_path):
    with run(tmp_path / "rounds.sqlite") as s:
        database, device, original, detached = _split(s, active=False, grade=True)
        with database.session(write=True) as db:
            names = {original: "Overture", detached: "Finale"}
            for kid, name in names.items():
                vid = val(db, "SELECT active_id FROM knowledge WHERE id=?", (kid,))
                library.edit(
                    db, kid, vid, {"answer": "Lighting desk for " + name, "scope": name}, s.clock[0]
                )
        first, second = _turn(True)
        _send(s, device, "revised", [v | {"revision": 2} for v in [*first, *second]])
        with database.session() as db:
            before = _snapshot(db, s.clock[0])
            assert len(before["current"]) == 2
            for item in before["current"]:
                assert item["answer"] == "Lighting desk for " + names[item["id"]]
                assert item["scope"] == names[item["id"]]
                assert item["status"] == "confirmed" and item["eligible"]
            assert len(before["grades"]) == 1
        _rebuild(s)
        with database.session() as db:
            assert _snapshot(db, s.clock[0]) == before


@pytest.mark.parametrize("ruling", [None, "invalid", "stale", "confirmed"])
def test_completing_a_response_clears_only_a_provisional_review_hold(tmp_path, ruling):
    with run(tmp_path / "partial.sqlite") as s:
        device = s.device("Practice", "sync")
        [prompt, answer], _ = _turn(True)
        _send(s, device, "question", [prompt])
        _send(s, device, "partial", [answer | {"complete": False}])
        database = s.client.app.state.service.database
        with database.session(write=True) as db:
            [before] = rows(db, "SELECT * FROM active_versions")
            assert before["status"] == "review" and not before["eligible"]
            if ruling:
                library.edit(
                    db, before["knowledge_id"], before["version_id"], {"status": ruling}, s.clock[0]
                )
        _send(s, device, "final", [answer | {"complete": True}])
        with database.session() as db:
            [after] = rows(db, "SELECT * FROM active_versions")
            assert after["knowledge_id"] == before["knowledge_id"]
            assert after["version_id"] != before["version_id"]
            assert after["status"] == (ruling or "pending")
            assert bool(after["eligible"]) == (ruling in {None, "confirmed"})
            assert after["ask_count"] == 1
            expected = _snapshot(db, s.clock[0])
        _rebuild(s)
        with database.session() as db:
            assert _snapshot(db, s.clock[0]) == expected


def test_a_later_correction_does_not_turn_the_earlier_explanation_into_a_second_claim(tmp_path):
    with run(tmp_path / "rounds.sqlite") as s:
        device = s.device("Practice", "sync")
        first, second = _turn(True)
        reason = "Because this interval marks the end of a musical phrase."
        first[1]["text"] += " " + reason
        _send(s, device, "base", first)
        _send(s, device, "later", second)
        database = s.client.app.state.service.database
        with database.session(write=True) as db:
            initial = rows(db, "SELECT id,answer,reason,status FROM versions ORDER BY rowid")
            assert [v["answer"] for v in initial] == [EARLY, LATE]
            assert [v["reason"] for v in initial] == [reason, ""]
            assert all(v["status"] == "conflict" for v in initial)
            [entry] = rows(db, "SELECT * FROM active_versions")
            library.resolve(
                db,
                entry["knowledge_id"],
                entry["version_id"],
                initial[0]["id"],
                "split",
                LABEL,
                s.clock[0],
            )
            expected = _snapshot(db, s.clock[0])
        _rebuild(s)
        with database.session() as db:
            assert _snapshot(db, s.clock[0]) == expected


@pytest.mark.parametrize("detach", [True, False])
def test_another_undifferentiated_repeat_cannot_borrow_either_ruling(tmp_path, detach):
    with run(tmp_path / "unresolved.sqlite") as s:
        database, device, original, detached = _split(s, active=detach, grade=True)
        with database.session() as db:
            before = _snapshot(db, s.clock[0])
        first, _ = _turn(True)
        _send(
            s,
            device,
            "third",
            [item | {"thread_id": "third", "sent_at": item["sent_at"] + 200} for item in first],
        )
        with database.session() as db:
            after = _snapshot(db, s.clock[0])
            assert all(row in after["current"] for row in before["current"])
            [unknown] = [row for row in after["current"] if row["id"] not in {original, detached}]
            assert unknown["status"] == "review" and not unknown["eligible"]
            assert after["grades"] == before["grades"]
        _rebuild(s)
        with database.session() as db:
            assert _snapshot(db, s.clock[0]) == after
