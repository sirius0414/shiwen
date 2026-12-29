"""A relevance opinion cannot grant authority, change a claim or count as study."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
import test_workflow_gateway as synthetic
from fastapi.testclient import TestClient

from shiwen import answer_check_api, api, auth, backup, devices, learning, library
from shiwen.contracts import ScopePatch
from shiwen.db import Database, digest, one, rows, val
from shiwen.gateway import Gateway

POLICY = {"verify": "reviewer", "allow_paid": True, "daily_calls": 3, "daily_cost_micros": 500_000}
REVIEW = synthetic.ROUTES[1].model_copy(
    update={"input_micros": 1_000_000, "output_micros": 2_000_000, "operations": ["verify"]}
)


@pytest.fixture()
def flow(tmp_path, request):
    f = synthetic.Workflow(tmp_path / "opinion.db", configure=False)
    f.gateway = Gateway(
        f.db.connect,
        [REVIEW, synthetic.ROUTES[0]],
        clock=lambda: f.now,
        transport=httpx.MockTransport(f.dispatch),
    )
    f.worker.gateway = f.gateway
    f.respond = lambda model, payload: synthetic.reply({"judgment": "no"})
    f.gateway.configure(POLICY)
    f.collect(**getattr(request, "param", {}))
    f.worker.drain()
    assert not f.calls
    with f.db.session(write=True) as db:
        f.kid, f.vid = db.execute("SELECT id,active_id FROM knowledge").fetchone()
        db.executemany(
            "INSERT INTO sessions VALUES (?,?)",
            [(digest("session", token), f.now + 7200) for token in ("first", "second")],
        )
        f.attempt = learning.practice(db, f.kid, f.now)
    service = SimpleNamespace(
        database=f.db, gateway=f.gateway, pipeline=f.worker, clock=lambda: f.now, demo=False
    )
    app = api._application(service)
    app.add_middleware(auth.Guard)
    f.detail = "/api/knowledge/" + f.kid
    f.endpoint = f.detail + "/answer-check"
    f.data = {"locale": "en", "version_id": f.vid}
    with TestClient(app, headers={"X-Shiwen": "1"}) as web:
        f.web = web
        web.cookies.set(auth.COOKIE, "first")
        yield f


def view(f):
    result = f.web.get(f.detail)
    assert result.is_success, result.text
    return result.json()


def preview(f, **changes):
    return f.web.post(f.endpoint + "/preview", json=f.data | changes)


def approve(f):
    response = preview(f)
    assert response.is_success, response.text
    return response.json()


def send(f, page, **changes):
    return f.web.post(
        f.endpoint, json=f.data | {"preview_id": page["preview_id"], "confirm": True} | changes
    )


def state(f):
    with f.db.session() as db:
        return [
            rows(db, f"SELECT * FROM {table}")
            for table in (
                "versions",
                "evidence",
                "knowledge",
                "review_attempts",
                "review_cards",
                "review_changes",
                "jobs",
            )
        ]


@pytest.mark.parametrize("judgment", ["yes", "no", "uncertain"])
def test_one_explicit_call_uses_review_route_and_keeps_the_same_grade_and_answer(flow, judgment):
    f = flow
    f.respond = lambda model, payload: synthetic.reply({"judgment": judgment})
    before = state(f)
    current = view(f)
    assert current["answer_checkable"] and current["answer_check"] is None
    page = approve(f)
    assert page["payload"] == {"question": synthetic.QUESTION, "reply": synthetic.ANSWER}
    assert page["route"]["id"] == "reviewer" and page["route"]["paid"]
    assert page["route"]["max_cost_micros"] > 0 and len(page["preview_id"]) == 64
    assert not f.calls and not f.gateway.status()["usage"]["calls"]
    result = send(f, page)
    assert result.is_success, result.text
    assert result.json() == {"judgment": judgment, "checked_at": f.now}
    assert f.calls == [("reviewer", page["payload"])]
    f.db.initialize(create=False)
    after = view(f)
    assert after["answer_check"] == result.json() and not after["answer_checkable"]
    assert after["eligible"] == current["eligible"] and state(f) == before
    assert send(f, page).json() == {"code": "duplicate"}
    assert preview(f, locale="zh-CN").json() == {"code": "duplicate"}
    assert len(f.calls) == 1
    with f.db.session() as db:
        assert one(db, "SELECT operation,cost_micros,state FROM gateway_attempts") == {
            "operation": "verify",
            "cost_micros": 18,
            "state": "complete",
        }
        assert learning.read(db, f.attempt["id"], f.now) == f.attempt


@pytest.mark.parametrize(
    "edit",
    [
        "unconfirmed",
        "locale",
        "token",
        "session",
        "restart",
        "expired",
        "policy",
        "recipient",
        "version",
        "source",
        "date",
        "paused",
        "closed",
        "dirty",
        "scope",
        "budget",
        "demo",
    ],
)
def test_consent_is_exact_current_and_not_transferable(flow, edit, monkeypatch):
    f = flow
    page = approve(f)
    changes = {}
    if edit == "unconfirmed":
        changes["confirm"] = False
    elif edit == "locale":
        changes["locale"] = "zh-CN"
    elif edit == "token":
        changes["preview_id"] = "0" * 64
    elif edit == "session":
        f.web.cookies.set(auth.COOKIE, "second")
    elif edit == "restart":
        monkeypatch.setattr(answer_check_api, "_PREVIEW_KEY", b"1" * 32)
    elif edit == "expired":
        f.now += 900
    elif edit == "policy":
        f.gateway.configure(POLICY | {"daily_calls": 2})
    elif edit == "recipient":
        f.gateway.configure(POLICY | {"verify": "writer"})
    elif edit == "version":
        changes["version_id"] = "old"
    elif edit == "source":
        f.collect(answer="New evidence.", batch_id="edit", revision=2)
    elif edit == "date":
        f.patch(first_at=f.now - 9)
    elif edit == "paused":
        f.patch(paused=True)
    elif edit == "closed":
        f.patch(enabled=False)
    elif edit == "dirty":
        with f.db.session(write=True) as db:
            db.execute("UPDATE messages SET dirty=1 WHERE role='user'")
    elif edit == "scope":
        f.patch(allow_model=False)
        f.patch(allow_model=True)
    elif edit == "budget":
        f.gateway.configure(POLICY | {"daily_cost_micros": 1})
    else:
        f.web.app.state.service.demo = True
    response = send(f, page, **changes)
    assert response.status_code in {400, 403, 404, 409}, response.text
    assert not f.calls and not f.gateway.status()["usage"]["calls"]
    with f.db.session() as db:
        assert not val(db, "SELECT count(*) FROM answer_checks")


@pytest.mark.parametrize(
    "raw", [{"judgment": "yes", "status": "confirmed"}, {"judgment": "maybe"}, {"judgment": 1}, {}]
)
def test_provider_cannot_supply_user_edits_or_free_text(flow, raw):
    f = flow
    f.respond = lambda model, payload: synthetic.reply(raw)
    page = approve(f)
    before = state(f)
    result = send(f, page)
    assert not result.is_success and result.json()["code"] in ("invalid_output", "invalid_proposal")
    current = view(f)
    assert current["answer_check"] is None and state(f) == before
    assert not current["answer_checkable"] and current["answer_check_blocked"] == "duplicate"
    assert not preview(f).is_success and len(f.calls) == 1


def test_concurrent_confirmation_while_owner_withdraws_access(flow):
    f = flow
    page = approve(f)
    another = approve(f)
    entered, release = Event(), Event()

    def block(model, payload):
        entered.set()
        assert release.wait(5)
        return synthetic.reply({"judgment": "yes"})

    f.respond = block
    with ThreadPoolExecutor(max_workers=1) as pool:
        action = pool.submit(send, f, page)
        try:
            assert entered.wait(5)
            assert send(f, another).json() == {"code": "unknown_usage"}
            f.patch(allow_model=False)
        finally:
            release.set()
        assert not action.result(timeout=5).is_success
    assert len(f.calls) == 1
    current = view(f)
    assert not current["answer_checkable"] and current["answer_check"] is None
    assert not preview(f).is_success
    with f.db.session() as db:
        assert not val(db, "SELECT count(*) FROM answer_checks")


def test_advice_is_local_and_not_copied_onto_a_new_answer(flow, tmp_path):
    f = flow
    result = send(f, approve(f))
    assert result.is_success
    f.patch(allow_model=False)
    assert view(f)["answer_check"] == result.json()
    file = tmp_path / "example.swb"
    phrase = "local synthetic test archive"
    with closing(f.db.connect()) as db:
        backup.create_backup(db, file, phrase, now=f.now + 1)
    other = Database(tmp_path / "restored.db")
    other.initialize()
    with closing(other.connect()) as db:
        backup.restore_backup(db, file, phrase, now=f.now + 2)
    with other.session(write=True) as db:
        devices.patch_scope(db, f.scope, ScopePatch(enabled=True), f.now + 3)
        assert not val(db, "SELECT count(*) FROM answer_checks")
        assert not val(db, "SELECT count(*) FROM gateway_attempts")
    with f.db.session(write=True) as db:
        library.edit(db, f.kid, f.vid, {"answer": "The owner supplied a new reply."}, f.now + 4)
    changed = view(f)
    assert changed["version_id"] != f.vid and changed["answer_check"] is None
    assert not changed["answer_checkable"]
    assert len(f.calls) == 1


@pytest.mark.parametrize(
    "flow,reply,condition,exception",
    [
        (
            {
                "question": "How do I seal a package?",
                "answer": "Use a seal on the package. Only for small packages. Except for glassware.",
            },
            "Use a seal on the package.",
            "Only for small packages.",
            "Except for glassware.",
        ),
        (
            {"question": "如何包裹展品？", "answer": "用布包裹展品。仅适用于木质展品。玻璃展品除外。"},
            "用布包裹展品。",
            "仅适用于木质展品。",
            "玻璃展品除外。",
        ),
    ],
    indirect=["flow"],
)
def test_exact_conditions_and_exceptions_are_preserved_in_preview_and_dispatch(
    flow, reply, condition, exception
):
    f = flow
    with f.db.session(write=True) as db:
        db.execute("UPDATE knowledge SET note='This is a private study note.'")
        db.execute("UPDATE messages SET title='Archive caption'")
    item = view(f)
    page = approve(f)
    assert page["payload"] == {
        "question": item["question"],
        "reply": reply,
        "conditions": condition,
        "exceptions": exception,
    }
    assert send(f, page).is_success and f.calls == [("reviewer", page["payload"])]
    assert view(f)["answer_check_blocked"] is None


@pytest.mark.parametrize("column", ["conditions", "exceptions"])
def test_a_changed_qualification_invalidates_a_previous_preview(flow, column):
    f = flow
    before = approve(f)
    with f.db.session(write=True) as db:
        db.execute(f"UPDATE versions SET {column}=? WHERE id=?", ("Only in the blue room.", f.vid))
    assert send(f, before).json() == preview(f).json() == {"code": "stale_evidence"}
    assert not view(f)["answer_checkable"]
    assert not f.calls and f.gateway.status()["usage"]["calls"] == 0


@pytest.mark.parametrize("role", ["user", "assistant"])
def test_unquoted_protected_material_stays_local(flow, role):
    f = flow
    page = approve(f)
    with f.db.session(write=True) as db:
        db.execute(
            """UPDATE revisions SET text=text||?
                   WHERE message_id IN (SELECT id FROM messages WHERE role=?)""",
            (" Additional example address: contact@example.invalid", role),
        )
    assert not view(f)["answer_checkable"]
    assert preview(f).json() == send(f, page).json() == {"code": "protected"}
    assert not f.calls and not f.gateway.status()["usage"]["calls"]


def test_an_enabled_writer_cannot_substitute_for_the_review_route(flow):
    f = flow
    f.gateway.configure({"generate": "writer", "daily_calls": 3})
    assert not view(f)["answer_checkable"]
    assert not preview(f).is_success
    assert not f.calls and not f.gateway.status()["usage"]["calls"]


def test_a_device_or_an_expired_session_cannot_initiate_a_review(flow):
    f = flow
    page = approve(f)
    f.web.cookies.clear()
    assert preview(f).status_code == send(f, page).status_code == 401
    f.web.headers["Authorization"] = "Bearer no-browser-session"
    assert preview(f).status_code == send(f, page).status_code == 401
    assert not f.calls


def test_a_lost_result_is_not_retried_or_silently_reset_on_reload(flow):
    f = flow
    page = approve(f)

    def timeout(model, payload):
        raise httpx.ReadTimeout("provider diagnostics must stay private")

    f.respond = timeout
    before = state(f)
    first = send(f, page)
    assert not first.is_success and "diagnostics" not in first.text
    assert f.gateway.status()["usage"]["uncertain"] == 1
    f.db.initialize(create=False)
    current = view(f)
    assert current["answer_check"] is None and not current["answer_checkable"]
    assert current["answer_check_blocked"] == "unknown_usage"
    assert preview(f, locale="zh-CN").json() == send(f, page).json() == {"code": "unknown_usage"}
    assert len(f.calls) == 1 and state(f) == before


def test_renewed_evidence_during_review_rejects_a_late_verdict(flow):
    f = flow
    page = approve(f)

    def revise(model, payload):
        f.collect(answer="A later explanation of the same seasons.", batch_id="second", revision=2)
        return synthetic.reply({"judgment": "yes"})

    f.respond = revise
    assert not send(f, page).is_success
    with f.db.session() as db:
        assert not val(db, "SELECT count(*) FROM answer_checks")
        assert not val(db, "SELECT 1 FROM review_attempts WHERE grade IS NOT NULL")
    assert len(f.calls) == 1


def test_deleting_a_source_removes_the_opinion_but_not_its_metering_entry(flow):
    f = flow
    assert send(f, approve(f)).is_success
    with f.db.session() as db:
        mid = val(db, "SELECT id FROM messages WHERE role='user'")
    body = {"kind": "thread", "id": mid}
    handle = f.web.post("/api/removal/preview", json=body)
    assert handle.is_success, handle.text
    removal = f.web.post("/api/removal", json=body | {"token": handle.json()["token"], "exclude": True})
    assert removal.is_success, removal.text
    with f.db.session() as db:
        assert not val(db, "SELECT count(*) FROM answer_checks")
        assert not val(db, "SELECT count(*) FROM revisions")
        assert val(db, "SELECT count(*) FROM gateway_attempts") == 1
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "extra",
        "offset",
        "fractional_offset",
        "different_text",
        "parent",
        "branch",
        "candidate",
        "changed_role",
        "unjustified_scope",
    ],
)
def test_review_requires_the_complete_same_quoted_source_even_after_preview(flow, change):
    f = flow
    page = approve(f)
    with f.db.session(write=True) as db:
        if change == "missing":
            db.execute("DELETE FROM evidence WHERE usage='support'")
        elif change == "extra":
            db.execute(
                """INSERT INTO evidence SELECT version_id,revision_id,start,end,'exception'
                   FROM evidence WHERE usage='support'"""
            )
        elif change == "offset":
            db.execute("UPDATE evidence SET start=start+1 WHERE usage='support'")
        elif change == "fractional_offset":
            db.execute("UPDATE evidence SET start=start+0.5 WHERE usage='question'")
        elif change == "different_text":
            db.execute(
                """UPDATE revisions SET text='X'||substr(text,2) WHERE message_id IN
                          (SELECT id FROM messages WHERE role='assistant')"""
            )
        elif change == "parent":
            db.execute("UPDATE messages SET parent_id='other' WHERE role='assistant'")
        elif change == "branch":
            db.execute("UPDATE messages SET branch='another' WHERE role='assistant'")
        elif change == "candidate":
            db.execute("UPDATE versions SET candidate='{}'")
        elif change == "changed_role":
            db.execute(
                """UPDATE versions SET candidate=json_set(candidate,'$.evidence[0].role','tool')"""
            )
        else:
            # Both display fields agree but no supporting span exists.
            db.execute(
                """UPDATE versions SET conditions='Only indoors.',
                    candidate=json_set(candidate,'$.conditions',json_array('Only indoors.'))"""
            )
    assert not view(f)["answer_checkable"]
    for response in (preview(f), send(f, page)):
        assert response.status_code == 409
        assert response.json() == {"code": "stale_evidence"}
    assert not f.calls and not f.gateway.status()["usage"]["calls"]


def test_new_generation_of_an_identical_source_requires_another_preview(flow):
    f = flow
    first = approve(f)
    with f.db.session(write=True) as db:
        db.execute("UPDATE messages SET generation=generation+1 WHERE role='assistant'")
    assert send(f, first).json() == {"code": "stale_preview"}
    assert not f.calls
    second = approve(f)
    assert first["payload"] == second["payload"] and first["preview_id"] != second["preview_id"]
    assert send(f, second).is_success and len(f.calls) == 1
