"""Exact, scope-filtered cosine retrieval over revision-bound float32 vectors."""

from __future__ import annotations

import heapq
import math
import operator
import sqlite3
import struct
import sys
from collections.abc import Iterable, Sequence
from numbers import Real

from .index import FIELDS, _write, restrictions, unpack
from .selection import Selection
from .types import Document

_MAX_DIMENSIONS = 16384
# SQLite column affinity alone does not guarantee a float32 byte buffer.
_PAYLOAD = """typeof(v.embedding)='blob' AND typeof(v.dimensions)='integer'
              AND length(v.embedding)=4*v.dimensions"""


def _unit(values: Sequence[float]) -> tuple[float, ...]:
    if isinstance(values, (str, bytes, bytearray)) or not 1 <= len(values) <= _MAX_DIMENSIONS:
        raise ValueError("invalid vector dimensions")
    if any(isinstance(x, bool) or not isinstance(x, Real) for x in values):
        raise ValueError("invalid vector value")
    try:
        converted = tuple(float(x) for x in values)
    except OverflowError as exc:
        raise ValueError("invalid vector magnitude") from exc
    if not all(math.isfinite(x) for x in converted):
        raise ValueError("non-finite vector")
    norm = math.hypot(*converted)
    if norm == 0 or not math.isfinite(norm):
        raise ValueError("invalid vector norm")
    return tuple(x / norm for x in converted)


def _validate_space(model: str) -> None:
    if not isinstance(model, str) or not model.strip() or "\0" in model:
        raise ValueError("missing embedding space")


def put_vector(
    db: sqlite3.Connection,
    *,
    doc_id: str,
    doc_type: str,
    scope_id: str,
    revision: str | int,
    model: str,
    vector: Sequence[float],
) -> bool:
    """Use a space identifier that includes model, provider and output format."""
    _validate_space(model)
    values = _unit(vector)
    dimension = len(values)
    encoded = struct.pack(f"<{dimension}f", *values)
    with _write(db):
        row = db.execute(
            """SELECT row_id FROM search_documents
               WHERE doc_id=? AND doc_type=? AND scope_id=? AND revision=? AND blocked=0""",
            (doc_id, doc_type, scope_id, str(revision)),
        ).fetchone()
        if not row:
            return False
        other = db.execute(
            f"SELECT dimensions FROM search_vectors v WHERE model=? AND {_PAYLOAD} LIMIT 1",
            (model,),
        ).fetchone()
        if other and other[0] != dimension:
            raise ValueError("embedding space dimension mismatch")
        db.execute(
            """INSERT INTO search_vectors(document,model,revision,dimensions,embedding)
                      VALUES(?,?,?,?,?)
                      ON CONFLICT(document,model) DO UPDATE SET
                          revision=excluded.revision, dimensions=excluded.dimensions,
                          embedding=excluded.embedding""",
            (row[0], model, str(revision), dimension, encoded),
        )
    return True


def list_pending_vectors(
    db: sqlite3.Connection, *, scope_ids: Iterable[str], model: str, limit: int = 20
) -> list[Document]:
    """The caller must check model permission again immediately before releasing text."""
    _validate_space(model)
    where, args = restrictions(scope_ids)
    if limit <= 0:
        return []
    rows = db.execute(
        f"""SELECT {FIELDS} FROM search_documents d
            WHERE {where} AND d.blocked=0 AND NOT EXISTS (
                SELECT 1 FROM search_vectors v
                WHERE v.document=d.row_id AND v.model=? AND v.revision=d.revision AND {_PAYLOAD}
            ) ORDER BY d.row_id LIMIT ?""",
        (*args, model, limit),
    )
    return [unpack(row) for row in rows]


def clear_vectors(
    db: sqlite3.Connection, *, scope_id: str | None = None, model: str | None = None
) -> int:
    clauses = ["1"]
    args = []
    if scope_id is not None:
        clauses.append("document IN (SELECT row_id FROM search_documents WHERE scope_id=?)")
        args.append(scope_id)
    if model is not None:
        clauses.append("model=?")
        args.append(model)
    return db.execute("DELETE FROM search_vectors WHERE " + " AND ".join(clauses), args).rowcount


