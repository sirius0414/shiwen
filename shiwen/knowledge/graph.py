"""Bounded traversal of directed prerequisite links in a single visible graph."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable


def cyclic_edges(edges: Iterable[tuple[str, str]]) -> set[tuple[str, str]]:
    """Mark only edges inside strongly connected components without recursive calls."""
    forward: dict[str, list[str]] = defaultdict(list)
    reverse: dict[str, list[str]] = defaultdict(list)
    for source, target in edges:
        forward[source].append(target)
        reverse[target].append(source)
    seen = set()
    finished = []
    for start in forward:
        stack = [(start, False)]
        while stack:
            node, processed = stack.pop()
            if processed:
                finished.append(node)
            elif node not in seen:
                seen.add(node)
                stack.append((node, True))
                stack.extend((target, False) for target in forward.get(node, ()) if target not in seen)
    component = {}
    for start in reversed(finished):
        if start in component:
            continue
        todo = [start]
        while todo:
            node = todo.pop()
            if node in component:
                continue
            component[node] = start
            todo.extend(reverse.get(node, ()))
    return {
        (source, target)
        for source, targets in forward.items()
        for target in targets
        if component[source] == component[target]
    }
