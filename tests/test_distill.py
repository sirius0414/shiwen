"""Exercise the evidence protocol using independent, fictional text and model responses."""

from __future__ import annotations

from dataclasses import replace

import pytest
from test_workflow_gateway import ANSWER, QUESTION, ROUTES

from shiwen.distill.engine import Report, advance
from shiwen.distill.packets import Book, Line, Request
from shiwen.distill.sampling import BUCKETS, Choice, _assign
from shiwen.distill.validation import can_quote, validate
from shiwen.gateway import GatewayError, protocol


def book_for(*pairs, route=None):
    lines = []
    for i, pair in enumerate(pairs, 1):
        for j, text in enumerate(pair):
            lines.append(Line(f"m{i}_{j}", f"rev{i}_{j}", i, "assistant" if j else "user", text))
    return Book(tuple(lines), route or ROUTES[0], "en")


def reading(payload, route="candidate", *, copy=False, need=""):
    return {
        "packet": payload["packet"],
        "items": [
            {
                "units": [u["id"]],
                "focus": "Seasons",
                "refs": [p["ref"] for p in u["parts"]],
                "route": {
                    "candidate": "reusable",
                    "record": "transient",
                    "project": "project_only",
                    "need": "missing_context",
                }[route],
                "why": need or "Scope of the answer",
                "copy": copy,
            }
            for u in payload["core"]
        ],
        "changes": [],
        "overflow": False,
    }


def draft(payload, text=ANSWER, ref=None):
    source = ref or next(p["ref"] for p in payload["direct"] if p["role"] == "assistant")
    return {
        "candidate": payload["candidate"],
        "status": "draft",
        "title": "Seasonal light",
        "question": QUESTION,
        "claims": [
            {
                "kind": "answer",
                "text": text,
                "basis": "assistant",
                "evidence": [{"ref": source, "quote": text}],
            }
        ],
        **({"checks": []} if payload["must_check"] else {}),
        "reason": "The text explains the phenomenon.",
        "need": [],
        "practice": False,
        "overflow": False,
    }


def test_balance_handles_overlapping_labels_and_shortages():
    pool = [
        Choice(str(i % 3), str(i), str(i), "chat", (BUCKETS[i % 5],), "short", "en") for i in range(40)
    ]
    pool[0] = replace(pool[0], buckets=("context", "concept"))
    pool.append(replace(pool[1], anchor="other-branch"))
    selection = _assign(pool, 40, "seed")
    assert len(selection) == len({(c.scope, c.thread) for _, c in selection}) == 40
    assert [sum(t == bucket for t, _ in selection) for bucket in BUCKETS] == [8] * 5
    assert _assign(pool, 40, "seed") == selection
    assert len(_assign(pool[1:], 40, "seed")) == 39


def test_splits_multibyte_text_without_replacing_source_or_context():
    book = book_for(
        ("如何比较同一组观测？", ("测量风速时，使用一致的单位。\r\n" * 600) + "末尾的注释。")
    )
    assert len(book.pages) > 2
    assert all(0 < p.upper <= 12000 for p in book.pages)
    external = [v for page in book.pages for u in page.payload["core"] for v in u["parts"]]
    assert len(external) == len(book.parts) == len({x["ref"] for x in external})
    assert "".join(p["text"] for p in external if p["role"] == "assistant") == (
        "测量风速时，使用一致的单位。\r\n" * 600 + "末尾的注释。"
    )
    assert book.pages[-1].payload["background"]
    assert all("rev1_" not in str(req.payload) for req in book.pages)


def test_complete_copy_only_with_both_whole_records():
    book = book_for((QUESTION, ANSWER))
    page = advance(book, {})
    saved = validate(page, reading(page.payload, copy=True))
    report = advance(book, {page.key: saved})
    assert isinstance(report, Report)
    assert report.totals == {"draft": 1, "excerpts": 1}
    assert "answer" not in report.items[0]
    assert report.items[0]["via"] == "copy"
    for q, a in [("Can this project draw a map?", ANSWER), ("那个呢？", "是的。")]:
        book = book_for((q, a))
        page = advance(book, {})
        next_step = advance(book, {page.key: validate(page, reading(page.payload, copy=True))})
        assert isinstance(next_step, Request) and next_step.stage == "draft"


