"""A caller's current grant, checked before ranking and against each surviving source."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Selection:
    """Use an application-owned view with a scope_id and a document key.

    No repository schema is required for callers that only use the index.
    The view and column are internal identifiers, never a request parameter.
    """

    view: str
    key: str
    starts: tuple[tuple[str, int], ...]

    def __post_init__(self):
        for value in (self.view, self.key):
            if not value.isascii() or not value.isidentifier():
                raise ValueError("invalid selection identifier")
        if any(not scope or type(start) is not int for scope, start in self.starts):
            raise ValueError("invalid grant window")

    def narrow(self, where: str, args: list) -> tuple[str, list]:
        """Skip unknown and expired timestamps before even decoding a vector."""
        if not self.starts or where == "0":
            return "0", []
        if len(self.starts) == 1:
            scope, start = self.starts[0]
            return where + " AND d.scope_id=? AND d.occurred_at>=?", [*args, scope, start]
        return (
            where
            + """ AND d.occurred_at>=(SELECT CAST(value AS INTEGER) FROM json_each(?)
                    WHERE key=d.scope_id)""",
            [*args, json.dumps(dict(self.starts))],
        )

    def exists(self) -> str:
        return f"""EXISTS (SELECT 1 FROM "{self.view}" permitted
                     WHERE permitted.scope_id=d.scope_id AND permitted."{self.key}"=d.doc_id)"""

    def checked(self, db: sqlite3.Connection, candidates: Iterable[int]) -> set[int]:
        """Full evidence joins run only for the small set that survived ranking."""
        ids = list(candidates)
        if not ids:
            return set()
        return {
            r[0]
            for r in db.execute(
                f"""SELECT d.row_id FROM search_documents d
                WHERE d.row_id IN (SELECT value FROM json_each(?)) AND {self.exists()}""",
                (json.dumps(ids),),
            )
        }
