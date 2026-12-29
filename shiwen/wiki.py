"""Rebuildable topic projections for a single SQLite snapshot.

Only the writer refreshes local projections. Readers use the same visibility
rules as the library if the snapshot has no current projection.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from itertools import islice
from sqlite3 import Connection

from pydantic import ValidationError

from .db import digest, encode, rows
from .knowledge import Candidate, Wiki, WikiEntry
from .knowledge.article import sections_for, summary_for
from .knowledge.concepts import unanswered
from .knowledge.graph import cyclic_edges
from .knowledge.text import identifier, literal, localized
from .knowledge.types import Locale, Topic
from .knowledge.wiki import ArticleNote, article_note, prerequisite_id, render_notes
from .pending import SourceUpdates

_GENERATION = 17
_PAGE_SIZE = 100
_SNOOZE = 7 * 86400


def _scopes(db: Connection, scope_id: str | None = None) -> Iterator[tuple[str, bool]]:
    sql = """SELECT s.id,w.generation FROM scopes s
             LEFT JOIN wiki_state w ON w.scope_id=s.id WHERE s.enabled=1"""
    params = ()
    if scope_id is not None:
        sql += " AND s.id=?"
        params = (scope_id,)
    for sid, generation in db.execute(sql + " ORDER BY s.id", params):
        yield sid, generation == _GENERATION


def _visible_open(db: Connection, sid: str, versions: dict[str, str]) -> set[str]:
    """Check a cached question against the current grants and revision heads.

    Stop at a different claim, an invisible version or a missing citation.
    At most two identical intervening replies may separate the current
    version from the originally unanswered question. Return only visible IDs.
    """
    sql = """
        WITH RECURSIVE history(kid,active,previous,depth,found) AS (
            SELECT k.id,a.id,a.supersedes,0,0
            FROM json_each(?) j
            CROSS JOIN knowledge k ON k.id=j.key AND k.active_id=j.value AND k.scope_id=?
            CROSS JOIN versions a ON a.id=k.active_id AND a.knowledge_id=k.id
            CROSS JOIN revisions source ON source.id=a.anchor_id AND source.complete
            CROSS JOIN delivery_messages owner ON owner.id=source.message_id AND owner.head=source.id
            WHERE owner.scope_id=k.scope_id AND NOT owner.dirty
             AND EXISTS (SELECT 1 FROM active_versions WHERE version_id=a.id AND scope_id=k.scope_id)
            UNION ALL
            SELECT h.kid,h.active,b.supersedes,h.depth+1,b.answer=''
            FROM history h
            CROSS JOIN versions a ON a.id=h.active
            CROSS JOIN versions b ON b.id=h.previous AND b.knowledge_id=h.kid
            CROSS JOIN revisions r ON r.id=b.anchor_id AND r.complete=1
            CROSS JOIN delivery_messages m ON m.id=r.message_id AND m.head=r.id
            WHERE NOT h.found AND h.depth < 3 AND b.status='updated'
             AND (b.answer=a.answer OR (b.answer='' AND NOT b.manual))
             AND b.question=a.question AND b.scope=a.scope
             AND m.role='user' AND m.kind='question' AND NOT m.dirty
             AND EXISTS (SELECT 1 FROM visible_versions WHERE version_id=b.id AND scope_id=m.scope_id)
             AND EXISTS (
                 SELECT 1 FROM evidence e WHERE e.version_id=b.id AND e.revision_id=r.id
                   AND e.usage='question' AND substr(r.text,e.start+1,e.end-e.start)=a.question
             )
             AND (b.answer='' OR EXISTS (
                 SELECT 1 FROM evidence e JOIN revisions s ON s.id=e.revision_id AND s.complete
                 JOIN delivery_messages sender ON sender.id=s.message_id AND sender.scope_id=m.scope_id
                 WHERE e.version_id=b.id AND e.usage='support' AND sender.role='assistant'
                  AND substr(s.text,e.start+1,e.end-e.start)=a.answer
             ))
             AND CASE WHEN json_valid(b.candidate) AND json_valid(a.candidate) THEN
                  (b.answer<>'' OR json_extract(b.candidate,'$.status')='missing')
                  AND json_extract(b.candidate,'$.answer')=b.answer
                  AND json_extract(b.candidate,'$.question')=b.question
                  AND json_extract(b.candidate,'$.scope')=b.scope
                  AND json_extract(b.candidate,'$.knowledge_key')=json_extract(a.candidate,'$.knowledge_key')
                  AND json_extract(b.candidate,'$.topic')=json_extract(a.candidate,'$.topic')
                  AND coalesce(json_extract(b.candidate,'$.aliases'),'[]')
                       =coalesce(json_extract(a.candidate,'$.aliases'),'[]')
                 END
        )
        SELECT kid FROM history WHERE found
    """
    return {row[0] for row in db.execute(sql, (encode(versions), sid))}


def _allowed_reminders(db: Connection, sid: str, items: Iterable[dict]) -> Iterator[dict]:
    # An ordinary result costs no extra SQL. If the stream contains a
    # protected question, evaluate only the candidates in a bounded window.
    stream = iter(items)
    for item in stream:
        if "_open_version" not in item:
            yield item
            continue
        window = (item, *islice(stream, 31))
        versions = {
            row["knowledge_id"]: row["_open_version"] for row in window if "_open_version" in row
        }
        visible = _visible_open(db, sid, versions)
        for row in window:
            if "_open_version" not in row:
                yield row
            elif row["knowledge_id"] in visible:
                yield {key: value for key, value in row.items() if key != "_open_version"}


def _load(
    db: Connection, sid: str, *, force: bool = False
) -> tuple[dict[str, ArticleNote], list[ArticleNote]]:
    # Recheck current visibility for every member, including previously indexed notes.
    # Large candidate JSON and its evidence are only needed for changed versions.
    sql = """SELECT av.knowledge_id,av.version_id,av.status,v.created_at,v.manual,f.note,
                    v.supersedes IS NOT NULL, v.anchor_id,
                    CASE WHEN f.note IS NULL THEN v.candidate END,
                    CASE WHEN f.note IS NULL THEN
                      (SELECT json_group_array(json_array(e.revision_id, e.start, e.end, e.usage,
                               m.role, substr(r.text, e.start+1, e.end-e.start),r.complete))
                       FROM evidence e JOIN revisions r ON r.id=e.revision_id
                       JOIN messages m ON m.id=r.message_id WHERE e.version_id=v.id)
                    END,
                    CASE WHEN f.note IS NULL THEN json_object(
                      'question',v.question,'answer',v.answer,'scope',v.scope,
                      'conditions',v.conditions,'exceptions',v.exceptions)
                    END
             FROM active_versions av JOIN versions v ON v.id=av.version_id
             LEFT JOIN wiki_facts f ON f.knowledge_id=av.knowledge_id
                  AND f.version_id=av.version_id AND f.generation=?
             WHERE av.scope_id=? AND av.status NOT IN ('invalid','updated')"""
    entries = {}
    changed = []
    for kid, vid, status, created, manual, cached, replaced, anchor, raw, spans, claim in db.execute(
        sql, (None if force else _GENERATION, sid)
    ):
        if cached:
            entries[kid] = ArticleNote.model_validate_json(cached)
            continue
        # Missing or displaced citations cannot suppress a study prompt. Keep the
        # underlying library entry readable even if its derived record is invalid.
        try:
            candidate = Candidate.model_validate_json(raw)
        except (TypeError, ValidationError, RecursionError):
            continue
        sources = json.loads(spans)
        if (
            not candidate.matches_claim(json.loads(claim))
            or not any(ref.ref == anchor for ref in candidate.evidence)
            or candidate.citations() != {tuple(row[:-1]) for row in sources}
            or candidate.status != "incomplete"
            and not all(row[-1] for row in sources)
        ):
            continue
        entries[kid] = article_note(
            WikiEntry(
                knowledge_id=kid,
                version_id=vid,
                candidate=candidate,
                status=status,
                updated_at=created,
                manual=bool(manual),
            )
        )
        # Cache only the current question. Any prior authorization is
        # transient and must be checked again when reading suggestions.
        if (
            replaced
            and status in {"pending", "confirmed", "review"}
            and (title := unanswered(candidate, masked=True))
        ):
            entries[kid] = entries[kid].model_copy(update={"missing": title})
        changed.append(entries[kid])
    return entries, changed


def _topic_id(sid: str, slug: str) -> str:
    return digest(sid, slug)[:32]


def _signature(topic: Topic, entries: dict[str, ArticleNote]) -> str:
    return digest([(kid, entries[kid].version_id, entries[kid].status) for kid in topic.knowledge_ids])


def _older_ids(sid: str, item: ArticleNote, label: str) -> tuple[str, str]:
    return (
        identifier("gap", sid, item.topic, label),
        identifier("gap", sid, item.topic, label, item.scope, item.study_frame),
    )


def _prior_decisions(db: Connection, sid: str, entries: dict[str, ArticleNote]) -> dict[str, str]:
    """Resolve earlier topic and field IDs only on the recorded source.

    Preserve the original decision, timestamp and undo handle. This also
    applies to read-only upgrades before the projection has been refreshed.
    """
    aliases = {}
    for old, kid in db.execute(
        """SELECT d.id,d.knowledge_id FROM gap_decisions d JOIN knowledge k ON k.id=d.knowledge_id
           WHERE k.scope_id=? ORDER BY d.decided_at,d.id""",
        (sid,),
    ):
        item = entries.get(kid)
        if not item:
            continue
        for label in item.prerequisites:
            current = prerequisite_id(sid, item, label)
            if old == current or old in _older_ids(sid, item, label):
                aliases[current] = old
    return aliases


def undo_gap(db: Connection, gid: str) -> None:
    """Undo one visible decision and retire its legacy handle in the same transaction."""
    removed = db.execute(
        """DELETE FROM gap_decisions WHERE id=? AND EXISTS (
               SELECT 1 FROM active_versions v WHERE v.knowledge_id=gap_decisions.knowledge_id
           ) RETURNING knowledge_id""",
        (gid,),
    ).fetchone()
    if not removed:
        return
    # A cached legacy ID is valid only while its owner still has that decision.
    # Never leave a window where clients receive an ID lost at the next rebuild.
    row = db.execute(
        """SELECT s.scope_id,f.note,json_extract(s.body_en,'$.target')
           FROM wiki_suggestions s JOIN wiki_facts f ON f.knowledge_id=s.source_id
           JOIN wiki_state w ON w.scope_id=s.scope_id AND f.generation=w.generation
           WHERE s.id=? AND s.source_id=? AND s.target_id IS NULL AND w.generation=?""",
        (gid, removed[0], _GENERATION),
    ).fetchone()
    if not row:
        return
    sid, raw, target = row
    item = ArticleNote.model_validate_json(raw)
    if target not in item.prerequisites:
        return
    topic, context = _older_ids(sid, item, target)
    canonical = prerequisite_id(sid, item, target)
    other = db.execute(
        """SELECT id FROM gap_decisions WHERE knowledge_id=? AND id IN (?,?,?)
           ORDER BY decided_at DESC,id DESC LIMIT 1""",
        (removed[0], canonical, topic, context),
    ).fetchone()
    key = other[0] if other else canonical
    if gid != key:
        db.execute(
            """UPDATE wiki_suggestions SET id=?,body_zh=json_set(body_zh,'$.id',?),
                   body_en=json_set(body_en,'$.id',?) WHERE id=? AND source_id=?""",
            (key, key, key, gid, removed[0]),
        )


def _suggestions(
    view: Wiki, sid: str, prior: dict[str, str], entries: dict[str, ArticleNote]
) -> Iterator[tuple[str, str, str | None, dict]]:
    for gap in view.gaps:
        key = prior.get(gap.id, gap.id)
        record = gap.model_dump(mode="json", exclude_defaults=True)
        record.update(id=key, topic_id=_topic_id(sid, gap.topic_id))
        note = entries[gap.knowledge_id]
        if note.missing and note.status != "missing":
            record["_open_version"] = note.version_id
        yield key, gap.knowledge_id, None, record
    for link in view.relations:
        yield link.id, link.from_id, link.to_id, link.model_dump()


def _store_suggestions(
    db: Connection, sid: str, zh: Wiki, en: Wiki, entries: dict[str, ArticleNote]
) -> None:
    prior = _prior_decisions(db, sid, entries)
    obsolete = {r[0] for r in db.execute("SELECT id FROM wiki_suggestions WHERE scope_id=?", (sid,))}
    english = {key: item for key, _, _, item in _suggestions(en, sid, prior, entries)}
    sql = """INSERT INTO wiki_suggestions(id,scope_id,source_id,target_id,body_zh,body_en,position)
             VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
             source_id=excluded.source_id,target_id=excluded.target_id,body_zh=excluded.body_zh,
             body_en=excluded.body_en,position=excluded.position
             WHERE body_zh<>excluded.body_zh OR body_en<>excluded.body_en OR position<>excluded.position"""
    for position, (key, source, target, item) in enumerate(_suggestions(zh, sid, prior, entries)):
        db.execute(sql, (key, sid, source, target, encode(item), encode(english[key]), position))
        obsolete.discard(key)
    db.executemany("DELETE FROM wiki_suggestions WHERE id=?", ((key,) for key in obsolete))


def _previous(db: Connection, sid: str) -> dict[str, tuple[str, int]]:
    return {
        key: (signature, stamp)
        for key, signature, stamp in db.execute(
            "SELECT id,signature,updated_at FROM wiki_topics WHERE scope_id=?", (sid,)
        )
    }


def _store(db: Connection, sid: str, at: int | None, *, force: bool = False) -> None:
    entries, changed = _load(db, sid, force=force)
    zh = render_notes(entries.values(), locale="zh-CN", namespace=sid, article_limit=_PAGE_SIZE)
    en = render_notes(entries.values(), locale="en", namespace=sid, article_limit=_PAGE_SIZE)
    english = {t.id: t for t in en.topics}
    previous = _previous(db, sid)
    for topic in zh.topics:
        key = _topic_id(sid, topic.id)
        signature = _signature(topic, entries)
        prior, stamp = previous.pop(key, (None, 0))
        if signature == prior:
            updated = stamp
        else:
            updated = max(topic.updated_at, stamp, at if prior and at is not None else 0)
        translated = english[topic.id]
        db.execute(
            """INSERT INTO wiki_topics(id,scope_id,title_zh,title_en,summary_zh,summary_en,signature,updated_at)
               VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
               title_zh=excluded.title_zh,title_en=excluded.title_en,summary_zh=excluded.summary_zh,
               summary_en=excluded.summary_en,signature=excluded.signature,updated_at=excluded.updated_at
               WHERE signature<>excluded.signature OR title_zh<>excluded.title_zh OR title_en<>excluded.title_en
                  OR summary_zh<>excluded.summary_zh OR summary_en<>excluded.summary_en""",
            (
                key,
                sid,
                topic.title,
                translated.title,
                topic.summary,
                translated.summary,
                signature,
                updated,
            ),
        )
        if signature == prior and not force:
            continue
        # Use the source timestamp as a sort key. Prepending one entry must not
        # renumber or invalidate the others, even in a very large article.
        removed = [
            (kid,)
            for (kid,) in db.execute("SELECT knowledge_id FROM wiki_members WHERE topic_id=?", (key,))
            if kid not in entries
        ]
        db.executemany("DELETE FROM wiki_members WHERE knowledge_id=?", removed)
        db.executemany(
            """INSERT INTO wiki_members(knowledge_id,topic_id,version_id,position) VALUES(?,?,?,?)
               ON CONFLICT(knowledge_id) DO UPDATE SET topic_id=excluded.topic_id,
               version_id=excluded.version_id,position=excluded.position
               WHERE version_id<>excluded.version_id OR position<>excluded.position
                  OR topic_id<>excluded.topic_id""",
            (
                (kid, key, entries[kid].version_id, entries[kid].updated_at)
                for kid in topic.knowledge_ids
            ),
        )
    db.executemany("DELETE FROM wiki_topics WHERE id=?", ((key,) for key in previous))
    db.executemany(
        """INSERT INTO wiki_facts(knowledge_id,version_id,generation,note)
           VALUES(?,?,?,?) ON CONFLICT(knowledge_id) DO UPDATE SET
           version_id=excluded.version_id,generation=excluded.generation,note=excluded.note
           WHERE note<>excluded.note OR generation<>excluded.generation OR version_id<>excluded.version_id""",
        (
            (n.knowledge_id, n.version_id, _GENERATION, n.model_dump_json(exclude_defaults=True))
            for n in changed
        ),
    )
    _store_suggestions(db, sid, zh, en, entries)
    db.execute(
        """INSERT INTO wiki_state(scope_id,generation) VALUES(?,?)
           ON CONFLICT(scope_id) DO UPDATE SET generation=excluded.generation
           WHERE generation<>excluded.generation""",
        (sid, _GENERATION),
    )


def refresh(
    db: Connection,
    scope_ids: Iterable[str] | str | None = None,
    at: int | None = None,
    *,
    force: bool = False,
) -> None:
    """Refresh changed scopes inside the caller's write transaction. No commits."""
    if isinstance(scope_ids, str):
        scope_ids = (scope_ids,)
    selected = None if scope_ids is None else set(scope_ids)
    for sid, current in list(_scopes(db)):
        if (force or not current) and (selected is None or sid in selected):
            _store(db, sid, at, force=force)


