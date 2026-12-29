"""Conservative, local disambiguation for an already matched history suggestion."""

from __future__ import annotations

import re
from typing import Literal

from ..knowledge import may_refer
from ..knowledge.policy import categorize, scope_of, subject_of
from .terms import features, folded

# Interrogatives, pronouns and scaffolding often yield several overlapping
# Han bigrams even when the prompt never names an object. Do not count them
# as independent evidence of continuity. This has no effect on search terms.
_FRAMING = re.compile(
    r"为什么|怎么(?:样)?|怎样|如何|为何|什么|哪些|哪个|能否|是否|到底|究竟|"
    r"[这那](?:个|种|样|些|件事|一点|一项)?|[它他她]们?|前者|后者|"
    r"请问|请解释|解释|说明|理解|知道|回事|意思|作用|用途|原理|含义|"
    r"发生|产生|造成|导致|情况|现象|东西|原因|问题|方法|做法|结果|"
    r"可以|应该|需要|继续|之前|上面|刚才|具体|这里|那里|一下|一个|"
    r"[的是否会呢吗了在有能要该用来把我你请又就还都做]|"
    r"\b(?:how|what|which|why|when|where|who|please|explain|tell|describe|"
    r"the|a|an|of|in|on|for|by|if|with|and|or|to|about|from|be|is|are|"
    r"was|were|do|does|did|can|could|should|would|will|have|has|had|"
    r"i|me|we|you|it|its|this|that|these|those|they|them|there|here|one|"
    r"works?|happens?|means?|meaning|purpose|use|used|reason|way|thing|results?|causes?|"
    r"case|example|method|previous|above|again|exactly|actually|really)\b"
)


def _anchors(text: str) -> frozenset[str]:
    value = _FRAMING.sub(" ", folded(text))
    return frozenset(word for word in features(value).words if len(word) > 1 and not word.isdecimal())


def _independent(prompt: str, anchors: frozenset[str]) -> bool:
    """Count non-overlapping evidence in the actual prompt, never its answer."""
    if len(anchors) < 2:
        return False
    value = _FRAMING.sub(" ", folded(prompt))
    # The earliest finishing span leaves the largest possible suffix.
    # Two adjacent bigrams from a single short noun share their middle
    # character, and cannot establish two independent terms.
    start = 0
    unused = set(anchors)
    for count in range(3):
        next_span = min(
            ((pos + len(word), word) for word in unused if (pos := value.find(word, start)) >= 0),
            default=None,
        )
        if not next_span:
            # Two ordinary terms may still be a single verb-object phrase.
            # A separately recognized topic or explicit environment helps
            # resolve it. The historical answer cannot supply that anchor.
            return count == 2 and (
                scope_of(prompt) != "unspecified" or categorize(prompt, "", "en")[0].id != "general"
            )
        start, word = next_span
        unused.remove(word)
    return True


def assess(
    query: str, question: str, answer: str, previous: str | None
) -> Literal["none", "clue", "allow"]:
    """Context may narrow a hint. It cannot grant permission to reuse an answer."""
    prompt = subject_of(query)
    anchors = _anchors(prompt)
    if not anchors:
        return "none"
    weak = not _independent(prompt, anchors) or may_refer(prompt)
    if not previous:
        return "none" if weak else "allow"

    recent = _anchors(previous)
    if not recent:
        return "none" if weak else "allow"
    if not weak and not anchors.intersection(recent):
        # A fully named new subject can legitimately change the conversation.
        return "allow"
    old_scope = scope_of(question)
    nearby_scope = scope_of(previous)
    if (
        nearby_scope != "unspecified"
        and nearby_scope != old_scope
        and (weak or old_scope == "unspecified")
    ):
        return "none"

    past = categorize(question, answer, "en")[0]
    present = categorize(previous, "", "en")[0]
    specific = past.id != "general" and present.id != "general"
    if specific and past.domain != present.domain:
        return "none"
    if not weak:
        return "allow"

    # Repeating the ambiguous term itself is not corroboration. Even when
    # supported, a short or dependent question only earns a source pointer.
    shared = (_anchors(answer) & recent) - anchors
    if shared or (specific and past.id == present.id and categorize(prompt, "", "en")[0].id != past.id):
        return "clue"
    return "none"
