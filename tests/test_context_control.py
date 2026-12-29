"""The context reader can access only a bounded local slice adjacent to a question."""

from __future__ import annotations

import json

import pytest

from shiwen import context, devices, knowledge, learning, library, worker
from shiwen.contracts import Batch, DeviceCreate, Incoming, ScopeCreate
from shiwen.db import Database, Problem, insert, one, val
from shiwen.gateway import Gateway
from shiwen.ingest import ingest

NOW = 1_825_000_000


class Branch:
    def __init__(self, db, kind="codex"):
        self.db = db
        self.kind = kind
        self.sid = self.scope("Lab")
        self.other = self.scope("Field")
        access = devices.enroll(
            db, DeviceCreate(label="Day", permissions=["sync"], scope_ids=[self.sid, self.other]), NOW
        )
        token = devices.pair(db, access["code"], NOW)["token"]
        self.device = devices.authorize(db, "Bearer " + token, NOW, permission="sync")
        self.sent = 0

    def scope(self, name):
        return devices.create_scope(
            self.db,
            ScopeCreate(
                kind=self.kind,
                account="Demo",
                workspace="Study",
                project=name,
                label=name,
                first_at=NOW - 24 * 3600,
                retention="body",
                personal=True,
            ),
            NOW,
        )

    def add(
        self, name, text, order, *, parent=None, scope=None, thread="t", branch="", role=None, **options
    ):
        scope = scope or self.sid
        self.sent += 1
        item = Incoming(
            message_id=name,
            text=text,
            role=role or ("assistant" if parent else "user"),
            sent_at=NOW - 500 + order if order is not None else None,
            thread_id=thread,
            branch=branch,
            parent_id=parent,
            personal=True,
            **options,
        )
        ingest(
            self.db,
            self.device,
            Batch(
                batch_id=str(self.sent),
                scope_id=scope,
                revision=1,
                start=NOW - 24 * 3600,
                stop=NOW,
                status="success",
                messages=[item],
            ),
            NOW,
        )
        return val(
            self.db,
            """SELECT id FROM messages WHERE scope_id=? AND thread_id=? AND branch=? AND external_id=?""",
            (scope, thread, branch, name),
        )

    def process(self, mid):
        packet = worker.prepare(self.db, mid)
        result, local = worker.reconcile(self.db, mid, packet)
        library.apply(self.db, mid, result, NOW, local=local)
        return result, local

    def read(self, mid):
        return context.read(self.db, mid, ("reference",))


@pytest.fixture()
def branch(tmp_path):
    library_db = Database(tmp_path / "data.db")
    library_db.initialize()
    with library_db.session(write=True) as db:
        yield Branch(db)


def test_no_supplement_for_independent_turn(branch):
    branch.add("other", "What is static typing?", 0)
    mid = branch.add("new", "How does a polarizer work?", 10)
    branch.add("answer", "A polarizer transmits light along a chosen axis.", 11, parent="new")
    packet = worker.prepare(branch.db, mid)
    assert "static typing" not in str(packet)
    _, local = branch.process(mid)
    assert local.triggers == () and local.history == () and local.total_bytes == 0


def test_same_branch_only_two_turns_no_tools(branch):
    branch.add("older", "What is a cache?", 0)
    branch.add("q", "为什么慢快门能拍摄星轨？", 1)
    branch.add("a", "曝光期间，星点受地球自转影响沿弧线移动。", 2, parent="q")
    branch.add("tool", "Other content", 3, parent="q", role="tool", complete=False)
    branch.add("follow", "它在白天也适用吗？", 4)
    branch.add("other", "Outside this thread", 5, thread="elsewhere")
    branch.add("secret", "A different branch", 6, branch="sibling")
    branch.add("elsewhere", "A different project", 7, scope=branch.other)
    mid = branch.add("new", "那种方法有没有例外？", 8)
    branch.add("after", "Later question", 9)
    local = branch.read(mid)
    assert local.outcome == "used" and len(local.history) == 2
    assert local.history[0].question.text.startswith("它在")
    assert len(local.history[1].answers) == 1
    assert len(local.revisions()) == 3
    assert local.total_bytes == sum(
        len(m.text.encode()) for t in local.history for m in (t.question, *t.answers)
    )
    pages = worker.prepare(branch.db, mid)
    assert pages.answers == ()
    with pytest.raises(Problem, match="insufficient_evidence"):
        worker.generation_pages(pages)


