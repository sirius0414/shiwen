"""Reject a reversal or excluded action only when the quoted roles are explicit."""

import re
from typing import Literal

_TASK = re.compile(r"如何|怎样|怎么|\b(?:how|where) (?:can|do|does|could|must|should|would|to)\b")
_HAN = r"[\u3400-\u9fff]"
_LEAD = rf"^(?:(?:如何|怎样|怎么)(?:由|让)?)?({_HAN}{{2,10}}?)(?:要|需|应该|应|需要)?"
_HAND = re.compile(_LEAD + rf"(?:将|把){_HAN}{{1,24}}?(?:给|至|到)({_HAN}{{2,10}})$")
_TO = re.compile(_LEAD + rf"(?:如何|怎样|怎么)?向({_HAN}{{4,20}})$")
_ROUTE = re.compile(rf"从({_HAN}{{2,10}}?)(?:传|送|交|发|转)(?:到|至|给)({_HAN}{{2,10}})$")
_NOUN = r"(?:the |an? )([a-z][a-z-]+(?: [a-z][a-z-]+){0,2}?)"
_AGENT = re.compile(
    r"^(?:(?:how|where) (?:can|do|does|could|must|should|would) )?"
    + _NOUN
    + r" (?:(?:must|should|can) )?(?!(?:is|was|were|are|not|cannot|never|has|had|will|must) )"
    r"(?P<verb>[a-z][a-z-]+) (?P<arguments>(?:the|an?|to) .+)$"
)
_RECIPIENT = re.compile(r"(?:[a-z -]+ )?to " + _NOUN + "$")
_DATIVE = re.compile(_NOUN + r" (?:that|whether|the|an?) [a-z -]+$")


def _participants(text: str) -> tuple[str, str] | None:
    """Recover an active giver and recipient. Passive and compound forms can reorder them."""
    if not 7 <= len(text) <= 160 or re.search(
        r"[,;]|不|未|别|从|\b(?:and|from|if|by|unless|not|never|instead)\b", text
    ):
        return None
    if m := _HAND.fullmatch(text):
        return m[1], m[2]
    if m := _AGENT.fullmatch(text):
        args = m["arguments"]
        # A bare prepositional phrase may describe the recipient's perception
        # or a symmetric relation. Require an explicit directed signal.
        if args.startswith("to ") and not re.fullmatch(
            r"(?:signal|nod|wave|gesture|point)s?", m["verb"]
        ):
            return None
        if goal := _RECIPIENT.fullmatch(args) or _DATIVE.fullmatch(args):
            return m[1], goal[1]
    return None


def _reverse(asked: str, answer: str) -> bool:
    if not re.search(r"[把将向从]|\b(?:an?|the) ", asked):
        return False
    if m := _ROUTE.search(asked):
        left, right = m[1], m[2]
        if left != right and re.fullmatch(
            r"(?:选择|将|指定)?"
            + right
            + r"(?:作|设)?为(?:来源|发送端|源端)[，,]"
            + left
            + r"(?:作|设)?为(?:目标|接收端|终点)",
            answer,
        ):
            return True
    for part in re.split(r"[,，]", asked):
        if (pair := _participants(part)) and pair[0] != pair[1] and _participants(answer) == pair[::-1]:
            return True
        if (q := _TO.fullmatch(part)) and (a := _TO.fullmatch(answer)) and q[1] != a[1]:
            before = q[2].removeprefix(a[1])
            after = a[2].removeprefix(q[1])
            # A request directed at someone can require the other person's action.
            if (
                before == q[2]
                or after == a[2]
                or before.startswith(("请", "借", "索", "求", "询", "问"))
            ):
                continue
            return _shared(before, after)
    return False


def _shared(first: str, second: str) -> bool:
    return any(first[n : n + 2] in second for n in range(len(first) - 1))


_EXCLUDED = re.compile(
    r"(?:(?:不[能得要应可]?|禁止)(?:使|采)?用|已排除)([\u3400-\u9fff]{2,10}?)(?=[，,把将]|的情况下|$)"
)
_NOT_DOING = re.compile(r"不((?!使用|用)[\u3400-\u9fff]{2,8})的情况下")
_AVOID = re.compile(r"\bwithout (?:using )?(?:(?:the|an?) )?([a-z-]+(?: [a-z-]+){0,4})(?=[,?]|$)")
_AFTER = r"(?=$| (?:in|on|for|to|into|at|by|with|before|after|and|then|as)\b)"
_MOVE = re.compile(rf"^({_HAN}{{1,2}})(?:入|进|在|到)({_HAN}{{2,18}})$")


