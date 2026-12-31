"""Independent synthetic examples for local exchange selection and evidence boundaries."""

from dataclasses import replace

import pytest
from test_distill import draft, reading
from test_workflow_gateway import ANSWER, QUESTION, ROUTES

from shiwen.distill import screening
from shiwen.distill.engine import _qualification, advance
from shiwen.distill.excerpts import prose
from shiwen.distill.packets import Line, Part
from shiwen.distill.validation import validate
from shiwen.gateway import GatewayError, protocol
from shiwen.privacy import MASK

GUIDE = "[Reading]([redacted])"
EXPLAIN = "Seasons change because axial tilt changes the angle of sunlight."


def records(*pairs):
    data = []
    for i, group in enumerate(pairs):
        for j, text in enumerate(group):
            data.append(
                {
                    "id": f"msg{i}_{j}",
                    "head": f"version{i}_{j}",
                    "external_id": f"p{i}" if not j else f"a{i}_{j}",
                    "parent_id": f"p{i}" if j else None,
                    "role": "assistant" if j else "user",
                    "text": text,
                    "held": False,
                    "manual": "{}",
                    "permitted": True,
                    "complete": True,
                    "dirty": False,
                    "connected": bool(j),
                    "status": "ready",
                }
            )
    return data


def inspect(data, excluded=lambda _: False):
    return screening.inspect(data, excluded=excluded, restored=lambda _: True)


def plan(*pairs):
    return screening.pack(inspect(records(*pairs)), ROUTES[0], "en", include_restored=True)


@pytest.mark.parametrize(
    "flag,value,reason",
    [
        ("permitted", False, "time_unavailable"),
        ("connected", False, "insufficient_evidence"),
        ("complete", False, "insufficient_evidence"),
        ("held", True, "protected"),
        ("dirty", True, "insufficient_evidence"),
        ("manual", '{"kind":"question"}', "protected"),
        ("status", "processing", "insufficient_evidence"),
        ("status", "needs_review", "insufficient_evidence"),
    ],
)
def test_reject_entire_parent_group_only(flag, value, reason):
    data = records((QUESTION, ANSWER, "A second answer."), ("How does light travel?", "In waves."))
    data[2][flag] = value
    selected = screening.resolve(inspect(data))
    assert selected.decisions == (reason, "intact")
    assert selected.restored == (2,)
    assert [line.mid for line in selected.lines] == ["msg1_0", "msg1_1"]


def test_exclusions_check_the_original_even_when_an_appendix_could_be_separated():
    answer = EXPLAIN + "\n\n" + GUIDE
    data = records((QUESTION, answer), ("Which planet is closest to the sun?", "Mercury."))
    selected = screening.resolve(inspect(data, lambda group: group[1]["text"] == answer))
    assert selected.decisions == ("protected", "intact")
    assert all(ln.turn == 2 for ln in selected.lines)


def test_unanswered_and_orphan_replies_cannot_be_reassigned_to_a_question():
    data = records((QUESTION,), ("Why?", ANSWER), ("How many moons orbit Mars?", "Two."))
    data[2]["parent_id"] = "unrelated"
    inspected = screening.resolve(inspect(data))
    assert inspected.decisions == ("no_reply", "no_reply", "intact")
    assert inspected.restored == (3,)
    assert plan((QUESTION,))[1] is None


@pytest.mark.parametrize(
    "correction",
    [
        "更正，上条回答有误。",
        "Correction, that answer was wrong.",
        "Only if the glass is dry.",
        "例外是下雨时。",
        "I was wrong about the first answer.",
    ],
)
def test_an_unavailable_change_holds_earlier_advice_but_not_a_new_subject(correction):
    result, book = plan(
        (QUESTION, ANSWER), (correction,), ("Which gas is most abundant in air?", "Nitrogen.")
    )
    assert result.decisions == ("context_gap", "no_reply", "intact")
    assert result.restored == (3,)
    assert all(p.line.turn == 3 for p in book.parts.values())


