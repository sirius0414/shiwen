"""SQLite-backed lexical and optional semantic retrieval."""

from .index import (
    delete,
    delete_rows,
    delete_scope,
    fts_available,
    init_schema,
    rebuild,
    refresh_rows,
    upsert,
)
from .search import InvalidProjection, search
from .selection import Selection
from .types import Document, Hit
from .vectors import clear_vectors, list_pending_vectors, neighbors, put_vector

__all__ = [
    "Document",
    "Hit",
    "InvalidProjection",
    "Selection",
    "clear_vectors",
    "delete",
    "delete_rows",
    "delete_scope",
    "fts_available",
    "init_schema",
    "list_pending_vectors",
    "neighbors",
    "put_vector",
    "rebuild",
    "refresh_rows",
    "search",
    "upsert",
]
