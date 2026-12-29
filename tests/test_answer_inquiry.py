"""An inquiry in an assistant turn does not by itself support an exercise."""

import pytest
from test_workflow_gateway import NOW, Workflow, proposal

from shiwen import knowledge, library, tasks
from shiwen.db import val
from shiwen.knowledge import Message, analyze_turn, model_requests

EN = "How should I store my slides?"
ZH = "怎样保护书页？"
REPLY = "Save them in a labeled folder."
DIRECT = "把书页放入防潮袋。"


def _turn(question, body):
    q = Message(role="user", ref="q", text=question)
    a = Message(role="assistant", ref="a", text=body)
    locale = "en" if question.isascii() else "zh-CN"
    (part,) = analyze_turn(q, [a], locale=locale).parts
    (packet,) = model_requests(q, [a], locale=locale)
    return part, packet


@pytest.mark.parametrize(
    ("question", "body"),
    [
        (EN, EN),
        (ZH, ZH),
        (EN, "Your question is “How should I store my slides?”"),
        (ZH, "你问的是“怎样保护书页？”"),
        (EN, "Can you clarify which slides you have in mind?"),
        (ZH, "请说明你指的是哪一种书页。"),
        (EN, "I need to know which slides you have in mind."),
        (ZH, "难道书页不怕潮湿吗？"),
        (ZH, ZH.rstrip("？")),
        (EN, EN[:-1] + "."),
    ],
)
def test_an_inquiry_alone_is_not_a_supported_answer(question, body):
    part, packet = _turn(question, body)
    assert not part.reviewable
    assert any(e.role == "assistant" for e in part.evidence)
    proposal_body = proposal({"sources": [{"text": body}]})
    assert not knowledge.validate_proposal(packet, proposal_body).parts


@pytest.mark.parametrize(
    ("question", "body", "answer"),
    [
        (EN, EN + " " + REPLY, REPLY),
        (ZH, ZH + DIRECT, DIRECT),
        (EN, REPLY + " " + EN, REPLY),
        (ZH, DIRECT + "还需要示例吗？", DIRECT),
        (EN, "Only paper slides? " + REPLY, REPLY),
        (ZH, "普通纸张吗？" + DIRECT, DIRECT),
        (ZH, "请确认你的书页是否干燥，再密封保存。", None),
        ("How do I title the checklist?", "Print “Are we ready?” at the top of the checklist.", None),
        ("怎样填写图表标题？", "在图表上方写上《是谁在奔跑？》作为标题。", None),
        ("How do I mark a question?", "Add the symbol '?' after the last word.", None),
    ],
)
def test_a_question_mark_does_not_erase_a_real_answer(question, body, answer):
    answer = answer or body
    part, packet = _turn(question, body)
    assert part.answer == answer and part.reviewable
    assert not part.conditions and not part.exceptions
    (support,) = [e for e in part.evidence if e.usage == "support"]
    assert body[support.start : support.end] == answer
    key = next(ref for ref, span in packet.source_map.items() if span == support)
    output = proposal({"sources": [{"text": answer}]}, support=[key])
    parsed = knowledge.validate_proposal(packet, output)
    assert parsed.status == "ok" and parsed.parts[0].reviewable


def test_a_receipt_cannot_turn_an_echo_into_a_claim_by_trimming_its_punctuation():
    _, packet = _turn(EN, EN + " " + REPLY)
    echo = proposal({"sources": [{"text": EN[:-1]}]})
    assert not knowledge.validate_proposal(packet, echo).parts
    output = proposal({"sources": [{"text": REPLY}]}, support=["s2"])
    response = knowledge.validate_proposal(packet, output)
    assert response.status == "ok"
    (accepted,) = response.parts
    old = accepted.model_copy(
        update={
            "answer": EN[:-1],
            "evidence": (*(e for e in accepted.evidence if e.role == "user"), packet.source_map["s1"]),
        }
    )
    restored = response.model_copy(update={"parts": (old,)})
    review = knowledge.aggregate_proposals([packet], [restored])
    assert not review.parts and review.pending and "unsupported_claim" in review.issues


def _old_echo(message, answers, **kwargs):
    result = analyze_turn(message, answers, **kwargs)
    (part,) = result.parts
    (support,) = [e for e in part.evidence if e.usage == "support"]
    old_support = support.model_copy(update={"start": 0, "end": len(EN), "quote": EN})
    echo = part.model_copy(
        update={
            "answer": EN,
            "evidence": tuple(old_support if e == support else e for e in part.evidence),
        }
    )
    return result.model_copy(update={"parts": (echo,)})


@pytest.mark.parametrize("manual", ["automatic", "confirmed", "edited"])
def test_reselection_in_same_reply_preserves_owner_history(tmp_path, monkeypatch, manual):
    flow = Workflow(tmp_path / "turn.db", configure=False)
    flow.collect(EN, EN + " " + REPLY)
    with monkeypatch.context() as patch:
        patch.setattr(knowledge, "analyze_turn", _old_echo)
        flow.worker.drain()
    with flow.db.session(write=True) as db:
        mid = val(db, "SELECT id FROM visible_messages WHERE role='user'")
        key, vid, answer = db.execute(
            "SELECT knowledge_id,version_id,answer FROM active_versions"
        ).fetchone()
        assert answer == EN
        if manual != "automatic":
            fields = {"status": "confirmed"}
            if manual == "edited":
                fields["answer"] = "Store the slides in an archive envelope."
            library.edit(db, key, vid, fields, NOW)
        original = val(db, "SELECT version_id FROM active_versions")
    for _ in range(2):
        with flow.db.session(write=True) as db:
            tasks.enqueue(db, mid, NOW, kind="rules", manual=True, force=True)
        flow.worker.drain()
        assert flow.job("rules")["state"] == "done"
        assert flow.value("SELECT count(*) FROM versions WHERE status='conflict'") == 0
        if manual == "automatic":
            assert flow.value("SELECT answer FROM active_versions") == REPLY
            assert flow.value("SELECT count(*) FROM versions") == 2
        else:
            assert flow.value("SELECT version_id FROM active_versions") == original
            assert flow.value("SELECT status FROM active_versions") == "confirmed"


@pytest.mark.parametrize(
    ("question", "inquiry", "answer"),
    [
        (EN, "Which slides are you filing?", REPLY),
        (ZH, "你指的是纸张还是塑料？", DIRECT),
    ],
)
def test_an_unrelated_second_citation_cannot_certify_a_question(question, inquiry, answer):
    _, packet = _turn(question, inquiry + " " + answer)
    output = proposal({"sources": [{"text": inquiry.rstrip("?？")}]}, support=["s1", "s2"])
    blocked = knowledge.validate_proposal(packet, output)
    assert not blocked.parts and "unsupported_claim" in blocked.issues
    output["items"][0]["answer"] = answer
    parsed = knowledge.validate_proposal(packet, output)
    assert parsed.status == "ok" and parsed.parts[0].answer == answer


@pytest.mark.parametrize(
    ("question", "body", "answer"),
    [
        (EN, "Use a labeled folder? Use a labeled folder.", "Use a labeled folder."),
        (ZH, "把书页放入防潮袋？把书页放入防潮袋。", DIRECT),
    ],
)
def test_a_statement_may_independently_confirm_the_same_words(question, body, answer):
    _, packet = _turn(question, body)
    output = proposal({"sources": [{"text": answer}]}, support=["s1", "s2"])
    parsed = knowledge.validate_proposal(packet, output)
    assert parsed.status == "ok" and parsed.parts[0].answer == answer
