"""Pure data exchanged by extraction, comparison and topic projection."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Locale = Literal["zh-CN", "en"]
Role = Literal["user", "assistant", "tool"]
MessageKind = Literal["question", "request", "context"]
ClaimKind = Literal["principle", "method", "fact", "advice", "observation", "temporary", "open"]
SectionKind = Literal["principles", "methods", "scenarios", "observations", "open"]
PartStatus = Literal["ready", "reference", "missing", "incomplete", "uncertain", "conflict"]
Outcome = Literal["ok", "no_knowledge", "need_context", "incomplete", "partial", "invalid"]
RelationKind = Literal[
    "same", "supplement", "scenario", "correction", "conflict", "related", "unrelated", "uncertain"
]


class Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


SPLIT_VERSION = 3


class Message(Record):
    """An authorized redacted revision. ref uniquely identifies this text revision."""

    ref: str = Field(min_length=1)
    role: Role
    text: str
    complete: bool = True
    # Keep the original question anchors across reprocessing. This is a
    # local source property, never part of the text sent for inference.
    split_version: Literal[1, 2, 3] = Field(default=SPLIT_VERSION, exclude=True, repr=False)


class Evidence(Record):
    """Zero-based [start, end) Unicode code points in the exact source revision."""

    ref: str = Field(min_length=1)
    role: Role
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    quote: str
    usage: Literal["question", "support", "reason", "condition", "exception", "correction", "context"]

    @model_validator(mode="after")
    def check_span(self) -> Self:
        if self.end <= self.start or self.end - self.start != len(self.quote):
            raise ValueError("invalid_span")
        return self


class Candidate(Record):
    """One question occurrence with a suggested answer. A key is a comparison hint."""

    part_id: str
    knowledge_key: str
    subject: str
    scope: str
    question: str
    answer: str
    domain: str
    scene: str
    topic: str
    kind: ClaimKind
    status: PartStatus
    reviewable: bool
    evidence: tuple[Evidence, ...]
    reason: str = ""
    conditions: tuple[str, ...] = ()
    exceptions: tuple[str, ...] = ()
    hint: str = ""
    correction: bool = False
    origin: Literal["rules", "model"] = "rules"
    aliases: tuple[str, ...] = ()
    locale: Locale = "zh-CN"

    def matches_claim(self, fields: Mapping[str, str]) -> bool:
        """Check that the stored projection still describes this exact claim."""
        return (
            self.question == fields["question"]
            and self.answer == fields["answer"]
            and self.scope == fields["scope"]
            and "\n".join(self.conditions) == fields["conditions"]
            and "\n".join(self.exceptions) == fields["exceptions"]
        )

    def citations(self) -> set[tuple[str, int, int, str, str, str]]:
        """Full citation identity, including role and literal Unicode slice."""
        return {(e.ref, e.start, e.end, e.usage, e.role, e.quote) for e in self.evidence}


class Analysis(Record):
    kind: MessageKind
    status: Outcome
    parts: tuple[Candidate, ...]
    pending: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()
    request_id: str = ""


class Relation(Record):
    kind: RelationKind
    reason: str
    reuse: bool = False
    freeze: bool = False


class WikiEntry(Record):
    """Only authorized current versions may enter the projection."""

    knowledge_id: str
    version_id: str
    candidate: Candidate
    status: str = "pending"
    updated_at: int = 0
    manual: bool = False


class TopicSection(Record):
    kind: SectionKind
    title: str
    knowledge_ids: tuple[str, ...]


class Topic(Record):
    id: str
    title: str
    summary: str
    knowledge_ids: tuple[str, ...]
    updated_at: int
    sections: tuple[TopicSection, ...] = ()


class Link(Record):
    id: str
    from_id: str
    to_id: str
    kind: Literal["analogy", "related", "contrast", "application", "prerequisite"]
    reason: str
    boundary: str
    confirmed: bool = False


class Gap(Record):
    id: str
    topic_id: str
    knowledge_id: str
    target: str
    title: str
    reason: str
    possible_explanations: tuple[str, ...] = Field(default=(), max_length=2)


class Wiki(Record):
    topics: tuple[Topic, ...]
    relations: tuple[Link, ...]
    gaps: tuple[Gap, ...]

    @property
    def links(self) -> tuple[Link, ...]:
        return self.relations
