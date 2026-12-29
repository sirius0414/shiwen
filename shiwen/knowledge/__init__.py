"""Evidence-based knowledge processing without network or database access."""

from .compare import compare
from .context import ContextTurn, context_reasons, may_refer, resolve_context
from .model import ModelRequest, aggregate_proposals, model_requests, validate_proposal
from .rules import analyze_turn
from .supplements import apply_supplements, missing_requests
from .text import classify, prose_segments, questions
from .types import (
    Analysis,
    Candidate,
    Evidence,
    Gap,
    Link,
    Message,
    Relation,
    Topic,
    TopicSection,
    Wiki,
    WikiEntry,
)
from .wiki import build_wiki

__all__ = [
    "Analysis",
    "Candidate",
    "ContextTurn",
    "Evidence",
    "Gap",
    "Link",
    "Message",
    "ModelRequest",
    "Relation",
    "Topic",
    "TopicSection",
    "Wiki",
    "WikiEntry",
    "aggregate_proposals",
    "analyze_turn",
    "apply_supplements",
    "build_wiki",
    "classify",
    "compare",
    "context_reasons",
    "may_refer",
    "missing_requests",
    "model_requests",
    "prose_segments",
    "questions",
    "resolve_context",
    "validate_proposal",
]
