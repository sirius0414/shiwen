"""Structured lessons, scoped source windows and exact comparisons on invented material."""

import json
from dataclasses import replace

from test_distill import book_for, draft, reading
from test_distill_api import ROOT, begin, library, member, post, sample
from test_distill_api import trial as trial  # noqa: PLC0414 - shared pytest fixture
from test_trial_repeat import anchors, finish, repeat
from test_trial_timeout import consent, timeout
from test_workflow_gateway import ANSWER, QUESTION, reply

from shiwen.db import encode
from shiwen.distill import sampling, session
from shiwen.distill.contract import PREVIOUS, VERSION
from shiwen.distill.engine import Report, advance
from shiwen.distill.packets import Book, Request, context_estimate, paragraphs
from shiwen.distill.validation import checkpoint
from shiwen.gateway import protocol


def initial(book):
    return {page.key: checkpoint(page, reading(page.payload)) for page in book.pages}


def test_disjoint_quotes_can_share_a_ref_but_duplicates_and_missing_text_fail():
    a = "Day length varies."
    b = "The observer sees different sunlight."
    book = book_for((QUESTION, a + " The sky is clear. " + b))
    step = advance(book, initial(book))
    body = draft(step.payload, a + " " + b)
    cites = body["claims"][0]["evidence"]
    cites[0]["quote"] = a
    cites.append({"ref": "r2.1", "quote": b})
    saved = checkpoint(step, body)
    assert saved["form"] == "concept"
    evidence = saved["claims"][0]["evidence"]
    assert len(evidence) == 2 and evidence[0]["end"] < evidence[1]["start"]
    assert all("quote" not in r for r in evidence)
    cites[1]["quote"] = a
    assert checkpoint(step, body)["diagnosis"]["cause"] == "invalid_reference"
    cites[1]["quote"] = "The sky was purple."
    assert checkpoint(step, body)["diagnosis"]["cause"] == "missing_quote"


def test_selected_passages_are_exact_unicode_offsets_and_gaps_are_inaccessible():
    a = "霞光映在群山上。\r\n"
    b = "灯塔与天空的明暗差异很明显。"
    book = book_for(("怎样观察天空？", a + "中间记录。" + b))
    q, c = book.parts.values()
    c = replace(c, line=replace(c.line, offset=17))
    first, last = replace(c, end=len(a)), replace(c, start=c.end - len(b))
    step = book.synthesis("c1", "Sunlight", [q, c], [], [], {c.ref: [first, last]})
    assert "中间记录" not in json.dumps(step.payload, ensure_ascii=False)
    body = draft(step.payload, b)
    cite = body["claims"][0]["evidence"][0]
    cite["quote"] = "@2"
    saved = checkpoint(step, body)
    assert saved["claims"][0]["evidence"] == [
        {"ref": c.ref, "start": 17 + last.start, "end": 17 + last.end, "role": "assistant"}
    ]
    cite["quote"] = "中间记录。"
    assert checkpoint(step, body)["diagnosis"]["cause"] == "missing_quote"
    cite["quote"] = "@2"
    cite["ref"] = q.ref
    assert "error" in checkpoint(step, body)
    alltext = ("Near dusk. Sky bright! \r\n\n" + b + "A" * 90 + "🌅。\n") * 40
    long = book_for((QUESTION, alltext))
    assert (
        "".join(
            s.text for p in long.parts.values() if p.line.role == "assistant" for s in paragraphs(p)
        )
        == alltext
    )


def test_a_split_condition_requires_adjacent_original_spans_from_the_same_reply():
    text = "Only in summer, daylight lasts longer."
    book = book_for((QUESTION, text))
    q, a = book.parts.values()
    pivot = text.index("daylight")
    first = replace(a, end=pivot)
    second = replace(a, ref="r2.2", start=pivot)
    step = book.synthesis("c1", "Light", [q, first, second], [], [])
    body = draft(step.payload, text)
    cites = body["claims"][0]["evidence"]
    cites[0]["quote"] = first.text
    cites.append({"quote": second.text, "ref": second.ref})
    assert checkpoint(step, body)["status"] == "draft"
    cites[0]["quote"] = first.text.rstrip()
    assert checkpoint(step, body)["diagnosis"]["cause"] == "missing_limit"
    cites.pop(0)
    assert checkpoint(step, body)["diagnosis"]["cause"] == "missing_limit"


