"""Bounded recovery, topic-specific review and source localization on synthetic data."""

import json

import pytest
from test_distill import ANSWER, QUESTION, book_for, draft, reading
from test_workflow_gateway import ROUTES

from shiwen.distill.engine import Report, advance
from shiwen.distill.packets import Book, Line, Request, context_estimate
from shiwen.distill.validation import checkpoint, validate
from shiwen.gateway import GatewayError, protocol


def test_duplicate_ids_and_inverted_columns_are_repaired_without_dispatch():
    book = book_for((QUESTION, ANSWER), ("Which date?", "In spring."))
    req = book.pages[0]
    raw = reading(req.payload, "record")
    a, b = raw["items"]
    a.update(units=[" u1 ", "u1"], refs=["r2.1", "r1.1", "r2.1"])
    b["units"], b["refs"] = b["refs"], b["units"]
    saved = checkpoint(req, raw)
    assert saved["items"][0]["refs"] == ["r2.1", "r1.1"]
    assert saved["items"][1]["units"] == ["u2"]
    result = advance(book, {req.key: saved})
    assert result.totals == {"record": 2} and [d["outcome"] for d in result.diagnostics] == [
        "local",
        "local",
    ]


def test_invalid_reference_rereads_only_the_invalid_unit_once():
    book = book_for((QUESTION, ANSWER), ("Turn the page.", "Done."))
    req = book.pages[0]
    raw = reading(req.payload, "record")
    raw["items"][1]["refs"] = ["outside"]
    saved = checkpoint(req, raw)
    assert saved["diagnosis"] == {"cause": "invalid_reference", "field": "items.2.refs"}
    assert saved["failed"] == ["u2"] and "outside" not in json.dumps(saved)
    cache = {req.key: saved}
    retry = advance(book, cache)
    assert [u["id"] for u in retry.payload["core"]] == ["u2"]
    assert QUESTION not in str(retry.payload) and retry.key != req.key
    cache[retry.key] = checkpoint(retry, reading(retry.payload, "project"))
    result = advance(book, cache)
    assert result.totals == {"record": 1, "project": 1}
    assert result.diagnostics[0]["outcome"] == "recovered"
    cache[retry.key] = checkpoint(retry, reading(retry.payload) | {"items": []})
    held = advance(book, cache)
    assert held.totals == {"record": 1, "issues": 1} and len(held.diagnostics) == 2


def test_valid_later_page_survives_but_a_followup_cannot_cross_an_unread_page():
    book = book_for(*[("File a report.", "Done.")] * 8, (QUESTION, ANSWER))
    first, last = book.pages
    cache = {first.key: {"error": "invalid_output"}}
    assert advance(book, cache).key == last.key
    cache[last.key] = checkpoint(last, reading(last.payload))
    final = advance(book, cache)
    cache[final.key] = checkpoint(final, draft(final.payload))
    result = advance(book, cache)
    assert result.totals == {"draft": 1, "issues": 1}
    lines = tuple(
        Line(
            p.line.mid,
            p.line.head,
            p.line.turn,
            p.line.role,
            p.line.text,
            follows=p.line.turn == 9 and p.line.role == "user",
        )
        for p in book.parts.values()
    )
    linked = Book(lines, book.route, "en")
    a, b = linked.pages
    hold = advance(
        linked, {a.key: {"error": "invalid_output"}, b.key: checkpoint(b, reading(b.payload))}
    )
    assert hold.items[0]["issue"] == "unread_context"


def test_repairs_never_repeat_refusals_or_mismatched_providers():
    book = book_for((QUESTION, ANSWER))
    req = book.pages[0]
    for code in ("refused", "connection_model_mismatch", "connection_response", "connection_message"):
        saved = (
            {"error": "refused"}
            if code == "refused"
            else {"error": "invalid_output", "diagnosis": {"cause": code, "field": "response"}}
        )
        result = advance(book, {req.key: saved})
        assert isinstance(result, Report) and result.issues and not result.items