def _build_now(
    db: Connection, sid: str, locale: Locale, entries: dict[str, ArticleNote]
) -> tuple[list[dict], list[dict]]:
    view = render_notes(entries.values(), locale=locale, namespace=sid, article_limit=_PAGE_SIZE)
    previous = _previous(db, sid)
    topics = []
    for topic in view.topics:
        key = _topic_id(sid, topic.id)
        signature, stamp = previous.get(key, (None, 0))
        current_signature = _signature(topic, entries)
        updated = (
            stamp if signature and signature == current_signature else max(stamp, topic.updated_at)
        )
        topics.append(
            {
                **topic.model_dump(exclude={"sections"}),
                "id": key,
                "scope_id": sid,
                "updated_at": updated,
                "signature": current_signature,
            }
        )
    prior = _prior_decisions(db, sid, entries)
    return topics, [record for _, _, _, record in _suggestions(view, sid, prior, entries)]


def _read(db: Connection, sid: str, locale: Locale) -> list[dict]:
    language = "en" if locale == "en" else "zh"
    topics = rows(
        db,
        f"""SELECT id,scope_id,title_{language} AS title,summary_{language} AS summary,updated_at,signature
            FROM wiki_topics WHERE scope_id=?""",
        (sid,),
    )
    memberships: dict[str, list[str]] = defaultdict(list)
    for key, kid in db.execute(
        """SELECT t.id,m.knowledge_id FROM wiki_topics t CROSS JOIN wiki_members m ON m.topic_id=t.id
           WHERE t.scope_id=? ORDER BY t.id,m.position DESC,m.knowledge_id""",
        (sid,),
    ):
        memberships[key].append(kid)
    for topic in topics:
        topic["knowledge_ids"] = tuple(memberships[topic["id"]])
    return topics


