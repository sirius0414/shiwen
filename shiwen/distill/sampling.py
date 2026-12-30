"""Stratify by local metadata. Only a selected, current branch may supply model inputs."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import partial
from sqlite3 import Connection, Row

from .. import exclusions, knowledge, maintenance
from ..db import Problem, digest, one, rows, val
from ..gateway import GatewayError, Route
from ..privacy import safe_for_model
from .contract import VERSION
from .packets import Book, Line

BUCKETS = ("concept", "project", "context", "conflict", "unmapped")
MAX_GROUPS = 40


@dataclass(frozen=True, repr=False)
class Choice:
    scope: str
    thread: str
    anchor: str
    source: str
    buckets: tuple[str, ...]
    size: str
    language: str
    turns: int = 1
    restored: bool = False


@dataclass(frozen=True, repr=False)
class Branch:
    scope: str
    anchor: str
    stamp: str
    lines: tuple[Line, ...]
    restored: tuple[int, ...]


@dataclass(frozen=True, repr=False)
class Selected:
    branch: Branch
    bucket: str
    pages: int
    upper: int
    reserve: int


@dataclass(repr=False)
class Selection:
    selected: list[Selected] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    available: int = 0


_PROJECT = re.compile(
    r"项目|工程|仓库|实现|部署|\b(?:project|repo|codebase|deploy|implement)\b", re.IGNORECASE
)
_CONTEXT = re.compile(
    r"刚才|上面|更正|说错|前面|那为什么|这个呢|换句话|"
    r"\b(?:earlier|above|instead|following up|correction|actually)\b",
    re.IGNORECASE,
)


def sources(db: Connection) -> list[dict]:
    return rows(
        db,
        """SELECT id,label,kind,revision FROM scopes
                     WHERE enabled AND NOT paused AND allow_model AND retention='body' ORDER BY kind,id""",
    )


def population(db: Connection, scopes: list[str]) -> list[Choice]:
    if not scopes or not set(scopes) <= {r["id"] for r in sources(db)}:
        raise Problem("scope_denied", 403)
    sql = f"""SELECT m.scope_id AS sid,s.kind,m.thread_id,m.branch,m.id,m.role,m.kind AS category,
                 CASE WHEN m.role='user' THEN substr(r.text,1,180) ELSE '' END AS cue,
                 length(r.text) AS size,
                 EXISTS(SELECT 1 FROM restored_messages h WHERE h.message_id=m.id) AS archived,
                 EXISTS(SELECT 1 FROM parts p JOIN knowledge k ON k.id=p.knowledge_id
                        WHERE p.message_id=m.id AND k.active_id<>'') AS known,
                 EXISTS(SELECT 1 FROM parts p JOIN knowledge k ON k.id=p.knowledge_id
                        JOIN versions v ON v.id=k.active_id WHERE p.message_id=m.id
                        AND v.status='conflict') AS disputed
              FROM delivery_messages m JOIN scopes s ON s.id=m.scope_id
              JOIN revisions r ON r.id=m.head AND r.message_id=m.id
              WHERE m.scope_id IN ({",".join("?" for _ in scopes)})
                AND m.role IN ('user','assistant') AND r.complete
              ORDER BY m.scope_id,m.thread_id,m.branch,m.sent_at,m.received_at,m.id"""
    return _choices(db.execute(sql, scopes))


def _choices(messages: Iterable[Row]) -> list[Choice]:
    groups = {}
    for m in messages:
        key = (m["sid"], m["thread_id"], m["branch"])
        group = groups.setdefault(
            key, {"n": 0, "size": 0, "source": m["kind"], "tags": set(), "zh": False}
        )
        group["size"] += m["size"]
        if m["archived"]:
            group["archived"] = True
        if m["role"] != "user":
            continue
        group.setdefault("anchor", m["id"])
        group["n"] += 1
        group["zh"] |= bool(re.search(r"[\u3400-\u9fff]", m["cue"]))
        tags = group["tags"]
        if m["disputed"]:
            tags.add("conflict")
        elif m["known"] and m["category"] == "question":
            tags.add("concept")
        if not m["known"]:
            tags.add("unmapped")
        if m["category"] == "request" or _PROJECT.search(m["cue"]):
            tags.add("project")
        if _CONTEXT.search(m["cue"]):
            tags.add("context")
    result = []
    for (scope, thread, _), g in groups.items():
        if not g["n"]:
            continue
        if g["n"] >= 5 or g["size"] >= 5500:
            g["tags"].add("context")
        if not g["tags"]:
            g["tags"].add("project")
        size = "long" if g["size"] >= 5500 else "short" if g["size"] < 600 else "medium"
        result.append(
            Choice(
                scope,
                thread,
                g["anchor"],
                g["source"],
                tuple(sorted(g["tags"])),
                size,
                "zh-CN" if g["zh"] else "other",
                g["n"],
                g.get("archived", False),
            )
        )
    return result


def _check_exclusions(db: Connection, sid: str, turns: list[list[dict]]) -> None:
    if not val(
        db,
        """SELECT 1 FROM exclusions WHERE thread_id='' AND
                     (scope_id=? OR knowledge_key GLOB 'mirror-entry:*') LIMIT 1""",
        (sid,),
    ):
        return
    for messages in turns:
        question, *answers = (
            knowledge.Message(
                ref=m["head"], role=m["role"], text=m["text"], split_version=m["split_version"]
            )
            for m in messages
        )
        try:
            old = knowledge.analyze_turn(question, answers)
        except ValueError:
            raise Problem("protected", 409) from None
        if any(exclusions.excluded(db, messages[0], part) for part in old.parts):
            raise Problem("protected", 409)


def load(db: Connection, anchor: str, *, policy: int, language: str) -> Branch:
    source = one(
        db,
        """SELECT m.scope_id,m.thread_id,m.branch,s.revision,s.first_at
                     FROM delivery_messages m JOIN scopes s ON s.id=m.scope_id
                     WHERE m.id=? AND m.role='user' AND s.allow_model AND NOT s.paused
                           AND s.retention='body'""",
        (anchor,),
    )
    if not source:
        raise Problem("scope_denied", 403)
    scope = source["scope_id"]
    data = rows(
        db,
        """SELECT m.id,m.scope_id,m.head,m.role,m.generation,m.external_id,m.parent_id,
                     m.manual,m.sent_at,m.dirty,m.split_version,m.status,r.complete,r.text,
                     EXISTS(SELECT 1 FROM delivery_messages d WHERE d.id=m.id) AS permitted,
                     EXISTS(SELECT 1 FROM current_parent_edges x WHERE x.child_id=m.id) AS connected,
                     EXISTS(SELECT 1 FROM index_holds h WHERE h.message_id=m.id AND h.head=m.head) AS held
                 FROM visible_messages m JOIN revisions r ON r.id=m.head AND r.message_id=m.id
                 WHERE m.scope_id=? AND m.thread_id=? AND m.branch=? AND m.role IN ('user','assistant')
                 ORDER BY m.sent_at,m.received_at,(SELECT rowid FROM messages WHERE id=m.id)""",
        (scope, source["thread_id"], source["branch"]),
    )
    turns = _turns(data)
    _check_exclusions(db, scope, turns)
    lines = _lines(turns)
    protected = tuple(
        turn for turn, group in enumerate(turns, 1) if maintenance.restored_question(db, group[0]["id"])
    )
    stamp = digest(
        VERSION,
        language,
        policy,
        source,
        [
            (
                m["id"],
                m["head"],
                m["generation"],
                m["sent_at"],
                m["parent_id"],
                m["role"],
                digest(m["text"]),
            )
            for m in data
        ],
        protected,
    )
    return Branch(scope, anchor, stamp, lines, protected)


def _turns(data: list[dict]) -> list[list[dict]]:
    if not data or len(data) > 512 or sum(len(m["text"]) for m in data) > 800_000:
        raise Problem("too_large", 409)
    ordered = {}
    for m in data:
        if not m["permitted"]:
            raise Problem("scope_denied", 403)
        if (
            not m["complete"]
            or m["dirty"]
            or m["status"] in ("needs_review", "processing")
            or (m["role"] == "assistant" and not m["connected"])
        ):
            raise Problem("insufficient_evidence", 409)
        if m["held"] or m["manual"] != "{}" or not safe_for_model(m["text"]):
            raise Problem("protected", 409)
        if m["role"] == "user":
            ordered[m["external_id"]] = [m]
    for m in data:
        if m["role"] == "assistant":
            if m["parent_id"] not in ordered:
                raise Problem("insufficient_evidence", 409)
            ordered[m["parent_id"]].append(m)
    return list(ordered.values())


def _lines(turns: list[list[dict]]) -> tuple[Line, ...]:
    return tuple(
        Line(m["id"], m["head"], turn, m["role"], m["text"])
        for turn, group in enumerate(turns, 1)
        for m in group
    )


def _assign(pool: list[Choice], limit: int, seed: str) -> list[tuple[str, Choice]]:
    """Maximum matching with one slot per conversation. Prefer diverse origins and lengths."""
    by_tag = {tag: [x for x in pool if tag in x.buckets] for tag in BUCKETS}
    wanted = Counter(BUCKETS[i % len(BUCKETS)] for i in range(limit))
    order = sorted(BUCKETS, key=lambda tag: len(by_tag[tag]))
    assigned: dict[tuple[str, str], tuple[str, Choice]] = {}
    ranks = {item: digest(seed, item.anchor) for item in pool}

    def fill(tag: str, seen: set) -> bool:
        current = [x for t, x in assigned.values() if t == tag]
        kinds = Counter(x.source for x in current)
        shapes = Counter((x.size, x.language) for x in current)

        def weight(x: Choice):
            key = (x.scope, x.thread)
            return (
                key in assigned,
                kinds[x.source],
                shapes[x.size, x.language],
                tag == "context" and x.turns < 2,
                len(x.buckets),
                ranks[x],
            )

        for item in sorted(by_tag[tag], key=weight):
            key = (item.scope, item.thread)
            if key in seen:
                continue
            seen.add(key)
            if key not in assigned or fill(assigned[key][0], seen):
                assigned[key] = (tag, item)
                return True
        return False

    for tag in order:
        for _ in range(wanted[tag]):
            if not fill(tag, set()):
                break
    # For a small manual preview any represented category is useful, even in
    # a library of requests with no pre-existing knowledge.
    if limit < len(BUCKETS):
        for tag in sorted(order, key=lambda tag: sum(t == tag for t, _ in assigned.values())):
            if len(assigned) == limit:
                break
            fill(tag, set())
    return sorted(assigned.values(), key=lambda pair: (BUCKETS.index(pair[0]), ranks[pair[1]]))


def select(
    db: Connection,
    scopes: list[str],
    route: Route,
    *,
    policy: int,
    language: str,
    limit: int,
    seed: str,
    include_restored: bool = False,
) -> Selection:
    if not 1 <= limit <= MAX_GROUPS:
        raise Problem("invalid_request")
    pool = population(db, scopes)
    get_branch = partial(load, db, policy=policy, language=language)
    return _sample(pool, get_branch, route, language, limit, seed, include_restored)


def _sample(
    pool: list[Choice],
    get_branch: Callable[[str], Branch],
    route: Route,
    language: str,
    limit: int,
    seed: str,
    include_restored: bool,
) -> Selection:
    result = Selection(available=len({(c.scope, c.thread) for c in pool}))
    if not include_restored:
        ordinary = [item for item in pool if not item.restored]
        if len(ordinary) != len(pool):
            result.skipped["restored_protected"] = len(pool) - len(ordinary)
        pool = ordinary
    checked = {}
    while pool:
        refused = set()
        matched = _assign(pool, limit, seed)
        if not matched:
            break
        seen = set()
        for _tag, choice in matched:
            if choice.anchor not in checked:
                try:
                    branch = get_branch(choice.anchor)
                    if branch.restored and not include_restored:
                        raise Problem("restored_protected", 409)
                    book = Book(branch.lines, route, language)
                    checked[choice.anchor] = (
                        branch,
                        len(book.pages),
                        sum(p.upper for p in book.pages),
                        sum(p.reserve for p in book.pages),
                        digest([(p.role, p.text) for p in branch.lines]),
                    )
                except (Problem, GatewayError) as exc:
                    result.skipped[exc.code] += 1
                    refused.add(choice.anchor)
                    continue
            fingerprint = checked[choice.anchor][-1]
            if fingerprint in seen:
                result.skipped["duplicate"] += 1
                refused.add(choice.anchor)
            seen.add(fingerprint)
        if not refused:
            for tag, item in matched:
                branch, pages, upper, reserve, _ = checked[item.anchor]
                result.selected.append(Selected(branch, tag, pages, upper, reserve))
            break
        pool = [item for item in pool if item.anchor not in refused]
    return result