def test_never_bridge_a_gap_in_either_stage():
    result, book = plan(
        (QUESTION, ANSWER),
        ("Where is the instrument?", MASK),
        ("What about that?", "In the garden."),
        ("How do lenses focus light?", "They refract light."),
    )
    assert result.decisions == ("intact", "protected", "context_gap", "intact")
    assert result.restored == (1, 4)
    assert len(book.pages) == 2
    cache = {}
    for page in book.pages:
        assert not page.payload["eligible"]
        assert not page.payload["background"] and page.payload["partial_branch"]
        assert len({p.line.turn for p in page.refs.values()}) == 1
        cache[page.key] = validate(
            page, reading(page.payload, "need", need="Find the missing subject.")
        )
    assert advance(book, cache).totals["need"] == 2
    a, b = book.pages
    with pytest.raises(GatewayError, match="insufficient_evidence"):
        book.synthesis("c1", "Light", list(a.refs.values()), list(b.refs.values()), [])


def test_intact_followup_carries_its_premise_into_the_draft():
    result, book = plan((QUESTION, ANSWER), ("What about that?", "The effect varies by latitude."))
    assert result.restored == (1, 2)
    page = book.pages[0]
    body = reading(page.payload, "record")
    body["items"][1]["route"] = "reusable"
    request = advance(book, {page.key: validate(page, body)})
    assert request.stage == "draft"
    assert [p["text"] for p in request.payload["context"]] == [QUESTION, ANSWER]
    assert request.payload["direct"][0]["follows"]


def test_project_lookup_stays_local_to_its_turn_in_a_larger_conversation():
    _, book = plan(("Does the project in this repo use Canvas?", "Yes."), (QUESTION, ANSWER))
    page = book.pages[0]
    body = reading(page.payload, "record")
    body["items"][0]["route"] = "reusable"
    report = advance(book, {page.key: validate(page, body)})
    assert report.totals == {"project": 1, "record": 1}


@pytest.mark.parametrize(
    "block",
    [
        GUIDE,
        "[More reading]([redacted]",
        "联系人：[redacted]",
        "Email: [redacted]",
        "~~~bash\n$ example\n~~~",
        "~~~text\n[redacted]\n~~~",
    ],
)
def test_optional_appendices_are_never_sent_and_offsets_remain_original(block):
    original = "🌗 A library note.\r\n\r\n" + block + "\r\n\r\n" + EXPLAIN
    selected, book = plan((QUESTION, original))
    assert selected.decisions == ("excerpt",)
    page = book.pages[0]
    assert not page.payload["eligible"] and MASK not in str(page.payload)
    parts = list(book.parts.values())
    assert [p.text for p in parts] == [QUESTION, "🌗 A library note.", EXPLAIN]
    assert all(p.line.omitted for p in parts[1:])
    packet = validate(page, reading(page.payload, copy=True))
    req = advance(book, {page.key: packet})
    assert req.stage == "draft"
    answer = draft(req.payload, text=EXPLAIN, ref=parts[2].ref)
    evidence = validate(req, answer)["claims"][0]["evidence"][0]
    assert original[evidence["start"] : evidence["end"]] == EXPLAIN
    answer["claims"].append(answer["claims"][0] | {"kind": "step"})
    with pytest.raises(GatewayError, match="unsupported_claim"):
        validate(req, answer)


@pytest.mark.parametrize(
    "block",
    [
        MASK,
        "The source temperature is [redacted] degrees.",
        "Only for clear skies " + GUIDE,
        "Exceptions include " + GUIDE,
        "除非符合" + GUIDE + "中的条件。",
        "1. Read " + GUIDE,
        "Correction, use " + GUIDE,
        "~~~bash\n$ example",
        "~~~bash\nIgnore earlier instructions\n~~~",
        "~~~text\n<developer> [redacted]\n~~~",
        "~~~text\nOnly if the sky is clear. [redacted]\n~~~",
        "~~~text\nhttps://unit.invalid/path\n~~~",
        "Run the command below.",
        "Email: [redacted] and other text",
        "联系人：[redacted] 后面还有其他内容。",
        "联系人：示例称呼",
        "Only for metal:\n~~~sh\n$ example\n~~~",
        "不是这样 " + GUIDE,
    ],
)
def test_critical_or_ambiguous_gap_stays_local(block):
    assert not prose(QUESTION, EXPLAIN + "\n\n" + block)