@pytest.mark.parametrize(
    "issue",
    [
        "current_tie",
        "prior_tie",
        "missing_time",
        "unknown",
        "unordered",
        "wrong_parent",
        "excluded",
        "incomplete",
        "large",
        "crowded",
    ],
)
def test_ambiguity_and_truncation_do_not_skip_to_an_older_premise(branch, issue):
    branch.add("older", "How do ovens heat food?", 0)
    branch.add("target", "Why do images blur?", 1, complete=issue != "incomplete")
    if issue == "current_tie":
        branch.add("tied", "Same second", 20)
    if issue == "prior_tie":
        branch.add("another", "Another question at the same time", 1)
    if issue == "unknown":
        branch.add("uncertain", "Unordered message", None)
    if issue == "unordered":
        branch.add("late", "A late reply", 25, parent="target")
    if issue == "large":
        branch.add("long", "中文" * (context.MAX_BYTES // 3), 2, parent="target")
    if issue == "crowded":
        for i in range(context.MAX_MESSAGES):
            branch.add(f"a{i}", "Reply", 3 + i, parent="target")
    mid = branch.add(
        "new",
        "What about that one?",
        None if issue == "missing_time" else 20,
        parent="unrelated" if issue == "wrong_parent" else None,
        role="user",
    )
    if issue == "excluded":
        insert(branch.db, "exclusions", id="hidden", scope_id=branch.sid, thread_id="t")
        with pytest.raises(Problem, match="not_found"):
            branch.read(mid)
        return
    local = branch.read(mid)
    assert not local.history and not local.total_bytes
    if issue in {"large", "crowded"}:
        assert local.outcome == "over_budget"
    elif issue == "incomplete":
        assert local.outcome == "incomplete"
    else:
        assert local.outcome == "ambiguous"


def test_timeout_disallows_context(branch, monkeypatch):
    branch.add("older", "How does photo exposure work?", 0)
    mid = branch.add("n", "What about that one?", 2)
    now = iter([0.0, context.MAX_SECONDS + 0.001])
    monkeypatch.setattr(context, "monotonic", lambda: next(now))
    local = branch.read(mid)
    assert local.outcome == "timeout" and not local.history


def test_new_evidence_invalidates_local_supplement_and_previous_job(branch):
    branch.add("q", "Why does an eclipse occur?", 1)
    mid = branch.add("n", "What about that one?", 5)
    db = branch.db
    local = branch.read(mid)
    assert local.history
    previous = one(db, "SELECT id,generation FROM jobs WHERE message_id=?", (mid,))
    branch.add("reply", "An eclipse is caused by the alignment of celestial bodies.", 3, parent="q")
    with pytest.raises(Problem, match="stale"):
        context.ensure_current(db, mid, local)
    assert val(db, "SELECT state FROM jobs WHERE id=?", (previous["id"],)) == "cancelled"
    current = one(
        db, "SELECT generation,manual FROM jobs WHERE message_id=? AND state='queued'", (mid,)
    )
    assert current == {"generation": previous["generation"] + 1, "manual": 1}


def test_correction_temporarily_blocks_scoring_even_before_processing(branch):
    q = branch.add("q", "How does retry jitter work?", 0)
    branch.add("a", "Use a random delay of 30 seconds to spread retry traffic.", 1, parent="q")
    branch.process(q)
    db = branch.db
    [attempt] = learning.daily(db, NOW)
    assert val(db, "SELECT eligible FROM active_versions") == 1
    mid = branch.add("change", "Correction: random delay should be 50 seconds.", 2)
    assert val(db, "SELECT eligible FROM active_versions") == 0
    assert val(db, "SELECT message_id FROM pending_checks") == mid
    with pytest.raises(Problem, match="review_stale"):
        learning.act(db, attempt["id"], "miss", NOW, version=0)
    assert not learning.daily(db, NOW)
    assert val(db, "SELECT count(*) FROM review_attempts WHERE grade IS NOT NULL") == 0


def test_supplement_is_local_and_never_quoted_as_current_support(branch):
    premise = "A high f-number makes the opening smaller."
    branch.add("earlier", "How does aperture affect light?", 1)
    branch.add("earlier_reply", premise, 2, parent="earlier")
    mid = branch.add("follow", "How does that method affect depth of field?", 5)
    branch.add("a", "A narrow opening reduces the diameter of the blur circle.", 6, parent="follow")
    db = branch.db
    packet = worker.prepare(db, mid)
    local = branch.read(mid)
    assert local.history[0].answers[0].text == premise
    for page in worker.generation_pages(packet):
        assert premise not in str(page.payload)
    direct = knowledge.analyze_turn(packet.question, packet.answers)
    part = direct.parts[0]
    prior = local.history[0].answers[0]
    forged = knowledge.Evidence(
        ref=prior.ref, role=prior.role, start=0, end=len(premise), quote=premise, usage="support"
    )
    wrong = part.model_copy(update={"evidence": (*part.evidence, forged)})
    with pytest.raises(Problem, match="stale_evidence"):
        library.apply(db, mid, direct.model_copy(update={"parts": (wrong,)}), NOW, local=local)
    assert not val(db, "SELECT count(*) FROM knowledge")


def test_visible_counters_contain_no_quotes(tmp_path):
    store = Database(tmp_path / "sample.db")
    store.initialize()
    with store.session(write=True) as db:
        branch = Branch(db)
        branch.add("q", "Why is a polarizer useful?", 2)
        mid = branch.add("f", "What about that one?", 4)
    pipeline = worker.Pipeline(store, Gateway(store.connect, clock=lambda: NOW), lambda: NOW)
    assert pipeline.drain() >= 2
    with store.session() as db:
        row = one(
            db,
            """SELECT jc.* FROM job_context jc JOIN jobs j ON j.id=jc.job_id
                   WHERE j.message_id=?""",
            (mid,),
            required=True,
        )
        assert "reference" in json.loads(row["triggers"])
        assert row["turns"] == 1 and row["outcome"] == "used"
        assert "polarizer" not in json.dumps(row)


@pytest.mark.parametrize("role", ["user", "assistant", "tool"])
def test_excerpt_does_not_retain_extra_content_in_title(branch, role):
    if role != "tool":
        branch.db.execute("UPDATE scopes SET retention='summary'")
    branch.add(
        "n",
        "Short excerpt",
        2,
        role=role,
        parent="first" if role != "user" else None,
        complete=False,
        title="Unrelated longer note" * 12,
    )
    assert val(branch.db, "SELECT title FROM messages WHERE external_id='n'") == ""


def test_missing_optional_reason_does_not_erase_an_owner_decision(branch):
    question = "为什么需要错开重试时间？"
    answer = "错开重试时间可以分散请求。因为同时重试会使服务器负载激增。"
    mid = branch.add("q", question, 2)
    branch.add("a", answer, 3, parent="q")
    result, local = branch.process(mid)
    db = branch.db
    [candidate] = result.parts
    assert candidate.reason
    previous = one(db, "SELECT knowledge_id,version_id FROM active_versions")
    kid = previous["knowledge_id"]
    library.edit(db, kid, previous["version_id"], {"answer": "应适当错开重试时间。"}, NOW)
    fixed = val(db, "SELECT active_id FROM knowledge")
    partial = candidate.model_copy(
        update={
            "origin": "model",
            "reason": "",
            "evidence": tuple(e for e in candidate.evidence if e.usage != "reason"),
        }
    )
    library.apply(
        db, mid, result.model_copy(update={"parts": (partial,)}), NOW + 1, model=True, local=local
    )
    current = one(
        db,
        "SELECT v.id,v.answer,v.reason,v.status FROM versions v JOIN knowledge k ON k.active_id=v.id",
    )
    assert current == {
        "id": fixed,
        "answer": "应适当错开重试时间。",
        "reason": candidate.reason,
        "status": "confirmed",
    }
    assert val(db, "SELECT count(*) FROM versions") == 2
    branch.add("a", "更正，同时重试不会使服务器负载激增。", 3, parent="q", revision=2)
    branch.process(mid)
    assert val(db, "SELECT status FROM active_versions WHERE knowledge_id=?", (kid,)) == "conflict"
    assert not val(db, "SELECT eligible FROM active_versions WHERE knowledge_id=?", (kid,))
