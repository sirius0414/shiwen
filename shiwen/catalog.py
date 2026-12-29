"""Permission-scoped browser queries. Never put search text in URLs or logs."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Literal

from pydantic import Field

from . import answer_check, devices, learning, practice_upgrade, projection, retrieval
from . import matches as history
from .contracts import Identifier, Input, Locale, Source
from .db import Problem, day, digest, encode, midnight, one, prefs, rows, uid, val
from .pending import RULE_JOB, SourceUpdates
from .privacy import public_location, redact, safe_for_model


class Filter(Input):
    scope_id: Identifier | None = None
    source: Source | None = None
    day: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    domain: str | None = Field(default=None, max_length=120)
    query: str = Field(default="", max_length=512)
    offset: int = Field(default=0, ge=0, le=10_000_000)
    limit: int = Field(default=50, ge=1, le=100)
    topic_id: Identifier | None = None
    status: str | None = Field(default=None, max_length=40)
    semantic: bool = False
    expected_revision: int | None = Field(default=None, ge=0)


QUESTION = f"""SELECT m.id,m.scope_id,s.kind AS source,m.thread_id,m.external_id AS message_id,
    m.title,r.text,m.sent_at,m.precision,m.day,m.received_at,m.archived,m.kind,m.domain,m.scene,
    json_type(m.manual,'$.domain') IS NOT NULL AS manual_domain,
    json_type(m.manual,'$.scene') IS NOT NULL AS manual_scene,
    r.complete,m.status,m.branch,m.turn_id,r.revision,
    CASE WHEN m.dirty THEN 1 WHEN m.status='queued' THEN {RULE_JOB} ELSE 0 END AS pending_update
    FROM visible_messages m JOIN revisions r ON m.head=r.id JOIN scopes s ON m.scope_id=s.id"""
_KNOWLEDGE_SOURCE = """FROM active_versions av JOIN versions v ON v.id=av.version_id"""
KNOWLEDGE = (
    """SELECT av.knowledge_id AS id,av.scope_id,av.question,av.domain,av.scene,av.status,
    av.answer,av.conditions,av.exceptions,v.reason,v.scope,av.first_at,av.last_at,av.ask_count,
    av.eligible,k.preference,av.version_id,k.note,v.created_at,v.manual """
    + _KNOWLEDGE_SOURCE
    + """
    JOIN knowledge k ON k.id=av.knowledge_id"""
)
# A day query starts from the current day's messages. A single-question
# query starts from the two link indexes. Never join both timelines first.
_MATCH = """SELECT t.id,t.current_id,t.previous_id,
    CASE WHEN t.decision='wrong' THEN 'needs_review'
         WHEN (ra.revision>1 AND ra.received_at>t.decided_at)
           OR (rb.revision>1 AND rb.received_at>t.decided_at) THEN 'needs_review'
         WHEN t.decision='scenario' THEN 'different_context'
         WHEN t.decision='deeper' THEN 'deeper' ELSE t.relation END AS relation,
    CASE WHEN t.decision='wrong' THEN 'unknown'
         WHEN (ra.revision>1 AND ra.received_at>t.decided_at)
           OR (rb.revision>1 AND rb.received_at>t.decided_at) THEN 'needs_review'
         WHEN t.decision='scenario' THEN 'new_context'
         WHEN t.decision IS NULL OR t.decision='mute' THEN t.reason
         ELSE t.decision END AS reason,t.decision,
    a.sent_at,a.precision,b.sent_at AS previous_at,b.precision AS previous_precision,
    s.kind AS source,s.kind AS previous_source,
    ra.text AS question,rb.text AS previous_question
    FROM matches t {join} visible_messages a ON a.id=t.current_id
    CROSS JOIN visible_messages b ON b.id=t.previous_id AND a.scope_id=b.scope_id
         AND a.role='user' AND b.role='user' AND a.kind='question' AND b.kind='question'
         AND NOT a.dirty AND NOT b.dirty AND a.day IS NOT NULL AND b.day IS NOT NULL
         AND a.precision IN ('turn','message') AND b.precision IN ('turn','message')
         AND a.sent_at>b.sent_at AND (a.thread_id<>b.thread_id OR
             (a.external_id<>b.external_id AND (a.turn_id='' OR a.turn_id<>b.turn_id)))
    CROSS JOIN scopes s ON a.scope_id=s.id AND b.sent_at>=s.first_at
    CROSS JOIN revisions ra ON ra.id=a.head AND ra.message_id=a.id AND ra.complete
    CROSS JOIN revisions rb ON rb.id=b.head AND rb.message_id=b.id AND rb.complete
    CROSS JOIN search_documents da ON da.scope_id=a.scope_id AND da.doc_id=a.id
         AND da.doc_type='message' AND NOT da.blocked AND da.text=ra.text
    CROSS JOIN search_documents db ON db.scope_id=b.scope_id AND db.doc_id=b.id
         AND db.doc_type='message' AND NOT db.blocked AND db.text=rb.text
         AND (t.decision IS NOT NULL OR instr(','||t.reason||',',',semantic,')=0 OR
             (s.allow_model AND NOT s.paused AND EXISTS (
                SELECT 1 FROM search_vectors va JOIN search_vectors vb
                  ON va.model=vb.model AND va.dimensions=vb.dimensions
                WHERE va.document=da.row_id AND va.revision=da.revision
                  AND typeof(va.embedding)='blob' AND typeof(vb.embedding)='blob'
                  AND typeof(va.dimensions)='integer' AND length(va.embedding)=4*va.dimensions
                  AND length(vb.embedding)=4*vb.dimensions
                  AND vb.document=db.row_id AND vb.revision=db.revision)))"""
MATCH = _MATCH.format(join="JOIN")
_QUESTION_MATCHES = (
    _MATCH.format(join="CROSS JOIN")
    + """
    WHERE t.rowid IN (SELECT rowid FROM matches WHERE current_id=?
                      UNION ALL SELECT rowid FROM matches WHERE previous_id=?)
    ORDER BY a.sent_at DESC,t.id"""
)
EVIDENCE = """SELECT r.id,r.revision,m.branch,m.role,m.sent_at,m.day,m.precision,m.thread_id,m.external_id AS message_id,
    s.kind AS source,r.complete,r.text,0 AS start,length(r.text) AS end,
    r.id=m.head AND EXISTS (SELECT 1 FROM current_parent_edges x WHERE x.child_id=m.id) AS live_reply
    FROM revisions r
    JOIN visible_messages m ON r.message_id=m.id JOIN scopes s ON s.id=m.scope_id"""


def _public_origins(row: dict) -> dict:
    for key in ("thread_id", "message_id", "turn_id", "branch"):
        if row.get(key):
            row[key] = public_location(row[key])
    return row


def _populate_questions(db: Connection, items: list[dict], updates: SourceUpdates) -> set[str]:
    """Attach authorized knowledge references, returning their live update IDs for the parts view."""
    if not items:
        return set()
    selected = {item["id"]: item for item in items}
    for item in items:
        for flag in ("archived", "manual_domain", "manual_scene", "complete", "pending_update"):
            item[flag] = bool(item.get(flag))
        item["knowledge_ids"] = []
        _public_origins(item)
    for mid, kid in db.execute(
        """SELECT DISTINCT p.message_id,p.knowledge_id FROM json_each(?) ids
           CROSS JOIN visible_messages m ON m.id=ids.value
           CROSS JOIN parts p ON p.message_id=m.id
           CROSS JOIN active_versions a ON a.knowledge_id=p.knowledge_id AND a.scope_id=m.scope_id
           ORDER BY p.message_id,p.knowledge_id""",
        (encode(list(selected)),),
    ):
        selected[mid]["knowledge_ids"].append(kid)
    waiting = updates.entries(kid for item in items for kid in item["knowledge_ids"])
    if waiting:
        for item in items:
            if not waiting.isdisjoint(item["knowledge_ids"]):
                item["pending_update"] = True
    return waiting


def _knowledge(item: dict, waiting: set[str]) -> dict:
    item["eligible"] = bool(item["eligible"])
    item["manual"] = bool(item["manual"])
    item["pending_update"] = item["id"] in waiting
    return item


def _topic_ids(db: Connection, data: Filter, at: int) -> list[str]:
    from . import wiki

    return wiki.members(db, data.topic_id, scope_id=data.scope_id) if data.topic_id else []


def vector_scopes(
    db: Connection, data: Filter, space: str, kind: str, *, topic_ids: list[str] | None = None
) -> list[str]:
    """Only search a currently granted index with vectors from the active model."""
    import json

    if not space:
        return []
    active = (
        """CROSS JOIN delivery_messages a ON a.scope_id=d.scope_id AND a.id=d.doc_id
            AND a.role='user' AND NOT a.dirty AND a.sent_at=d.occurred_at
            CROSS JOIN revisions r ON r.id=a.head AND r.message_id=a.id
              AND r.complete AND r.text=d.text"""
        if kind == "message"
        else """CROSS JOIN delivery_versions a ON a.scope_id=d.scope_id
            AND a.version_id=d.doc_id AND a.question=d.text AND a.answer=d.body
            CROSS JOIN knowledge k ON k.id=a.knowledge_id AND k.active_id=a.version_id"""
    )
    clauses = ["s.enabled AND s.allow_model AND NOT s.paused"]
    params = []
    if data.scope_id:
        clauses.append("s.id=?")
        params.append(data.scope_id)
    if data.source:
        clauses.append("s.kind=?")
        params.append(data.source)
    facets = ["d.occurred_at>=s.first_at"]
    facet_args = []
    if data.topic_id:
        if kind != "version":
            return []
        # Topic membership includes manual adjustments. Re-read the owner's
        # effective directory when checking a model grant, not just the cache.
        members = topic_ids if topic_ids is not None else _topic_ids(db, data, 0)
        if not members:
            return []
        facets.append("a.knowledge_id IN (SELECT value FROM json_each(?))")
        facet_args.append(json.dumps(members))
    for column, value in (
        ("a.day", data.day if kind == "message" else None),
        ("a.domain", data.domain),
        ("a.status", data.status),
    ):
        if value:
            facets.append(f"{column}=?")
            facet_args.append(value)
    return [
        r[0]
        for r in db.execute(
            f"""
        SELECT s.id FROM scopes s WHERE {" AND ".join(clauses)} AND EXISTS (
            SELECT 1 FROM search_documents d JOIN search_vectors v
              ON v.document=d.row_id AND v.revision=d.revision
              AND typeof(v.embedding)='blob' AND typeof(v.dimensions)='integer'
              AND length(v.embedding)=4*v.dimensions
              {active} WHERE d.scope_id=s.id AND d.doc_type=? AND NOT d.blocked AND v.model=?
                         AND {" AND ".join(facets)}
        )""",
            (*params, kind, space, *facet_args),
        )
    ]


def semantic_query(env, data: Filter, authorize) -> tuple:
    if not data.semantic or not data.query.strip():
        return None, None, "off"
    from .gateway import GatewayError

    if data.expected_revision is None or not safe_for_model(data.query):
        raise Problem("unsafe_input")
    if data.expected_revision != env.gateway.revision():
        raise Problem("stale_config", 409)
    try:
        space = env.gateway.embedding_space()
        if not space or not authorize(space):
            return None, None, "unavailable"
        response = env.gateway.embed(
            task_id=uid(),
            texts=[data.query],
            query=True,
            background=False,
            authorize=lambda: authorize(space),
            expected_revision=data.expected_revision,
        )
        return response[0], space, "active"
    except GatewayError:
        return None, None, "unavailable"


def _finish_page(db: Connection, items: list[dict], question: bool, scope_id: str | None) -> None:
    if items:
        # Only identify the sources of rows already authorized for this page.
        # Never send workspace, account or project identifiers as display labels.
        labels = {
            sid: (source, redact(label))
            for sid, source, label in db.execute(
                """SELECT id,kind,label FROM scopes WHERE enabled
                   AND id IN (SELECT value FROM json_each(?))""",
                (encode(sorted({item["scope_id"] for item in items})),),
            )
        }
        for item in items:
            item["source"], item["scope_label"] = labels[item["scope_id"]]
        updates = SourceUpdates(db, scope_id)
        if question:
            _populate_questions(db, items, updates)
        else:
            waiting = updates.entries(item["id"] for item in items)
            for item in items:
                _knowledge(item, waiting)


def current_page(db: Connection, kind: Literal["message", "version"], ids: list[str]) -> list[dict]:
    """Re-read just the selected records. No ranking, search query or model request."""
    question = kind == "message"
    query = (
        QUESTION + " WHERE m.role='user' AND m.id IN (SELECT value FROM json_each(?))"
        if question
        else KNOWLEDGE + " WHERE av.knowledge_id IN (SELECT value FROM json_each(?))"
    )
    selected = {item["id"]: item for item in rows(db, query, (encode(ids),))}
    if len(selected) != len(ids):
        return []
    items = [selected[key] for key in ids]
    _finish_page(db, items, question, None)
    return items


def browse(
    db: Connection,
    data: Filter,
    kind: Literal["message", "version"],
    semantic=(None, None, "off"),
    *,
    at: int = 0,
) -> dict:
    import json

    question = kind == "message"
    query = QUESTION if question else KNOWLEDGE
    key = "m.id" if question else "av.version_id"
    field = "id" if question else "version_id"
    table = "m" if question else "av"
    vector, model, mode = semantic
    topic_ids = _topic_ids(db, data, at) if not question and data.topic_id else None
    allowed_vectors = None
    if mode == "active":
        allowed_vectors = vector_scopes(db, data, model, kind, topic_ids=topic_ids)
        if not allowed_vectors:
            vector, model, mode = None, None, "unavailable"
    clauses = ["m.role='user'" if question else "1"]
    args = []
    for column, value in (
        (f"{table}.scope_id", data.scope_id),
        (f"{table}.domain", data.domain),
        (f"{table}.status", data.status),
        ("s.kind" if question else "av.source", data.source),
        ("m.day", data.day if question else None),
    ):
        if value:
            clauses.append(f"{column}=?")
            args.append(value)
    if not question and data.topic_id:
        if not topic_ids:
            return {"items": [], "total": 0, "semantic": mode, "limited": False}
        clauses.append("av.knowledge_id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(topic_ids))

    statement = query + " WHERE " + " AND ".join(clauses)
    limited = False
    if data.query.strip():
        scopes = projection.available_scopes(db, data.scope_id)
        if data.source:
            permitted = {r[0] for r in db.execute("SELECT id FROM scopes WHERE kind=?", (data.source,))}
            scopes = [sid for sid in scopes if sid in permitted]

        # Scope and source already constrain the index directly. Narrow other
        # facets before ranking so unrelated records cannot crowd out a match.
        include = None
        if data.domain or data.status or (data.day if question else data.topic_id):
            include = (r[0] for r in db.execute(f"SELECT {field} FROM ({statement})", args))
        # Use the same candidate window for every page. The extra hit tells
        # the reader when the displayed count is a lower bound.
        cap = 1000
        hits = retrieval.search(
            db,
            data.query,
            scope_ids=scopes,
            doc_types=[kind],
            include_ids=include,
            limit=cap + 1,
            query_vector=vector,
            vector_scope_ids=allowed_vectors,
            vector_selection=history.delivery_selection(db, allowed_vectors, kind)
            if allowed_vectors
            else None,
            model=model,
        )
        if not hits:
            return {"items": [], "total": 0, "semantic": mode, "limited": False}
        restricted = statement + f" AND {key} IN (SELECT value FROM json_each(?))"
        title = "text" if question else "question"
        body = "" if question else " AND d.body=found.answer"
        # Recheck identity and the current title before exposing any
        # comparison. Never infer authorization from a hit or a model score.
        authorized = {
            (row[0], row[1])
            for row in db.execute(
                f"""SELECT found.{field},found.scope_id FROM ({restricted}) found
                CROSS JOIN search_documents d ON d.scope_id=found.scope_id
                AND d.doc_type=? AND d.doc_id=found.{field} AND d.text=found.{title}{body}""",
                (*args, json.dumps([h.doc_id for h in hits]), kind),
            )
        }
        ranked = {h.doc_id: h for h in hits if (h.doc_id, h.scope_id) in authorized}
        ordered = list(ranked)
        limited = len(ordered) > cap
        total = min(cap, len(ordered))
        page = ordered[data.offset : min(total, data.offset + data.limit)]
        rank = {doc_id: i for i, doc_id in enumerate(page)}
        result = rows(db, restricted, (*args, json.dumps(page))) if page else []
        result.sort(key=lambda item: rank[item[field]])
        for item in result:
            hit = ranked[item[field]]
            relation = hit.relation
            if relation == "same" and data.query.strip() != item[title].strip():
                relation = "related"
            item["search_match"] = {
                "relation": relation,
                "differences": [name for name in hit.differences if name != "blocked"],
            }
    elif question:
        total = val(db, f"SELECT count(*) FROM ({statement})", args)
        result = rows(
            db,
            statement + " ORDER BY m.sent_at DESC,m.received_at DESC,m.id LIMIT ? OFFSET ?",
            (*args, data.limit, data.offset),
        )
    else:
        # Authorizing every cited source is the main cost on a large library.
        # Count and sort one narrow snapshot. Only read answers and timelines
        # for the selected page, even when the requested offset is now empty.
        # Row numbers are internal to this transaction. Both sort keys are
        # integers so no note text or public ID enters the in-memory table.
        selection = db.execute(
            f"""WITH permitted AS MATERIALIZED (
                    SELECT v.created_at,v.rowid AS seq {_KNOWLEDGE_SOURCE}
                    WHERE {" AND ".join(clauses)}
                ), page AS (
                    SELECT seq FROM permitted ORDER BY created_at DESC,seq DESC LIMIT ? OFFSET ?
                )
                SELECT total,seq FROM (SELECT count(*) AS total FROM permitted)
                LEFT JOIN page ON 1""",
            (*args, data.limit, data.offset),
        ).fetchall()
        total = selection[0][0]
        selected = [seq for _, seq in selection if seq is not None]
        result = (
            rows(
                db,
                KNOWLEDGE
                + """ WHERE v.rowid IN (SELECT value FROM json_each(?))
                ORDER BY v.created_at DESC,v.rowid DESC""",
                (encode(selected),),
            )
            if selected
            else []
        )
    _finish_page(db, result, question, data.scope_id)
    return {
        "items": result,
        "total": total,
        "semantic": mode,
        "limited": limited,
    }


def edit_revision(db: Connection, mid: str) -> str:
    """Compare the visible source and split within the edit transaction."""
    source = db.execute(
        """SELECT m.id,m.head,m.generation,m.kind,m.domain,m.scene,m.manual,m.dirty,s.revision
           FROM visible_messages m JOIN scopes s ON s.id=m.scope_id
           WHERE m.id=? AND m.role='user'""",
        (mid,),
    ).fetchone()
    if not source:
        raise Problem("not_found", 404)
    parts = db.execute(
        """SELECT p.id,p.version_id,p.question,p.knowledge_id,k.active_id
           FROM parts p LEFT JOIN knowledge k ON k.id=p.knowledge_id AND k.scope_id=(
               SELECT scope_id FROM messages WHERE id=p.message_id
           ) WHERE p.message_id=? ORDER BY p.rowid""",
        (mid,),
    )
    return digest("question-edit-v1", tuple(source), [tuple(row) for row in parts])


def question(db: Connection, mid: str, *, detail: bool = True) -> dict:
    raw = one(db, QUESTION + " WHERE m.id=? AND m.role='user'", (mid,), required=True)
    item = dict(raw)
    waiting = _populate_questions(db, [item], SourceUpdates(db, raw["scope_id"]))
    if not detail:
        return item
    replies = rows(
        db,
        EVIDENCE
        + """ WHERE m.scope_id=? AND m.thread_id=? AND m.parent_id=? AND m.branch=?
        AND m.role IN ('assistant','tool') ORDER BY m.sent_at,r.revision""",
        (raw["scope_id"], raw["thread_id"], raw["message_id"], raw["branch"]),
    )
    answers, other_answers = [], []
    for entry in replies:
        (answers if entry.pop("live_reply") else other_answers).append(entry)
        _public_origins(entry)
        entry["complete"] = bool(entry["complete"])
    origins = rows(
        db,
        """WITH sources AS (
            SELECT id FROM permitted_messages WHERE id=?
            UNION ALL
            SELECT m.id FROM messages base CROSS JOIN permitted_messages m
                ON m.mirror_key=base.mirror_key AND m.id<>base.id
            WHERE base.id=? AND base.mirror_key IS NOT NULL)
        SELECT o.device_label,MIN(o.seen_at) AS seen_at FROM sources
        CROSS JOIN revisions r ON r.message_id=sources.id
        CROSS JOIN observations o ON o.revision_id=r.id
        GROUP BY o.device_id ORDER BY seen_at,o.device_id""",
        (mid, mid),
    )
    parts = rows(
        db,
        """SELECT p.id,p.question,v.knowledge_id,v.scope FROM parts p
           JOIN visible_messages m ON m.id=p.message_id
           LEFT JOIN active_versions v ON v.knowledge_id=p.knowledge_id AND v.scope_id=m.scope_id
           WHERE p.message_id=? ORDER BY p.rowid""",
        (mid,),
    )
    for part in parts:
        part["pending_update"] = part["knowledge_id"] in waiting
    matches = history.enrich(db, rows(db, _QUESTION_MATCHES, (mid, mid)))
    return {
        **item,
        "edit_revision": edit_revision(db, mid),
        "answers": answers,
        "other_answers": other_answers,
        "origins": origins,
        "parts": parts,
        "matches": matches,
    }


def knowledge(
    db: Connection, kid: str, at: int, *, detail: bool = True, locale: Locale | None = None
) -> dict:
    from . import wiki

    raw = one(db, KNOWLEDGE + " WHERE k.id=?", (kid,), required=True)
    updates = SourceUpdates(db, raw["scope_id"])
    item = _knowledge(raw, updates.entries((kid,)))
    if not detail:
        return item
    versions = rows(
        db,
        """SELECT v.id,v.question,v.answer,v.conditions,v.exceptions,v.reason,v.scope,v.status,
                  v.created_at,v.manual,v.supersedes
           FROM versions v JOIN visible_versions vv ON v.id=vv.version_id
           WHERE v.knowledge_id=? ORDER BY v.created_at DESC,v.rowid DESC""",
        (kid,),
    )
    by_version = {v["id"]: v for v in versions}
    for version in versions:
        version.update(manual=bool(version["manual"]), historical=False, evidence=[])
    # Read quoted spans in one pass. Never expose an excluded version's remaining evidence.
    evidence = db.execute(
        """SELECT e.version_id,r.id,r.revision,m.branch,m.role,m.sent_at,m.day,m.precision,m.thread_id,
                  m.external_id AS message_id,s.kind AS source,r.complete,
                  (r.id<>m.head OR (m.role='assistant' AND NOT EXISTS (
                      SELECT 1 FROM current_parent_edges x WHERE x.child_id=m.id
                  ))) AS historical,
                  substr(r.text,e.start+1,e.end-e.start) AS text,e.start,e.end,e.usage
           FROM evidence e JOIN revisions r ON r.id=e.revision_id
           JOIN visible_messages m ON m.id=r.message_id JOIN scopes s ON s.id=m.scope_id
           WHERE e.version_id IN (SELECT version_id FROM visible_versions WHERE knowledge_id=?)
           ORDER BY m.sent_at,e.start,e.end,e.usage""",
        (kid,),
    )
    for row in evidence:
        quote = _public_origins(dict(row))
        quote["complete"] = bool(quote["complete"])
        version = by_version[quote.pop("version_id")]
        if quote.pop("historical"):
            version["historical"] = True
        version["evidence"].append(quote)

    questions = rows(
        db,
        f"""SELECT q.* FROM (SELECT DISTINCT message_id FROM parts WHERE knowledge_id=?) p
            CROSS JOIN ({QUESTION} WHERE m.role='user') q ON q.id=p.message_id
            WHERE q.scope_id=? AND q.kind='question'
            ORDER BY q.sent_at DESC,q.id""",
        (kid, item["scope_id"]),
    )
    _populate_questions(db, questions, updates)
    relations = wiki.relations(
        db, at, locale or prefs(db).locale, scope_id=item["scope_id"], knowledge_id=kid
    )
    current = by_version[item["version_id"]]
    caution = None
    if (
        current["answer"]
        and not current["historical"]
        and not item["pending_update"]
        and all(quote["complete"] for quote in current["evidence"])
        and (
            not item["eligible"]
            and val(db, "SELECT 1 FROM practice_holds WHERE version_id=?", (current["id"],))
            or not current["manual"]
            and (
                current["status"] == "review"
                or current["status"] == "pending"
                and not item["eligible"]
                and not val(db, "SELECT reviewable FROM versions WHERE id=?", (current["id"],))
            )
        )
    ):
        from . import prompt_context
        from .knowledge.policy import answer_caution

        if prompt_context.missing(db, current["id"]):
            caution = "missing_setup"
        elif not current["manual"] and current["status"] in {"pending", "review"}:
            caution = answer_caution(
                current["question"],
                current["answer"],
                conditions=current["conditions"].splitlines(),
                exceptions=current["exceptions"].splitlines(),
            )
            if not caution and current["conditions"] and prompt_context.hidden(db, current["id"]):
                caution = "hidden_setup"
    return {
        **item,
        "versions": versions,
        "questions": questions,
        "relations": relations,
        "answer_caution": caution,
        **answer_check.describe(db, item, current),
    }


def options(db: Connection) -> dict:
    return prefs(db).model_dump(
        include={
            "limit",
            "minutes",
            "focus",
            "focus_scene",
            "focus_start",
            "focus_stop",
            "confirmed_only",
            "locale",
        }
    )


def today(db: Connection, at: int, locale: Locale | None = None) -> dict:
    from . import wiki

    current = day(at)
    stop = midnight(current)
    yesterday = day(stop - 1)
    start = midnight(yesterday)
    preferences = options(db)
    reviews = learning.daily(db, at, **preferences)
    stats = learning.brief.counts(db, start, stop)
    safe = learning.brief.safe_to_show(db, at)
    highlights = []
    for row in db.execute(
        QUESTION
        + """ WHERE m.day=? AND m.role='user' AND m.kind='question' AND NOT m.dirty
                       ORDER BY m.sent_at DESC,m.received_at DESC,m.id LIMIT 16""",
        (yesterday,),
    ):
        if safe(row["text"], row["title"], source_ids=(row["id"], None)):
            highlights.append(dict(row))
            if len(highlights) == 8:
                break
    matches = rows(
        db,
        MATCH
        + """ WHERE a.day=? AND a.role='user' AND b.role='user'
                    AND a.kind='question' AND b.kind='question'
                    AND NOT a.dirty AND NOT b.dirty AND coalesce(t.decision,'') NOT IN ('wrong','mute')
                    ORDER BY a.sent_at DESC,t.id LIMIT 20""",
        (yesterday,),
    )
    pending = val(
        db,
        """SELECT count(*) FROM jobs j JOIN visible_messages m ON m.id=j.message_id
           WHERE j.generation=m.generation AND j.state IN ('queued','running','retry_wait','blocked','needs_review','failed')""",
    )
    gaps = wiki.gaps(db, at, locale or preferences["locale"], limit=10)
    if highlights:
        _populate_questions(db, highlights, SourceUpdates(db))
    return {
        "day": current,
        "yesterday": yesterday,
        "stats": stats,
        "coverage": devices.coverage(db, yesterday=yesterday, as_of=at),
        "reviews": reviews,
        "practice_checks": practice_upgrade.count(db),
        "highlights": highlights,
        "matches": history.enrich(
            db,
            [
                m
                for m in matches
                if safe(
                    m["question"],
                    m["previous_question"],
                    source_ids=(m["current_id"], m["previous_id"]),
                )
            ][:10],
        ),
        "gaps": [g for g in gaps if safe(g["title"], g["reason"], g["target"])][:5],
        "pending": pending,
    }
