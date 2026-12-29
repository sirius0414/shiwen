"""Independent browser and collector roles using disposable, synthetic libraries."""

from __future__ import annotations

from contextlib import contextmanager
from secrets import token_urlsafe

import pytest
from fastapi.testclient import TestClient

from shiwen.api import create_app
from shiwen.db import day, midnight, val

START = midnight("2027-02-01")
DAY = 86400
QUESTIONS = [
    ("为什么长曝光能拍到星轨？", "地球自转使固定相机中的星点沿弧线移动，长曝光记录它们的连续位置。"),
    (
        "Why does a prism separate colors?",
        "A prism bends wavelengths by different amounts because the refractive index varies with wavelength.",
    ),
    (
        "二分查找为什么比逐项查找快？",
        "在列表有序时，与中间元素比较就可以排除一半候选，这使得查找次数随列表长度呈对数增长。",
    ),
]


def messages(thread, ordinal=0, *, at=START + 123):
    question, answer = QUESTIONS[ordinal]
    shared = {"personal": True, "thread_id": thread, "title": "Studio"}
    return [
        {**shared, "message_id": "q", "role": "user", "text": question, "sent_at": at},
        {
            **shared,
            "message_id": "a",
            "parent_id": "q",
            "role": "assistant",
            "text": answer,
            "sent_at": at + 10,
        },
    ]


def ok(reply):
    assert reply.is_success, reply.text
    return reply.json()


class Session:
    def __init__(self, client, clock):
        self.client = client
        self.clock = clock
        ok(client.post("/api/setup", json={"password": token_urlsafe(20)}))
        self.sid = ok(
            client.post(
                "/api/scopes",
                json={
                    "personal": True,
                    "kind": "codex",
                    "account": "Personal",
                    "workspace": "Study",
                    "project": "Field",
                    "label": "Field",
                    "first_at": START,
                    "retention": "body",
                },
            )
        )["id"]

    def device(self, name, *permissions):
        record = ok(
            self.client.post(
                "/api/devices",
                json={
                    "permissions": permissions,
                    "scope_ids": [self.sid],
                    "label": name,
                },
            )
        )
        pair = ok(self.client.post("/api/device/pair", json={"code": record["code"]}))
        return {"Authorization": "Bearer " + pair["token"]}

    def batch(self, name, entries, **overrides):
        return {
            "batch_id": name,
            "scope_id": self.sid,
            "revision": 1,
            "start": START,
            "stop": self.clock[0],
            "messages": entries,
            "status": "success",
            **overrides,
        }

    def post(self, device, path, **data):
        return self.client.post("/api/device/" + path, headers=device, json=data)

    def drain(self):
        self.client.app.state.pipeline.drain()

    def settings(self, **kwargs):
        return ok(self.client.patch("/api/settings", json=kwargs))

    def plan(self, device):
        return ok(self.post(device | {"X-Shiwen-Metadata": "1"}, "plan"))["scopes"][0]


@contextmanager
def run(path):
    clock = [START + 35 * DAY + 50_000]
    app = create_app(path, worker=False, clock=lambda: clock[0])
    with TestClient(app, headers={"X-Shiwen": "1"}) as client:
        yield Session(client, clock)


def test_mirrored_devices_have_independent_progress_and_one_canonical_message(tmp_path):
    with run(tmp_path / "library.db") as s:
        left = s.device("First", "sync")
        right = s.device("Second", "sync")
        first = s.batch("initial", messages("t"))
        assert ok(s.post(left, "ingest", **first))["accepted"] == 2
        assert ok(s.post(left, "ingest", **first))["accepted"] == 2
        assert ok(s.post(right, "ingest", **first))["duplicates"] == 2
        shadow = s.batch("initial", messages("different"))
        assert s.post(right, "ingest", **shadow).status_code == 409
        later = s.batch("later", messages("new", at=START + DAY))
        assert ok(s.post(right, "ingest", **later))["accepted"] == 2
        s.drain()
        questions = ok(s.client.post("/api/questions", json={}))
        assert questions["total"] == 2
        with s.client.app.state.service.database.session() as db:
            assert val(db, "SELECT count(*) FROM observations") == 6
            assert val(db, "SELECT count(*) FROM messages") == 4
            assert val(db, "SELECT count(*) FROM receipts") == 3
            assert val(db, "SELECT count(*) FROM active_versions") == 1
            assert val(db, "SELECT ask_count FROM active_versions") == 2
        assert ok(s.client.get("/api/wiki"))["topics"]
        assert len(ok(s.client.get("/api/today"))["reviews"]) == 1