def _merge(suggestions: Iterable[dict], manual: list[dict]) -> list[dict]:
    overridden = {r["id"] for r in manual}
    endpoints = {(r["from_id"], r["to_id"], r["kind"]) for r in manual}
    links = [
        item
        for item in suggestions
        if item["id"] not in overridden
        and (item["from_id"], item["to_id"], item["kind"]) not in endpoints
    ]
    links.extend({**r, "confirmed": bool(r["confirmed"])} for r in manual if not r["hidden"])
    return links


def _with_questions(db: Connection, sid: str, links: list[dict]) -> list[dict]:
    from .relationships import present

    return present(db, sid, links)


@dataclass(slots=True)
class _Catalog:
    sid: str
    pages: list[dict]
    latest: dict | None
    allowed: set[str]
    facts: dict[str, ArticleNote]
    suggestions: list[dict] | None


def _revision(db: Connection, sid: str, pages: list[dict], edits: list[dict]) -> str:
    # Source edits can invalidate displayed paragraphs without changing the
    # knowledge ID. Signatures cover versions and their review status as well.
    return digest(
        sid,
        db.execute("SELECT revision FROM scopes WHERE id=?", (sid,)).fetchone()[0],
        sorted((p["id"], p["signature"]) for p in pages),
        [(e["id"], e["undone_at"], e["items"]) for e in edits],
    )