def test_plan_only_sees_locators_and_must_cover_each_item_exactly_once():
    book = book_for(
        (QUESTION, ANSWER),
        ("When do days lengthen?", "Days grow longer in spring."),
        ("What color is this cap?", "The cap is green."),
    )
    cache = initial(book)
    roster = advance(book, cache)
    assert roster.stage == "context" and len(roster.payload["items"]) == 3
    assert ANSWER not in str(roster.arguments()) and QUESTION not in str(roster.arguments())
    plan = {
        "outline": roster.payload["outline"],
        "topics": [
            {"subject": "Sunlight across seasons", "members": ["i2", "i1"], "form": "concept"},
            {"subject": "Cap color", "members": ["i3"], "form": "reference"},
        ],
        "overflow": False,
    }
    for members in (["i3", "i1"], [], ["i4"], ["i3", "i3"]):
        broken = plan | {"topics": [plan["topics"][0], dict(plan["topics"][1], members=members)]}
        assert "error" in checkpoint(roster, broken)
    cache[roster.key] = checkpoint(roster, plan)
    step = advance(book, cache)
    assert {p.line.turn for p in step.refs.values()} == {1, 2}
    assert "cap" not in str(step.payload)
    body = draft(step.payload)
    sentence = "Days grow longer in spring."
    body["claims"].append(
        {
            "kind": "reason",
            "text": sentence,
            "basis": "assistant",
            "evidence": [{"ref": "r4.1", "quote": sentence}],
        }
    )
    cache[step.key] = checkpoint(step, body)
    next_step = advance(book, cache)
    assert {p.line.turn for p in next_step.refs.values()} == {3}
    where = draft(next_step.payload, "The cap is green.") | {
        "title": "Cap color",
        "question": "Which color?",
    }
    cache[next_step.key] = checkpoint(next_step, where)
    result = advance(book, cache)
    assert result.totals == {"draft": 1, "reference": 1}
    assert result.items[0]["combined"] == 2 and result.items[1]["form"] == "reference"
    assert len(result.items[0]["claims"]) == 2


def test_roster_never_merges_across_a_gap():
    original = book_for((QUESTION, ANSWER), ("When do days lengthen?", "Days grow longer in spring."))
    lines = tuple(replace(p.line, section=p.line.turn) for p in original.parts.values())
    book = Book(lines, original.route, "en")
    step = advance(book, initial(book))
    assert step.stage == "draft" and {p.line.turn for p in step.refs.values()} == {1}


def test_references_and_methods_stay_separate_and_search_does_not_dispatch(trial):
    before = library(trial.flow)

    def respond(_, p):
        if "core" in p:
            return reply(reading(p))
        return reply(draft(p) | {"status": "reference"})

    trial.flow.respond = respond
    start = sample(trial)
    assert start["organized"]
    body = {"batch": start["id"], "window": 1}
    post(trial, "/shelf", body, 409)
    end = finish(trial, start, 2)
    assert end["groups"][0]["totals"] == {"reference": 1}
    shown = post(trial, "/shelf", body)
    assert shown == [
        {
            "group": start["groups"][0]["id"],
            "form": "reference",
            "combined": 1,
            "question": QUESTION,
            "title": "Seasonal light",
            "claims": [{"kind": "answer", "text": ANSWER}],
        }
    ]
    post(trial, "/shelf", body | {"window": 2}, 409)
    assert len(trial.flow.calls) == 2 and library(trial.flow) == before
    trial.flow.patch(allow_model=False)
    assert not post(trial, "/shelf", body)
    assert len(trial.flow.calls) == 2


def _prior(trial):
    batch = sample(trial)
    with trial.flow.db.session(write=True) as db:
        manifest = json.loads(db.execute("SELECT skipped FROM distill_batches").fetchone()[0])
        manifest.update(namespace="earlier", previous={"id": "past", "protocol": PREVIOUS})
        db.execute("UPDATE distill_batches SET protocol=?, skipped=?", (PREVIOUS, encode(manifest)))
        g = session.groups(db, batch)[0]
        snap = sampling.load(
            db,
            g["anchor"],
            policy=batch["policy"],
            language="en",
            protocol=PREVIOUS,
            namespace="earlier",
        )
        db.execute("UPDATE distill_groups SET stamp=? WHERE id=?", (snap.stamp, g["id"]))
    return trial.web.get(ROOT).json()["batch"]