def test_explicit_rescan_for_complete_old_day_is_urgent_and_per_device(tmp_path):
    with run(tmp_path / "library.db") as s:
        first = s.device("First", "sync")
        second = s.device("Second", "sync")
        read_only = s.device("Reader", "review")
        for d in (first, second):
            assert ok(s.post(d, "ingest", **s.batch("initial", [])))["complete"]
            assert s.plan(d)["due_at"] > s.clock[0]
        old = START + DAY

        def queue():
            return ok(s.client.post(f"/api/scopes/{s.sid}/backfill", json={"day": day(old)}))

        assert queue() == queue() == {"queued": True}
        target = {"start": old, "stop": old + DAY}
        requests = []
        for d in first, second:
            legacy = ok(s.post(d, "plan"))
            assert "metadata_clock" not in legacy
            assert all("request_id" not in w for w in legacy["scopes"][0]["windows"])
            plan = s.plan(d)
            assert plan["due_at"] == s.clock[0]
            window = plan["windows"][0]
            assert len(window["request_id"]) == 32
            assert window == {**target, "request_id": window["request_id"]}
            requests.append(window)
        assert requests[0] != requests[1]
        assert s.post(read_only, "ingest", **s.batch("invalid", [])).status_code == 403
        success = s.batch("rescan", messages("later", at=old + 10), **requests[0])
        assert ok(s.post(first, "ingest", **success))["complete"]
        assert not ok(
            s.post(second, "ingest", **s.batch("failed", [], status="offline", **requests[1]))
        )["complete"]
        assert "request_id" not in s.plan(first)["windows"][0]
        assert s.plan(second)["windows"][0] == requests[1]
        # A successful upload under the other device's request cannot clear ours.
        assert ok(s.post(second, "ingest", **success))["duplicates"] == 2
        assert s.plan(second)["windows"][0] == requests[1]
        own = s.batch("own", messages("later", at=old + 10), **requests[1])
        assert ok(s.post(second, "ingest", **own))["duplicates"] == 2
        assert "request_id" not in s.plan(second)["windows"][0]
        assert queue()
        again = s.plan(second)["windows"][0]
        assert again == {**target, "request_id": again["request_id"]} and again != requests[1]
        assert ok(s.post(second, "ingest", **own))["duplicates"] == 2
        stale = s.batch("delayed", [], **requests[1])
        assert ok(s.post(second, "ingest", **stale))["complete"]
        assert ok(s.post(second, "ingest", **s.batch("older", [])))["complete"]
        assert s.plan(second)["windows"][0] == again
        with s.client.app.state.service.database.session() as db:
            assert val(db, "SELECT count(*) FROM backfills") == 2


def test_reply_must_belong_to_current_project_session_and_daily_claim(tmp_path):
    with run(tmp_path / "library.db") as s:
        first = s.device("First", "sync", "review")
        second = s.device("Second", "review")
        entries = messages("one") + messages("two", 1, at=START + 1_000)
        assert ok(s.post(first, "ingest", **s.batch("gather", entries)))["accepted"] == 4
        s.drain()
        context = {"scope_id": s.sid, "session_id": "daily", "revision": 1}
        assert s.post(first, "today", claim=True, **context).status_code == 403
        s.settings(reminders=True, remind_time="23:30")
        assert not ok(s.post(first, "today", claim=True, **context))["reviews"]
        s.settings(remind_time="00:00")
        today = ok(s.post(first, "today", claim=True, **context))
        item = today["reviews"][0]
        assert item["hint"] is None and item["answer"] is None
        assert not ok(s.post(second, "today", claim=True, **context))["reviews"]
        submit = {"id": item["id"], "action": "independent", "version": item["version"]}
        other = context | {"session_id": "other"}
        assert not ok(s.post(first, "today", **other))["reviews"]
        assert ok(s.post(first, "today", **context))["reviews"][0]["id"] == item["id"]
        assert not ok(s.post(first, "delivered", day=today["day"], **other))["delivered"]
        assert ok(s.post(first, "delivered", day=today["day"], **context))["delivered"]
        for device, ctx in ((second, context), (first, other), (first, context | {"revision": 2})):
            assert s.post(device, "review", **ctx, **submit).status_code == 403
        invalid = submit | {"id": "unrelated"}
        assert s.post(first, "review", **context, **invalid).status_code == 403
        assert s.post(first, "review", session_id=None, **submit).status_code == 400
        assert ok(s.post(first, "review", **context, **submit))["grade"] == "independent"
        again = submit.copy()
        del again["id"]
        reread = ok(s.client.post("/api/review/" + item["id"], json=again))
        assert reread["via"] == "codex" and reread["grade"] == "independent"
        s.clock[0] += DAY
        assert s.post(first, "review", **context, **submit).status_code == 403


