"""Shared normalization for indexing and ranking. Concept tags only widen recall."""

import re
import unicodedata
from dataclasses import dataclass

_HAN = r"\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U0002ebef"
_PARTS = re.compile(rf"[{_HAN}]+|[a-z0-9_]+(?:[./:-][a-z0-9_]+)*(?:\+{{1,2}}|#)?|[^\W\d_{_HAN}]+")
_HAN_START = re.compile(rf"[{_HAN}]")
_STOP_WORDS = """
what how the and are does did is a i do to if in at on an of or can why you for it with
为什 什么 怎么 怎样 如何 为何 到底 请问 还是 么会 么要 一个 是否 可以 这个 那个
问题 现在 就是 没有 说明 需要 么把 么办 么样 时候
"""
_STOP = frozenset(_STOP_WORDS.split())
# Related terms are hints for recall only. Shared tags do not establish equivalence.
_CONCEPTS = {
    "cache": ("缓存", "cache", "caches", "caching"),
    "expiry": ("过期", "失效", "到期", "有效期", "ttl", "expiry", "expiration", "expire"),
    "stagger": ("随机过期", "抖动", "错开", "错峰", "jitter", "stagger", "staggering"),
    "burst": ("缓存雪崩", "大量回源", "同时失效", "集中失效", "thundering herd"),
    "hotkey": ("热点", "热键", "热门商品", "hot key", "hotkey", "缓存击穿"),
    "index": ("索引", "index", "indexes", "indices", "indexing"),
    "plan": ("执行计划", "全表扫描", "查询计划", "explain", "table scan", "query plan"),
    "tree": ("b+树", "b+ 树", "b+tree", "b+ tree", "b plus tree"),
    "halving": ("二分查找", "二分搜索", "折半查找", "排除一半", "binary search", "halve"),
    "sorted": ("有序", "排序", "排过序", "无序", "sorted", "unsorted"),
    "transaction": ("事务", "transaction", "transactions"),
    "isolation": ("隔离级别", "事务隔离", "isolation level", "transaction isolation"),
    "retry": ("重试", "退避", "retry", "retries", "backoff"),
    "delay": ("超时", "timeout", "time out"),
    "regression": ("线性回归", "linear regression"),
    "squares": ("平方误差", "平方损失", "最小二乘", "残差平方和", "least squares", "squared error"),
    "likelihood": ("最大似然", "极大似然", "maximum likelihood", "mle"),
    "derivative": ("可导", "导数", "求导", "derivative", "differentiable"),
    "continuity": ("连续", "continuity", "continuous"),
    "gradient": ("梯度", "gradient", "gradients"),
    "probability": ("概率", "probability", "probabilities"),
}
_TAGS = tuple(
    (
        tag,
        names,
        re.compile(
            "|".join(
                rf"(?<![a-z0-9_]){re.escape(term)}(?![a-z0-9_])" if term.isascii() else re.escape(term)
                for term in names
            )
        ),
    )
    for tag, names in _CONCEPTS.items()
)


def normalize(s: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", s).casefold().split())


def folded(s: str) -> str:
    return normalize(s).strip(" \t.!?。")


def _words(normalized: str) -> set[str]:
    result = set()
    for word in _PARTS.findall(normalized):
        if _HAN_START.match(word) and len(word) > 1:
            result.update(word[n : n + 2] for n in range(len(word) - 1))
        else:
            result.add(word)
    return result


def _encoded(word: str) -> str:
    return "w" + word.encode("utf-8").hex()


def _variants(word: str) -> tuple[str, ...]:
    """Regular English noun forms, for recall only. Do not rewrite identifiers."""
    if not (4 <= len(word) <= 48 and word.isascii() and word.isalpha()):
        return ()
    if word.endswith("ies") and len(word) >= 6:
        return word[:-3] + "y", word[:-1]
    if word.endswith(("sses", "ches", "shes", "xes", "zes", "uses")) and len(word) >= 6:
        return word[:-2], word[:-1]
    if word.endswith(("is", "ous", "ics")):
        return ()
    if word.endswith(("ss", "ch", "sh", "x", "z", "us")):
        return (word + "es",)
    if word.endswith("s"):
        return (word[:-1],) if len(word) > 4 else ()
    if word.endswith("y") and word[-2] not in "aeiou":
        return (word[:-1] + "ies",)
    return (word + "s",)


def inflected_matches(left: frozenset[str], right: frozenset[str]) -> int:
    """One vote per distinct word pair, never double-count a literal match."""
    # Iterate the smaller vocabulary. A long historical excerpt should
    # not allocate a second set of all its terms for a short query.
    if len(left) > len(right):
        left, right = right, left
    used = set()
    for word in sorted(w for w in left if w not in right and w.isascii()):
        for form in _variants(word):
            if form in right and form not in left and form not in used and word in _variants(form):
                used.add(form)
                break
    return len(used)


@dataclass(frozen=True, slots=True)
class Features:
    value: str
    words: frozenset[str]
    concepts: frozenset[str]
    original: str

    @property
    def tokens(self) -> list[str]:
        # Only alphanumeric strings reach MATCH. User text never enters its grammar.
        return ["c" + tag for tag in sorted(self.concepts)] + [
            _encoded(word) for word in sorted(self.words) if len(word) <= 128
        ]


def features(s: str) -> Features:
    value = folded(s)
    raw = _words(value)
    return Features(
        value,
        frozenset(raw - _STOP or raw),
        frozenset(
            tag
            for tag, names, pattern in _TAGS
            if any(term in value for term in names) and pattern.search(value)
        ),
        s,
    )


def query_tokens(query: Features, limit: int = 64) -> list[str]:
    """Spend only unused query slots on variants. Stored postings stay literal."""
    tokens = query.tokens[:limit]
    if len(tokens) < limit:
        for word in sorted(query.words):
            for form in _variants(word):
                if form not in query.words and word in _variants(form):
                    tokens.append(_encoded(form))
                    if len(tokens) >= limit:
                        return tokens
    return tokens


def scope_token(scope_id: str) -> str:
    return "s" + scope_id.encode("utf-8").hex()


def stream(value: str) -> str:
    # Bound the temporary vocabulary for long or high-entropy source documents.
    # Overlap covers Han pairs, identifiers and multiword tags at chunk boundaries.
    if len(value) <= 8192:
        return " ".join(features(value).tokens)
    return " ".join(
        " ".join(features(value[max(0, start - 128) : start + 8192]).tokens)
        for start in range(0, len(value), 8192)
    )


def window(s: str, query: Features) -> Features:
    """Use a query-centred window for reranking only. Indexing covers the whole document."""
    if len(s) <= 4096:
        return features(s)
    normalized = folded(s)
    position = normalized.find(query.value)
    if position == -1:
        probes = sorted(query.words, key=lambda w: (-len(w), w))[:32]
        probes += [variant for word in probes for variant in _variants(word)]
        probes.extend(name for tag in sorted(query.concepts) for name in _CONCEPTS[tag])
        for probe in probes:
            position = normalized.find(probe)
            if position >= 0:
                break
        else:
            return features("")
    return features(normalized[max(0, position - 256) : position + len(query.value) + 256])


def needs_substring_scan(query: Features) -> bool:
    if len(query.value) == 1 or not query.words or query.words & _STOP:
        return True
    # A retained Han pair is already an exact FTS key. Latin words can be fragments.
    return not any(len(word) == 2 and _HAN_START.match(word) for word in query.words)