def test_initial_coverage_references_and_empty_verdict_are_distinct():
    book = book_for((QUESTION, ANSWER), ("Water the plants.", "Done."))
    page = book.pages[0]
    body = reading(page.payload, "record")
    good = validate(page, body)
    assert advance(book, {page.key: good}).totals == {"record": 2}
    for key, value in [("packet", "other"), ("items", body["items"][:1]), ("items", [])]:
        with pytest.raises(GatewayError):
            validate(page, body | {key: value})
    body["items"][0]["refs"].append("r4.1")
    with pytest.raises(GatewayError):
        validate(page, body)
    body = reading(page.payload)
    body["items"][0]["copy"] = ["r2.1", "r1.1"]
    with pytest.raises(GatewayError):
        validate(page, body)


def test_reuse_derived_from_the_complete_original_pair_never_an_arbitrary_ref():
    book = book_for((QUESTION, ANSWER))
    page = book.pages[0]
    body = reading(page.payload, copy=True)
    body["items"][0]["refs"].reverse()
    assert validate(page, body)["items"][0]["copy"] == ["r1.1", "r2.1"]
    body["items"][0]["refs"].pop()
    saved = validate(page, body)
    assert not saved["items"][0]["copy"]
    assert advance(book, {page.key: saved}).stage == "draft"
    for route in ("project", "record"):
        saved = validate(page, reading(page.payload, route, copy=True))
        assert not saved["items"][0]["copy"]


@pytest.mark.parametrize(
    "pair",
    [
        ("Which file format does this application use?", "This application uses CSV."),
        ("当前仓库默认用哪种配色？", "这个仓库使用浅色。"),
        ("## 该工程支持夜间主题吗？", "支持。"),
    ],
)
def test_scoped_lookup_cannot_be_promoted_by_a_reuse_suggestion(pair):
    book = book_for(pair)
    page = book.pages[0]
    result = advance(book, {page.key: validate(page, reading(page.payload, copy=True))})
    assert isinstance(result, Report) and result.totals == {"project": 1}


def test_a_method_in_a_project_question_reaches_synthesis_without_an_empty_checklist():
    book = book_for(("How does this repository order events?", "First compare dates, then names."))
    page = book.pages[0]
    req = advance(book, {page.key: validate(page, reading(page.payload, copy=True))})
    assert req.stage == "draft" and "checks" not in req.arguments()["schema"]["properties"]
    obj = draft(req.payload, "First compare dates, then names.")
    obj.update(title="Event order", question="How should events be ordered?")
    assert validate(req, obj)["status"] == "draft"
    with pytest.raises(GatewayError, match="unsupported_claim"):
        validate(req, obj | {"question": "How does the current repository order events?"})


def test_incomplete_page_never_treated_as_no_knowledge():
    book = book_for(*[(f"Read the {i} label.", "Done.") for i in range(9)])
    first, second = book.pages
    saved = {first.key: validate(first, reading(first.payload))}
    assert advance(book, saved).key == second.key
    saved[second.key] = {"error": "incomplete"}
    issue = advance(book, saved)
    assert issue.issues == ["incomplete"]
    assert len(issue.items) == len(first.payload["core"])
    assert all(item["status"] == "need" and item["issue"] == "unread_context" for item in issue.items)


def test_overflow_splits_units_without_reusing_neighbor_as_new_intent():
    book = book_for((QUESTION, ANSWER), ("Close the book.", "Done."))
    first = book.pages[0]
    results = {first.key: validate(first, reading(first.payload) | {"overflow": True, "items": []})}
    for expected in ["u1", "u2"]:
        child = advance(book, results)
        assert child.payload["core"][0]["id"] == expected and child.payload["background"]
        results[child.key] = validate(child, reading(child.payload, "record"))
    assert advance(book, results).totals == {"record": 2}