@pytest.mark.parametrize("flag", ["enabled", "paused"])
def test_scope_regrant_and_denial_of_old_checkpoints(tmp_path, flag):
    with run(tmp_path / "library.db") as s:
        d = s.device("First", "sync")
        data = s.batch("old", messages("one"))
        assert ok(s.post(d, "ingest", **data))["accepted"] == 2
        s.drain()
        path = f"/api/scopes/{s.sid}"
        block = flag == "paused"
        assert ok(s.client.patch(path, json={flag: block, "expected_revision": 1}))["revision"] == 2
        assert s.post(d, "ingest", **data).status_code in {403, 409}
        assert s.client.patch(path, json={flag: not block, "expected_revision": 1}).status_code == 409
        assert ok(s.client.patch(path, json={flag: not block, "expected_revision": 2}))["revision"] == 3
        assert s.post(d, "ingest", **data).status_code == 409
        fresh = s.batch("fresh", messages("one"), revision=3)
        assert ok(s.post(d, "ingest", **fresh))["duplicates"] == 2


def test_settings_schedule_and_restricted_plan(tmp_path):
    with run(tmp_path / "library.db") as s:
        sender = s.device("Primary", "sync")
        reader = s.device("Reader", "review")

        def coverage():
            payload = ok(s.client.get("/api/settings"))
            assert payload["server_time"] == s.clock[0]
            return payload["coverage"][0]

        assert coverage()["schedule"] == "manual"
        assert s.plan(reader)["windows"] == []
        s.settings(background=True, interval_minutes=65)
        assert ok(s.post(sender, "ingest", **s.batch("check", [])))["complete"]
        assert coverage()["schedule"] == "incremental"
        assert coverage()["due_at"] == s.clock[0] + 65 * 60
        s.settings(mode="daily", daily_time="07:00")
        assert coverage()["due_at"] == s.plan(sender)["due_at"]
        s.settings(paused=True)
        assert coverage()["schedule"] == "paused" and coverage()["due_at"] is None
        assert s.client.patch("/api/scopes/" + s.sid, json={"enabled": False}).is_success
        assert coverage()["schedule"] == "disabled"
        for device in reader, sender:
            assert ok(s.post(device, "plan"))["scopes"] == []


def test_owner_exception_revision_is_not_a_new_grade(tmp_path):
    with run(tmp_path / "library.db") as s:
        device = s.device("Notes", "sync")
        ok(s.post(device, "ingest", **s.batch("first", messages("x"))))
        s.drain()
        [item] = ok(s.client.post("/api/knowledge", json={}))["items"]
        payload = {"version_id": item["version_id"], "exceptions": "移动相机时还要考虑相机的运动。"}
        path = "/api/knowledge/" + item["id"]
        assert s.client.patch(path, json=payload).is_success
        current = ok(s.client.post("/api/knowledge", json={}))["items"][0]
        assert current["exceptions"] == payload["exceptions"]
        assert current["version_id"] != item["version_id"]
        assert s.client.patch(path, json=payload).status_code == 409
        payload["version_id"] = current["version_id"]
        assert s.client.patch(path, json=payload).is_success
        assert len(ok(s.client.get(path))["versions"]) == 2
        with s.client.app.state.service.database.session() as db:
            assert val(db, "SELECT count(*) FROM review_attempts") == 0


