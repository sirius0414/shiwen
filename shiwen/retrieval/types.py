"""Search inputs contain only text already approved for indexing."""

from dataclasses import dataclass
from typing import Literal

DocumentType = Literal["message", "version"]
DOCUMENT_TYPES = ("message", "version")


@dataclass(frozen=True, slots=True)
class Document:
    doc_id: str
    doc_type: DocumentType
    scope_id: str
    text: str
    body: str = ""
    aliases: tuple[str, ...] = ()
    conditions: str = ""
    revision: str = "1"
    verified: bool = False
    blocked: bool = False
    occurred_at: int | None = None

    def __post_init__(self) -> None:
        if self.doc_type not in DOCUMENT_TYPES:
            raise ValueError("invalid document type")
        if isinstance(self.revision, int) and not isinstance(self.revision, bool):
            object.__setattr__(self, "revision", str(self.revision))
        for key in (self.doc_id, self.scope_id, self.revision):
            if not isinstance(key, str) or not key.strip() or "\0" in key:
                raise ValueError("invalid document key")
        if isinstance(self.aliases, (str, bytes)):
            raise TypeError("aliases must be a sequence of strings")
        object.__setattr__(self, "aliases", tuple(self.aliases))
        for field in (self.text, self.body, self.conditions, *self.aliases):
            if not isinstance(field, str):
                raise TypeError("invalid search text")
        if not isinstance(self.verified, bool) or not isinstance(self.blocked, bool):
            raise TypeError("invalid verification state")


@dataclass(frozen=True, slots=True)
class Hit:
    doc_id: str
    doc_type: DocumentType
    scope_id: str
    score: float
    relation: str
    intent: str
    differences: tuple[str, ...]
    notify: bool
    reuse_answer: bool
    terms: tuple[str, ...]