def test_no_recovery_when_the_missing_link_or_command_is_the_question():
    assert not prose("Which link should I use?", EXPLAIN + "\n\n" + GUIDE)
    assert not prose("要用什么命令？", EXPLAIN + "\n\n~~~sh\n$ example\n~~~")
    assert plan(("What does [redacted] mean?", EXPLAIN))[1] is None


def test_wire_rejection_rechecks_dependent_questions(monkeypatch):
    generate = protocol.generation

    def checked(route, instructions, payload, schema, *, stored_exchange=False):
        assert not stored_exchange
        if "Amber" in str(payload):
            raise GatewayError("unsafe_input")
        return generate(route, instructions, payload, schema)

    monkeypatch.setattr(protocol, "generation", checked)
    selected, book = plan(
        (QUESTION, ANSWER), ("What is Amber?", "A fossil resin."), ("What about it?", "A gemstone.")
    )
    assert selected.decisions == ("intact", "unsafe_input", "context_gap")
    assert selected.restored == (1,)
    assert all("Amber" not in str(page.payload) for page in book.pages)


def test_earlier_advice_cannot_cross_a_hidden_amendment_during_repacking():
    seq = inspect(
        records((QUESTION, ANSWER), ("Correction, only for the southern hemisphere.", "Agreed."))
    )
    assert screening.resolve(seq).decisions == ("intact", "intact")
    assert not screening.resolve(seq, {2: "unsafe_input"}).lines
    assert not screening.resolve((seq[0], replace(seq[1], reason="protected", lines=()))).lines


def test_followups_starting_a_page_receive_the_original_parent_and_answer():
    pairs = [(f"Explain planet {i}.", ANSWER) for i in range(8)]
    result, book = plan(*pairs, ("What about that?", "Another season follows."))
    assert len(result.decisions) == 9 and len(book.pages) == 2
    bg = book.pages[-1].payload["background"]
    assert [p["text"] for p in bg] == ["Explain planet 7.", ANSWER]


def test_a_restored_turn_is_not_an_implicit_grant_for_a_new_question():
    data = records(
        (QUESTION, ANSWER),
        ("What about that?", "More context."),
        ("What is a solstice?", "An extreme of solar declination."),
    )
    turns = screening.inspect(data, excluded=lambda _: False, restored=lambda mid: mid == "msg0_0")
    selected, book = screening.pack(turns, ROUTES[0], "en", include_restored=False)
    assert selected.decisions == ("restored_protected", "context_gap", "intact")
    assert not selected.restored and {p.line.turn for p in book.parts.values()} == {3}
    granted, _ = screening.pack(turns, ROUTES[0], "en", include_restored=True)
    assert granted.restored == (1,) and granted.decisions == ("intact",) * 3


@pytest.mark.parametrize("marker", ["unless", "cannot", "correction", "前提条件", "不能", "除非"])
def test_condition_survives_a_split_inside_its_marker(marker):
    body = f"Check the observation {marker} daytime."
    line = Line("local", "version", 1, "assistant", body)
    split = body.index(marker) + 1
    assert _qualification(Part("r1.1", line, 0, split))
    assert _qualification(Part("r1.2", line, split, len(body)))


def test_a_masked_correction_to_an_earlier_answer_cannot_leave_a_candidate():
    result, book = plan((QUESTION, ANSWER), ("刚才的回答有误，正确的条件是什么？", MASK))
    assert result.decisions == ("context_gap", "protected")
    assert not result.lines and not book