def test_upgrade_preserves_latest_baseline_and_unknown_billing_on_a_settled_timeout(trial):
    assert VERSION != PREVIOUS
    # Use a real metered retry, in a previous comparison, without borrowing any new approval.
    first = _prior(trial)
    order = anchors(trial.flow)
    trial.flow.respond = timeout
    paused = post(trial, "/next", begin(trial, first))
    trial.flow.respond = lambda _, p: reply(reading(p) if "core" in p else draft(p))
    action = begin(trial, paused, **consent(paused))
    resumed = post(trial, "/next", action)
    done = post(trial, "/next", action | {"cursor": resumed["cursor"]})
    assert done["usage"]["uncertain"] == 1 and done["repeatable"]
    assert not done["organized"] and done["state"] == "complete"
    second = repeat(trial, done)
    assert anchors(trial.flow) == order and second["previous_usage"] == done["usage"]
    assert second["organized"] and second["usage"]["calls"] == 0 and not second["max_calls"]
    old = post(trial, "/group", member(second))["previous"]
    assert old["report"]["items"][0]["question"] == QUESTION
    assert old["usage"]["uncertain"] == 1
    complete = finish(trial, second, 2)
    assert not complete["repeatable"] and complete["previous_usage"] == done["usage"]
    assert len(trial.flow.calls) == 5


def test_upgrade_never_repeats_an_unsettled_delivery(trial):
    first = _prior(trial)
    trial.flow.respond = timeout
    paused = post(trial, "/next", begin(trial, first))
    skipped = post(trial, "/skip", member(first) | {"preview_id": paused["preview_id"]})
    assert not skipped["repeatable"]
    repeat(trial, skipped, 409)
    assert len(trial.flow.calls) == 1


def test_long_topic_reviews_every_remaining_block_and_can_veto_the_article():
    prose = ("Only compare daylight at the same latitude. " * 550) + "The lens must be dry."
    book = book_for((QUESTION, ANSWER + " " + prose))
    cache = initial(book)
    stages = []
    while isinstance(step := advance(book, cache), Request):
        query = protocol.generation(book.route, **step.arguments())
        assert len(query.data) <= book.route.max_input_bytes
        assert step.upper <= book.token_budget or context_estimate(query.data) <= book.token_budget
        assert step.key not in cache and len(cache) < 55
        payload = step.payload
        if "segment" in payload:
            stages.append("locate")
            picks = []
            for ref, part in step.refs.items():
                labels = [t for t, p in step.passages.items() if p.ref == ref]
                picks.append({"ref": ref, "relation": "relevant", "quotes": labels[:1] or [part.text]})
            raw = {"segment": payload["segment"], "overflow": False, "selections": picks}
        elif "selection" in payload:
            stages.append("reduce")
            raw = {
                "selection": payload["selection"],
                "keep": list(step.passages),
                "unrelated": [],
                "uncertain": [],
                "overflow": False,
            }
            bad = raw | {"keep": list(step.passages)[1:]}
            assert "error" in checkpoint(step, bad)
        elif "audit" in payload:
            stages.append("audit")
            raw = {
                "audit": payload["audit"],
                "consistent": list(step.passages),
                "limitation": [],
                "conflict": [],
                "unclear": [],
                "overflow": False,
            }
            assert "error" in checkpoint(step, raw | {"consistent": []})
            ids = list(step.passages)
            failed = checkpoint(step, raw | {"consistent": ids[1:], "limitation": ids[:1]})
            held = advance(book, cache | {step.key: failed})
            assert isinstance(held, Report) and held.totals["need"] and not held.totals.get("draft")
            assert ANSWER not in str(held.items)
        else:
            stages.append("write")
            assert payload["provisional"] and step.pending_review
            raw = draft(payload)
            assert any(ANSWER in p.text for p in step.refs.values())
        cache[step.key] = checkpoint(step, raw)
        assert "error" not in cache[step.key], cache[step.key]
    assert isinstance(step, Report) and step.totals == {"draft": 1}
    assert set(stages) == {"locate", "reduce", "write", "audit"}


def test_previous_checkpoint_wire_and_request_hash_are_stable():
    previous = book_for((QUESTION, ANSWER))
    old = Book(tuple(p.line for p in previous.parts.values()), previous.route, "en", editorial=False)
    assert old.pages[0].arguments()["instructions"] != previous.pages[0].arguments()["instructions"]
    assert (
        advance(old, initial(old)).arguments()["schema"]
        != advance(previous, initial(previous)).arguments()["schema"]
    )