def test_draft_repair_is_limited_to_one_claim_set_and_localized_to_original_offsets():
    answer = "The   axis tilts.\r\nThe angle varies."
    book = book_for((QUESTION, answer))
    req = book.pages[0]
    cache = {req.key: checkpoint(req, reading(req.payload))}
    next_step = advance(book, cache)
    bad = draft(next_step.payload, "An invented statement.")
    cache[next_step.key] = checkpoint(next_step, bad)
    correction = advance(book, cache)
    assert correction.payload["retry"] == {
        "cause": "missing_quote",
        "field": "claims.1.evidence.1.quote",
    }
    assert "invented" not in json.dumps(cache) and "invented" not in json.dumps(correction.payload)
    valid = draft(correction.payload, "The axis tilts.\nThe angle varies.")
    cache[correction.key] = checkpoint(correction, valid)
    report = advance(book, cache)
    cite = report.items[0]["claims"][0]["evidence"][0]
    assert cite["end"] == len(answer) and cite["start"] == 0 and "quote" not in cite
    assert report.diagnostics[0]["outcome"] == "recovered"


@pytest.mark.parametrize(
    ("source", "quote", "claim", "reason"),
    [
        ("Four stars. Four stars.", "Four stars.", "Four stars.", "ambiguous_quote"),
        ("Use 10 seconds.", "Use 10 seconds.", "Use 11 seconds.", "unsupported_number"),
        ("Use 10 seconds.", "Use 10 seconds.", "Use 10 minutes.", "unsupported_quantity"),
        ("Do not move.", "move.", "Move.", "changed_negation"),
        ("Only draw in daylight.", "draw in daylight.", "Draw in daylight.", "missing_limit"),
        ("Does the axis tilt?", "the axis tilt", "The axis tilts.", "quoted_question"),
        ("Observe clouds.", "Observe clouds.", "Apples grow.", "unrelated_claim"),
    ],
)
def test_claim_failures_have_distinct_causes(source, quote, claim, reason):
    book = book_for((QUESTION, source))
    req = book.pages[0]
    step = advance(book, {req.key: checkpoint(req, reading(req.payload))})
    raw = draft(step.payload, quote)
    raw["claims"][0]["text"] = claim
    result = checkpoint(step, raw)
    assert result["error"] == "unsupported_claim" and result["diagnosis"]["cause"] == reason
    assert "claims.1" in result["diagnosis"]["field"]


def test_later_unlinked_amendments_require_decisions_but_separate_explicit_targets_do_not():
    book = book_for(
        (QUESTION, ANSWER),
        ("How do lenses focus?", "They refract light."),
        ("Which lens?", "Only the curved lens."),
    )
    page = book.pages[0]
    body = reading(page.payload, "record")
    body["items"][0]["route"] = "reusable"
    body["changes"] = [
        {"kind": "limit", "source": ["r6.1"], "target": ["r4.1"], "effect": "Curved only."}
    ]
    req = advance(book, {page.key: checkpoint(page, body)})
    assert not req.payload["must_check"] and set(req.refs) == {"r1.1", "r2.1"}
    body["changes"][0]["target"] = []
    req = advance(book, {page.key: checkpoint(page, body)})
    assert req.payload["must_check"][0]["source"] == ["r6.1"] and "r6.1" in req.refs
    raw = draft(req.payload)
    assert checkpoint(req, raw)["diagnosis"]["cause"] == "missing_change"


def test_context_estimate_does_not_replace_wire_or_billing_limits():
    route = ROUTES[0].model_copy(
        update={"max_input_bytes": 25000, "input_micros": 7, "output_micros": 12}
    )
    book = book_for((QUESTION, "星体的地轴倾斜。" * 435), route=route)
    results = {p.key: checkpoint(p, reading(p.payload)) for p in book.pages}
    req = advance(book, results)
    data = protocol.generation(route, **req.arguments()).data
    assert req.stage == "draft" and len(data) > 12000
    assert context_estimate(data) <= book.token_budget and req.upper == len(data) + 256
    assert req.reserve == route.cost(req.upper, route.max_output_tokens)
    narrow = book_for(
        (QUESTION, "星体的地轴倾斜。" * 435), route=route.model_copy(update={"max_input_bytes": 10500})
    )
    cache = {p.key: checkpoint(p, reading(p.payload)) for p in narrow.pages}
    step = advance(narrow, cache)
    assert step.stage == "context" and step.upper <= 10500 + 256


