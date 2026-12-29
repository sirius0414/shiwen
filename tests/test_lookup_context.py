"""Device-local context is a veto, never a new source of an automatic answer."""

from __future__ import annotations

from contextlib import closing

import pytest
import test_lookup
from fastapi.testclient import TestClient
from test_lookup import ANSWER, AT, MISS, QUESTION, capture, request

from shiwen import devices
from shiwen.api import create_app
from shiwen.contracts import DeviceCreate
from shiwen.db import digest, val
from shiwen.lookup import lookup

db = test_lookup.db

SHORT = "How does a prism work?"
HISTORY = "A prism separates light into colors by refraction at its surfaces."
RELATED = "Why do the colors in a beam bend at different angles?"
NEAR = "Their refractive indices depend on wavelength."


def recent(db, prompt=RELATED, response=NEAR, **options):
    return capture(db, thread="present", q=prompt, a=response, sent=AT - 320, **options)


@pytest.mark.parametrize(
    ("prompt", "response", "prior", "reply"),
    [
        (SHORT, HISTORY, RELATED, NEAR),
        (
            "什么是波长？",
            "波长是相邻两个波峰之间的距离。",
            "相邻的两个波峰为什么能表示一个完整周期？",
            "因为波形从一个波峰到下一个波峰恰好重复一次。",
        ),
    ],
)
def test_supported_short_repeats_only_point_to_a_prior_source(db, prompt, response, prior, reply):
    old = capture(db, q=prompt, a=response)
    recent(db, prior, reply)
    event = request(session_id="present", query=prompt)
    result = lookup(db, event, AT, device_id="tablet")
    assert result["status"] == "hit"
    assert result["thread_id"] == "camera"
    assert all(text not in result["context"] for text in (response, prior, reply))
    assert lookup(db, event, AT, device_id="tablet") == MISS
    assert lookup(db, event, AT, manual=True, device_id="tablet")["items"][0]["id"] == old
    assert not val(db, "SELECT 1 FROM review_attempts")
    assert not val(db, "SELECT 1 FROM gateway_attempts")
    assert not val(db, "SELECT 1 FROM jobs WHERE kind NOT IN ('rules')")
    logs = list(map(tuple, db.execute("SELECT * FROM lookups")))
    assert all(text not in str(logs) for text in (prompt, response, prior, reply))


@pytest.mark.parametrize(
    ("prompt", "response", "prior", "reply"),
    [
        (
            "How does a scale work?",
            "A musical scale arranges pitches by successive intervals from a tonic.",
            "How can a balance compare the weight of two parcels?",
            "A balance compares their weights using opposing forces on a lever.",
        ),
        (
            "什么是拍子？",
            "拍子是音乐里重复出现的强弱节拍组合。",
            "羽毛球器材怎么选择？",
            "羽毛球拍需要合适的平衡点和重量。",
        ),
        (
            "索引的作用是什么？",
            "书后的索引可以帮助读者找到相应的页码。",
            "数据库查询执行计划怎么看？",
            "查询计划展示数据库准备采用的扫描和连接方法。",
        ),
    ],
)
def test_an_identical_question_in_a_different_context_is_not_an_automatic_hint(
    db, prompt, response, prior, reply
):
    old = capture(db, q=prompt, a=response)
    recent(db, prior, reply)
    event = request(query=prompt, session_id="present")
    assert lookup(db, event, AT, device_id="tablet") == MISS
    assert lookup(db, event, AT, manual=True, device_id="tablet")["items"][0]["id"] == old


@pytest.mark.parametrize(
    "prompt",
    ["Why does this happen?", "How does it work?", "这是为什么？", "为什么会出现这种现象？", SHORT],
)
def test_neutral_or_unqualified_repeat_does_not_reuse_a_historical_answer(db, prompt):
    old = capture(db, q=prompt, a=HISTORY)
    event = request(query=prompt)
    assert lookup(db, event, AT, device_id="tablet") == MISS
    assert lookup(db, event, AT, manual=True, device_id="tablet")["items"][0]["id"] == old