@pytest.mark.parametrize(
    "workspace", [" TEAM ", "Ｓｈａｒｅｄ", "Enterprise ", " 组织 ", "ORGANISATION"]
)
def test_reject_personal_attestation_for_explicit_shared_alias(tmp_path, workspace):
    with run(tmp_path / "data.db") as s:
        data = {
            "personal": True,
            "account": "Guest",
            "workspace": workspace,
            "kind": "codex",
            "project": "Study",
            "label": "Notebook",
            "first_at": START,
            "retention": "body",
        }
        assert s.client.post("/api/scopes", json=data).status_code == 403


def test_narrowed_date_excludes_earlier_evidence_from_delivery(tmp_path):
    from shiwen import retrieval

    with run(tmp_path / "store.db") as s:
        device = s.device("First", "sync", "review")
        ok(s.post(device, "ingest", **s.batch("initial", messages("first"))))
        s.drain()
        [item] = ok(s.post(device, "today"))["reviews"]
        with s.client.app.state.service.database.session(write=True) as db:
            docs = list(db.execute("SELECT doc_id,doc_type,revision FROM search_documents"))
            assert len(docs) == 2
            for key, kind, revision in docs:
                assert retrieval.put_vector(
                    db,
                    doc_id=key,
                    doc_type=kind,
                    scope_id=s.sid,
                    revision=revision,
                    model="study",
                    vector=[1.0, 0.0, 0.0],
                )
            assert val(db, "SELECT count(*) FROM delivery_versions") == 1
        assert s.client.patch("/api/scopes/" + s.sid, json={"first_at": START + DAY}).is_success
        assert not ok(s.post(device, "today"))["reviews"]
        assert s.post(
            device, "review", id=item["id"], version=item["version"], action="miss"
        ).status_code in (403, 404, 409)
        with s.client.app.state.service.database.session() as db:
            assert val(db, "SELECT count(*) FROM search_vectors") == 0
            assert not val(db, "SELECT count(*) FROM delivery_versions")
            assert not val(db, "SELECT count(*) FROM delivery_messages")
            assert not val(db, "SELECT count(*) FROM review_changes")
        assert ok(s.client.get("/api/today"))["reviews"][0]["id"] == item["id"]
        assert ok(s.client.post("/api/questions", json={"query": "星轨"}))["total"] == 1


def same_question(s, device, decision="wrong", *, unanswered=False, reverse=False):
    first = s.batch("first", messages("first", at=START + 10))
    later = messages("second", at=START + DAY + 5)
    second = s.batch("second", later[:1] if unanswered else later)
    for payload in (second, first) if reverse else (first, second):
        ok(s.post(device, "ingest", **payload))
        s.drain()
    qs = ok(s.client.post("/api/questions", json={}))["items"]
    assert len(qs) == 2 and qs[0]["knowledge_ids"] == qs[1]["knowledge_ids"]
    detail = ok(s.client.get("/api/questions/" + qs[0]["id"]))
    [match] = detail["matches"]
    url = "/api/matches/" + match["id"]
    ok(s.client.post(url, json={"decision": decision}))
    return url + "/separation", qs


def choose(s, url, scope="Field work"):
    preview = ok(s.client.post(url + "/preview", json={}))
    [option] = preview["choices"]
    data = {"part_id": option["part_id"], "token": option["token"], "scope": scope}
    return option, data