def test_localized_segments_only_rebuild_original_sentences():
    answer = "The axis tilts. " + ("A telescope records the image. " * 860) + "Never open the lens."
    book = book_for((QUESTION, answer))
    results = {p.key: checkpoint(p, reading(p.payload)) for p in book.pages}
    count = 0
    while isinstance(req := advance(book, results), Request) and "segment" in req.payload:
        count += 1
        assert count <= 8
        selections = []
        for ref, part in req.refs.items():
            quotes = ["The axis tilts."] if "The axis tilts." in part.text else []
            selections.append(
                {"ref": ref, "relation": "relevant" if quotes else "different_scope", "quotes": quotes}
            )
        body = {"segment": req.payload["segment"], "overflow": False, "selections": selections}
        results[req.key] = checkpoint(req, body)
    assert count and req.stage == "draft"
    assert "Never open" in str(req.payload) and "The axis tilts." in str(req.payload)
    assert all(part.text == part.line.text[part.start : part.end] for part in req.refs.values())
    assert all(p["text"] in answer or p["text"] == QUESTION for p in req.payload["direct"])


def test_overflow_or_unclear_scope_does_not_manufacture_a_quote():
    book = book_for((QUESTION, "A telescope records the image. " * 860))
    cache = {p.key: checkpoint(p, reading(p.payload)) for p in book.pages}
    step = advance(book, cache)
    assert "segment" in step.payload
    body = {
        "segment": step.payload["segment"],
        "overflow": False,
        "selections": [{"ref": r, "relation": "unclear", "quotes": []} for r in step.refs],
    }
    cache[step.key] = checkpoint(step, body)
    assert advance(book, cache).issues == ["unclear_scope"]
    with pytest.raises(GatewayError):
        validate(step, body | {"selections": []})


@pytest.mark.parametrize(
    ("source", "excerpt"),
    [
        ("If the lens is dry, wipe gently.", "wipe gently."),
        ("Use the path except in winter.", "Use the path"),
        ("云层稀薄不代表观测条件稳定。", "观测条件稳定。"),
    ],
)
def test_condition_cannot_be_removed_from_a_citation(source, excerpt):
    book = book_for((QUESTION, source))
    req = book.pages[0]
    next_step = advance(book, {req.key: checkpoint(req, reading(req.payload))})
    assert (
        checkpoint(next_step, draft(next_step.payload, excerpt))["diagnosis"]["cause"]
        == "missing_limit"
    )


def test_precise_response_path_contains_schema_names_only():
    book = book_for((QUESTION, ANSWER))
    validator = protocol.generation(book.route, **book.pages[0].arguments()).validator
    assert protocol._response_field(validator, ["items", 0, "refs", 1]) == "items.1.refs.2"
    assert protocol._response_field(validator, ["items", 0, "unexpected", "refs"]) == "items.1"
    assert not protocol._response_field(validator, ["not-a-field"])


def test_repair_of_a_split_answer_keeps_its_question_as_background():
    book = book_for((QUESTION, ANSWER * 105))
    page = book.pages[0]
    raw = reading(page.payload, "record")
    assert len(raw["items"]) > 1
    raw["items"][1]["refs"] = ["outside"]
    retry = advance(book, {page.key: checkpoint(page, raw)})
    assert [u["id"] for u in retry.payload["core"]] == ["u2"]
    assert retry.payload["background"][0]["text"] == QUESTION
    assert all(p["role"] != "user" for u in retry.payload["core"] for p in u["parts"])