def _catalog(
    db: Connection,
    sid: str,
    current: bool,
    locale: Locale,
    *,
    headings_only: bool = False,
    pinned: str | None = None,
) -> _Catalog:
    facts = {}
    suggestions = None
    if current:
        if (
            headings_only
            and not db.execute(
                "SELECT 1 FROM topic_changes WHERE scope_id=? AND (undone_at IS NULL OR ?) LIMIT 1",
                (sid, pinned is not None),
            ).fetchone()
        ):
            language = "en" if locale == "en" else "zh"
            fingerprint = ",signature" if pinned else ""
            pages = rows(
                db,
                f"""SELECT id,scope_id,title_{language} AS title,updated_at{fingerprint}
                    FROM wiki_topics WHERE scope_id=?""",
                (sid,),
            )
            if pinned:
                focused = next((p for p in pages if p["id"] == pinned), None)
                if focused:
                    focused["revision"] = _revision(db, sid, pages, [])
            return _Catalog(sid, pages, None, set(), {}, None)
        pages = _read(db, sid, locale)
    else:
        facts, _ = _load(db, sid)
        pages, suggestions = _build_now(db, sid, locale, facts)
    allowed = {kid for t in pages for kid in t["knowledge_ids"]}
    pages, latest = _directory(db, sid, locale, pages, allowed)
    return _Catalog(sid, pages, latest, allowed, facts, suggestions)


def _annotations(
    db: Connection, catalog: _Catalog, at: int, locale: Locale
) -> tuple[list[dict], list[dict]]:
    sid = catalog.sid
    suggestions = catalog.suggestions
    if suggestions is None:
        language = "en" if locale == "en" else "zh"
        suggestions = [
            json.loads(row[0])
            for row in db.execute(
                f"SELECT body_{language} FROM wiki_suggestions WHERE scope_id=? ORDER BY position",
                (sid,),
            )
        ]
    dismissed = {
        row[0]
        for row in db.execute(
            """SELECT d.id FROM gap_decisions d JOIN knowledge k ON k.id=d.knowledge_id
            WHERE k.scope_id=? AND (d.decision<>'later' OR d.decided_at>?)""",
            (sid, at - _SNOOZE),
        )
    }
    manual = [
        link
        for link in rows(
            db,
            """SELECT r.* FROM relations r JOIN knowledge k ON k.id=r.from_id
               WHERE k.scope_id=? ORDER BY r.id""",
            (sid,),
        )
        if link["from_id"] in catalog.allowed and link["to_id"] in catalog.allowed
    ]
    references: dict[str, list[str]] = defaultdict(list)
    if catalog.latest:
        for page in catalog.pages:
            for kid in page["knowledge_ids"]:
                references[kid].append(page["id"])
    reminders = []
    for item in _allowed_reminders(db, sid, suggestions):
        if "topic_id" not in item or item["id"] in dismissed:
            continue
        if catalog.latest:
            available = references[item["knowledge_id"]]
            if not available:
                continue
            if item["topic_id"] not in available:
                item["topic_id"] = available[0]
        reminders.append(item)
    merged = _merge((r for r in suggestions if "topic_id" not in r), manual)
    links = _with_questions(db, sid, merged)
    cycles = cyclic_edges((r["from_id"], r["to_id"]) for r in links if r["kind"] == "prerequisite")
    for link in links:
        if link["kind"] == "prerequisite" and (link["from_id"], link["to_id"]) in cycles:
            link["cycle"] = True
    return reminders, links