@pytest.mark.parametrize(
    ("decision", "reverse"), [("wrong", False), ("scenario", False), ("scenario", True)]
)
def test_separate_one_source_without_moving_evidence_or_attempts(tmp_path, decision, reverse):
    with run(tmp_path / "library.db") as s:
        d = s.device("Notebook", "sync")
        url, qs = same_question(s, d, decision, reverse=reverse)
        [attempt] = ok(s.client.get("/api/today"))["reviews"]
        path = "/api/review/" + attempt["id"]
        choice, stale = choose(s, url)
        assert choice["pending"] == 1 and choice["grades"] == 0 and choice["remaining"] == 1
        assert choice["detached"] == ("previous" if reverse else "current")
        ok(s.client.post(path, json={"action": "independent", "version": attempt["version"]}))
        assert s.client.post(url, json=stale).status_code == 409
        choice, request = choose(s, url)
        assert choice["grades"] == 1 and choice["pending"] == 0
        assert s.client.post(url, json=request | {"scope": choice["scope"]}).status_code == 409
        result = ok(s.client.post(url, json=request))
        assert s.client.post(url, json=request).status_code == 409
        assert result["original_id"] == attempt["knowledge_id"]
        new = ok(s.client.get("/api/knowledge/" + result["knowledge_id"]))
        assert new["status"] == "review" and not new["eligible"]
        for surface in (
            new,
            ok(s.client.get("/api/wiki")),
            ok(s.client.get("/api/export?format=json")),
        ):
            links = [r for r in surface["relations"] if r["from_id"] == new["id"]]
            assert len(links) == int(decision == "scenario")
            if links:
                assert links[0]["reason"] == new["scope"]
                assert links[0]["kind"] == "contrast" and links[0]["confirmed"]
        assert new["ask_count"] == 1 and new["note"] == ""
        assert len(new["versions"]) == 1
        assert {e["thread_id"] for e in new["versions"][0]["evidence"]} == {
            "first" if reverse else "second"
        }
        old = ok(s.client.get("/api/knowledge/" + result["original_id"]))
        assert old["ask_count"] == 1 and old["version_id"] == attempt["version_id"]
        assert {e["thread_id"] for e in old["questions"]} == {"second" if reverse else "first"}
        ok(s.client.post("/api/rebuild", json={"kind": "knowledge"}))
        s.drain()
        items = ok(s.client.post("/api/knowledge", json={}))
        assert items["total"] == 2 and {row["ask_count"] for row in items["items"]} == {1}
        [retained] = ok(s.client.get("/api/today"))["reviews"]
        assert retained["id"] == attempt["id"] and retained["grade"] == "independent"
        with s.client.app.state.service.database.session() as db:
            assert val(db, "SELECT count(*) FROM review_changes") == 1
            [link] = db.execute("SELECT confirmed,hidden FROM relations WHERE from_id=?", (new["id"],))
            assert tuple(link) == ((1, 0) if decision == "scenario" else (0, 1))
        applied = ok(s.client.post(url + "/preview", json={}))["applied"]
        assert applied[0]["can_undo"] is True
        ok(s.client.post("/api/separations/" + result["id"] + "/undo", json={}))
        assert s.client.post(url, json=request).status_code == 409
        _, fresh = choose(s, url)
        assert fresh["token"] != request["token"]
        [joined] = ok(s.client.post("/api/knowledge", json={}))["items"]
        assert joined["id"] == result["original_id"] and joined["ask_count"] == 2
        assert ok(s.client.get("/api/questions/" + qs[0]["id"]))["matches"][0]["decision"] == decision
        with s.client.app.state.service.database.session() as db:
            assert val(db, "PRAGMA integrity_check") == "ok"
            assert db.execute("PRAGMA foreign_key_check").fetchone() is None


def test_unanswered_repeat_never_borrows_original_answer(tmp_path):
    with run(tmp_path / "library.db") as s:
        d = s.device("Studio", "sync")
        url, _ = same_question(s, d, unanswered=True)
        choice, request = choose(s, url)
        assert choice["answer"] and not choice["detached_answer"]
        result = ok(s.client.post(url, json=request))
        new = ok(s.client.get("/api/knowledge/" + result["knowledge_id"]))
        assert new["answer"] == "" and new["status"] == "missing"
        assert not new["eligible"]
        assert all(e["role"] == "user" for e in new["versions"][0]["evidence"])


def test_annotation_makes_separation_non_destructively_irreversible(tmp_path):
    with run(tmp_path / "library.db") as s:
        d = s.device("Studio", "sync")
        url, _ = same_question(s, d)
        _, request = choose(s, url)
        action = ok(s.client.post(url, json=request))
        new = "/api/knowledge/" + action["knowledge_id"]
        vid = ok(s.client.get(new))["version_id"]
        ok(s.client.patch(new, json={"version_id": vid, "note": "A separate observation"}))
        assert not ok(s.client.post(url + "/preview", json={}))["applied"][0]["can_undo"]
        assert s.client.post("/api/separations/" + action["id"] + "/undo", json={}).status_code == 409
        assert ok(s.client.get(new))["note"] == "A separate observation"


