"""Replyable Codex practice notices. Only explicit commands may change a grade."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..contracts import Access
from ..privacy import safe_for_model
from .bindings import enabled
from .errors import ClientError
from .i18n import Language
from .plan import ZONE, Plan
from .review import GRADES, _moment, observed_time, rationale
from .state import DeviceState
from .transport import DeviceAPI

_ID = re.compile(r"[0-9a-f]{32}")
_RESERVED = re.compile(r"^\s*(?:拾问|shiwen)\s+[0-9a-f]{32}(?:\s|$)", re.IGNORECASE)
_COMMAND = re.compile(
    r"(拾问|Shiwen|shiwen) ([0-9a-f]{32}) (?:(确认|confirm) (0|[1-9][0-9]{0,18}) )?(hint2|[a-z]+|[\u4e00-\u9fff]+)"
)
_ACTIONS = {
    "查看": "show",
    "提示": "hint",
    "再提示": "hint2",
    "揭晓": "reveal",
    "跳过": "skip",
    "恢复": "resume",
    "独立想起": "independent",
    "提示后想起": "assisted",
    "没想起": "miss",
}
_MARKER = "[shiwen:review] "


def reserved(text: object) -> bool:
    return isinstance(text, str) and bool(_RESERVED.match(text))


@dataclass(frozen=True, slots=True)
class Reply:
    key: str
    action: str
    version: int | None


def parse(text: str) -> Reply | None:
    match = _COMMAND.fullmatch(text)
    if not match:
        return None
    prefix, key, confirm, version, label = match.groups()
    if prefix == "拾问":
        if label not in _ACTIONS or confirm not in (None, "确认"):
            return None
        action = _ACTIONS[label]
    else:
        if label not in _ACTIONS.values() or confirm not in (None, "confirm"):
            return None
        action = label
    if confirm and (action not in GRADES or int(version) >= 2**63):
        return None
    return Reply(key, action, int(version) if confirm else None)


def blocked(message: str) -> dict[str, str]:
    # Blocking prevents this explicit control command from starting a model turn.
    return {"decision": "block", "reason": _MARKER + message}


def interrupted(ui: Language) -> dict[str, str]:
    return blocked(
        ui(
            "尚未确认保存。请检查当前会话的授权，重连后先在网页查看今日练习。",
            "Save unconfirmed. Check this session's permissions and open Today on the web before retrying.",
        )
    )


def _day(plan: Plan) -> str:
    return datetime.fromtimestamp(plan.now, ZONE).date().isoformat()


def due(state: DeviceState, plan: Plan, scope_id: str) -> bool:
    if datetime.fromtimestamp(plan.now, ZONE).strftime("%H:%M") < plan.remind_time:
        return False
    saved = state.get("notice", scope_id)
    return not saved or saved.get("day") != _day(plan)


def _check(state: DeviceState, scope_id: str, deadline: float) -> None:
    if time.monotonic() >= deadline or not enabled(state, scope_id, "review"):
        raise ClientError("scope_denied")


def _quoted(text: Any, ui: Language, *, maximum: int) -> str:
    # The host may render warnings as markup. Keep history on a single quoted line.
    if not isinstance(text, str) or not safe_for_model(text) or reserved(text):
        return ui("内容未显示，请在网页核对。", "Open the web app to check this item.")
    line = " ".join(text.split())
    if len(line) > maximum:
        line = line[: maximum - 1] + "…"
    return "│ " + line.replace("[", "［").replace("]", "］").replace("<", "＜").replace(">", "＞")


def _validated(item: Any, *, scope_id: str, day: str, key: str | None = None) -> dict[str, Any]:
    if (
        not isinstance(item, dict)
        or not isinstance(item.get("id"), str)
        or not _ID.fullmatch(item["id"])
        or key is not None
        and item["id"] != key
        or item.get("scope_id") != scope_id
        or item.get("day") != day
        or item.get("source") != "codex"
        or item.get("stale") is not False
        or type(item.get("version")) is not int
        or not 0 <= item["version"] < 2**63
        or item.get("grade") not in (*GRADES, None)
        or not isinstance(item.get("reason"), str)
    ):
        raise ClientError("review_refresh")
    return item


def _question(item: dict[str, Any], ui: Language, *, detail: bool) -> str:
    status = rationale(item, ui)
    source = ui.term(item["source"]) + " · " + observed_time(item, "source", ui)
    if detail:
        for field in ("thread_id", "message_id"):
            value = item.get(field)
            if (
                isinstance(value, str)
                and safe_for_model(value)
                and re.fullmatch(r"[a-zA-Z0-9_.:@+-]{1,192}", value)
            ):
                source += " · " + value
    lines = [
        item["id"] + " · " + status,
        _quoted(item.get("prompt"), ui, maximum=900 if detail else 168),
        ui("上次接触 ", "Last seen ")
        + observed_time(item, "last", ui)
        + ui(" · 出处 ", " · Source ")
        + source,
    ]
    if item.get("verified") is not True:
        lines.append(ui("据当时回答，请核对适用条件。", "Check the limits of the earlier answer."))
    return "\n".join(lines)


def _guide(ui: Language, key: str) -> str:
    return ui(
        f"在本会话回复「拾问 {key} 提示」。可替换题号和操作。查看、提示、揭晓、跳过、恢复均不计分。自评用独立想起、提示后想起或没想起。",
        f"Reply here with Shiwen {key} hint. Replace the ID and action as needed. "
        "Use show, hint, reveal, skip or resume without grading. Self-grade with independent, assisted or miss.",
    )


def claim(
    state: DeviceState,
    api: DeviceAPI,
    plan: Plan,
    access: Access,
    ui: Language,
    deadline: float,
) -> str | None:
    sid = access.scope_id
    if not due(state, plan, sid) or deadline - time.monotonic() < 0.20:
        return None
    _check(state, sid, deadline)
    context = {**access.model_dump(), "revision": plan.scope(sid).revision}
    result = api.post("today", {**context, "claim": True})
    day = _day(plan)
    items = result.get("reviews")
    if result.get("day") != day or not isinstance(items, list) or len(items) > 50:
        raise ClientError("invalid_reply")
    if not items:
        return None
    records = {}
    lines = [
        _MARKER
        + ui("今日复习", "Today's practice")
        + " · "
        + day
        + ui(" · 北京时间", " · Beijing time")
    ]
    for row in items:
        item = _validated(row, scope_id=sid, day=day)
        key = item["id"]
        if key in records or item.get("grade") or item.get("deferred") is not False:
            raise ClientError("invalid_reply")
        records[key] = {"version": item["version"]}
        lines.append(_question(item, ui, detail=False))
    lines.append(_guide(ui, next(iter(records))))
    # Store only the recipient, issued IDs and versions. Emitting a warning is not proof of delivery.
    with state.transaction():
        _check(state, sid, deadline)
        if not due(state, plan, sid):
            return None
        state.put("notice", sid, {"day": day, "context": context, "items": records})
    return "\n\n".join(lines)


def _feedback(item: dict[str, Any], ui: Language, action: str) -> str:
    lines = [_question(item, ui, detail=True)]
    grade = item.get("grade")
    if grade in GRADES:
        lines.append(
            ui("已保存 ", "Saved ") + ui.term(grade) + " · " + _moment(item.get("answered_at"))
        )
        if item.get("due") is not None:
            lines.append(
                ui("下次复习 ", "Next review ")
                + _moment(item["due"])
                + ui(
                    "（北京时间）。按自评和历史表现安排。",
                    " Beijing time, based on this grade and your review history.",
                )
            )
    elif item.get("deferred"):
        lines.append(
            ui("已跳过，未记分。可回复恢复。", "Deferred without a grade. Use resume to continue.")
        )
    elif action == "resume":
        lines.append(ui("已恢复，未记分。", "Resumed without a grade."))
    if action == "hint":
        lines.append(ui("提示 ", "Hint ") + _quoted(item.get("hint"), ui, maximum=512))
        if item.get("has_hint2") is True:
            key = item["id"]
            lines.append(
                ui(
                    f"需要更多线索可回复「拾问 {key} 再提示」。",
                    f"For another cue, reply Shiwen {key} hint2.",
                )
            )
    if action == "hint2":
        lines.append(ui("再想一步 ", "Second hint ") + _quoted(item.get("hint2"), ui, maximum=512))
    if action == "reveal":
        for field, label in (
            ("answer", ui("参考答案", "Reference answer")),
            ("conditions", ui("适用条件", "Conditions")),
            ("exceptions", ui("例外", "Exceptions")),
        ):
            if item.get(field):
                lines.append(
                    label + " " + _quoted(item[field], ui, maximum=1300 if field == "answer" else 384)
                )
        if isinstance(item.get("equivalents"), list):
            for other in item["equivalents"][:1]:
                lines.append(
                    ui("也可这样表述 ", "Another way to say it ") + _quoted(other, ui, maximum=1300)
                )
    if not grade:
        lines.append(_guide(ui, item["id"]))
    return "\n".join(lines)


def _conflict(item: dict[str, Any], ui: Language, action: str) -> str:
    key, version = item["id"], item["version"]
    current = ui.term(item["grade"]) if item.get("grade") else ui("已看过提示", "A hint was opened")
    label = next(label for label, value in _ACTIONS.items() if value == action)
    return ui(
        f"当前记录为「{current}」。尚未改为「{label}」。若确认更正，请回复「拾问 {key} 确认 {version} {label}」。",
        f"Current record · {current}. Your choice of {action} has not been saved. "
        f"To confirm, reply with Shiwen {key} confirm {version} {action}.",
    )


def respond(
    state: DeviceState,
    api: DeviceAPI,
    plan: Plan,
    access: Access,
    ui: Language,
    deadline: float,
    command: Reply,
) -> dict[str, str]:
    sid = access.scope_id
    context = {**access.model_dump(), "revision": plan.scope(sid).revision}
    day = _day(plan)
    _check(state, sid, deadline)
    saved = state.get("notice", sid)
    key, action = command.key, command.action
    if (
        not saved
        or saved.get("day") != day
        or saved.get("context") != context
        or key not in saved["items"]
    ):
        return blocked(
            ui("请仅回复本会话今天收到的题号。", "Reply only to an item received here today.")
        )
    previous = saved["items"][key]
    version = previous["version"]
    confirm = command.version is not None
    if confirm and (previous.get("pending") != action or command.version != version):
        return blocked(
            ui(
                "没有匹配的更正请求，请重新自评。",
                "No matching correction. Submit your self-assessment again.",
            )
        )
    _check(state, sid, deadline)
    if api.post("delivered", {**context, "day": day}).get("delivered") is not True:
        raise ClientError("review_refresh")
    _check(state, sid, deadline)
    conflict = False
    try:
        if action == "show":
            listing = api.post("today", {**context, "claim": False})
            rows = listing.get("reviews")
            if listing.get("day") != day or not isinstance(rows, list):
                raise ClientError("review_refresh")
            raw = next((row for row in rows if isinstance(row, dict) and row.get("id") == key), None)
        else:
            raw = api.post(
                "review",
                {**context, "id": key, "action": action, "version": version, "confirm": confirm},
            )
    except ClientError as exc:
        if exc.status != 409 or exc.code not in {"grade_conflict", "hint_used"} or action not in GRADES:
            raise
        raw = exc.current
        conflict = True
    item = _validated(raw, scope_id=sid, day=day, key=key)
    if item["version"] < version or not conflict and action in GRADES and item.get("grade") != action:
        raise ClientError("review_refresh")
    message = _conflict(item, ui, action) if conflict else _feedback(item, ui, action)
    with state.transaction():
        _check(state, sid, deadline)
        current = state.get("notice", sid)
        if (
            not current
            or current.get("day") != day
            or current.get("context") != context
            or current["items"].get(key) != previous
        ):
            raise ClientError("review_refresh")
        current["items"][key] = {
            "version": item["version"],
            **({"pending": action} if conflict else {}),
        }
        state.put("notice", sid, current)
    return blocked(message)