def _order(page: dict) -> tuple[int, str]:
    return -page["updated_at"], page["id"]


def project(db: Connection, at: int, locale: Locale, *, scope_id: str | None = None) -> dict:
    """Read in one snapshot. Live decisions override generated suggestions immediately."""
    topics: list[dict] = []
    reminders: list[dict] = []
    links: list[dict] = []
    undo = []
    updates = SourceUpdates(db, scope_id, full=True)
    for sid, current in _scopes(db, scope_id):
        catalog = _catalog(db, sid, current, locale)
        if catalog.latest:
            undo.append(catalog.latest)
        if not catalog.allowed:
            continue
        _mark_updates(catalog.pages, updates)
        _materialize(db, catalog, locale, catalog.pages, updates)
        topics.extend(catalog.pages)
        gaps, edges = _annotations(db, catalog, at, locale)
        reminders.extend(gaps)
        links.extend(edges)
    topics.sort(key=_order)
    result = {"topics": topics, "gaps": reminders, "relations": links}
    if undo:
        result["undo"] = undo
    return result


def edit_state(db: Connection, sid: str, locale: Locale) -> dict:
    """Internal read for directory edits. It never reads unrelated article bodies."""
    state = next(_scopes(db, sid), None)
    if not state:
        return {"topics": []}
    catalog = _catalog(db, sid, state[1], locale)
    return {"topics": catalog.pages, "undo": [catalog.latest] if catalog.latest else []}


def members(db: Connection, topic_id: str, *, scope_id: str | None = None) -> list[str]:
    """Current authorized topic membership, including cross-references."""
    for sid, current in _scopes(db, scope_id):
        if (
            current
            and not db.execute(
                """SELECT 1 FROM topic_changes WHERE scope_id=? AND undone_at IS NULL
               AND (source_id=? OR target_id=?) LIMIT 1""",
                (sid, topic_id, topic_id),
            ).fetchone()
        ):
            ids = [
                row[0]
                for row in db.execute(
                    """SELECT m.knowledge_id FROM wiki_topics t JOIN wiki_members m ON t.id=m.topic_id
                       WHERE t.id=? AND t.scope_id=? ORDER BY m.position DESC,m.knowledge_id""",
                    (topic_id, sid),
                )
            ]
            if ids:
                return ids
            continue
        matching = next(
            (t for t in _catalog(db, sid, current, "en").pages if t["id"] == topic_id), None
        )
        if matching:
            return list(matching["knowledge_ids"])
    return []


def _mark_updates(pages: list[dict], updates: SourceUpdates) -> None:
    """Use effective memberships, including the fast directory without a loaded article."""
    changed = updates.topics(pages)
    for page in pages:
        page["pending_update"] = page["id"] in changed


def _page_window(
    pages: Iterable[dict],
    *,
    query: str,
    offset: int | None,
    limit: int,
    updates: SourceUpdates,
    focus: dict | None = None,
) -> tuple[dict, dict | None]:
    value = literal(query).casefold()
    matching = sorted(
        (p for p in pages if not value or value in literal(p["title"]).casefold()), key=_order
    )
    size = len(matching)
    if offset is None:
        position = next((i for i, p in enumerate(matching) if p is focus), 0) if focus else 0
        offset = position // limit * limit
    elif offset >= size:
        offset = max(0, size - 1) // limit * limit
    chosen = matching[offset : offset + limit]
    _mark_updates([*chosen, focus] if focus else chosen, updates)
    directory = {
        "items": [
            {
                field: page[field]
                for field in ("id", "scope_id", "title", "updated_at", "pending_update")
            }
            for page in chosen
        ],
        "total": size,
        "limit": limit,
        "offset": offset,
    }
    return directory, chosen[0] if chosen else None


def destinations(
    db: Connection, sid: str, locale: Locale, *, exclude_id: str, query: str, offset: int, limit: int
) -> dict:
    state = next(_scopes(db, sid), None)
    pages = _catalog(db, sid, state[1], locale, headings_only=True).pages if state else []
    directory, _ = _page_window(
        (p for p in pages if p["id"] != exclude_id),
        query=query,
        offset=offset,
        limit=limit,
        updates=SourceUpdates(db, sid),
    )
    return directory


def browse(
    db: Connection,
    at: int,
    locale: Locale,
    *,
    scope_id: str | None = None,
    topic_id: str | None = None,
    query: str = "",
    offset: int | None = None,
    limit: int = 20,
    directory_only: bool = False,
) -> dict:
    """Return one current article and an independently paged directory in the same snapshot."""
    catalogs = {
        sid: _catalog(db, sid, current, locale, headings_only=directory_only, pinned=topic_id)
        for sid, current in _scopes(db, scope_id)
    }
    pages = [p for c in catalogs.values() for p in c.pages]
    updates = SourceUpdates(db, scope_id)
    focus = next((p for p in pages if p["id"] == topic_id), None) if topic_id else None
    directory, first = _page_window(
        pages, query=query, offset=offset, limit=limit, updates=updates, focus=focus
    )
    active = focus if topic_id else first
    result = {"directory": directory, "topics": [], "references": [], "relations": [], "gaps": []}
    if topic_id is not None:
        result["topic_available"] = active is not None
        if active:
            result["topic_revision"] = active["revision"]
            result["topic_pending_update"] = active["pending_update"]
    undo = [
        c.latest
        for c in catalogs.values()
        if c.latest and (not c.pages or not active or c.sid == active["scope_id"])
    ]
    if undo:
        result["undo"] = undo
    if directory_only or not active:
        return result
    catalog = catalogs[active["scope_id"]]
    _materialize(db, catalog, locale, [active], updates)
    result["topics"] = [active]
    displayed = {entry["id"] for entry in active["entries"]}
    # Automatic memberships are unique. Only curated pages can share entries.
    for page in sorted(catalog.pages, key=_order) if catalog.latest else ():
        if page["id"] == active["id"]:
            continue
        common = [kid for kid in page["knowledge_ids"] if kid in displayed]
        if common:
            result["references"].append(
                {
                    "id": page["id"],
                    "scope_id": catalog.sid,
                    "title": page["title"],
                    "knowledge_ids": common,
                }
            )
    allowed = set(active["knowledge_ids"])
    reminders, edges = _annotations(db, catalog, at, locale)
    result["gaps"] = [r for r in reminders if r["knowledge_id"] in allowed]
    result["relations"] = [r for r in edges if r["from_id"] in allowed or r["to_id"] in allowed]
    return result


