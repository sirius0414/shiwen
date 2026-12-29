"""Build current topic projections from a single authorized set of entries."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from ..retrieval.terms import features
from .article import Reading, reading, sections_for, summary_for
from .concepts import (
    independent_study_evidence,
    labels,
    mention_only,
    named_prerequisite,
    prerequisites,
    unanswered,
    unattended_boundary,
)
from .definitions import quoted_fragment, study_definitions
from .policy import EXPLANATION, TOPICS, discoverable, topic_supported, uncertain
from .study import (
    DefinitionIndex,
    MaskBudget,
    compound_heads,
    study_context,
    study_key,
)
from .study_evidence import study_source
from .study_reports import reports_name
from .text import identifier, localized, normalized
from .types import Candidate, Gap, Link, Locale, Record, Topic, Wiki, WikiEntry

_BLOCKED = frozenset({"conflict", "invalid", "updated", "stale", "review", "missing", "superseded"})


@dataclass(frozen=True)
class _Suggestion:
    source_topic: str
    target: str
    trigger: str
    covered_by: str
    title: tuple[str, str]
    reason: tuple[str, str]


_SUGGESTIONS = (
    _Suggestion(
        "indexes",
        "tree-range",
        r"联合索引|复合索引|前缀|索引列|回表|扫描|查询|主键|列顺序|数据行|"
        r"\b(?:query|queries|scans?|primary key|columns?|rows?|composite|covering)\b",
        r"b\s*(?:\+|plus)\s*(?:树|tree)\b|b\s*\+\s*树",
        ("B+ 树如何支持范围查询？", "How does a B+ tree support range queries?"),
        (
            "这能接着你关于索引的问题，进一步说明相邻记录是怎样查找的。",
            "This follows your question about indexes by asking how neighboring records can be found.",
        ),
    ),
    _Suggestion(
        "cache",
        "hot-key",
        r"过期|缓存雪崩|集中失效|大量回源|\b(?:expiry|expiration|expire|ttl|cache stampede)\b",
        r"热点键|热点\s*key|缓存击穿|单个热|\b(?:hot key|cache breakdown|singleflight)\b",
        ("只有一个热门条目失效时会怎样？", "What happens if a single popular item expires?"),
        (
            "你讨论过批量失效。换成一个频繁读取的条目，可以检查原做法的边界。",
            "Your question concerned expiration across entries. A single busy entry tests the limits of that approach.",
        ),
    ),
    _Suggestion(
        "retry",
        "idempotency",
        r"重试|退避|断线|\b(?:retr(?:y|ies)|backoff)\b",
        r"幂等|重复执行|重复生效|\bidempoten\w*",
        ("重复发送请求时怎样避免重复生效？", "How can a retry avoid applying the same action twice?"),
        (
            "你问过请求失败后的处理。这个问题关注首次请求已生效但回执丢失的情况。",
            "Your question concerned a failed request. What if the action succeeded but the reply was lost?",
        ),
    ),
    _Suggestion(
        "algorithms",
        "monotonicity",
        r"二分(?:法|查找|搜索)|折半查找|\bbinary search\b",
        r"单调(?:性|函数|谓词)|\bmonotonic(?:ity)?\b",
        ("什么时候可以放心地排除一段候选？", "When can a search discard a range of candidates?"),
        (
            "你讨论过折半查找。可以再想一想判断条件的单调性。",
            "This extends your search question to the monotonicity of the predicate.",
        ),
    ),
    _Suggestion(
        "regression",
        "likelihood",
        r"平方(?:误差|损失)|最小二乘|\b(?:squared error|least squares)\b",
        r"似然|\blikelihood\b",
        (
            "误差假设怎样影响损失函数的选择？",
            "How do assumptions about errors affect the loss function?",
        ),
        (
            "你问过回归的平方损失。可以从似然的角度再检查推导所需的假设。",
            "Your question about squared loss connects to the assumptions in a likelihood argument.",
        ),
    ),
    _Suggestion(
        "astronomy",
        "parallax",
        r"恒星.{0,12}(?:距离|多远)|星体距离|测距|\b(?:stellar distance|distance to a star)\b",
        r"视差|\bparallax\b",
        ("怎样用视差估计距离？", "How can parallax be used to estimate distance?"),
        (
            "这和你的天体测距问题有关，可以进一步考虑观测位置的影响。",
            "This follows your distance question by considering a change of observing position.",
        ),
    ),
    _Suggestion(
        "optics",
        "dispersion",
        r"折射|\brefraction\b",
        r"色散|\bdispersion\b",
        ("不同颜色的光折射时会有什么区别？", "How does refraction differ across colors?"),
        (
            "你问过光路的改变。比较不同波长可以进一步检查这个解释。",
            "You asked about a change in a light path. Comparing wavelengths would extend that question.",
        ),
    ),
)

_STAGGER = re.compile(
    r"错峰|错开|抖动|随机|分散|摊开|分批|\b(?:jitter|stagger\w*|spread|random\w*)", re.IGNORECASE
)
_TREE_SCAN = re.compile(
    r"范围|叶(?:子|节点)|链表|顺序(?:扫描|遍历)|\b(?:range|leaves|leaf|linked)\b", re.IGNORECASE
)


_COVERED = re.compile("|".join(s.covered_by for s in _SUGGESTIONS), re.IGNORECASE)
_BY_TOPIC = {s.source_topic: s for s in _SUGGESTIONS}
_FIGURATIVE = re.compile(
    r"比喻|譬喻|隐喻|象征|借喻|寓意|映射出|"
    r"折射.{0,16}(?:心[理情境]|情[绪感]|人物|角色|时代|社会|文化|个性|性格|价值|主题|精神)|"
    r"\b(?:metaphor\w*|figurative\w*|symboli[sz]\w*|literary|"
    r"refract\w*.{0,40}\b(?:characters?|emotions?|culture|society|values?))\b",
    re.IGNORECASE,
)


def _supported(topic: str, text: str) -> bool:
    """A topic label alone does not justify a technical follow-up."""
    if topic == "optics" and _FIGURATIVE.search(text):
        return False
    return topic_supported(topic, text)


class ArticleNote(Record):
    """Small, rebuildable facts from one visible active version."""

    knowledge_id: str
    version_id: str
    status: str
    updated_at: int
    topic: str
    label: str = ""
    usable: bool = False
    reading: Reading
    anchors: tuple[str, ...] = ()
    triggers: str = ""
    covered: tuple[str, ...] = ()
    scope: str = ""
    concept_terms: tuple[str, ...] = ()
    comparison_terms: tuple[str, ...] = ()
    quoted_fragment: str = ""
    name_report: bool = False
    study_fields: tuple[str, ...] = ()
    study_words: tuple[str, ...] = ()
    study_detail: tuple[str, ...] = ()
    study_frame: str = ""
    study_parent: str = ""
    study_statement: str = ""
    study_focused: bool = False
    study_patterns: tuple[str, ...] = ()
    study_direction: tuple[tuple[str, str], ...] = ()
    study_only: tuple[str, ...] = ()
    definition_fields: tuple[str, ...] | None = None
    prerequisites: tuple[str, ...] = ()
    condition: str = ""
    clarified: tuple[str, ...] = ()
    missing: str = ""
    key: str = ""

    def excludes_explanation(self, term_key: str) -> bool:
        """A documented occurrence may be true without teaching the named concept."""
        return self.name_report or self.quoted_fragment == term_key


def _usable(entry: WikiEntry) -> bool:
    candidate = entry.candidate
    return bool(
        entry.status not in _BLOCKED
        and (
            candidate.status in {"ready", "reference"}
            or entry.status == "confirmed"
            and candidate.status != "incomplete"
        )
        and candidate.kind not in {"open", "temporary"}
        and candidate.answer
        and any(e.usage == "support" and e.role == "assistant" for e in candidate.evidence)
        and (entry.status == "confirmed" or not uncertain(candidate.answer))
    )


def _covers(note: Candidate, text: str, suggestion: _Suggestion) -> bool:
    if mention_only(note.answer):
        return False
    if suggestion.target == "tree-range" and not _TREE_SCAN.search(text):
        return False
    if re.search(suggestion.covered_by, note.question, re.IGNORECASE):
        return len(normalized(note.answer)) >= 8
    return any(
        re.search(suggestion.covered_by, source.quote, re.IGNORECASE)
        and not mention_only(source.quote)
        and not named_prerequisite(source.quote)
        and EXPLANATION.search(source.quote)
        for source in note.evidence
        if source.usage in {"support", "reason", "condition", "exception"}
    )


def _anchors(note: Candidate, text: str) -> Iterable[str]:
    topic = note.topic
    if not _supported(topic, text):
        return
    if topic in {"cache", "retry"} and _STAGGER.search(note.answer + " " + note.reason):
        yield topic
    if topic == "indexes":
        yield topic
    if topic in {"trees", "regression", "optimization", "probability"}:
        tags = features(text).concepts
        if topic == "trees" and "tree" in tags:
            yield topic
        for tag in ("likelihood", "squares", "gradient"):
            if tag in tags:
                yield tag


def _study_context(card: Candidate, names: tuple[str, ...], needs: tuple[str, ...]) -> dict:
    instructions = tuple(
        quote
        for quote in card.conditions
        if any(term in quote for term in needs) and named_prerequisite(quote)
    )
    return study_context(
        card.question,
        card.answer,
        card.reason,
        names + needs,
        instructions=instructions,
        conditions=card.conditions,
        exceptions=card.exceptions,
    )


def article_note(entry: WikiEntry) -> ArticleNote:
    """Extract explicit labels, boundaries and unresolved subquestions once per version."""
    note = entry.candidate
    usable = _usable(entry)
    held = entry.status == "review" and not entry.manual
    source = (
        study_source(note, manual=entry.manual and entry.status == "confirmed")
        if usable or held
        else None
    )
    terms = labels(source.card if source else note)
    # Preserve the user's exact terminology for concepts outside known subject areas.
    label = terms[0] if note.topic == "general" and terms else ""
    topic = identifier("subject", label) if label else note.topic
    fields = {
        "knowledge_id": entry.knowledge_id,
        "version_id": entry.version_id,
        "updated_at": entry.updated_at,
        "status": entry.status,
        "scope": note.scope,
        "topic": topic,
        "label": label,
        "key": note.knowledge_key,
        "reading": reading(entry, terms, usable and source is not None),
    }
    if source is None or not usable:
        if held and source is not None:
            explained, needs = independent_study_evidence(note)
            if explained or needs:
                return ArticleNote(
                    **fields,
                    concept_terms=explained,
                    quoted_fragment=quoted_fragment(note.question, explained),
                    name_report=reports_name(source.card, explained),
                    prerequisites=needs,
                    **_study_context(note, explained, needs),
                )
        return ArticleNote(**fields, missing=unanswered(note) if entry.status == "missing" else "")
    if not discoverable(note.question):
        return ArticleNote(**fields, usable=True)
    note, text = source.card, source.text
    suggestion = _BY_TOPIC.get(note.topic)
    trigger = (
        suggestion.target
        if suggestion
        and _supported(note.topic, text)
        and re.search(suggestion.trigger, text, re.IGNORECASE)
        else ""
    )
    covered = (
        tuple(s.target for s in _SUGGESTIONS if _covers(note, text, s)) if _COVERED.search(text) else ()
    )
    needs = prerequisites(note)
    known, restriction, alternatives = study_definitions(source, terms, needs)
    context = (
        _study_context(note, known or alternatives, needs) if known or alternatives or needs else {}
    )
    if known and restriction and not context["study_frame"]:
        context["study_frame"] = restriction[0]
    explained = note.reason or EXPLANATION.search(note.answer)
    clarified = (
        tuple(
            identifier("condition", note.scope, line) for line in (*note.conditions, *note.exceptions)
        )
        if explained
        else ()
    )
    return ArticleNote(
        **fields,
        usable=True,
        anchors=tuple(_anchors(note, text)),
        triggers=trigger,
        covered=covered,
        concept_terms=known,
        comparison_terms=alternatives,
        quoted_fragment=quoted_fragment(entry.candidate.question, known + alternatives),
        name_report=reports_name(note, known + alternatives),
        **context,
        definition_fields=restriction,
        prerequisites=needs,
        condition=unattended_boundary(note) if not needs else "",
        clarified=clarified,
    )


def _topic(topic_id: str, items: list[ArticleNote], locale: Locale, article_limit: int | None) -> Topic:
    subject = TOPICS.get(topic_id, TOPICS["general"])
    title = items[0].label or subject.title(locale)
    readings = [i.reading for i in items[:article_limit]]
    return Topic(
        id=topic_id,
        title=title,
        summary=summary_for(readings, locale),
        sections=sections_for(readings, locale),
        knowledge_ids=tuple(item.knowledge_id for item in items),
        updated_at=max(item.updated_at for item in items),
    )


def _relations(items: list[ArticleNote], locale: Locale) -> Iterable[Link]:
    anchors: dict[str, ArticleNote] = {}
    for item in items:
        for tag in item.anchors:
            anchors.setdefault(tag, item)
    # Curated analogies stay directional, bounded and explicitly distinguish their limits.
    pairs = (
        (
            "cache",
            "retry",
            "analogy",
            ("两处都在分散短时间内集中的访问。", "Both approaches spread requests over time."),
            (
                "一处调整到期时间，另一处调整重试间隔。参数不能直接照搬。",
                "One changes expiration times and the other changes retry intervals. Their settings differ.",
            ),
        ),
        (
            "indexes",
            "trees",
            "related",
            (
                "这两条记录分别讨论索引与树形查找。",
                "These notes discuss indexes and tree-based lookup.",
            ),
            (
                "具体索引使用哪种结构，仍要核对实现。",
                "Check the implementation before assuming the index uses that structure.",
            ),
        ),
        (
            "likelihood",
            "squares",
            "related",
            (
                "可以对照似然推导与平方损失的依据。",
                "Compare the likelihood argument with the basis of squared loss.",
            ),
            ("需要分别检查误差假设。", "Check the error assumptions separately."),
        ),
        (
            "squares",
            "gradient",
            "contrast",
            (
                "一条讨论损失函数，另一条讨论优化步骤。",
                "One note concerns the loss function and the other the optimization steps.",
            ),
            (
                "确定目标后，求解方法仍有选择。",
                "A particular objective can have multiple optimization methods.",
            ),
        ),
    )
    for left, right, kind, reason, boundary in pairs:
        if left not in anchors or right not in anchors:
            continue
        from_id = anchors[left].knowledge_id
        to_id = anchors[right].knowledge_id
        if from_id == to_id:
            continue
        yield Link(
            id=identifier("link", from_id, to_id, kind),
            from_id=from_id,
            to_id=to_id,
            kind=kind,
            reason=localized(locale, *reason),
            boundary=localized(locale, *boundary),
        )


def prerequisite_id(namespace: str, item: ArticleNote, target: str) -> str:
    """A decision affects one knowledge item, not every occurrence of a name.

    Repeated evidence on the same item can share a decision. A different
    subject must not inherit it through a common topic or an empty field.
    """
    return identifier(
        "gap",
        namespace,
        "source",
        item.knowledge_id,
        target,
        item.scope,
        item.study_frame,
        *item.study_only,
        *(identifier("direction", a, b) for a, b in sorted(item.study_direction)),
    )


def _gap(
    item: ArticleNote,
    target: str,
    title: tuple[str, str],
    reason: tuple[str, str],
    locale: Locale,
    namespace: str,
    possible: tuple[str, ...] = (),
    *,
    prerequisite: bool = False,
) -> Gap:
    return Gap(
        id=prerequisite_id(namespace, item, target)
        if prerequisite
        else identifier("gap", namespace, item.topic, target),
        topic_id=item.topic,
        knowledge_id=item.knowledge_id,
        target=target,
        possible_explanations=possible,
        title=localized(locale, *title),
        reason=localized(locale, *reason)
        + (
            localized(
                locale,
                "其他问答里出现了同名解释，还需核对这里的含义。",
                " This name appears elsewhere. Check whether it means the same thing here.",
            )
            if possible
            else localized(
                locale,
                "在当前可查的问答里还没找到具体解释。",
                " No detailed explanation was found in the available conversations.",
            )
        ),
    )


def _open_meaning(entry: ArticleNote) -> bool:
    """Compare distinct senses only when the source has not supplied a setting."""
    return entry.usable and not (
        entry.study_focused
        or entry.study_frame
        or entry.study_fields
        or entry.study_patterns
        or entry.study_direction
        or entry.study_only
    )


def _comparison_ids(
    existing: tuple[str, ...],
    index: DefinitionIndex | None,
    source: ArticleNote,
    choices: dict[str, str] | None,
) -> tuple[str, ...]:
    """Append independently evidenced examples. Never change an earlier choice."""
    if not choices or len(existing) >= 2:
        return existing
    seen = {index.notes[index.positions[kid]].study_statement for kid in existing} if index else set()
    result = list(existing)
    for statement, kid in choices.items():
        if kid == source.knowledge_id or kid in result or statement in seen:
            continue
        result.append(kid)
        if len(result) == 2:
            break
    return tuple(result)


def _study_prompts(items: list[ArticleNote], locale: Locale, namespace: str) -> Iterable[Gap | Link]:
    budget = MaskBudget()
    definitions: dict[tuple[str, str], DefinitionIndex] = defaultdict(
        lambda: DefinitionIndex(budget=budget)
    )
    requested = {(item.scope, study_key(term)) for item in items for term in item.prerequisites}
    explicit: dict[tuple[str, str], set[str]] = defaultdict(set)
    # Keep these postings separate from DefinitionIndex. They are never
    # eligible to close a gap, create a relation, or displace an existing hit.
    comparisons: dict[tuple[str, str], dict[str, str]] = {}
    restricted: dict[str, ArticleNote] = {}
    for item in items:
        if item.name_report or item.quoted_fragment:
            restricted[item.knowledge_id] = item
        if item.study_frame:
            for target in item.prerequisites:
                explicit[item.scope, study_key(target)].add(item.study_frame)
        elif item.prerequisites and _open_meaning(item):
            for target in item.prerequisites:
                comparisons.setdefault((item.scope, study_key(target)), {})
    # A held citation can suppress a reminder but never take precedence over
    # usable evidence, even if the held citation was observed more recently.
    for usable in (True, False):
        for item in items:
            if item.usable == usable:
                if usable and comparisons:
                    for name in item.comparison_terms:
                        bucket = comparisons.get((item.scope, study_key(name)))
                        # Two options plus one existing result and the source.
                        if bucket is not None and len(bucket) < 4:
                            bucket.setdefault(item.study_statement, item.knowledge_id)
                for term in dict.fromkeys(map(study_key, item.concept_terms)):
                    key = item.scope, term
                    if key in requested:
                        definitions[key].add(item)
                if requested and item.usable and not item.study_frame and not item.definition_fields:
                    for full in item.concept_terms:
                        for prefix, noun in compound_heads(full):
                            key = item.scope, study_key(noun)
                            if key in requested:
                                definitions[key].add_compound(item, prefix, explicit.get(key))
    known = set()
    triggers: dict[str, ArticleNote] = {}
    answered = set()
    open_questions = set()
    for item in items:
        if item.status == "missing" and item.missing:
            open_questions.add(item.key)
        if not item.usable:
            continue
        answered.add(item.key)
        if item.triggers:
            triggers.setdefault(item.triggers, item)
        known.update(item.covered)
        known.update(item.clarified)
    for item in items:
        # A direct open question takes priority over any later masked copy.
        if (
            item.missing
            and item.key not in answered
            and (item.status == "missing" or item.key not in open_questions)
        ):
            yield _gap(
                item,
                item.key,
                (item.missing, item.missing),
                ("你问过这个问题。", "You asked this question."),
                locale,
                namespace,
            )
        for label in item.prerequisites:
            key = item.scope, study_key(label)
            sources = definitions.get(key)
            explanation, options = sources.lookup(item, label) if sources else (None, ())
            # Check the name and statement after ranking. Removing a contender
            # earlier could break a tie and promote an unrelated explanation.
            if explanation is None or explanation.excludes_explanation(key[1]):
                if explanation is not None:
                    options = ()
                elif _open_meaning(item):
                    options = _comparison_ids(options, sources, item, comparisons.get(key))
                if options and restricted:
                    options = tuple(
                        kid
                        for kid in options
                        if kid not in restricted or not restricted[kid].excludes_explanation(key[1])
                    )
                yield _gap(
                    item,
                    label,
                    (f"如何理解“{label}”？", f"How does “{label}” work?"),
                    (
                        "原回答把这个概念列为前提。",
                        "The source answer names this concept as a prerequisite.",
                    ),
                    locale,
                    namespace,
                    options,
                    prerequisite=True,
                )
            elif item.usable and explanation.usable and explanation.knowledge_id != item.knowledge_id:
                yield Link(
                    id=identifier("link", item.knowledge_id, explanation.knowledge_id, "prerequisite"),
                    from_id=item.knowledge_id,
                    to_id=explanation.knowledge_id,
                    kind="prerequisite",
                    reason=localized(
                        locale,
                        f"原回答把“{label}”列为前提。",
                        f"The source names “{label}” as a prerequisite.",
                    ),
                    boundary=localized(
                        locale,
                        "请对照两条记录的适用条件。",
                        "Check both notes for relevant conditions.",
                    ),
                )
        if item.condition and identifier("condition", item.scope, item.condition) not in known:
            yield _gap(
                item,
                identifier("condition", item.scope, item.condition),
                (
                    f"这个限制为什么重要？“{item.condition}”",
                    f"Why does this limit matter? “{item.condition}”",
                ),
                ("原回答列出了这个限制。", "The answer states this limit."),
                locale,
                namespace,
            )
    for suggestion in _SUGGESTIONS:
        if suggestion.target in triggers and suggestion.target not in known:
            yield _gap(
                triggers[suggestion.target],
                suggestion.target,
                suggestion.title,
                suggestion.reason,
                locale,
                namespace,
            )


def render_notes(
    notes: Iterable[ArticleNote],
    *,
    locale: Locale = "zh-CN",
    dismissed_gaps: Collection[str] = (),
    dismissed_links: Collection[str] = (),
    namespace: str = "",
    article_limit: int | None = None,
) -> Wiki:
    """Render a single visibility scope using entry-level facts."""
    groups: dict[str, list[ArticleNote]] = defaultdict(list)
    items = sorted(notes, key=lambda x: (-x.updated_at, x.knowledge_id))
    for note in items:
        groups[note.topic].append(note)
    gaps: dict[str, Gap] = {}
    links = {edge.id: edge for edge in _relations(items, locale)}
    for suggestion in _study_prompts(items, locale, namespace):
        if isinstance(suggestion, Link):
            links.setdefault(suggestion.id, suggestion)
        elif suggestion.id not in dismissed_gaps:
            gaps.setdefault(suggestion.id, suggestion)
    return Wiki(
        topics=tuple(_topic(key, values, locale, article_limit) for key, values in groups.items()),
        relations=tuple(link for key, link in links.items() if key not in dismissed_links),
        gaps=tuple(gaps.values()),
    )


def build_wiki(
    entries: Iterable[WikiEntry],
    *,
    locale: Locale = "zh-CN",
    dismissed_gaps: Collection[str] = (),
    dismissed_links: Collection[str] = (),
    namespace: str = "",
) -> Wiki:
    """Project one visibility scope. Do not mix independently authorized scopes."""
    current: dict[str, WikiEntry] = {}
    for entry in entries:
        if entry.status in {"invalid", "updated", "superseded"}:
            continue
        if entry.knowledge_id in current and current[entry.knowledge_id] != entry:
            raise ValueError("multiple_active_versions")
        current[entry.knowledge_id] = entry
    return render_notes(
        (article_note(item) for item in current.values()),
        locale=locale,
        dismissed_gaps=dismissed_gaps,
        dismissed_links=dismissed_links,
        namespace=namespace,
    )