def nearest(
    db: sqlite3.Connection,
    where: str,
    args: list[str],
    vector: Sequence[float],
    model: str,
    maximum: int,
) -> dict[int, float]:
    """Read only allowed vectors. Keep memory bounded even for high dimensions."""
    try:
        _validate_space(model)
        query = _unit(vector)
    except (ValueError, TypeError, OverflowError):
        return {}
    dimensions = len(query)
    rows = db.execute(
        f"""SELECT d.row_id, v.embedding FROM search_vectors v
            JOIN search_documents d ON d.row_id=v.document
            WHERE {where} AND NOT d.blocked AND v.model=? AND v.dimensions=?
              AND v.revision=d.revision AND {_PAYLOAD}""",
        (*args, model, dimensions),
    )
    batch_size = min(1024, 512 * 1024 // dimensions)
    batch = rows.fetchmany(batch_size)
    if not batch:
        return {}
    try:
        import numpy as np
    except ImportError:
        np = None
    if np is not None:
        target = np.asarray(query, dtype="<f4")
    unpack_vector = struct.Struct(f"<{dimensions}f").unpack
    top: list[tuple[float, int]] = []
    while batch:
        if np is not None:
            matrix = np.frombuffer(b"".join(row[1] for row in batch), dtype="<f4")
            scores = np.einsum("ij,j->i", matrix.reshape(-1, dimensions), target)
        elif sys.version_info >= (3, 12) and sys.byteorder == "little":
            scores = (math.sumprod(memoryview(row[1]).cast("f"), query) for row in batch)
        else:
            scores = (sum(map(operator.mul, unpack_vector(row[1]), query)) for row in batch)
        for row, score in zip(batch, scores, strict=True):
            if not math.isfinite(score) or score <= 0:
                continue
            item = (min(1.0, float(score)), -row[0])
            if len(top) < maximum:
                heapq.heappush(top, item)
            elif top[0] < item:
                heapq.heapreplace(top, item)
        batch = rows.fetchmany(batch_size)
    return {-negative_id: score for score, negative_id in sorted(top, reverse=True)}


def neighbors(
    db: sqlite3.Connection,
    *,
    scope_id: str,
    doc_id: str,
    doc_type: str,
    model: str | None = None,
    limit: int = 12,
    selection: Selection | None = None,
) -> list[tuple[str, float]]:
    """Find neighbors of an existing document without sending its text anywhere.

    A caller that has not specified a space may only reuse an unambiguous one.
    Do not compare vectors from different revisions, models or scopes.
    """
    if limit <= 0 or model == "" or (selection and scope_id not in dict(selection.starts)):
        return []
    params = [scope_id, doc_type, doc_id]
    condition = ""
    if model is not None:
        condition = " AND v.model=?"
        params.append(model)
    if selection:
        bounds, params = selection.narrow("1", params)
        condition += f" AND {bounds} AND {selection.exists()}"
    source = db.execute(
        f"""
        SELECT v.model,v.dimensions,v.embedding FROM search_documents d
        JOIN search_vectors v ON d.row_id=v.document AND d.revision=v.revision
        WHERE d.scope_id=? AND d.doc_type=? AND d.doc_id=? AND NOT d.blocked
            AND {_PAYLOAD}"""
        + condition
        + " LIMIT 2",
        params,
    ).fetchall()
    if len(source) != 1:
        return []
    space, dimensions, raw = source[0]
    if not 1 <= dimensions <= _MAX_DIMENSIONS or len(raw) != 4 * dimensions:
        return []
    query = struct.unpack(f"<{dimensions}f", raw)
    where, args = restrictions([scope_id], [doc_type], [doc_id])
    if selection:
        where, args = selection.narrow(where, args)
    scores = nearest(db, where, args, query, space, limit)
    if selection and scores:
        allowed = selection.checked(db, scores)
        scores = {key: score for key, score in scores.items() if key in allowed}
    if not scores:
        return []
    keys = dict(
        db.execute(
            "SELECT row_id,doc_id FROM search_documents WHERE row_id IN ("
            + ",".join("?" for _ in scores)
            + ")",
            tuple(scores),
        )
    )
    return [(keys[key], score) for key, score in scores.items() if key in keys]