def gaps(
    db: Connection,
    at: int,
    locale: Locale,
    *,
    scope_id: str | None = None,
    limit: int = 5,
    knowledge_ids: Collection[str] | None = None,
) -> list[dict]:
    """Filter authorized reminders by source before selecting the requested count."""
    selected = frozenset(knowledge_ids) if knowledge_ids is not None else None
    if limit <= 0 or selected is not None and not selected:
        return []
    source_filter = ""
    lookup = ""
    bindings = ()
    if selected is not None:
        # Avoid scanning an entire scope to find a few sparse sources.
        # Keep the position index available for large, ordered selections.
        if len(selected) <= 32:
            lookup = "INDEXED BY wiki_suggestions_source"
        source_filter = " AND w.source_id IN (SELECT value FROM json_each(?))"
        bindings = (encode(list(selected)),)
    result = []
    language = "en" if locale == "en" else "zh"
    for sid, current in _scopes(db, scope_id):
        remaining = limit - len(result)
        if remaining <= 0:
            break
        if (
            not current
            or db.execute(
                """SELECT 1 FROM topic_changes c JOIN topic_items i ON i.change_id=c.id
                   JOIN wiki_suggestions w ON w.source_id=i.knowledge_id
                   WHERE c.scope_id=? AND c.undone_at IS NULL AND w.target_id IS NULL
                   AND c.kind IN ('exclude','move','merge','split') LIMIT 1""",
                (sid,),
            ).fetchone()
        ):
            reminders, _ = _annotations(db, _catalog(db, sid, current, locale), at, locale)
            matching = (r for r in reminders if selected is None or r["knowledge_id"] in selected)
            result.extend(islice(matching, remaining))
            continue
        sql = f"""SELECT w.body_{language} FROM wiki_suggestions w {lookup}
                  WHERE w.scope_id=? AND w.target_id IS NULL AND NOT EXISTS (
                       SELECT 1 FROM gap_decisions d JOIN knowledge k ON k.id=d.knowledge_id
                       WHERE d.id=w.id AND k.scope_id=w.scope_id
                       AND (d.decision<>'later' OR d.decided_at>?)
                  ) {source_filter} ORDER BY w.position"""
        items = (json.loads(row[0]) for row in db.execute(sql, (sid, at - _SNOOZE, *bindings)))
        result.extend(islice(_allowed_reminders(db, sid, items), remaining))
    return result


def _reachable(db: Connection, sid: str, start: str, needed: set[str], *, reverse: bool) -> set[str]:
    """Walk only visible prerequisites in one direction, stopping after all sought nodes.

    A recursive UNION visits each node at most once. Following a manual edge
    requires checking its other endpoint as well. Automatic edges belong to
    this current projection and can be overridden even by a hidden decision.
    """
    source, target = ("to_id", "from_id") if reverse else ("from_id", "to_id")
    origin, end = ("target_id", "source_id") if reverse else ("source_id", "target_id")
    index = "wiki_suggestions_target" if reverse else "wiki_suggestions_source"
    found = db.execute(
        f"""WITH RECURSIVE connected(node) AS (
              VALUES(:start)
              UNION
              SELECT r.{target} FROM connected c
              CROSS JOIN relations r ON r.{source}=c.node
              CROSS JOIN wiki_members m ON m.knowledge_id=r.{target}
              CROSS JOIN wiki_topics t ON t.id=m.topic_id
              WHERE r.kind='prerequisite' AND NOT r.hidden AND t.scope_id=:sid
                AND (
                    EXISTS (SELECT 1 FROM relation_reviews review
                            JOIN relation_revisions n ON n.relation_id=review.relation_id
                            WHERE review.relation_id=r.id)
                    OR (
                        EXISTS (SELECT 1 FROM versions v WHERE v.id=m.version_id
                                AND v.status IN ('pending','confirmed'))
                        AND EXISTS (SELECT 1 FROM wiki_members parent
                                    JOIN versions v ON v.id=parent.version_id
                                    WHERE parent.knowledge_id=c.node AND v.status IN ('pending','confirmed'))
                    )
                )
              UNION
              SELECT w.{end} FROM connected c
              CROSS JOIN wiki_suggestions w INDEXED BY {index} ON w.{origin}=c.node
              WHERE w.scope_id=:sid AND w.target_id IS NOT NULL
                  AND json_extract(w.body_en,'$.kind')='prerequisite'
                  AND NOT EXISTS (
                      SELECT 1 FROM relations r WHERE r.from_id=w.source_id
                          AND r.to_id=w.target_id AND r.kind='prerequisite'
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM relations r
                      JOIN wiki_members a ON a.knowledge_id=r.from_id
                      JOIN wiki_members b ON b.knowledge_id=r.to_id
                      JOIN wiki_topics x ON x.id=a.topic_id
                      JOIN wiki_topics y ON y.id=b.topic_id
                      WHERE r.id=w.id AND x.scope_id=:sid AND y.scope_id=:sid
                  )
            ) SELECT node FROM connected WHERE node IN (
                SELECT value FROM json_each(:needed)
            ) LIMIT :size""",
        {"sid": sid, "start": start, "needed": encode(sorted(needed)), "size": len(needed)},
    )
    return {row[0] for row in found}