def test_a_fully_specified_object_can_start_a_new_topic(db):
    capture(db)
    recent(db, "How do giant planets form?", "Gravity pulls dust and gas into a protoplanet.")
    result = lookup(db, request(session_id="present"), AT, device_id="tablet")
    assert result["status"] == "hit" and ANSWER in result["context"]
    assert QUESTION not in result["context"]


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE messages SET dirty=1",
        "UPDATE messages SET role='tool'",
        "UPDATE messages SET archived=1",
        "UPDATE messages SET kind='context'",
        "UPDATE messages SET turn_id=''",
        "UPDATE messages SET branch='another'",
        """UPDATE messages SET manual='{"scene":"Workshop"}'""",
        "UPDATE messages SET precision='unknown'",
        "UPDATE messages SET sent_at=NULL",
        "UPDATE messages SET sent_at=1720000000",
        "UPDATE messages SET turn_id='new-turn'",
        "UPDATE messages SET head='unknown'",
    ],
)
def test_unavailable_or_non_user_context_cannot_enable_a_hint(db, change):
    capture(db, q=SHORT, a=HISTORY)
    mid = recent(db)
    db.execute(change + " WHERE id=?", (mid,))
    event = request(query=SHORT, session_id="present")
    assert lookup(db, event, AT, device_id="tablet") == MISS


@pytest.mark.parametrize("case", ["excluded", "foreign", "manual", "proxy", "partial", "oversized"])
def test_context_does_not_depend_on_a_partial_excluded_or_modified_source(db, case):
    capture(db, q=SHORT, a=HISTORY)
    mid = recent(db)
    head = val(db, "SELECT head FROM messages WHERE id=?", (mid,))
    if case == "foreign":
        db.execute("UPDATE observations SET device_id='another' WHERE revision_id=?", (head,))
    elif case == "excluded":
        key = val(
            db,
            "SELECT k.knowledge_key FROM knowledge k JOIN parts p ON p.knowledge_id=k.id WHERE p.message_id=?",
            (mid,),
        )
        db.execute(
            "INSERT INTO exclusions(id,scope_id,knowledge_key) VALUES('x','lab',?)",
            (digest("exclude", key),),
        )
    elif case == "manual":
        db.execute("UPDATE versions SET manual=1 WHERE anchor_id=?", (head,))
    elif case == "proxy":
        db.execute("UPDATE revisions SET text='<automation> '||text WHERE id=?", (head,))
    elif case == "partial":
        db.execute("UPDATE revisions SET complete=0 WHERE id=?", (head,))
    else:
        db.execute("UPDATE revisions SET text=text||? WHERE id=?", ("abc " * 1100, head))
    event = request(query=SHORT, session_id="present")
    assert lookup(db, event, AT, device_id="tablet") == MISS


def test_the_authenticated_device_controls_context_without_changing_the_wire_format(db, tmp_path):
    capture(db, q=SHORT, a=HISTORY)
    mid = recent(db)
    offers = [
        devices.enroll(db, DeviceCreate(label="Reader", scope_ids=["lab"], permissions=["lookup"]), AT)
        for _ in range(2)
    ]
    db.execute(
        "UPDATE observations SET device_id=? WHERE revision_id=(SELECT head FROM messages WHERE id=?)",
        (offers[1]["device_id"], mid),
    )
    db.commit()
    app = create_app(
        tmp_path / "test.sqlite", worker=False, clock=lambda: AT, web_dir=tmp_path / "no-web"
    )
    with closing(app.state.service.database.connect()) as target:
        db.backup(target)
    with TestClient(app, headers={"X-Shiwen": "1"}) as client:
        results = []
        for i, offer in enumerate(offers):
            paired = client.post("/api/device/pair", json={"code": offer["code"]})
            assert paired.status_code == 200
            token = paired.json()["token"]
            headers = {"Authorization": "Bearer " + token}
            payload = request(session_id="present", turn_id=f"query-{i}", query=SHORT).model_dump()
            response = client.post("/api/device/lookup", headers=headers, json=payload)
            assert response.status_code == 200
            results.append(response.json())
            assert "device_id" not in results[-1]
            assert RELATED not in response.text and NEAR not in response.text
            assert client.post("/api/device/search", headers=headers, json=payload).json()["items"]
    assert results[0] == MISS
    assert results[1]["status"] == "hit"
    assert HISTORY not in results[1]["context"]


def test_overlapping_bigrams_from_one_noun_are_not_distinct_objects(db):
    title = "什么是调色板？"
    capture(db, q=title, a="调色板是画家混合颜料的平面工具。")
    recent(db, "网页主题如何定义一组颜色？", "网页主题可以使用颜色变量。")
    assert lookup(db, request(query=title, session_id="present"), AT, device_id="tablet") == MISS
    assert lookup(db, request(query=title), AT, device_id="tablet") == MISS
