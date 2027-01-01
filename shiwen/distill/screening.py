"""Select intact exchanges and isolated excerpts without bridging gaps in a branch."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..db import Problem
from ..gateway import GatewayError, Route
from ..knowledge.context import may_refer
from ..privacy import MASK, safe_for_model
from .excerpts import prose
from .packets import Book, Line
from .relevance import record_reason

_FOLLOW = re.compile(
    r"^(?:那[么个些]?|这[个样些]|它|然后呢|为什么呢|但是为什么|所以呢|上面|接着|继续|再说说|"
    r"(?:what about|which one|why|how so|and then|continue|what else)[?!. ]*$|"
    r"(?:it|they|that|this|these|those|what about it|how about that)\b)",
    re.IGNORECASE,
)
_SHORT_FOLLOW = re.compile(
    r"^(?:(?:为什么|为啥|为何|什么原因|怎么做到的|具体呢|那为什么)[？?。!！ ]*$|"
    r"为什么要?这样|这样(?:做|设置|配置)|why (?:is|does|did|would) (?:it|that|this) "
    r"(?:work|matter|happen|help|fail|so|necessary)\b)",
    re.IGNORECASE,
)
_DEMONSTRATIVE = re.compile(
    r"这(?:个|段|些|条)(?=\s*(?:代码|命令|脚本|函数|示例|语句|表达式|公式|查询))|"
    r"\bthis(?=\s+(?:\w+\s+)?(?:example|block|snippet|command|code|function|expression|script|query)\b)",
    re.IGNORECASE,
)
_FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")
_INLINE_CODE = re.compile(r"(?<!\x60)\x60([^\x60\r\n]+)\x60(?!\x60)")
_REVISION = re.compile(
    r"更正|撤回|纠正|勘误|说反|说错|我错了|答错|前[面文].{0,24}不对|原先有误|先前有误|"
    r"(?:前面|上面|上述|上一轮|刚才|之前的回答).{0,36}(?:有误|错误|不适用|仅适用|例外|不成立|有限制)|"
    r"\b(?:earlier|above|previous|that advice)\b.{0,48}\b(?:incorrect|except|wrong|only|unless)\b|"
    r"(?:^|[\r\n])\s*(?:不对[，。！,:：]|不成立|不是这样|改口|补充(?:一个条件|一点|条件|说明)|仅限|仅当|只有在|"
    r"前提是|例外是|应该是|更准确地说|只适用|仅适用|其实不是|"
    r"(?:only (?:if|when)|unless|the exception is|one more condition|actually|to clarify|that is wrong|"
    r"that is incorrect|not quite)\b)|"
    r"\b(?:correction|errata|retract|withdraw|mistaken|meant to say|was wrong|only applies|"
    r"previous (?:answer|claim|statement) (?:is|was) (?:wrong|incorrect))\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, repr=False)
class Turn:
    number: int
    lines: tuple[Line, ...]
    reason: str
    follows: bool
    revision: bool
    restored: bool
    record: str = ""


@dataclass(frozen=True, repr=False)
class Plan:
    lines: tuple[Line, ...]
    restored: tuple[int, ...]
    decisions: tuple[str, ...]

    @property
    def counts(self) -> dict[str, int]:
        return dict(Counter(self.decisions))


def _has_example(cue: str) -> bool:
    """A local demonstrative needs an actual example, not just an opening fence."""
    if any(m[1].strip() not in ("", MASK) for m in _INLINE_CODE.finditer(cue)):
        return True
    marker = ""
    body = False
    for line in cue.splitlines():
        if fence := _FENCE.match(line):
            if not marker:
                marker = fence[1]
            elif fence[1].startswith(marker) and not fence[2].strip():
                if body:
                    return True
                marker = ""
        elif marker and line.strip() not in ("", MASK):
            body = True
    return False


def _follows(cue: str, *, stored: bool) -> bool:
    if stored and _DEMONSTRATIVE.search(cue) and _has_example(cue):
        # Evaluate the pronoun separately from the verbatim evidence. Other
        # references in the same question can still require an earlier turn.
        cue = _DEMONSTRATIVE.sub("", cue)
    return bool(
        _FOLLOW.search(cue)
        or may_refer(cue)
        or _REVISION.search(cue)
        or (stored and _SHORT_FOLLOW.search(cue))
    )


def _evidence(
    messages: list[dict], number: int, excluded: Callable[[list[dict]], bool], *, stored: bool
) -> tuple[tuple[Line, ...], str]:
    question = messages[0]
    if not all(m["permitted"] for m in messages):
        return (), "time_unavailable"
    if any(
        not m["complete"]
        or not m["text"].strip()
        or (stored and m["text"].strip() == MASK)
        or m["dirty"]
        or m["status"] in ("needs_review", "processing")
        or (m["role"] == "assistant" and not m["connected"])
        for m in messages
    ):
        return (), "insufficient_evidence"
    if len(messages) == 1:
        return (), "no_reply"
    if any(m["held"] or m["manual"] != "{}" for m in messages) or excluded(messages):
        return (), "source_excluded" if stored else "protected"
    if not stored and not safe_for_model(question["text"]):
        return (), "protected"
    lines = [Line(question["id"], question["head"], number, "user", question["text"])]
    for answer in messages[1:]:
        # A linked reply, even a second or third one, may change the
        # conclusion. Do not silently drop a missing or unsafe sibling.
        passages = ((0, answer["text"]),) if stored else prose(question["text"], answer["text"])
        if not passages:
            return (), "protected"
        for offset, text in passages:
            lines.append(
                Line(
                    answer["id"],
                    answer["head"],
                    number,
                    "assistant",
                    text,
                    offset=offset,
                    omitted=text != answer["text"],
                )
            )
    return tuple(lines), ""


def inspect(
    data: list[dict],
    *,
    excluded: Callable[[list[dict]], bool],
    restored: Callable[[str], bool],
    stored: bool = False,
) -> tuple[Turn, ...]:
    """The caller supplies the entire visible branch and the verified current parent edges."""
    if not data or len(data) > 512 or sum(len(m["text"]) for m in data) > 800_000:
        raise Problem("too_large", 409)
    parents = {m["external_id"]: [m] for m in data if m["role"] == "user"}
    if len(parents) != sum(m["role"] == "user" for m in data):
        raise Problem("insufficient_evidence", 409)
    for m in data:
        if m["role"] == "assistant" and m["parent_id"] in parents:
            parents[m["parent_id"]].append(m)
    turns = []
    number = 0
    for m in data:
        if m["role"] == "assistant":
            if m["parent_id"] not in parents:
                # An orphan breaks adjacency, but is never a new question.
                turns.append(
                    Turn(
                        0, (), "insufficient_evidence", False, bool(_REVISION.search(m["text"])), False
                    )
                )
            continue
        number += 1
        group = parents[m["external_id"]]
        lines, reason = _evidence(group, number, excluded, stored=stored)
        cue = m["text"].lstrip("#>*- \r\n\t")
        revision = any(_REVISION.search(item["text"]) for item in group)
        follows = _follows(cue, stored=stored)
        record = ""
        if stored and lines and not revision:
            record = record_reason(cue, [answer["text"] for answer in group[1:]])
            if record == "project_fact":
                follows = False
        turns.append(
            Turn(number, lines, reason, follows, revision, bool(lines and restored(m["id"])), record)
        )
    return tuple(turns)


def resolve(turns: tuple[Turn, ...], refused: dict[int, str] | None = None) -> Plan:
    """Do not treat the nearest surviving question as the parent of a follow-up."""
    reasons = []
    sections = []
    section = 0
    last_gap = hold_through = -1
    for i, turn in enumerate(turns):
        reason = turn.reason or (refused or {}).get(turn.number, "")
        if not reason and turn.follows and (not i or reasons[-1]):
            reason = "context_gap"
        # If a later correction is unavailable, or would need to cross a
        # break, its target is ambiguous. Hold earlier evidence locally.
        if turn.revision:
            hold_through = i if reason else last_gap
        reasons.append(reason)
        sections.append(section)
        if reason:
            last_gap = i
            section += 1
    # A one-off request may supply the subject of a later explanation. Keep
    # only that dependency, never promote it to an independent candidate.
    required = set()
    for i in range(len(turns) - 1, hold_through, -1):
        if reasons[i] or (turns[i].record and i not in required):
            continue
        if turns[i].follows and i:
            required.add(i - 1)
    lines, protected, decisions = [], [], []
    for i, turn in enumerate(turns):
        if not turn.number:
            continue
        reason = reasons[i]
        if not reason and i <= hold_through:
            reason = "context_gap"
        if reason:
            decisions.append(reason)
            continue
        if turn.record and i not in required:
            decisions.append(turn.record)
            continue
        content = "excerpt" if any(line.omitted for line in turn.lines) else "intact"
        decisions.append("context_only" if turn.record else content)
        if turn.restored:
            protected.append(turn.number)
        lines.extend(
            replace(
                line,
                section=sections[i] + 1 if section else 0,
                follows=turn.follows and line.role == "user",
                context_only=bool(turn.record),
            )
            for line in turn.lines
        )
    return Plan(tuple(lines), tuple(protected), tuple(decisions))


def pack(
    turns: tuple[Turn, ...],
    route: Route,
    language: str,
    *,
    include_restored: bool,
    stored: bool = False,
    legacy: bool = False,
    editorial: bool = True,
) -> tuple[Plan, Book | None]:
    """Re-evaluate context if a single exchange fails the stricter wire check."""
    if not include_restored:
        turns = tuple(
            replace(turn, lines=(), reason="restored_protected") if turn.restored else turn
            for turn in turns
        )
    plan = resolve(turns)
    if not plan.lines:
        return plan, None
    try:
        return plan, Book(
            plan.lines, route, language, stored=stored, legacy=legacy, editorial=editorial
        )
    except GatewayError as exc:
        if exc.code not in ("too_large", "unsafe_input"):
            raise
        failed = {}
        for turn in turns:
            if not turn.lines or plan.decisions[turn.number - 1] not in (
                "intact",
                "excerpt",
                "context_only",
            ):
                continue
            try:
                Book(
                    tuple(line for line in plan.lines if line.turn == turn.number),
                    route,
                    language,
                    stored=stored,
                    legacy=legacy,
                    editorial=editorial,
                )
            except GatewayError as error:
                if error.code not in ("too_large", "unsafe_input"):
                    raise
                failed[turn.number] = error.code
        if not failed:
            raise
    plan = resolve(turns, failed)
    return plan, Book(
        plan.lines, route, language, stored=stored, legacy=legacy, editorial=editorial
    ) if plan.lines else None