def _mark_cycles(db: Connection, sid: str, kid: str, links: list[dict]) -> None:
    prerequisites = [link for link in links if link["kind"] == "prerequisite"]
    incoming = {r["from_id"] for r in prerequisites if r["to_id"] == kid}
    outgoing = {r["to_id"] for r in prerequisites if r["from_id"] == kid}
    if not incoming or not outgoing:
        return
    # An incoming edge is in a cycle iff its source can also be reached from
    # this node. For outgoing edges the corresponding test runs in reverse.
    forward = _reachable(db, sid, kid, incoming, reverse=False)
    if not forward:
        return
    backward = _reachable(db, sid, kid, outgoing, reverse=True)
    for link in prerequisites:
        if link["from_id"] in forward or link["to_id"] in backward:
            link["cycle"] = True


def relations(
    db: Connection, at: int, locale: Locale, *, scope_id: str, knowledge_id: str
) -> list[dict]:
    """Read a single visible entry's neighborhood, including manual decisions."""
    state = next(_scopes(db, scope_id), None)
    if state is None:
        return []

    if not state[1]:
        local = _catalog(db, scope_id, state[1], locale)
        _, links = _annotations(db, local, at, locale)
        return [r for r in links if knowledge_id in (r["from_id"], r["to_id"])]

    language = "en" if locale == "en" else "zh"
    proposed = db.execute(
        f"""SELECT body_{language} FROM (
                SELECT body_{language},position FROM wiki_suggestions INDEXED BY wiki_suggestions_source
                    WHERE source_id=:kid AND scope_id=:sid AND target_id IS NOT NULL
                UNION ALL
                SELECT body_{language},position FROM wiki_suggestions INDEXED BY wiki_suggestions_target
                    WHERE target_id=:kid AND scope_id=:sid AND source_id<>:kid
            ) ORDER BY position""",
        {"sid": scope_id, "kid": knowledge_id},
    )
    manual = rows(
        db,
        """SELECT r.* FROM relations r
           JOIN wiki_members a ON a.knowledge_id=r.from_id
           JOIN wiki_topics x ON x.id=a.topic_id
           JOIN wiki_members b ON b.knowledge_id=r.to_id
           JOIN wiki_topics y ON y.id=b.topic_id
           WHERE (r.from_id=? OR r.to_id=?) AND x.scope_id=? AND y.scope_id=x.scope_id ORDER BY r.id""",
        (knowledge_id, knowledge_id, scope_id),
    )
    selected = _merge((json.loads(row[0]) for row in proposed), manual)
    links = _with_questions(db, scope_id, selected)
    _mark_cycles(db, scope_id, knowledge_id, links)
    return links


def suggestion(db: Connection, rid: str, at: int, locale: Locale) -> dict | None:
    """Find a current derived link without loading all articles to hide one suggestion."""
    row = db.execute(
        """SELECT w.scope_id,w.source_id FROM wiki_suggestions w
           JOIN wiki_state z ON z.scope_id=w.scope_id
           JOIN scopes s ON s.id=w.scope_id
           WHERE w.id=? AND w.target_id IS NOT NULL AND z.generation=? AND s.enabled""",
        (rid, _GENERATION),
    ).fetchone()
    if row:
        links = relations(db, at, locale, scope_id=row[0], knowledge_id=row[1])
        return next((link for link in links if link["id"] == rid), None)
    for sid, current in _scopes(db):
        if current:
            continue
        local = _catalog(db, sid, current, locale)
        if not any(s["id"] == rid and "to_id" in s for s in local.suggestions or ()):
            continue
        _, links = _annotations(db, local, at, locale)
        return next((link for link in links if link["id"] == rid), None)
    return None


def _visible_edits(db: Connection, sid: str, allowed: set[str]) -> list[dict]:
    history: dict[str, dict] = {}
    for record in db.execute(
        """SELECT c.*,i.knowledge_id FROM topic_changes c JOIN topic_items i ON i.change_id=c.id
           WHERE c.scope_id=? ORDER BY c.ordinal,i.knowledge_id""",
        (sid,),
    ):
        kid = record["knowledge_id"]
        if kid not in allowed:
            continue
        identifier = record["id"]
        if identifier not in history:
            history[identifier] = {**dict(record), "items": []}
        history[identifier]["items"].append(kid)
    return list(history.values())


_TRACKED_FIELDS = ("question", "answer", "scope", "conditions", "exceptions", "reason")
_VISIBLE_PREDECESSOR = """
    LEFT JOIN versions p ON p.id=v.supersedes AND p.knowledge_id=k.id
      AND p.status<>'invalid' AND EXISTS (
          SELECT 1 FROM visible_versions x WHERE x.version_id=p.id
            AND x.knowledge_id=k.id AND x.scope_id=k.scope_id
      )
"""
_CHANGED = ", ".join(
    f"(p.id IS NOT NULL AND p.{field}<>v.{field}) AS changed_{field}" for field in _TRACKED_FIELDS
)


def _assemble(
    topic: dict, db: Connection, locale: Locale, facts: dict[str, ArticleNote], *, edited: bool
) -> None:
    """Attach each visible paragraph to its own sources and any visible predecessor."""
    ids = topic["knowledge_ids"][:_PAGE_SIZE]
    sql = f"""SELECT k.id,k.note,v.question,v.answer,a.status,v.scope,v.conditions,v.exceptions,
                     a.status<>v.status AS detached,
                     v.reason,v.manual,v.id AS version_id,v.created_at AS updated_at,
                     f.note AS cached,CASE WHEN f.note IS NULL THEN v.candidate END AS candidate,
                     p.id AS previous_version_id,{_CHANGED}
              FROM json_each(?) members CROSS JOIN knowledge k ON k.id=members.value
              JOIN versions v ON k.active_id=v.id AND k.id=v.knowledge_id
              CROSS JOIN visible_versions a ON a.version_id=v.id AND a.knowledge_id=k.id
              LEFT JOIN wiki_facts f ON f.knowledge_id=k.id AND f.version_id=v.id AND f.generation=?
              {_VISIBLE_PREDECESSOR}
              WHERE k.scope_id=? ORDER BY members.key"""
    content = rows(db, sql, (encode(ids), _GENERATION, topic["scope_id"]))
    readings = []
    for row in content:
        cached, raw, manual = (row.pop(key) for key in ("cached", "candidate", "manual"))
        fact = facts.get(row["id"]) or (
            ArticleNote.model_validate_json(cached)
            if cached
            else article_note(
                WikiEntry(
                    knowledge_id=row["id"],
                    candidate=Candidate.model_validate_json(raw),
                    version_id=row["version_id"],
                    status=row["status"],
                    updated_at=row["updated_at"],
                    manual=bool(manual),
                )
            )
        )
        if row.pop("detached"):
            # The original decision and its source text remain in history.
            # This paragraph can no longer claim an answer for this question.
            row.update(answer="", conditions="", exceptions="", reason="", scope="unspecified")
        facts[row["id"]] = fact
        item = fact.reading
        readings.append(item)
        row.update(
            verified=row["status"] == "confirmed",
            origin=item.origin,
            kind=item.kind,
            verbatim=item.verbatim,
            source_count=item.source_count,
            context_question=item.context_question,
            changed_fields=[field for field in _TRACKED_FIELDS if row.pop(f"changed_{field}")],
        )
    if edited:
        topic["summary"] = summary_for(readings, locale)
    topic["sections"] = [section.model_dump() for section in sections_for(readings, locale)]
    topic["entries"] = content
    topic["has_more"] = len(topic["knowledge_ids"]) > _PAGE_SIZE


