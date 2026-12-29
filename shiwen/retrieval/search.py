"""Scope-first hybrid retrieval. Search has no learning, logging or notification effects."""

from __future__ import annotations

import heapq
import json
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from time import monotonic

from .index import FIELDS, fts_available, restrictions, unpack
from .policy import classify, intent
from .selection import Selection
from .terms import (
    Features,
    features,
    inflected_matches,
    needs_substring_scan,
    query_tokens,
    scope_token,
    window,
)
from .types import Document, Hit
from .vectors import nearest


class InvalidProjection(sqlite3.DatabaseError):
    """An indexed candidate cannot be trusted until it has been rebuilt."""


def _matches(
    db: sqlite3.Connection,
    query: Features,
    scopes: tuple[str, ...],
    where: str,
    args: list[str],
    maximum: int,
) -> Iterator[int]:
    # Do not let a ubiquitous term crowd out a known exact title.
    exact = db.execute(
        f"""SELECT d.row_id FROM search_documents d INDEXED BY search_by_title
            WHERE {where} AND d.folded_title=?
            ORDER BY d.occurred_at DESC, d.row_id DESC LIMIT ?""",
        (*args, query.value, maximum),
    )
    yield from (row[0] for row in exact)
    tokens = query_tokens(query)
    found = False
    if tokens:
        allowed = " OR ".join(scope_token(key) for key in scopes)
        match = f"allowed:({allowed}) AND ({' OR '.join(tokens)})"
        rows = db.execute(
            f"""SELECT d.row_id FROM search_terms CROSS JOIN search_documents d
                    ON d.row_id=search_terms.rowid
                WHERE {where} AND search_terms MATCH ?
                ORDER BY bm25(search_terms,0,5,4,1), d.occurred_at DESC, d.row_id DESC LIMIT ?""",
            (*args, match, maximum),
        )
        for row in rows:
            found = True
            yield row[0]
    # One Han character and fragments of technical identifiers can fall between tokens.
    if len(query.value) == 1 or (not found and needs_substring_scan(query)):
        rows = db.execute(
            f"""SELECT d.row_id FROM search_documents d
                WHERE {where} AND (
                    instr(lower(d.text),?) OR instr(lower(d.body),?) OR
                    instr(lower(d.aliases),?) OR instr(lower(d.conditions),?)
                ) ORDER BY d.occurred_at DESC,d.row_id DESC LIMIT ?""",
            (*args, query.value, query.value, query.value, query.value, maximum),
        )
        yield from (row[0] for row in rows)


def _documents(
    db: sqlite3.Connection, ids: set[int] | None, where: str, args: list[str]
) -> Iterator[tuple[int, Document]]:
    sql = f"SELECT d.row_id,{FIELDS} FROM search_documents d WHERE {where}"
    params: list[object] = list(args)
    if ids is not None:
        if not ids:
            return
        if len(ids) > 256:
            sql += " AND d.row_id IN (SELECT value FROM json_each(?))"
            params.append(json.dumps(sorted(ids)))
        else:
            sql += " AND d.row_id IN (" + ",".join("?" for _ in ids) + ")"
            params.extend(sorted(ids))
    for row in db.execute(sql, params):
        try:
            doc = unpack(row[1:])
        except (TypeError, ValueError, RecursionError) as error:
            # Silently discarding a corrupt runner-up could make a close tie
            # look unambiguous and allow unintended answer reuse.
            raise InvalidProjection("invalid search projection") from error
        yield row[0], doc


def _dice(a: frozenset, b: frozenset) -> float:
    return 2 * len(a & b) / (len(a) + len(b)) if a and b else 0.0


def _lexical(query: Features, target: Features) -> float:
    if not target.value:
        return 0.0
    if query.value == target.value:
        return 1.0
    word_score = _dice(query.words, target.words)
    if word_score < 1 and query.words and target.words:
        similar = inflected_matches(query.words, target.words)
        word_score += 1.5 * similar / (len(query.words) + len(target.words))
    concepts = _dice(query.concepts, target.concepts)
    score = 0.68 * word_score + 0.32 * concepts
    if query.value in target.value:
        score = max(score, 0.80 + 0.12 * word_score)
    return score


@dataclass(frozen=True, slots=True)
class _Ranked:
    key: tuple
    hit: Hit


