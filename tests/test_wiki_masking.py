"""Study suggestions use complete, attributable explanations."""

import pytest
from test_advice import note
from test_end_to_end import START, messages, ok, run

from shiwen.knowledge import Message, WikiEntry, analyze_turn, build_wiki
from shiwen.knowledge.concepts import comparison_terms, explained_terms
from shiwen.knowledge.wiki import article_note

LESSON = ("In joinery, how do I follow the next lesson?", "First understand a tenon.")
QUESTION = "In joinery, what is a tenon?"
ANSWER = "A tenon is a projection cut to fit a matching mortise."


def _open(entry):
    source = note(*LESSON, "lesson")
    for locale in ("en", "zh-CN"):
        result = build_wiki([source, entry], locale=locale)
        assert not result.relations
        [gap] = result.gaps
        assert gap.target == "tenon" and not gap.possible_explanations
        assert {i for t in result.topics for i in t.knowledge_ids} == {"lesson", "detail"}


@pytest.mark.parametrize("role", ["question", "support"])
@pytest.mark.parametrize("issue", ["absent", "blank", "invisible", "tool", "unrelated"])
def test_confirmation_does_not_supply_a_missing_original(role, issue):
    entry = note(QUESTION, ANSWER, "detail")
    assert build_wiki([note(*LESSON, "lesson"), entry]).relations
    refs = []
    for ref in entry.candidate.evidence:
        if ref.usage == role:
            if issue == "absent":
                continue
            if issue == "tool":
                ref = ref.model_copy(update={"role": "tool"})
            else:
                quote = {"blank": " ", "invisible": "\u200b", "unrelated": "x"}[issue] * len(ref.quote)
                ref = ref.model_copy(update={"quote": quote})
        refs.append(ref)
    candidate = entry.candidate.model_copy(update={"evidence": tuple(refs)})
    assert explained_terms(candidate, ("tenon",)) == ((), None)
    assert not comparison_terms(candidate, ())
    for status in ("pending", "confirmed"):
        _open(entry.model_copy(update={"candidate": candidate, "status": status}))
    if issue != "unrelated":
        _open(entry.model_copy(update={"candidate": candidate, "status": "confirmed", "manual": True}))


@pytest.mark.parametrize(
    "change",
    [
        {"question": "In [REDACTED], what is a tenon?"},
        {"answer": "A tenon is a projection cut to fit <hidden>."},
        {"answer": "［ＭＡＳＫＥＤ］"},
        {"scope": "【已删除】"},
        {"reason": "Because the [removed] fits."},
        {"conditions": ("When [masked] allows it.",)},
        {"exceptions": ("除非【已移除】。",)},
    ],
)
def test_manual_edits_do_not_reuse_an_earlier_clean_explanation(change):
    entry = note(QUESTION, ANSWER, "detail")
    edited = entry.candidate.model_copy(update=change)
    _open(entry.model_copy(update={"candidate": edited, "status": "confirmed", "manual": True}))


def test_unrelated_redaction_and_display_numbering_do_not_hide_the_evidence():
    source = note("在木工中，下一步要学什么？", "先理解榫头。", "lesson")
    question = "1. 在木工中，什么是榫头？"
    claim = "榫头是木料上插进对应凹槽的凸起部分。"
    detail = note(question, f"1. {claim}\n联系人为【已隐藏】。", "detail")
    assert detail.candidate.answer == claim
    evidence = detail.candidate.evidence
    assert any(ref.quote == "1. " + claim for ref in evidence)
    [link] = build_wiki([detail, source]).relations
    assert (link.kind, link.from_id, link.to_id) == ("prerequisite", "lesson", "detail")
    assert detail.candidate.evidence == evidence
    masked = note(question, "榫头是【已脱敏】的凸起部分。", "detail")
    [gap] = build_wiki([masked, source]).gaps
    assert gap.target == "榫头" and not gap.possible_explanations


def test_an_empty_gloss_cannot_resolve_a_subject_prompt():
    lesson = note("Why stagger cache expiry?", "Staggering expiration spreads the workload.")
    detail = note("What is a hot key?", "[redacted]", "detail")
    assert not article_note(detail).covered
    [gap] = build_wiki([lesson, detail]).gaps
    assert gap.target == "hot-key"
    valid = note("What is a hot key?", "A hot key is one entry requested very frequently.", "detail")
    assert not build_wiki([lesson, valid]).gaps


def test_ingest_confirm_edit_and_rebuild_use_the_current_explanation(tmp_path):
    with run(tmp_path / "test.sqlite") as service:
        device = service.device("training", "sync")
        for index, (question, answer) in enumerate((LESSON, (QUESTION, "sample@example.invalid"))):
            pair = messages(str(index), at=START + index * 190)
            pair[0]["text"], pair[1]["text"] = question, answer
            ok(service.post(device, "ingest", **service.batch(f"card-{index}", pair)))
            service.drain()
        client = service.client
        items = ok(client.post("/api/knowledge", json={}))["items"]
        record = next(n for n in items if n["question"] == QUESTION)
        assert record["answer"] == "[redacted]"

        def check(open_prompt):
            page = ok(client.get("/api/wiki"))
            if open_prompt:
                [gap] = page["gaps"]
                assert gap["target"] == "tenon" and not gap.get("possible_explanations")
                assert not page["relations"]
            else:
                assert not page["gaps"]
                [link] = page["relations"]
                assert link["kind"] == "prerequisite" and link["to_id"] == record["id"]

        check(True)
        for changes, expected in (
            ({"status": "confirmed"}, True),
            ({"conditions": "For a square joint."}, True),
            ({"answer": ANSWER}, False),
            ({"answer": "A tenon is [redacted]."}, True),
        ):
            record = ok(
                client.patch(
                    "/api/knowledge/" + record["id"],
                    json={"version_id": record["version_id"], **changes},
                )
            )
            check(expected)
            ok(client.post("/api/rebuild", json={"kind": "knowledge"}))
            service.drain()
            check(expected)


def test_an_unanswered_question_waits_for_a_substantive_reply():
    question = Message(ref="first", role="user", text=QUESTION)
    [card] = analyze_turn(question, []).parts
    original = WikiEntry(knowledge_id="first", version_id="v", status="missing", candidate=card)
    [gap] = build_wiki([original]).gaps
    blank = note(QUESTION, "[redacted]", "other")
    assert build_wiki([original, blank]).gaps == (gap,)
    assert article_note(blank).reading.section == "open"
    assert not build_wiki([original, note(QUESTION, ANSWER, "other")]).gaps


def test_an_ordered_answer_keeps_all_of_its_supporting_spans():
    question = "How can I make a paper fan?"
    entry = note(question, "1. Fold the paper into pleats.\n2. Tie the base of the fan.")
    refs = entry.candidate.evidence
    question_ref, first, second = refs
    assert first.usage == second.usage == "support" and first.end <= second.start
    assert article_note(entry).usable

    def at(ref, offset):
        return ref.model_copy(update={"start": offset, "end": offset + len(ref.quote)})

    for steps in (
        (first,),
        (second, first),
        (at(first, second.end + 1), second),
        (first, at(second, first.end - 1)),
        (first, second.model_copy(update={"ref": "another-revision"})),
    ):
        changed = entry.candidate.model_copy(update={"evidence": (question_ref, *steps)})
        assert not article_note(entry.model_copy(update={"candidate": changed})).usable