def _version_changes(db: Connection, topic: dict) -> list[dict]:
    ids = topic["knowledge_ids"] if topic["manual"] else topic["knowledge_ids"][:5]
    return rows(
        db,
        f"""SELECT CASE WHEN p.id IS NULL THEN 'added' ELSE 'updated' END AS kind,
                   v.created_at AS at,1 AS count,v.id AS version_id,k.id AS knowledge_id
            FROM json_each(?) members CROSS JOIN knowledge k ON k.id=members.value
            JOIN versions v ON k.active_id=v.id AND v.knowledge_id=k.id
            {_VISIBLE_PREDECESSOR}
            WHERE k.scope_id=?
            ORDER BY v.created_at DESC,k.id LIMIT 5""",
        (encode(ids), topic["scope_id"]),
    )


def _directory(
    db: Connection,
    sid: str,
    locale: Locale,
    pages: list[dict],
    allowed: set[str],
) -> tuple[list[dict], dict | None]:
    """Replay the current scope's own references. Never replay hidden content."""
    edits = _visible_edits(db, sid, allowed)
    by_id = {page["id"]: page for page in pages}
    revision = _revision(db, sid, pages, edits)
    for page in pages:
        page.pop("signature")
        page.update(manual=False, confirmed=False, revision=revision, changes=[])
    changed = set()
    latest = None
    for edit in edits:
        if edit["undone_at"] is not None:
            continue
        source, target, kind, stamp = (
            edit["source_id"],
            edit["target_id"],
            edit["kind"],
            edit["created_at"],
        )
        items = tuple(edit["items"])
        latest = {"id": edit["id"], "scope_id": sid, "kind": kind, "at": stamp, "revision": revision}
        destination = target or source
        # A user reference can outlive the first entry of an automatic page.
        # Use only user-authored titles or a neutral fallback in that case.
        if (
            kind in {"create", "split", "move", "merge", "include", "rename", "confirm"}
            and destination not in by_id
        ):
            by_id[destination] = {
                "id": destination,
                "scope_id": sid,
                "title": edit["title"] or localized(locale, "手动专题", "Curated topic"),
                "updated_at": stamp,
                "knowledge_ids": items if kind in {"rename", "confirm"} else (),
                "changes": [],
                "revision": revision,
                "manual": True,
                "confirmed": False,
            }
            changed.add(destination)
        if kind in {"exclude", "move", "merge", "split"} and source in by_id:
            removed = set(items)
            by_id[source]["knowledge_ids"] = tuple(
                kid for kid in by_id[source]["knowledge_ids"] if kid not in removed
            )
            changed.add(source)
        if kind in {"include", "create", "move", "merge", "split"} and destination in by_id:
            page = by_id[destination]
            page["knowledge_ids"] = tuple(dict.fromkeys((*items, *page["knowledge_ids"])))
            changed.add(destination)
        if kind == "rename" and source in by_id:
            by_id[source]["title"] = edit["title"]
        for key in (source, target):
            if key not in by_id:
                continue
            page = by_id[key]
            page["updated_at"] = max(page["updated_at"], stamp)
            page["manual"] = True
            page["confirmed"] = kind == "confirm" and set(items) == set(page["knowledge_ids"])
            page["changes"].append(
                {"kind": kind, "at": stamp, "count": len(items), "knowledge_id": items[0]}
            )
    result = []
    for key, page in by_id.items():
        if not page["knowledge_ids"]:
            continue
        if key in changed:
            page.pop("summary", None)
        if page["manual"]:
            history = [*reversed(page["changes"]), *_version_changes(db, page)]
            page["changes"] = sorted(history, key=lambda r: -r["at"])[:5]
            if page["changes"]:
                page["updated_at"] = max(page["updated_at"], page["changes"][0]["at"])
        result.append(page)
    return result, latest


def _materialize(
    db: Connection, catalog: _Catalog, locale: Locale, pages: list[dict], updates: SourceUpdates
) -> None:
    if not pages:
        return
    for page in pages:
        _assemble(page, db, locale, catalog.facts, edited="summary" not in page)
        if not page["manual"]:
            page["changes"] = _version_changes(db, page)
    # Eligibility is live. A topic can be unchanged when a practice preference,
    # evidence revision or authorization changes elsewhere in the transaction.
    displayed = {entry["id"] for page in pages for entry in page["entries"]}
    waiting = updates.entries(displayed)
    eligible = {
        kid
        for (kid,) in db.execute(
            """SELECT knowledge_id FROM active_versions WHERE scope_id=? AND eligible
               AND knowledge_id IN (SELECT value FROM json_each(?))""",
            (catalog.sid, encode(sorted(displayed))),
        )
    }
    eligible.difference_update(waiting)
    for page in pages:
        for entry in page["entries"]:
            entry["pending_update"] = entry["id"] in waiting
        page["practice_ids"] = [e["id"] for e in page["entries"] if e["id"] in eligible]