_OFFLINE = re.compile(
    rf"^({_HAN}{{2,10}}?)(?:已(?:经)?)?(?:停用|不可用|无法使用)$"
    r"|^(?:the )?([a-z-]+(?: [a-z-]+){0,2}) is (?:offline|unavailable|not working)$"
)
_REVISED = re.compile(
    r"过去|原来|曾经|之前|先前|后来|现在|改成|返回|送回|发回|换成|恢复|误|"
    r"\b(?:previously|formerly|originally|mistakenly|before|now|instead|back|return|resume)\b"
)


def _applied(target: str, step: str, instruction: str) -> bool:
    """Moving a tool aside or using a different tool with the same prefix is inconclusive."""
    if use := re.match(rf"^(?:用|使用|利用|借助){target}", step):
        tail = step[use.end() :]
        return not tail or tail[:2] in instruction or tail.startswith(("把", "将", "来"))
    if not step.startswith(("将" + target, "把" + target)):
        return False
    if not (move := _MOVE.fullmatch(step[1 + len(target) :])) or re.search(r"后|再|改用", move[2]):
        return False
    return _shared(move[2], instruction) or not move[1].startswith(("移", "放", "收", "拿", "搬"))


def _without(phrase: str, answer: str) -> bool:
    """Match the affirmative verb and any stated object, never a mere shared mention."""
    operation, _, obj = phrase.partition(" ")
    if operation == "using" or not operation.endswith("ing"):
        tool = re.sub(r"^(?:using )?(?:the |an? )?", "", phrase)
        return bool(re.match(rf"^use (?:the |an? )?{tool}{_AFTER}", answer))
    if not (m := re.match(r"^(?:please |first |you (?:can|should) )?([a-z-]{3,})\b(.*)$", answer)):
        return False
    stem = m[1]
    if not _gerund(stem, operation):
        return False
    if not obj:
        return True
    obj = re.sub(r"^(?:the |an? )", "", obj)
    return bool(re.match(rf" (?:the |an? )?{obj}{_AFTER}", m[2]))


def _excluded(source: str, answer: str, question: str) -> bool:
    if "without " in source and (avoid := _AVOID.search(source)):
        return _without(avoid[0].removeprefix("without "), answer)
    step = re.sub(r"^(?:先|再|请|直接)", "", answer)
    if m := _OFFLINE.fullmatch(source):
        return _without(m[2], answer) if m[2] else _applied(m[1], step, question)
    if not ("不" in source or "排除" in source or "禁止" in source):
        return False
    if (operation := _NOT_DOING.search(source)) and step.startswith(operation[1]):
        tail = step[len(operation[1]) :]
        return not tail or (
            not tail.startswith(("的", "不", "是", "无法"))
            and (_shared(tail, question) or re.match(r".{0,6}(?:后|再)", tail) is not None)
        )
    if not (m := _EXCLUDED.search(source)):
        return False
    if m[0].startswith("已排除") and not re.search(r"不|未|别", step):
        return bool(re.search(rf"(?:至|送到|运到|交给){m[1]}(?!外|以外)", step))
    return _applied(m[1], step, question)


def calls_for_transfer(source: str, question: str) -> bool:
    """A matching, explicit endpoint can confirm the subject of an adjacent action."""
    roles = _participants(source.casefold().rstrip(".。！!"))
    if not roles or roles[0] == roles[1]:
        return False
    if roles[0].isascii():
        return bool(
            re.search(
                rf"\b(?:from (?:the |an? )?{roles[0]}|to (?:the |an? )?{roles[1]})(?:[?.,!]|$)",
                question.casefold(),
            )
        )
    return bool(re.search("从" + roles[0] + "|(?:至|给|到)" + roles[1], question))


def conflict(
    question: str, answer: str, *, premise: str = ""
) -> Literal["direction", "circumstance"] | None:
    """The question and any supplied premise are already in the evidence set."""
    if not 5 <= len(question) <= 350 or len(answer) > 240:
        return None
    asked = question.casefold().rstrip("?？")
    if not _TASK.search(asked):
        return None
    statement = answer.casefold().rstrip(".。！!")
    source = asked
    if premise:
        source = premise.casefold().rstrip(".。！!")
        if len(source) > 220 or _REVISED.search(source) or _REVISED.search(asked):
            return None
        if _uses_explicitly_excluded(source, statement):
            return "circumstance"
    if _reverse(source, statement):
        return "direction"
    if _excluded(source, statement, asked):
        return "circumstance"
    return None


