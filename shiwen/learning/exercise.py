"""Render a fixed practice prompt and a non-revealing cue from the selected evidence."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from sqlite3 import Connection, Row

from ..db import Problem
from ..knowledge.compare import ordered_quantities
from ..knowledge.policy import hint_for
from .premise import Setup, usable_setup

__all__ = ["fingerprint", "name_pair", "recommend_format", "render", "safe_question", "usable_setup"]

_NO_SETUP = Setup()

_SETTINGS = {
    "production": ("Production", "生产环境"),
    "test": ("Test environment", "测试环境"),
    "staging": ("Staging", "预发布环境"),
    "demo": ("Demo", "演示环境"),
    "development": ("Development", "开发环境"),
    "local": ("Local environment", "本地环境"),
    "windows": ("Windows", "Windows"),
    "macos": ("macOS", "macOS"),
    "linux": ("Linux", "Linux"),
}

_PROMPTS = {
    "recall": ("", ""),
    "explain": (
        "Explain the reasoning in your own words and name a condition it depends on.",
        "用自己的话解释原理，并指出一个成立条件。",
    ),
    "compare": (
        "Compare the case where the answer applies with the exception in your notes. What changes?",
        "对照适用情况和记录中的例外，两者的关键区别是什么？",
    ),
    "apply": (
        "Imagine using this in a new project. What would you check first, and how would you decide?",
        "假设要把这个结论用于新项目。你会先核实什么，再怎样判断它是否适用？",
    ),
    "counterexample": (
        "Give an exception from the evidence. Which part of the conclusion no longer follows?",
        "请举出依据中的一个例外。原结论的哪一部分不再成立？",
    ),
    "transfer": (
        "Imagine a different field. Give an analogy and explain where it breaks down.",
        "迁移练习。假设要向另一个领域的人解释这个思路，请举一个类比，再指出类比失效的边界。",
    ),
}
_CUES = {
    "recall": (
        "Recall the goal first, then the idea that helped you reach it.",
        "先回想要解决的问题，再想当时用的思路。",
    ),
    "explain": (
        "Think about why each step follows from the one before it.",
        "想一想每一步为什么能由上一步推出。",
    ),
    "compare": (
        "Look for the one assumption that changes between the two cases.",
        "找一找两种情况里发生变化的前提。",
    ),
    "apply": (
        "Separate what you already know from what you still need to verify.",
        "把已知事实和仍需核实的条件分开。",
    ),
    "counterexample": (
        "Try changing one condition while keeping the others fixed.",
        "只改变一个条件，其他条件保持不变。",
    ),
    "transfer": (
        "Compare the constraints before comparing the solutions.",
        "先对照两种情况的限制，再比较做法。",
    ),
}
_FORMATS = ("recall", "explain", "apply", "compare", "counterexample", "transfer")
_NAME = re.compile(r"([A-Za-z]{2,}(?: [A-Za-z]{2,}){1,6}) \(([A-Z]{2,7})\)([。.]?)")


def name_pair(text: str) -> tuple[str, str, str] | None:
    """Recognize only an expansion together with its literal initials."""
    found = _NAME.fullmatch(text)
    if found:
        expansion, short, punctuation = found.groups()
        if "".join(word[0] for word in expansion.split()).upper() == short:
            return expansion, short, punctuation
    return None


def fingerprint(version: Row) -> str:
    fields = (
        "scope_id",
        "knowledge_id",
        "version_id",
        "source",
        "thread_id",
        "message_id",
        "question",
        "answer",
        "scope",
        "conditions",
        "exceptions",
    )
    data = json.dumps([version[key] for key in fields], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _plain(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def _setting(version: Row, language: int) -> str:
    scope = (version["scope"] or "").strip()
    if not scope or scope == "unspecified":
        return ""
    labels = [s.strip() for s in scope.split("|") if s.strip()]
    question = _plain(version["question"])
    parts = [_SETTINGS.get(s, (s, s))[language] for s in labels]
    return " · ".join(part for part in parts if _plain(part) not in question)


def safe_question(version: Row) -> bool:
    question = _plain(version["question"] or "")
    answer = _plain(version["answer"] or "")
    if not question or not answer:
        return False
    surfaces = (question, *(_plain(_setting(version, language)) for language in (0, 1)))
    if any(answer in text for text in surfaces):
        return False
    pair = name_pair(version["answer"])
    if pair:
        expansion, short, _ = pair
        if _plain(expansion) in question and re.search(
            rf"(?<![a-z]){short}(?![a-z])", version["question"], re.IGNORECASE
        ):
            return False
    sentences = re.split(r"[。！？；;\n]|[.!?](?=\s|$)", version["answer"])
    return not any(
        len(part) >= 4 and any(part in text for text in surfaces) for part in map(_plain, sentences)
    )


def _leaks(hint: str, version: Row) -> bool:
    plain = _plain(hint)
    if not plain or "\n" in hint or len(hint) > 220:
        return True
    # A hint should cue an idea without quoting its solution or giving away quantities.
    normalized = unicodedata.normalize("NFKC", hint)
    if re.search(r"\d", normalized) or ordered_quantities(hint):
        return True
    # Reject answer terms smuggled into a longer hint, including a two-character
    # Chinese word. Repeating the subject already present in the prompt is fine.
    terms = set(re.findall(r"[a-z]{4,}", normalized.casefold()))
    terms.update(term.casefold() for term in re.findall(r"\b[A-Z]{2,}\b", normalized))
    terms.update(re.findall(r"(?=([\u3400-\u9fff]{2}))", plain))
    question = _plain(version["question"])
    novel = {word for word in terms if word not in question}
    for field in ("answer", "conditions", "exceptions"):
        for fragment in re.split(r"[。！？，；.!?,;\n]", version[field] or ""):
            fact = _plain(fragment)
            if fact and (fact in plain or (len(plain) >= 3 and plain in fact)):
                return True
            if any(word in fact for word in novel):
                return True
    return False


def _supported(version: Row, kind: str, setup: Setup) -> bool:
    if kind == "recall":
        return True
    if setup.withheld:
        return False
    answer = _plain(version["answer"])
    conditions = {
        _plain(line) for line in (version["conditions"] or "").splitlines() if line not in setup.quoted
    } - {"", answer}
    exceptions = (
        {_plain(line) for line in (version["exceptions"] or "").splitlines()}
        - {"", answer}
        - conditions
    )
    facts = {answer} | conditions | exceptions
    if any(fact in _plain(section) for fact in facts for section in _PROMPTS[kind]):
        return False
    requires_conditions = kind in {"explain", "apply", "compare", "transfer"}
    requires_exception = kind in {"counterexample", "compare", "transfer"}
    # One sentence can be both a direct answer and a prerequisite. It does
    # not establish two distinct points to explain or compare.
    if requires_conditions and not conditions:
        return False
    return not requires_exception or bool(exceptions)


def recommend_format(
    db: Connection, item: Row, at: int, reason: str, setup: Setup = _NO_SETUP
) -> tuple[str, str | None]:
    """Choose a format without changing the shared card or constraining manual practice."""
    recent = db.execute(
        """SELECT day,kind,grade,hint_at FROM review_attempts
           WHERE version_id=? AND fingerprint=? AND answered_at<=?
           ORDER BY answered_at DESC,seq DESC LIMIT 2""",
        (item["version_id"], fingerprint(item), at),
    ).fetchall()
    if not recent:
        return "recall", None
    latest = recent[0]
    kind = latest["kind"]
    if not _supported(item, kind, setup):
        return "recall", None
    index = _FORMATS.index(kind)
    if latest["grade"] == "miss" and index:
        easier = next(k for k in reversed(_FORMATS[:index]) if _supported(item, k, setup))
        return easier, "simplify"
    if latest["grade"] in {"miss", "assisted"}:
        return kind, "retry"
    if (
        len(recent) == 2
        and recent[1]["kind"] == kind
        and recent[1]["grade"] == "independent"
        and latest["day"] != recent[1]["day"]
        and all(r["hint_at"] is None for r in recent)
        and reason != "forgot"
        and index + 1 < len(_FORMATS)
        and _supported(item, _FORMATS[index + 1], setup)
    ):
        return _FORMATS[index + 1], "advance"
    return kind, "consolidate"


def _hidden_setup(version: Row, language: int) -> str:
    # A stable label for the item, never a session id, source title, timestamp or answer.
    token = hashlib.sha256(version["knowledge_id"].encode()).hexdigest()[:8]
    tag = token.translate(str.maketrans("0123456789abcdef", "ABCDEFGHIJKLMNOP"))
    notice = (
        "Some context is hidden to protect the answer. Skip this question if you need it.",
        "部分情境可能透露答案，已隐藏。无法判断时可以暂缓。",
    )[language]
    answer = _plain(version["answer"])
    if answer in _plain(tag + notice):
        raise Problem("review_unavailable", 409)
    return f"#{tag} · {notice}"


def render(version: Row, kind: str, locale: str, setup: Setup = _NO_SETUP) -> tuple[str, str, str]:
    if kind not in _PROMPTS:
        raise Problem("review_kind")
    if not safe_question(version):
        raise Problem("review_unavailable", 409)
    if not _supported(version, kind, setup):
        kind = "recall"
    language = 1 if locale == "zh-CN" else 0
    prompt = version["question"].strip()
    setting = _setting(version, language)
    if setup.withheld:
        prompt = f"{_hidden_setup(version, language)}\n\n{prompt}"
    elif setup.quoted:
        context = "\n".join(setup.quoted)
        prompt = f"{context}\n\n{prompt}"
    if not setup.withheld and setting and _plain(setting) not in _plain(prompt):
        prompt = f"{setting}\n\n{prompt}"
    if kind != "recall":
        prompt += "\n\n" + _PROMPTS[kind][language]
    hint = (version["hint"] or "").strip()
    if setup.withheld:
        hint = ""
    if hint and kind == "recall":
        cues = (hint_for(version["question"], "en"), hint_for(version["question"], "zh-CN"))
        if hint in cues:
            hint = cues[language]
            # The generic knowledge cue asks for an exception. It is only
            # appropriate when this exercise actually has both parts.
            if cues[0] == hint_for("", "en") and not _supported(version, "compare", setup):
                hint = ""
    if kind != "recall" or _leaks(hint, version):
        options = (_CUES[kind], ("First step?", "先找线索。"), ("Why?", "为什么？"))
        hint = next((cue[language] for cue in options if not _leaks(cue[language], version)), "")
        if not hint:
            # All fixed cues share words with this particular topic. Keep
            # the cue neutral rather than quoting a full solution.
            answer = _plain(version["answer"])
            hint = next(cue[language] for cue in options if answer not in _plain(cue[language]))
    return kind, prompt, hint