def test_ambiguous_third_occurrence_and_backup_do_not_rejoin(tmp_path):
    from contextlib import closing

    from shiwen import backup
    from shiwen.db import Database

    with run(tmp_path / "library.db") as s:
        d = s.device("Studio", "sync")
        url, _ = same_question(s, d)
        _, request = choose(s, url)
        action = ok(s.client.post(url, json=request))
        ok(s.post(d, "ingest", **s.batch("third", messages("third", at=START + DAY * 2))))
        s.drain()
        items = ok(s.client.post("/api/knowledge", json={}))["items"]
        assert len(items) == 3
        assert sum(item["eligible"] for item in items) == 1
        archive = tmp_path / "library.swb"
        phrase = token_urlsafe(22)
        with closing(s.client.app.state.service.database.connect()) as db:
            backup.create_backup(db, archive, phrase, now=s.clock[0])
        store = Database(tmp_path / "restored.db")
        store.initialize()
        with closing(store.connect()) as db:
            backup.restore_backup(db, archive, phrase, now=s.clock[0])
            assert val(db, "SELECT id FROM separations") == action["id"]
            assert val(db, "SELECT count(*) FROM active_versions") == 0
            assert val(db, "SELECT count(*) FROM knowledge") == 3


def test_detached_repeat_stays_pending_when_its_answer_arrives(tmp_path):
    with run(tmp_path / "store.db") as s:
        device = s.device("Field", "sync")
        url, _ = same_question(s, device, unanswered=True)
        _, request = choose(s, url)
        action = ok(s.client.post(url, json=request))
        later = messages("second", at=START + DAY + 5)
        ok(s.post(device, "ingest", **s.batch("answer", later[1:])))
        s.drain()
        item = ok(s.client.get("/api/knowledge/" + action["knowledge_id"]))
        assert item["answer"] == later[1]["text"]
        assert item["status"] == "review" and not item["eligible"]
        assert item["scope"] == request["scope"] and item["ask_count"] == 1
        assert len(item["versions"]) == 2


def test_edited_question_rebinds_only_a_unique_occurrence(tmp_path):
    with run(tmp_path / "store.db") as s:
        device = s.device("Field", "sync")
        url, _ = same_question(s, device)
        _, request = choose(s, url)
        action = ok(s.client.post(url, json=request))
        question = messages("second", at=START + DAY + 5)[0]
        updated = question | {"revision": 2, "text": "\n" + question["text"]}
        ok(s.post(device, "ingest", **s.batch("revise", [updated])))
        s.drain()
        with s.client.app.state.service.database.session() as db:
            [link] = db.execute(
                """SELECT x.part_id,x.knowledge_id FROM separations x JOIN parts p
                   ON p.id=x.part_id AND p.message_id=x.message_id AND p.knowledge_id=x.knowledge_id"""
            )
            assert link["part_id"] != request["part_id"]
            assert link["knowledge_id"] == action["knowledge_id"]
        duplicate = question | {"revision": 3, "text": question["text"] + "\n" + question["text"]}
        ok(s.post(device, "ingest", **s.batch("again", [duplicate])))
        s.drain()
        with s.client.app.state.service.database.session() as db:
            assert (
                val(
                    db,
                    "SELECT count(*) FROM jobs WHERE reason='split_changed' AND state='needs_review'",
                )
                == 1
            )
            assert (
                val(db, "SELECT count(*) FROM parts WHERE knowledge_id=?", (action["knowledge_id"],))
                == 1
            )
            assert val(db, "SELECT count(*) FROM active_versions") == 2


