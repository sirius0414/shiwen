"""Only the missing source-backed item may be included in an owner-reviewed retry."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from shiwen.knowledge import (
    Message,
    aggregate_proposals,
    apply_supplements,
    missing_requests,
    model_requests,
    validate_proposal,
)


def packet(*, complete=True, declared=""):
    q = Message(
        ref="original-prompt",
        role="user",
        text=(
            declared
            + "1. What is a topographic map?\n2. How do I compare contour lines?\n3. Why does map scale matter?"
        ),
    )
    a = Message(
        ref="original-reply",
        role="assistant",
        text=(
            "1. A topographic map depicts terrain. Only if the legend defines the symbols.\n"
            "2. Compare the heights attached to each contour. However, separate maps may use different units.\n"
            "3. A scale bar relates distance on the map to distance on the ground."
        ),
        complete=complete,
    )
    return model_requests(q, [a], locale="en")[0]


def item(req, part, source, **fields):
    return {
        "part": part,
        "question_quote": "",
        "decision": "propose",
        "answer": req.source_map[source].quote,
        "support": [source],
        "reason": [],
        "conditions": [],
        "exceptions": [],
        "topic": "",
        "domain": "",
        "scene": "",
        "aliases": [],
        "hint": "",
        **fields,
    }


def partial(req):
    return validate_proposal(req, {"items": [item(req, "p3", "s5"), item(req, "p1", "s1")]})


def receipt(req):
    return validate_proposal(
        req,
        {
            "items": [
                item(
                    req,
                    req.part_names[0],
                    next(k for k, v in req.source_map.items() if v.usage == "support"),
                )
            ]
        },
    )


def test_repair_contains_only_the_original_omitted_part_and_its_qualifications():
    req = packet()
    first = partial(req)
    assert first.issues == ("missing_part",)
    (retry,) = missing_requests([req], [first])
    assert retry.request_id != req.request_id
    assert missing_requests([req], [first]) == (retry,)
    assert retry.payload["parts"] == [req.payload["parts"][1]]
    assert retry.payload["sources"] == req.payload["sources"][2:4]
    assert retry.part_names == ("p2",) and list(retry.source_map) == ["s3", "s4"]
    text = json.dumps(retry.payload)
    for removed in ("topographic", "scale bar", "original-reply", "original-prompt", "legend"):
        assert removed not in text
    followup = receipt(retry)
    repaired = apply_supplements([req], [first], [retry], [followup])
    final = aggregate_proposals([req], repaired)
    assert final.status == "ok" and not final.issues and not final.pending
    assert len(final.parts) == 3
    assert final.parts[0] == first.parts[0] and final.parts[2] == first.parts[1]
    assert repaired[0].parts[0] is first.parts[0]
    assert repaired[0].parts[1] == followup.parts[0]
    assert first.status == "partial" and first.pending
    assert final.parts[1].exceptions == (req.sources[3].quote,)
    assert missing_requests([req], repaired) == ()
    assert apply_supplements([req], [first], [retry], [followup]) == repaired


def test_several_missing_parts_cannot_swap_or_expand_their_sources():
    req = packet()
    first = validate_proposal(req, {"items": [item(req, "p2", "s3")]})
    one, three = missing_requests([req], [first])
    assert one.part_names == ("p1",) and three.part_names == ("p3",)
    assert set(one.source_map) == {"s1", "s2"} and set(three.source_map) == {"s5"}
    repaired = apply_supplements([req], [first], [three, one], [receipt(one), receipt(three)])
    result = aggregate_proposals([req], repaired)
    assert result.parts[1] == first.parts[0] and result.status == "ok"
    with pytest.raises(ValueError, match="invalid_supplement"):
        apply_supplements([req], [first], [one, three], [receipt(one), receipt(one)])
    with pytest.raises(ValueError, match="invalid_supplement"):
        apply_supplements([req], [first], [one], [receipt(one)])


def test_shared_user_qualification_keeps_its_source_ref_and_only_the_missing_answer():
    req = packet(declared="In a test environment.\n")
    first = validate_proposal(req, {"items": [item(req, "p3", "s6"), item(req, "p1", "s2")]})
    (retry,) = missing_requests([req], [first])
    assert retry.part_names == ("p2",)
    assert set(retry.source_map) == {"s1", "s4", "s5"}
    assert retry.source_map["s1"].role == "user"
    checked = receipt(retry)
    assert checked.parts[0].scope == "test"
    assert "In a test environment." in checked.parts[0].conditions
    illegal = validate_proposal(retry, {"items": [item(retry, "p2", "s1")]})
    assert illegal.status == "invalid" and "invalid_role" in illegal.issues


@pytest.mark.parametrize(
    "change",
    [
        {"part": "p1"},
        {"part": "p9"},
        {"support": ["s1"]},
        {"support": ["s5"]},
        {"support": ["s1", "s3"]},
        {"answer": "The contour is 30 meters high."},
        {"decision": "need_context", "answer": "", "support": []},
        {"decision": "no_knowledge", "answer": "", "support": [], "reason": ["s3"]},
        {"question_quote": "What is a topographic map?"},
    ],
)
def test_unauthorized_missing_or_uncited_repair_does_not_replace_any_prior_part(change):
    req = packet()
    first = partial(req)
    (retry,) = missing_requests([req], [first])
    proposal = item(retry, "p2", "s3")
    result = validate_proposal(retry, {"items": [{**proposal, **change}]})
    with pytest.raises(ValueError, match="invalid_supplement"):
        apply_supplements([req], [first], [retry], [result])
    assert first == partial(req)


def test_mutated_packet_wrong_checkpoint_and_forged_anchor_all_fail_closed():
    req = packet()
    first = partial(req)
    (retry,) = missing_requests([req], [first])
    result = receipt(retry)
    wrong = replace(
        retry, sources=(*retry.sources, req.sources[0]), source_refs=(*retry.source_refs, "s1")
    )
    forged = result.model_copy(update={"parts": (first.parts[0],)})
    changed = result.parts[0].evidence[1].model_copy(update={"ref": "foreign"})
    bad = result.model_copy(
        update={
            "parts": (
                result.parts[0].model_copy(update={"evidence": (result.parts[0].evidence[0], changed)}),
            )
        }
    )
    for plan, receipt_ in [(wrong, result), (retry, first), (retry, forged), (retry, bad)]:
        with pytest.raises(ValueError, match="invalid_supplement"):
            apply_supplements([req], [first], [plan], [receipt_])


def test_nothing_is_resent_for_unavailable_ambiguous_or_rejected_data():
    req = packet()
    first = partial(req)
    short = packet(complete=False)
    assert not missing_requests([short], [partial(short)])
    assert not missing_requests([req], [])
    assert not missing_requests([req], [first, first])
    assert not missing_requests([req], [first.model_copy(update={"request_id": "unrelated"})])
    assert not missing_requests(
        [req], [first.model_copy(update={"issues": ("invalid_citation", "missing_part")})]
    )
    later = replace(req, chunk_count=2)
    assert not missing_requests([later], [first])
    q = Message(ref="prompt", role="user", text="What is a comet? What is the orbital period?")
    a = Message(ref="reply", role="assistant", text="A comet contains frozen gases.")
    unrelated = model_requests(q, [a])[0]
    pending = validate_proposal(unrelated, {"items": [item(unrelated, "p1", "s1")]})
    assert not missing_requests([unrelated], [pending])


def pages():
    q = Message(ref="pairs", role="user", text="1. What is reflection?\n2. What is refraction?")
    a = Message(
        ref="beam",
        role="assistant",
        text=("1. Reflection sends a ray back.\n2. Refraction bends the ray.\n") * 64,
    )
    requests = model_requests(q, [a])
    assert len(requests) == 2
    saved = tuple(validate_proposal(req, {"items": [item(req, "p1", "s1")]}) for req in requests)
    return requests, saved


def test_sibling_pages_have_the_same_omission_but_disjoint_approved_sources():
    base, saved = pages()
    first, second = missing_requests(base, saved)
    assert first.request_id != second.request_id
    assert first.anchors == second.anchors == (base[0].parts[1],)
    assert (first.payload["chunk"], second.payload["chunk"]) == (1, 2)
    assert first.payload["chunks"] == second.payload["chunks"] == 2
    assert first.sources[-1].end <= second.sources[0].start
    assert set(first.source_map) == set(second.source_map) == {f"s{n}" for n in range(2, 65, 2)}
    merged = apply_supplements(base, saved, [first, second], [receipt(second), receipt(first)])
    assert [p.request_id for p in merged] == [r.request_id for r in base]
    result = aggregate_proposals(base, merged)
    assert not result.issues and not result.pending and result.status == "ok"
    assert result.parts[0] == aggregate_proposals(base, saved).parts[0]
    assert {e.start for e in result.parts[1].evidence if e.usage == "support"} == {
        first.sources[0].start,
        second.sources[0].start,
    }
    assert not result.parts[1].reviewable


def test_a_completed_sibling_page_or_overlapping_answer_disables_a_second_dispatch():
    base, saved = pages()
    finished = validate_proposal(
        base[0], {"items": [item(base[0], "p1", "s1"), item(base[0], "p2", "s2")]}
    )
    assert not missing_requests(base, [finished, saved[1]])
    assert not missing_requests([base[0]], saved[:1])
    overlap = replace(base[1], sources=(base[1].sources[0], base[0].sources[1], *base[1].sources[2:]))
    assert not missing_requests([base[0], overlap], saved)
    duplicate = replace(base[1], chunk_index=0)
    assert not missing_requests([base[0], duplicate], saved)


def test_a_numbered_exception_stays_with_its_paragraph_even_if_it_names_the_next_subject():
    q = Message(
        ref="subjects", role="user", text="1. Why apply a wash?\n2. How does dry brushing work?"
    )
    a = Message(
        ref="panel",
        role="assistant",
        text=(
            "1. A wash adds a thin layer of color. It helps unify the painting. "
            "Only if the pigment is diluted. However, dry brushing produces a different texture.\n"
            "2. Dry brushing leaves pigment on raised areas. This creates a grainy effect."
        ),
    )
    (req,) = model_requests(q, [a])
    original = validate_proposal(req, {"items": [item(req, "p1", "s1")]})
    assert original.parts[0].exceptions == (req.source_map["s4"].quote,)
    (retry,) = missing_requests([req], [original])
    assert list(retry.source_map) == ["s5", "s6"]
    (fixed,) = apply_supplements([req], [original], [retry], [receipt(retry)])
    assert fixed.parts[0] == original.parts[0]
    assert fixed.parts[1].exceptions == ()


def test_ownership_keeps_the_previous_page_number_until_the_next_explicit_marker():
    q = Message(ref="frame", role="user", text="1. What is a groove?\n2. What is a bevel?")
    a = Message(
        ref="wood",
        role="assistant",
        text=(
            "1. A groove is a channel.\n2. A bevel is a sloped edge.\n" * 31
            + "2. A bevel is a sloped edge.\n1. A groove is a channel.\n"
            + "However, the bevel can still be cut on the same piece.\n"
            + "1. A groove is a channel.\n2. A bevel is a sloped edge."
        ),
    )
    first, second = model_requests(q, [a])
    saved = (
        validate_proposal(first, {"items": [item(first, "p1", "s1")]}),
        validate_proposal(second, {"items": [item(second, "p1", "s2")]}),
    )
    left, right = missing_requests((first, second), saved)
    assert left.sources[-1] == first.source_map["s63"]
    assert list(right.source_map) == ["s3"]
    assert "same piece" not in json.dumps(right.payload)
    reverse = missing_requests((second, first), saved)
    assert reverse == (right, left)