def test_last_page_can_restrict_first_answer_even_with_no_matching_keyword():
    book = book_for(
        (QUESTION, ANSWER),
        *[(f"File the note {i}.", "Done.") for i in range(15)],
        ("Earlier feedback applies to the blue planet alone.",),
    )
    cache = {}
    for i, page in enumerate(book.pages):
        assert advance(book, cache).key == page.key
        result = reading(page.payload, "record")
        if not i:
            result["items"][0]["route"] = "reusable"
        if i == 2:
            source = page.payload["core"][0]["parts"][0]["ref"]
            result["changes"] = [
                {"kind": "limit", "source": [source], "target": [], "effect": "Only the blue planet."}
            ]
        cache[page.key] = validate(page, result)
    req = advance(book, cache)
    assert req.stage == "draft" and req.payload["context"][0]["ref"] == source
    raw = draft(req.payload)
    with pytest.raises(GatewayError, match="incomplete"):
        validate(req, raw)
    raw["checks"] = [{"id": "e1", "refs": [source, "r2.1"], "result": "applied"}]
    with pytest.raises(GatewayError, match="unsupported_claim"):
        validate(req, raw)
    raw["claims"].append(
        {
            "kind": "condition",
            "basis": "personal",
            "text": req.payload["context"][0]["text"],
            "evidence": [{"ref": source, "quote": req.payload["context"][0]["text"]}],
        }
    )
    cache[req.key] = validate(req, raw)
    assert advance(book, cache).totals["draft"] == 1


def test_separate_context_request_only_if_new_evidence_can_be_added():
    book = book_for(
        *[(f"Note {i}", "Done.") for i in range(7)],
        ("How are the seasons defined?", ANSWER),
        ("Which one?", "Autumn."),
    )
    saved = {}
    for i, page in enumerate(book.pages):
        body = reading(
            page.payload, "record" if not i else "need", need="Earlier question" if i else ""
        )
        saved[page.key] = validate(page, body)
    extra = advance(book, saved)
    assert extra.stage == "context" and extra.payload["background"]
    assert {u["id"] for u in extra.payload["core"]} == {"u9"}
    saved[extra.key] = validate(extra, reading(extra.payload, "need", need="Earlier question"))
    assert advance(book, saved).totals["need"] == 1


@pytest.mark.parametrize(
    "mutation",
    [
        "invent",
        "number",
        "wrong_speaker",
        "negation",
        "detached",
        "title",
        "practice",
        "empty",
        "duplicate",
    ],
)
def test_unsupported_claims_are_held(mutation):
    text = "Never store samples at 15 °C."
    if mutation == "duplicate":
        text += " " + text
    book = book_for(("How are samples stored?", text))
    page = book.pages[0]
    req = advance(book, {page.key: validate(page, reading(page.payload))})
    obj = draft(req.payload, text)
    claim = obj["claims"][0]
    cite = claim["evidence"][0]
    match mutation:
        case "invent":
            cite.update(quote="A different text")
        case "number":
            claim.update(text="Never store samples at 17 °C.")
        case "wrong_speaker":
            claim.update(basis="personal")
        case "negation":
            claim.update(text="Store samples at 15 °C.")
        case "detached":
            cite.update(ref="other")
        case "title":
            obj.update(title="However")
        case "practice":
            obj.update(practice=True)
        case "empty":
            obj.update(claims=[])
        case "duplicate":
            cite.update(quote="Never store samples at 15 °C.")
    with pytest.raises(GatewayError):
        validate(req, obj)


def test_safe_text_gate_before_pagination_and_byte_cap():
    with pytest.raises(GatewayError, match="unsafe_input"):
        book_for((QUESTION, "A sentence. " * 800 + "[redacted]"))
    with pytest.raises(GatewayError, match="too_large"):
        book_for((QUESTION, ANSWER), route=ROUTES[0].model_copy(update={"max_input_bytes": 1024}))