_NEITHER = re.compile(r"^neither ([a-z-]{4,32}) (?:is working|is available|works)$")
_RULED_OUT = re.compile(
    r"^(i|we)(?: have)? (?:ruled out|excluded) ([a-z-]{2,32}ing) ((?:by|with|using) (?:[a-z-]+ ){0,2}[a-z-]+)$"
)


def _gerund(verb: str, action: str) -> bool:
    return action in {verb + "ing", verb.removesuffix("e") + "ing", verb + verb[-1] + "ing"}


def _named_tool(tool: str, question: str) -> bool:
    if not tool.isascii():
        return tool in question
    name = tool.split()[-1]
    if not re.search(rf"\b{tool}\b", question):
        # A qualified device can be referenced in two parts, but the
        # qualifier and the head must both remain in the question.
        qualifier = tool.removesuffix(" " + name)
        return bool(
            qualifier != tool
            and re.search(rf"\b{qualifier}\b", question)
            and re.search(rf"\b(?:without|no) (?:working )?{name}\b", question)
        )
    return bool(re.search(rf"\b(?:no |the |without |a |an ){tool}\b", question))


def local_condition(statement: str, question: str) -> bool:
    """A user-only restriction needs an exact shared subject, not merely an adjacent question."""
    if not (3 <= len(statement) <= 150 and 4 <= len(question) <= 240):
        return False
    text = statement.casefold().rstrip("。.")
    query = question.casefold()
    if not _TASK.search(query) or _REVISED.search(text) or _REVISED.search(query):
        return False
    if offline := _OFFLINE.fullmatch(text):
        return _named_tool(offline[1] or offline[2], query)
    if pair := _NEITHER.fullmatch(text):
        return bool(re.search(rf"\b{pair[1]} (?:problem|fault|issue|failure)\b", query))
    if restriction := _EXCLUDED.search(text):
        topic = text[: restriction.start()]
        return bool(3 <= len(topic) <= 18 and topic in query and not re.search(r"[,，：:]", topic))
    if deleted := _RULED_OUT.fullmatch(text):
        method = re.match(rf"how (?:can|should|do|could) {deleted[1]} ([a-z-]+)\b", query)
        return bool(method and _gerund(method[1], deleted[2]))
    if roles := _participants(text):
        content = text.replace(roles[0], "").replace(roles[1], "")
        return calls_for_transfer(text, query) and _shared(content, query)
    return False


def _uses_explicitly_excluded(source: str, answer: str) -> bool:
    if tool := _NEITHER.fullmatch(source):
        return bool(re.match(rf"^use (?:one|either) of the (?:two )?{tool[1]}s?\b", answer))
    if limit := _RULED_OUT.fullmatch(source):
        verb = answer.partition(" ")[0]
        return bool(verb and _gerund(verb, limit[2]) and re.search(rf"\b{limit[3]}{_AFTER}", answer))
    return False


def alternative_step(statement: str, question: str, answer: str) -> str | None:
    """Isolate the proposed action after repeating a known exclusion.

    This is for checking text overlap before practice. It cannot certify that
    an answer is true, change the quote or override a mismatched instruction.
    """
    if len(answer) > 210 or not local_condition(statement, question):
        return None
    source = statement.casefold().rstrip(".。")
    instruction = answer.casefold().rstrip(".。")
    if excluded := _EXCLUDED.search(source):
        echo = rf"^(?:不|别|避免)(?:使)?用{excluded[1]}[，,]((?:改用|换用|采用|改为){_HAN}{{2,54}})$"
        if (action := re.fullmatch(echo, instruction)) and excluded[1] not in action[1]:
            return action[1]
    if (tool := _OFFLINE.fullmatch(source)) and tool[2]:
        name = tool[2].split()[-1]
        prefix = rf"avoid (?:the )?(?:unavailable )?{name} and "
        if (
            action := re.fullmatch(prefix + r"(use [a-z -]{3,70})", instruction)
        ) and name not in action[1]:
            return action[1]
    if not (limit := _RULED_OUT.fullmatch(source)):
        return None
    if not (excluded_by := re.fullmatch(r"by ([a-z-]{3,24})", limit[3])):
        return None
    step = re.sub(rf"^(?:avoid|skip) {excluded_by[1]}(?: order)? and ", "", instruction)
    if re.search(rf"\b{excluded_by[1]}", step):
        return None
    change = re.fullmatch(r"([a-z-]+)(?: [a-z-]+){0,5} by [a-z-]+", step)
    if change and _gerund(change[1], limit[2]):
        # Only the preposition is shared in "by X" and "by Y".
        return step.replace(" by ", " ")
    if step != instruction and re.fullmatch(r"use [a-z -]{3,70}", step):
        return step
    return None