def test_subsequent_repeat_is_not_arbitrarily_assigned_after_split(tmp_path):
    with run(tmp_path / "store.db") as s:
        device = s.device("Field", "sync")
        url, _ = same_question(s, device)
        _, request = choose(s, url)
        action = ok(s.client.post(url, json=request))
        late = messages("later", at=START + DAY * 2)
        ok(s.post(device, "ingest", **s.batch("repeat", late)))
        s.drain()
        rows = ok(s.client.post("/api/knowledge", json={}))["items"]
        [item] = [r for r in rows if r["id"] not in (action["original_id"], action["knowledge_id"])]
        for _ in range(2):
            assert all(r["ask_count"] == 1 for r in rows) and len(rows) == 3
            ok(s.client.post("/api/rebuild", json={"kind": "knowledge"}))
            s.drain()
            rows = ok(s.client.post("/api/knowledge", json={}))["items"]
            changed = ok(s.client.get("/api/knowledge/" + item["id"]))
            assert changed["status"] == "review" and not changed["eligible"]
            assert len(changed["versions"]) == 1 and changed["ask_count"] == 1


@pytest.mark.parametrize("name", ["拾问", "Shiwen"])
def test_masking_a_grade_identifier_never_turns_it_into_a_question(tmp_path, name):
    with run(tmp_path / "store.db") as s:
        device = s.device("Field", "sync")
        packet = messages("notice")
        ref = "a" * 7 + "0" * 18 + "b" * 7
        command = packet[0] | {"text": f"{name} {ref} independent"}
        sent = s.batch("reply", [command])
        result = ok(s.post(device, "ingest", **sent))
        assert result["accepted"] == 0 and result["skipped"] == 1
        assert ok(s.post(device, "ingest", **sent)) == result
        assert ok(s.client.post("/api/questions", json={}))["total"] == 0
        assert not ok(s.client.get("/api/settings"))["jobs"]


def test_protected_identifiers_fail_before_any_receipt_or_echo(tmp_path):
    with run(tmp_path / "store.db") as s:
        device = s.device("First", "sync")
        unsafe = "not-a-user@example.invalid"
        for field in (
            "thread_id",
            "message_id",
            "parent_id",
            "branch",
            "turn_id",
            "mirror_id",
            "batch_id",
        ):
            pair = messages("studio")
            batch = s.batch("sample", pair)
            if field == "batch_id":
                batch[field] = unsafe
            else:
                pair[1][field] = unsafe
            response = s.post(device, "ingest", **batch)
            assert response.status_code in (400, 422)
            assert unsafe not in response.text
        with s.client.app.state.service.database.session() as db:
            assert val(db, "SELECT count(*) FROM messages") == 0
            assert val(db, "SELECT count(*) FROM receipts") == 0
        ordinary = messages("b" * 7 + "0" * 18 + "b" * 7)
        assert ok(s.post(device, "ingest", **s.batch("sample", ordinary)))["accepted"] == 2


def test_diagnostics_never_store_free_form_provider_details(tmp_path):
    with run(tmp_path / "store.db") as s:
        device = s.device("First", "sync")
        raw = "synthetic_unlisted_reason"
        report = s.batch("problem", [], status="unreadable", reason=raw)
        result = ok(s.post(device, "ingest", **report))
        assert raw not in str(result)
        with s.client.app.state.service.database.session() as db:
            assert val(db, "SELECT reason FROM receipts") == "source_error"
        settings = ok(s.client.get("/api/settings"))
        assert raw not in str(settings)


def test_jobs_only_link_to_the_current_permitted_question(tmp_path):
    with run(tmp_path / "store.db") as s:
        device = s.device("First", "sync")
        ok(s.post(device, "ingest", **s.batch("first", messages("first"))))

        def jobs():
            return ok(s.client.get("/api/settings"))["jobs"]

        assert not any(job["question_id"] for job in jobs())
        s.drain()
        [job] = jobs()
        assert not job["can_retry"]
        with s.client.app.state.service.database.session() as db:
            assert job["question_id"] == val(db, "SELECT id FROM messages WHERE role='user'")
        pair = messages("first")
        pair[1].update(revision=2, text="A corrected description of the same photograph.")
        ok(s.post(device, "ingest", **s.batch("second", pair)))
        assert all(j["question_id"] is None for j in jobs())
        s.drain()
        assert [j["question_id"] for j in jobs() if j["question_id"]] == [job["question_id"]]
        ok(s.client.patch("/api/scopes/" + s.sid, json={"first_at": START + DAY}))
        assert all(j["question_id"] is None for j in jobs())