def test_small_previews_can_reach_project_only_libraries():
    one = Choice("s", "t", "a", "chat", ("project",), "short", "en")
    assert _assign([one], 1, "seed") == [("project", one)]


@pytest.mark.parametrize("format", ["json_object", "json_schema"])
def test_each_continuation_requires_a_separate_verdict_and_fits_the_wire(format):
    route = ROUTES[0].model_copy(update={"format": format, "max_input_bytes": 9900})
    question = "如何在观测时标注位置？"
    book = book_for((question, ("在图上标出观测地点。🌌\r\n" * 300) + "请保留末尾。"), route=route)
    assert len(book.pages) > 1
    assert all(len(u.parts) == 1 for u in book.units)
    for page in book.pages:
        query = protocol.generation(route, **page.arguments())
        assert len(query.data) <= route.max_input_bytes
        assert page.upper == 256 + len(query.data) <= book.cap
        body = reading(page.payload, "record")
        body["items"].pop()
        with pytest.raises(GatewayError, match="incomplete"):
            validate(page, body)


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("How is the result calculated?", "Done."),
        ("Does our project store maps?", "It stores maps."),
        ("那个位置呢？", "正确。"),
        ("## 当前项目支持分支吗？", "支持分支。"),
        ("那么为什么画完图后？", "选择一种布局。"),
        ("Please deploy the graphics.", "The deployment is complete."),
    ],
)
def test_unclear_pair_cannot_bypass_second_reading(question, answer):
    assert not can_quote(question, answer)


def test_a_question_or_a_cut_negation_cannot_be_a_claim():
    for body, proposed in [
        ("Do leaves reflect blue light?", "leaves reflect blue light"),
        ("Plants do not reflect blue light.", "reflect blue light"),
        ("Flowers bloom only in spring.", "Flowers bloom"),
        ("Never " + "slowly " * 409 + "move the marker.", "move the marker."),
    ]:
        book = book_for((QUESTION, body))
        results = {p.key: validate(p, reading(p.payload)) for p in book.pages}
        req = advance(book, results)
        source = next(p.ref for p in req.refs.values() if proposed in p.text)
        with pytest.raises(GatewayError, match="unsupported_claim"):
            validate(req, draft(req.payload, proposed, source))


def test_separate_sentence_after_a_quote_does_not_change_its_polarity():
    book = book_for((QUESTION, ANSWER + " Do not stare at the Sun."))
    page = book.pages[0]
    req = advance(book, {page.key: validate(page, reading(page.payload))})
    assert validate(req, draft(req.payload))["status"] == "draft"


def test_whole_long_answer_that_cannot_be_represented_is_held_without_shortening():
    book = book_for((QUESTION, "Only compare the same month. " * 700))
    results = {p.key: validate(p, reading(p.payload)) for p in book.pages}
    report = advance(book, results)
    checks = 0
    while isinstance(report, Request):
        checks += 1
        assert checks <= 8 and report.stage == "context"
        # Even an attempt to dismiss every fragment cannot discard a qualification.
        results[report.key] = validate(
            report,
            {
                "segment": report.payload["segment"],
                "overflow": False,
                "selections": [
                    {"ref": r, "relation": "different_scope", "quotes": []} for r in report.refs
                ],
            },
        )
        report = advance(book, results)
    assert checks and isinstance(report, Report)
    assert report.issues == ["too_large"]
    assert report.items[0]["status"] == "need"


def test_invalid_combination_does_not_escape_after_the_reading(monkeypatch):
    book = book_for((QUESTION, ANSWER))
    page = book.pages[0]

    def blocked(*args):
        raise GatewayError("unsafe_input")

    monkeypatch.setattr(book, "synthesis", blocked)
    report = advance(book, {page.key: validate(page, reading(page.payload))})
    assert isinstance(report, Report) and report.issues == ["unsafe_input"] and not report.items
