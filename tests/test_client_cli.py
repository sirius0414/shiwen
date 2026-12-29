"""Bilingual terminal behavior and encrypted state across repeated commands."""

from __future__ import annotations

import io
import json
from unittest.mock import Mock

import httpx
import pytest

from shiwen.client import cli, desktop
from shiwen.client.transport import DeviceAPI


class Practice:
    def __init__(self):
        self.received = []
        self.grade = None
        self.version = 0
        self.disconnected = False
        self.claimed = False
        self.answer = "A light wave.\n  The second line contains a caveat."
        self.item = {
            "id": "question",
            "source": "codex",
            "thread_id": "astronomy",
            "message_id": "rainbow",
            "reason": "forgot",
            "verified": True,
            "last_at": 1771234567,
            "prompt": "What can be refracted?\u001b[0m\npassword=private-placeholder",
            "hint": "Consider optics.",
            "answer": self.answer,
            "conditions": "A change of medium.",
            "exceptions": "Assume a transparent medium.",
            "due": 1771237890,
        }

    def __call__(self, req):
        route = req.url.path.rsplit("/", 1)[1]
        data = json.loads(req.content)
        self.received.append((route, data))
        if self.disconnected:
            raise httpx.ConnectError("fictional upstream detail")
        if route == "pair":
            assert data == {"code": "fictional-enrollment"}
            return httpx.Response(200, json={"device_id": "sample", "token": "fictional-bearer"})
        assert req.headers["authorization"] == "Bearer fictional-bearer"
        if route == "today":
            claim = data["claim"]
            reviews = (
                []
                if claim and self.claimed
                else [{**self.item, "version": self.version, "grade": self.grade}]
            )
            if claim:
                self.claimed = True
            return httpx.Response(200, json={"reviews": reviews, "day": "2026-05-05"})
        if route == "review":
            assert data["id"] == self.item["id"]
            if data["action"] in ("independent", "assisted", "miss"):
                if (
                    self.grade
                    and self.grade != data["action"]
                    and (not data["confirm"] or data["version"] != self.version)
                ):
                    return httpx.Response(
                        409,
                        json={
                            "code": "grade_conflict",
                            "current": {**self.item, "version": self.version, "grade": self.grade},
                        },
                    )
                if not self.grade or self.grade != data["action"]:
                    self.grade = data["action"]
                    self.version += 1
            return httpx.Response(200, json={**self.item, "grade": self.grade, "version": self.version})
        if route == "delivered":
            assert data == {"day": "2026-05-05"}
            return httpx.Response(200, json={"delivered": self.claimed})
        raise AssertionError("unexpected operation")


@pytest.fixture
def shell(tmp_path, monkeypatch, capsys):
    protected = {}
    vault = Mock()
    vault.set_password.side_effect = lambda service, user, key: protected.update({(service, user): key})
    vault.get_password.side_effect = lambda service, user: protected.get((service, user))
    vault.delete_password.side_effect = lambda service, user: protected.pop((service, user))
    monkeypatch.setattr(desktop, "native_vault", lambda: vault)
    monkeypatch.setattr("shiwen.client.state.native_vault", lambda: vault)
    service = Practice()

    def connect(*args, **kwargs):
        return DeviceAPI(*args, **{**kwargs, "transport": httpx.MockTransport(service)})

    monkeypatch.setattr(desktop, "DeviceAPI", connect)
    monkeypatch.setattr(cli, "DeviceAPI", connect)
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("fictional-enrollment\n"))

    def invoke(*args, lang="en", expected=0):
        status = cli.main(["--lang", lang, "--state", str(tmp_path / "device"), *args])
        output = capsys.readouterr()
        text = output.out + output.err
        assert status == expected, text
        for sensitive in (
            "private-placeholder",
            "fictional-",
            "library.invalid",
            str(tmp_path),
            "\x1b",
            "upstream detail",
        ):
            assert sensitive not in text
        return text

    assert "paired" in invoke("pair", "--server", "https://library.invalid", "--code-stdin")
    return invoke, service


def test_bilingual_help_and_local_controls(shell):
    invoke, service = shell
    assert "拾问" in invoke("--help", lang="zh-CN")
    assert "Shiwen" in invoke("--help")
    assert "on" in invoke("pause")
    assert "关" in invoke("resume", lang="zh-CN")
    invoke("background", "--enable")
    invoke("background", "--disable")
    invoke("unpair", expected=1)
    invoke("review", "--id", "fictional-value", "--action", "unknown", expected=1)
    assert "Revoke" in invoke("unpair", "--confirm")
    assert "Pair" in invoke("today", expected=1)
    assert len(service.received) == 1


def test_only_a_known_turn_time_is_approximate(shell):
    invoke, service = shell
    assert "Approx." not in invoke("today")
    service.item["last_precision"] = "turn"
    assert "Approx. 2026-" in invoke("today")
    assert "约 2026-" in invoke("today", lang="zh-CN")
    service.item["last_at"] = None
    assert "Approx." not in invoke("today")


def test_list_claim_visibility_and_explicit_delivery(shell):
    invoke, service = shell
    presentation = invoke("today", lang="zh-CN")
    assert "你曾标记为忘记" in presentation and "astronomy" in presentation
    assert "What can be refracted" in presentation and "  │ " in presentation
    assert "A light wave" not in presentation and "Consider optics" not in presentation
    assert "[question]" in invoke("today", "--claim")
    assert invoke("today", "--claim") == ""
    assert "Delivery" in invoke("delivered", "--day", "2026-05-05")
    invoke("delivered", "--day", "2026-02-29", expected=1)
    assert [r[0] for r in service.received if r[0] == "delivered"] == ["delivered"]
    assert not service.grade


def test_grading_requires_explicit_action_and_conflict_confirmation(shell):
    invoke, service = shell
    base = ["review", "--id", "question", "--version", "0", "--action"]
    hint = invoke(*base, "hint")
    assert "Consider optics" in hint and "A light wave" not in hint
    reveal = invoke(*base, "reveal")
    assert "A light wave" in reveal and "second line" in reveal and "Exceptions" in reveal
    invoke(*base, "skip")
    invoke(*base, "resume")
    assert not service.grade
    assert "Next review" in invoke(*base, "assisted")
    assert service.grade == "assisted" and service.version == 1
    assert "Saved" in invoke(*base, "assisted")
    assert service.version == 1
    conflict = invoke(*base, "miss", expected=1)
    assert "--version 1" in conflict and "--confirm" in conflict and "A light wave" not in conflict
    assert "Recalled with help" in conflict and "Could not recall" in conflict
    assert service.grade == "assisted"
    invoke(*base, "miss", "--confirm", expected=1)
    assert service.version == 1
    invoke("review", "--id", "question", "--version", "1", "--action", "miss", "--confirm")
    assert service.grade == "miss" and service.version == 2


def test_lost_review_ack_never_reports_success(shell):
    invoke, service = shell
    service.disconnected = True
    reply = invoke(
        "review", "--id", "question", "--version", "0", "--action", "independent", expected=1
    )
    assert "Save unconfirmed" in reply and "Saved" not in reply
    assert service.grade is None