def _rank(query: Features, reason: str, row_id: int, doc: Document, cosine: float) -> _Ranked | None:
    titles = [window(doc.text, query), *(window(a, query) for a in doc.aliases)]
    detail = window(doc.conditions + " " + doc.body, query)
    lexical = max(*(_lexical(query, t) for t in titles), 0.75 * _lexical(query, detail))
    if lexical <= 0 and cosine <= 0:
        return None
    # Monotone fusion keeps exact matches first and enables vector-only candidates.
    score = lexical + 0.75 * cosine * (1 - lexical)
    word_similarity = max(_dice(query.words, t.words) for t in titles)
    if len(doc.text) > 4096 or len(doc.conditions) > 4096:
        # An excerpt cannot establish that an entire question has the same intent.
        relation, diff, notify, reuse = "needs_review", ("conditions",), False, False
    else:
        relation, diff, notify, reuse = classify(query, doc, reason, word_similarity)
    overlap = query.words.intersection(detail.words.union(*(t.words for t in titles)))
    hit = Hit(
        doc.doc_id,
        doc.doc_type,
        doc.scope_id,
        round(score, 6),
        relation,
        reason,
        diff,
        notify,
        reuse,
        tuple(sorted(overlap)[:12]),
    )
    key = (score, not doc.blocked, reuse, doc.verified, doc.occurred_at or 0, row_id)
    return _Ranked(key, hit)


def search(
    db: sqlite3.Connection,
    query: str,
    *,
    scope_ids: Iterable[str],
    doc_types: Iterable[str] | None = None,
    limit: int = 10,
    exclude_ids: Iterable[str] = (),
    include_ids: Iterable[str] | None = None,
    query_vector: Sequence[float] | None = None,
    vector_scope_ids: Iterable[str] | None = None,
    selection: Selection | None = None,
    vector_selection: Selection | None = None,
    model: str | None = None,
    deadline: float | None = None,
) -> list[Hit]:
    """Return display references only. Recheck current grants before dereferencing a hit."""
    if isinstance(scope_ids, (str, bytes)):
        raise TypeError("scope_ids must be a collection")
    scopes = tuple(dict.fromkeys(scope_ids))
    where, args = restrictions(scopes, doc_types, exclude_ids, include_ids)
    if selection:
        where, args = selection.narrow(where, args)
    if where == "0" or limit <= 0:
        return []
    q = features(query)
    if not q.value:
        return []
    maximum = max(96, min(400, 4 * limit), limit)
    vector_where, vector_args = where, args
    if vector_selection:
        vector_where, vector_args = vector_selection.narrow(vector_where, vector_args)
    if vector_scope_ids is not None:
        if isinstance(vector_scope_ids, (str, bytes)):
            raise TypeError("vector_scope_ids must be a collection")
        permitted = tuple(set(scopes).intersection(vector_scope_ids))
        vector_where += " AND d.scope_id IN (SELECT value FROM json_each(?))"
        vector_args = [*vector_args, json.dumps(permitted)]
    semantic = (
        nearest(db, vector_where, vector_args, query_vector, model, maximum)
        if query_vector is not None and model
        else {}
    )
    if semantic and vector_selection:
        permitted_rows = vector_selection.checked(db, semantic)
        semantic = {row: score for row, score in semantic.items() if row in permitted_rows}
    candidates = None
    if fts_available(db):
        candidates = set(_matches(db, q, scopes, where, args, maximum))
        candidates.update(semantic)
        if selection:
            candidates = selection.checked(db, candidates)
    elif selection:
        where += " AND " + selection.exists()
    reason = intent(q.value)

    def ranked() -> Iterator[_Ranked]:
        for row_id, doc in _documents(db, candidates, where, args):
            if deadline is not None and monotonic() >= deadline:
                raise TimeoutError
            result = _rank(q, reason, row_id, doc, semantic.get(row_id, 0.0))
            if result is not None:
                yield result

    # Inspect even the runner-up when the caller only asks for one suggestion.
    best = heapq.nlargest(max(limit, 2), ranked(), key=lambda x: x.key)
    ambiguous = len(best) > 1 and best[0].hit.score - best[1].hit.score < 0.04
    return [
        item.hit if i == 0 and not ambiguous else replace(item.hit, notify=False, reuse_answer=False)
        for i, item in enumerate(best[:limit])
    ]
