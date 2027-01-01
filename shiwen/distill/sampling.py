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
from . import screening
from .contract import LEGACY, VERSION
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


@dataclass(frozen=True, repr=False)
class Snapshot:
    scope: str
    anchor: str
    stamp: str
    turns: tuple[screening.Turn, ...]
    stored: bool = False


@dataclass(frozen=True, repr=False)
class Branch:
    scope: str
    anchor: str
    stamp: str
    lines: tuple[Line, ...]
    restored: tuple[int, ...]
    decisions: tuple[str, ...]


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
    mode: str = "sample"
    held: Counter = field(default_factory=Counter)
    include_restored: bool = False
    stored: bool = False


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
            )
        )
    return result


def _exclusion_check(db: Connection, sid: str) -> Callable[[list[dict]], bool]:
    if not val(
        db,
        """SELECT 1 FROM exclusions WHERE thread_id='' AND
                     (scope_id=? OR knowledge_key GLOB 'mirror-entry:*') LIMIT 1""",
        (sid,),
    ):
        return lambda _: False

    def check(messages: list[dict]) -> bool:
        question, *answers = (
            knowledge.Message(
                ref=m["head"], role=m["role"], text=m["text"], split_version=m["split_version"]
            )
            for m in messages
        )
        try:
            old = knowledge.analyze_turn(question, answers)
        except ValueError:
            return True
        return any(exclusions.excluded(db, messages[0], part) for part in old.parts)

    return check


def load(
    db: Connection,
    anchor: str,
    *,
    policy: int,
    language: str,
    stored: bool = False,
    protocol: str = VERSION,
    namespace: str = "",
) -> Snapshot:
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
    turns = screening.inspect(
        data,
        excluded=_exclusion_check(db, scope),
        restored=partial(maintenance.restored_question, db),
        stored=stored,
    )
    # Seal even the messages that were withheld. Changes to a missing premise
    # or a protected correction must invalidate every dependent preview.
    stamp = digest(
        protocol,
        language,
        policy,
        stored,
        source,
        data,
        [(t.number, t.reason, t.restored, t.revision, t.follows, t.record) for t in turns],
    )
    if namespace:
        stamp = digest(stamp, namespace)
    return Snapshot(scope, anchor, stamp, turns, stored)


def prepare(
    snapshot: Snapshot, route: Route, language: str, *, include_restored: bool, protocol: str = VERSION
) -> tuple[Branch, Book]:
    plan, book = screening.pack(
        snapshot.turns,
        route,
        language,
        include_restored=include_restored,
        stored=snapshot.stored,
        legacy=protocol == LEGACY,
        editorial=protocol == VERSION,
    )
    if not book:
        reason = next(
            (
                key
                for key in (
                    "restored_protected",
                    "context_gap",
                    "unsafe_input",
                    "protected",
                    "source_excluded",
                    "too_large",
                    "one_off_task",
                    "current_status",
                    "project_fact",
                    "conversation_only",
                    "insufficient_evidence",
                    "time_unavailable",
                    "no_reply",
                )
                if key in plan.decisions
            ),
            "insufficient_evidence",
        )
        raise Problem(reason, 409, plan.counts)
    branch = Branch(
        snapshot.scope, snapshot.anchor, snapshot.stamp, plan.lines, plan.restored, plan.decisions
    )
    return branch, book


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
    mode: str = "sample",
    stored: bool = False,
) -> Selection:
    if not 1 <= limit <= MAX_GROUPS or mode not in ("sample", "all"):
        raise Problem("invalid_request")
    pool = population(db, scopes)
    get_branch = partial(load, db, policy=policy, language=language, stored=stored)
    result = _sample(
        pool, get_branch, route, language, limit, seed, include_restored, mode, stored=stored
    )
    if mode == "all":
        # Count branches with no usable anchor without retrieving their content.
        missing = one(
            db,
            f"""SELECT count(*) AS branches,coalesce(sum(questions-dated),0) AS outside,
                       coalesce(sum(dated),0) AS incomplete FROM (
              SELECT count(*) FILTER (WHERE m.role='user') AS questions,
                     count(*) FILTER (WHERE m.role='user' AND d.id IS NOT NULL) AS dated
              FROM visible_messages m JOIN revisions r ON r.id=m.head AND r.message_id=m.id
              LEFT JOIN delivery_messages d ON d.id=m.id
              WHERE m.scope_id IN ({",".join("?" for _ in scopes)}) AND m.role IN ('user','assistant')
              GROUP BY m.scope_id,m.thread_id,m.branch
              HAVING count(*) FILTER (WHERE m.role='user' AND d.id IS NOT NULL AND r.complete)=0)""",
            scopes,
            required=True,
        )
        if missing["branches"]:
            result.skipped["no_anchor"] += missing["branches"]
            result.available += missing["branches"]
        if missing["outside"]:
            result.held["time_unavailable"] += missing["outside"]
        if missing["incomplete"]:
            result.held["insufficient_evidence"] += missing["incomplete"]
    return result


def _sample(
    pool: list[Choice],
    get_branch: Callable[[str], Snapshot],
    route: Route,
    language: str,
    limit: int,
    seed: str,
    include_restored: bool,
    mode: str = "sample",
    *,
    stored: bool = False,
) -> Selection:
    exhaustive = mode == "all"
    result = Selection(
        available=len(pool) if exhaustive else len({(c.scope, c.thread) for c in pool}),
        mode=mode,
        include_restored=include_restored,
        stored=stored,
    )
    checked = {}
    while pool:
        refused = set()
        if exhaustive:
            # A fixed manifest with one position per branch. Never repeatedly
            # sample a large population to simulate a complete traversal.
            matched = [
                (next(tag for tag in BUCKETS if tag in item.buckets), item)
                for item in sorted(pool, key=lambda c: (c.scope, c.thread, c.anchor))
            ]
        else:
            matched = _assign(pool, limit, seed)
        if not matched:
            break
        seen = set()
        for _tag, choice in matched:
            if choice.anchor not in checked:
                try:
                    branch, book = prepare(
                        get_branch(choice.anchor), route, language, include_restored=include_restored
                    )
                    if branch.restored and not include_restored:
                        raise Problem("restored_protected", 409)
                    checked[choice.anchor] = (
                        branch,
                        len(book.pages),
                        sum(p.upper for p in book.pages),
                        sum(p.reserve for p in book.pages),
                        digest(
                            [
                                (p.role, p.text, p.omitted, p.section, p.follows, p.context_only)
                                for p in branch.lines
                            ]
                        ),
                    )
                except (Problem, GatewayError) as exc:
                    result.skipped[exc.code] += 1
                    if isinstance(exc, Problem) and isinstance(exc.current, dict):
                        result.held.update(exc.current)
                    refused.add(choice.anchor)
                    continue
            fingerprint = checked[choice.anchor][-1]
            if fingerprint in seen:
                result.skipped["duplicate"] += 1
                refused.add(choice.anchor)
            seen.add(fingerprint)
        if exhaustive or not refused:
            for tag, item in matched:
                if item.anchor in refused:
                    continue
                branch, pages, upper, reserve, _ = checked[item.anchor]
                result.selected.append(Selected(branch, tag, pages, upper, reserve))
                result.held.update(x for x in branch.decisions if x not in ("intact", "excerpt"))
            break
        pool = [item for item in pool if item.anchor not in refused]
    return result
