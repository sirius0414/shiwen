"""Exact occurrence mappings across earlier question grammars."""

from __future__ import annotations

from collections.abc import Iterator

from .text import may_join_premise, questions
from .types import SPLIT_VERSION, Evidence, Message


def changes(
    text: str, *, earlier: int = 1, later: int = SPLIT_VERSION
) -> Iterator[tuple[Evidence, tuple[Evidence, ...]]]:
    """Recognize complete joins only. A partial overlap is not evidence of a shared source."""
    if not may_join_premise(text):
        return
    message = Message(ref="source", role="user", text=text, split_version=later)
    _, current = questions(message)
    _, previous = questions(message.model_copy(update={"split_version": earlier}))
    index = 0
    for span in current:
        while index < len(previous) and previous[index].end <= span.start:
            index += 1
        begin = index
        while index < len(previous) and previous[index].end <= span.end:
            index += 1
        if (
            index - begin > 1
            and previous[begin].start == span.start
            and previous[index - 1].end == span.end
        ):
            yield span, previous[begin:index]


def fragment(text: str, earlier: int, start: int, end: int) -> bool:
    """A part cut from a now indivisible premise and question may lose its setting."""
    if earlier >= SPLIT_VERSION:
        return False
    return any(
        part.start <= start < end <= part.end
        for _, members in changes(text, earlier=earlier)
        for part in members
    )


def counterparts(text: str, start: int, end: int) -> Iterator[Evidence]:
    """A join covers each member. Distinct members never cover one another."""
    if not may_join_premise(text):
        return
    emitted: set[Evidence] = set()
    for earlier, later in ((1, 3), (2, 3), (1, 2)):
        for whole, members in changes(text, earlier=earlier, later=later):
            if whole.start > start:
                break
            if whole.end < end:
                continue
            if (whole.start, whole.end) == (start, end):
                alternatives = members
            elif any((part.start, part.end) == (start, end) for part in members):
                alternatives = (whole,)
            else:
                break
            for other in alternatives:
                if other not in emitted:
                    emitted.add(other)
                    yield other
            break
