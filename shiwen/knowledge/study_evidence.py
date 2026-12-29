"""Distinguish a definition from a mention in one cited statement."""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import pairwise

from ..privacy import contains_mask
from .text import clean_list_prefix, literal
from .types import Candidate, Evidence

DEFINITION_PREFIX = re.compile(
    r"^(?:所谓(?:的)?|这里(?:所说)?的|文中的|其中[，,]?|"
    r"the (?:term|word|expression) (?=[\w -]{2,40} (?:means?|denotes?|refers? to|signif(?:y|ies))\b)|"
    r"(?:by|an?|the)\s+)",
    re.IGNORECASE,
)
MEANS = (
    r"(?:(?:这个词|这[个一]术语|一词|在这里|在此|的本义|的含义)?(?:是指|指的是|表示|意味着|意为|就是)"
    r"|(?:这个词|一词)?的(?:含义|意思)是)"
)
_DEFINITION = re.compile(
    rf"^(?:{MEANS}|是|描述|定义|维护|连接|记录|衡量|包含|用来|用于|指|"
    r"代表|决定|反映|存放|由|负责|等于|提供|可以|指向|把|将|保存|管理|使)"
    r"|^\s+(?:is|are|means?|denotes?|signif(?:y|ies)|describes?|defines?|refers? to|connects?|measures?|maintains?|"
    r"stores?|includes?|tracks?|represents?|contains?|holds?|expresses?|specifies?|(?:I|we) mean)\s+",
    re.IGNORECASE,
)
_MENTION = re.compile(
    r"未(?:曾|有|能)?(?:展开|解释|说明|讨论)|不(?:展开|讨论)|仅(?:提及|列出)|只(?:提到|列出)|"
    r"没有(?:给出|具体)?(?:说明|讨论|解释)|另行讨论|有待(?:说明|讨论|解释)|下次再"
    r"|(?:下[一个]?[章节课回]|后续|之后|以后|稍后).{0,10}(?:介绍|说明|讲解|解释|展开|讨论|再讲)"
    r"|(?:下[周月次]|明天|将来|以后|日后).{0,14}(?:介绍|说明|讲解|解释|展开|讨论|再讲)"
    r"|(?:不能|无法|没有|未能|暂不).{0,12}(?:定义|解释|说明)"
    r"|(?:是|只是)[^，。；！？]{0,28}(?:提到|提及|查过|查到|见过|读过|学过|标记|列出|列举|收录)[^，。；！？]{0,8}"
    r"(?:词|术语|名词|概念|话题|单词|内容)[。！.]?$"
    r"|(?:今天|本节|这节课|这一课)(?:我们)?(?:要|会|只)?(?:讲|看|读|翻到)第.{1,6}[章页节课][。！.]?$"
    r"|(?:是|只是)(?:本[章节]的)?(?:[一某]个)?(?:术语|前置知识|前置概念|先修课|先决条件)[。？！.!]?$"
    r"|\b(?:not (?:defined|explained|discussed|covered)|only (?:a )?mention\w*|without (?:further )?"
    r"explanation|no (?:details|definition|explanation)|out of scope|to be discussed"
    r"|(?:cannot|can['’]t|unable to|don['’]t|do not|won['’]t|will not|isn['’]t|is not)"
    r"\b[^.!?;]{0,60}\b(?:explain|define|definition|explanation|defined)"
    r"|(?:is|are)\b[^.!?;]{0,56}\b(?:next|future|tomorrow['’]s|glossary|last page)"
    r"[^.!?;]{0,24}\b(?:lesson|chapter|title|entry|topic|class|course|reading|heading)"
    r"|(?:appears?|is (?:mentioned|listed|printed|found|located))\s+(?:only\s+)?"
    r"(?:on|in|at)\s+(?:(?:the|last|first|next)\s+){0,2}(?:page|section|glossary|appendix|chapter)\b"
    r"|will (?:be )?(?:covered|explained|discussed|cover|explain|discuss|introduce)"
    r"|(?:is|are) (?:an? )?(?:term|prerequisite|topic)(?:s| for .{1,40})?(?=[.!]?$))\b",
    re.IGNORECASE,
)
_REFERENCE_ONLY = re.compile(
    r"^(?:请?(?:参见|查阅|参阅|翻到)|详见|见第|"
    r"(?:please\s+)?(?:refer to|see|consult|check|look in)\s+(?:the\s+)?"
    r"(?:glossary|appendix|manual|chapter|index|page|section|dictionary)\b)"
    r"[^。.!！?？,，:：]{0,90}[.。!！]?$",
    re.IGNORECASE,
)
_SPELLING_REPORT = re.compile(
    r"[^，,。！？!?；;.\n]{1,48}(?:是(?P<place>[^，,。！？!?；;.\n]{1,32}[上中里内])"
    r"(?:被)?[拼抄誊书]写错误的(?:一[个项处])?(?:字词|词语?|单词|术语|名词|词条|名字|名称|标签|汉?字)"
    r"| (?:is|are|was|were) (?:(?:only|just) )?(?:(?:an?|the) )?"
    r"(?:misspelled|misspelt|incorrectly (?:spelled|spelt)) (?:words?|terms?|names?|labels?|entry|entries)"
    r" (?:on|in) (?P<source>[\w'’-]+(?: [\w'’-]+){0,6}))",
    re.IGNORECASE,
)
_LABEL_ONLY = re.compile(
    r"(?:(?:是|就是|属于)[^，,。！？!?；;]{0,24}"
    r"(?:前置知识|前置概念|先修知识|先修概念|先决条件|先(?:理解|掌握|学习|了解)的(?:概念|术语)|"
    r"(?:术语|概念|词条)的名称|(?:这|本)[一节门次章课]{1,3}的(?:一[个项])?(?:词|术语|概念))"
    r"|(?:第.{1,6}[段章节页]|正文|词表|本[章节课]|文章|(?:开头|最后|前|后).{0,4}[段章节页])"
    r"(?:里|中)?(?:还|也|曾|只)?(?:提到|提及|列出|列举)(?:了|过)?[^，,。！？!?；;]{1,35}"
    r"|(?:留到|留待|留给)[^，,。！？!?；;]{1,12}(?:解释|讲解|详述|讨论|介绍)"
    r"|\b(?:is|are)\s+(?:(?:only|just|an?|the)\s+){0,2}"
    r"(?:(?:a |the )?name of (?:an? |the )?(?:word|term|concept)|"
    r"(?:words?|terms?|concepts?) to (?:learn|understand|study|know)(?: first)?)"
    r"|\b(?:is|are|was|were)\s+(?:(?:also|only|just)\s+)?(?:mentioned|listed|cited|named)"
    r"\s+(?:in|on|by|at)\b[^.?!,;]{1,60})$",
    re.IGNORECASE,
)
_REPORTER = re.compile(
    r"(?:[我你他她]们?|老师|同学|教师|作者|讲师|讲者|读者|同桌|学员|全班|小组|大家|队友|组员|伙伴|社员|讲解员|"
    r"[今昨前]天|上次|上周|[上那这]节课|刚才|刚刚)"
    r"[^，,。；;]{0,28}?(?:抄|写|划|记[到下在过]|记录过|摘[录下]|标[过了注出记]|圈[出过了起]|画线|画了|"
    r"读[出过了]|念[出过了]|看[到过见]|见过|听|提[过到及]|说[过了出]|背过|记过|留[下了]|添[上了]|补[写上了]|"
    r"选[中定过用出为做作了]|挑[中出选了]|用过|抽[到中出]|问[过了问]|查[过到问了]|"
    r"(?:学[习会]?|预习|复习|背诵|练习|记住|学到|接触|遇到)(?:过|了|的|到)|刚[刚才]?学)"
    r"|(?:抄|记|写|标|画|圈|读|念)(?:下|到|上|出|完|过|在|进|起|着|了){1,3}(?:来|去)?"
    r"(?:了|的|过|在)?(?:[我你他她]们?的|这一?[页张本次]|那一?[页张本次])"
    r"|\b(?:i|we|they|he|she|teachers?|instructors?|lecturers?|classmates?|tutors?|students?|authors?|"
    r"groups?|pupils?|partners?|teams?|readers?|presenters?|speakers?|editors?|friends?|yesterday|today|last (?:week|time))"
    r"(?: [\w'’-]+){0,6} (?:copied|wrote|written|noted|recorded|marked|underlined|highlighted|circled|read|"
    r"saw|seen|heard|mentioned|quoted|repeated|memorized|learned|studied|said|listed|spoke|uttered|added|"
    r"jotted|pencilled|penciled|put|placed|typed|spelled|counted|recited|pronounced|used to say|"
    r"discussed|noticed|pointed (?:at|out)|looked up|came across|found|picked|chose|chosen|selected|"
    r"drew|asked|checked|had to look up)\b"
    r"|\b(?:was|were|is|are) (?:copied|written|mentioned|read|quoted|repeated|underlined|marked|circled|added|typed)"
    r"(?: [\w'’-]+){0,4} by (?:the |an? |our |my )?(?:teacher|student|instructor|lecturer|tutor|author|classmate|group|team|me)\b",
    re.IGNORECASE,
)
_LOCATION = re.compile(
    r"页(?:码|边|眉|脚|首|尾|面)|第.{1,6}[行页章节段]|[上下一这本]页|封面|目录|扉页|页[上中]|"
    r"角落|[上下左右]角|讲义|卡片|课本|教材|标题|注释|笔记|词表|标签|名单|封底|段落|黑板|白板|练习册|"
    r"\b(?:pages?|headings?|headers?|footers?|paragraphs?|margins?|footnotes?|notes?|notebooks?|"
    r"labels?|handouts?|slides?|cards?|cover|glossary|index|(?:work)?sheets?|(?:work|text)books?|chapters?|"
    r"top|bottom|corners?|(?:first|second|last|next) line)\b",
    re.IGNORECASE,
)
_TYPE_SETTING = re.compile(
    r"(?:写|排|标|印|抄|列|放)(?:在|了|着|成)|出现(?:在|了|过|的)|印有|标有|位于|加粗|斜体|大写|小写|画线|"
    r"\b(?:appears?|appeared|occurs?|occurred|sits?|stands?|says?|reads?|contains? (?:the )?(?:word|term)|"
    r"printed|spelled|written|marked|placed|displayed|listed|highlighted|shown|underlined|"
    r"bold|italics?|uppercase|lowercase)\b",
    re.IGNORECASE,
)
_TEXT_LABEL = re.compile(
    r"(?:是|只是)(?:[^，。；！？]{0,32}(?:课本|手册|目录|词典|词表|章节|课文|页|章|节|课)[^，。；！？]{0,20})?"
    r"(?:标题|小标题|题名|名称|词条|主题|标签|术语)[。！.]?$"
    r"|\b(?:is|are)\s+(?:only\s+|just\s+)?(?:an?\s+|the\s+)?"
    r"(?:title|heading|entry|label|term|word|topic|name)\b[^.!?;]{0,96}"
    r"\b(?:page|glossary|index|chapter|lesson|unit|course|session|class|appendix|syllabus|"
    r"handout|card|sheet|workbook|notebook|slide|margin)\b",
    re.IGNORECASE,
)
_SPECIFIC_TEXT = re.compile(
    r"(?:[本这那该][次份本张页个节段门一幅]{0,3}|[我你他她]们?的?|今天的?|昨天的?|上次的?)"
    r"(?:讲义|海报|手册|材料|清单|名册|书[中上本]?|图片?|练习[题册]?|笔记|段落|课文|页[面眉脚]?|题[目干]?|"
    r"作业|卡片|纸[张面]?|教材|文档|例[子题句]|标签|表[格单]?|名单|目录|幻灯片|投影片|课件|黑板|白板|词表)|"
    r"(?:上|下|前|后|这|那|该|本)一?[篇章节门]课?|第[一二三四五六七八九十百千0-9]{1,6}[页行栏张段章节]|"
    r"\b(?:(?:this|that|my|your|our|their|his|her|today['’]s|yesterday['’]s|the current)"
    r"(?: [\w-]+){0,2} (?:pages?|handouts?|sheets?|books?|worksheets?|workbooks?|posters?|slides?|"
    r"notebooks?|notes?|cards?|lists?|labels?|copies|copy|documents?|examples?|passages?|"
    r"headings?|screens?|boards?|manuals?|exercises?|textbooks?|diagrams?|covers?|margins?|lines?|chapters?)|"
    r"(?:page|line|slide|sheet|row|column) (?:[0-9]+|one|two|three|four|five|six|seven|eight|nine|ten)|"
    r"(?:first|second|third|fourth|fifth|sixth|last|next) (?:page|line|slide|sheet|row|column) of "
    r"(?:this|that|my|his|her|our|their))\b",
    re.IGNORECASE,
)
_PLACEMENT = re.compile(
    r"[在于]|上[方面的]|下[方边面]|[左右前后][侧方面边]|行[首末]|首[行列]|末[行列]|字样|印字|词[汇语]|标题|标签|"
    r"\b(?:is|was|are|were|found|sits?|occupies?|located|word|term|label|heading|title|"
    r"letters?|left|right|top|bottom|margin|line|row|column|type)\b",
    re.IGNORECASE,
)
_TOKEN_OCCURRENCE = re.compile(
    r"(?:[一二三四五六七八九十两几]个?字|这[个组]词|一词|[这那]个术语|这个词语)"
    r"(?:都|就|只|曾|也|被|又|刚)?(?:在|排|印|放|写|列|标|看|出现|读|用|念|抄|圈)"
    r"|\b(?:word|name|term|label|phrase|letters?) (?:that |which )?"
    r"(?:(?:i|we|they|someone|you|he|she) (?:\w+ ){0,3}\w+(?:ed|en)|(?:was |is |were |are )?"
    r"(?:on|in|at|by|below|above|near|beside|next to) (?:this|that|my|our|the first|the last))\b",
    re.IGNORECASE,
)
_RECURRENCE = re.compile(
    r"(?:出现|提及|说过|提到|读过|念过|写过|记录过)(?:了|过)?(?:共|仅|总共|大约)?"
    r"(?:[一二三四五六七八九十百两几多0-9]{1,5}次|的?频(?:率|次)|得[很较]?[多频少])"
    r"|(?:出现|提及|遇到|见到|碰到)(?:次数|频率)|(?:频繁|多次|常常|反复|经常|偶尔|很少)(?:被)?(?:出现|提及|提到|用到)"
    r"|(?:词语?|字样|名称|术语|字眼|说法|名词)(?:使用|出现|提到|提及)?(?:次数|频[率次]|很常见|很常用)"
    r"|(?:出现|用到|提及|提到)(?:的)?(?:次数|频[率次]|得?(?:比较|特别|十分|最|不|很|较)(?:多|少|频繁|频密))"
    r"|\b(?:occurs?|appears?|appeared|occurred|used|mentioned|printed|written|repeated)\b"
    r"(?: [\w-]+){0,5} (?:once|twice|times|often|frequently|rarely|repeatedly)\b"
    r"|\b(?:often|frequently|rarely|never|sometimes|repeatedly) (?:appears?|occurs?|mentioned|used)\b",
    re.IGNORECASE,
)
_WORD_REPORT = re.compile(
    r"(?:[尚还需]要?|打算|准备|[尚待还]得|有待)[^，。！？]{0,10}(?:再问|问问|请教|询问|查证|核实|求证|确认含义)"
    r"|(?:字样|两个字|这[个组]词|第[一二三四五六七八九十]个词|一词)(?:而已)?[。！.]?$"
    r"|\b(?:need|needs|have|want|going|plan|intend) to (?:ask|check|look up|find out|confirm|verify)\b"
    r"|\b(?:first|second|next|last|only|underlined|highlighted|printed|bold) (?:word|term|label|phrase)\b"
    r"|\b(?:word|term|phrase) (?:that )?(?:the |our |a )?(?:[\w-]+ ){0,4}(?:chose|picked|selected)\b",
    re.IGNORECASE,
)
_LEARNING_LABEL = re.compile(
    r"(?:首[先个]|最先|本课|课程|课堂|上课|课前|课后|预习|入门|[上下本这]一?[章节门]课?|先[要得]?).{0,30}"
    r"(?:(?:学[习会]?|掌握|理解|弄懂|了解|记住|认识|熟悉|明白)(?:的.{0,8})?|重要的?)"
    r"(?:词(?:汇|语)?|术语|概念|内容|知识(?:点)?|课题|名词|单词|事项)?(?:之一)?$"
    r"|(?:预习|复习|记忆|学习)的(?:一[个项])?(?:词(?:汇|语)?|术语|单词|概念|名词)$"
    r"|\b(?:words?|terms?|concepts?|things?|topics?|ideas?|subjects?)"
    r"(?: [\w'’-]+){0,7} (?:learn|study|master|understand|memorize|review|know)\b"
    r"|\b(?:must|should|needs? to|has to) be (?:learned|learnt|studied|understood|mastered|memorized)\b"
    r"|\b(?:key|important|basic|main|first) (?:word|term|concept|topic|idea)s?"
    r" (?:in|of|for|from) (?:this |our |the )?(?:lesson|syllabus|class|exercise|chapter|course)\b",
    re.IGNORECASE,
)
_EXPLICIT_DEFINITION = re.compile(
    r"是指|指的是|表示|意为|意味着|用来|用于|指一[个种类]|"
    r"\b(?:refers? to|denotes?|means?|is defined as|used to|is a (?:type|style|kind|method|form|way) of)\b",
    re.IGNORECASE,
)
_GENERAL_TEXT = re.compile(
    r"(?:是|指|位于|出现|标在|排在|印在)[^，。？！]{0,18}(?:通常|一般|每一?|一[页章节篇段]|一种)"
    r"|\b(?:on|in|of|at|within|following|above|below|before|after)\s+"
    r"(?:an?|each|every|any)\s+(?:printed |written )?"
    r"(?:pages?|documents?|books?|chapters?|sections?|texts?|sentences?|paragraphs?|headings?|titles?|lines?)\b"
    r"|\b(?:pages?|lines?|sections?)\s+(?:on|in) which\b",
    re.IGNORECASE,
)
_POSITIONAL_TYPE = re.compile(
    r"(?:是|指)[^。！？，]{1,36}的(?P<kind>[\u3400-\u9fff]{2,14})[。！.]?$"
    r"|^an? (?:[a-z-]+ ){1,6}is (?:an? |the )?"
    r"(?!(?:[\w-]+ ){0,3}(?:word|term|phrase|name|label|letters?|heading|title|entry)\b)"
    r"(?!(?:printed|written|shown|marked|placed|displayed|in|on|at|under|between|above|below)\b)"
    r"(?:[a-z-]+ ){1,6}(?:on|in|at|above|below|under|beside|before|after|inside|outside|between|"
    r"across|near|along|through|following|next to|towards?|which|that|where|with|by)\s+",
    re.IGNORECASE,
)
_PRINT_LABEL = re.compile(
    r"(?:字样|词|词条|词语|术语|名称|词汇|字眼|名字|单词|标签|称呼|名词|内容|说法|主题|"
    r"(?<!文)字)$"
)
_NOMINAL_DEFINITION = re.compile(
    r"(?:是|指)[^。！？，]{2,32}的(?:一[个种组条列类段])"
    r"(?!(?:名称|词|字|标签|术语|例子|名词|标题|单词))[\u3400-\u9fff]{1,12}[。！.]?$"
    r"|\b(?:is|are)\s+(?:a|an|the) "
    r"(?!(?:[\w-]+ ){0,3}(?:word|phrase|term|label|entry|letters?|topic|example|item)\b)"
    r"(?!(?:printed|listed|written|displayed|marked|placed|underlined|highlighted) )"
    r"(?:[a-z-]+ ){1,7}(?:of|that|which|where|used|located|placed|positioned|found|printed|"
    r"shown|displayed|set|appearing|sitting|written)\b",
    re.IGNORECASE,
)


def _general_definition(text: str) -> bool:
    """A statement about pages in general can itself define a typographic term."""
    if _EXPLICIT_DEFINITION.search(text):
        return True
    if _SPECIFIC_TEXT.search(text):
        return False
    if _TYPE_SETTING.search(text) and (positional := _POSITIONAL_TYPE.search(text)):
        kind = positional["kind"]
        if not kind or not _PRINT_LABEL.search(kind):
            return True
    return bool(
        _GENERAL_TEXT.search(text) and re.search(r"是|指|(?:\bis|\bare)\s", text, re.IGNORECASE)
    )


def _reports_use(text: str) -> bool:
    """A particular occurrence, transcription, or assignment does not give a sense."""
    if (
        _REPORTER.search(text)
        or _WORD_REPORT.search(text)
        or _LEARNING_LABEL.search(text.rstrip(".。!！ "))
    ):
        return True
    if _SPECIFIC_TEXT.search(text) and _PLACEMENT.search(text):
        return not _EXPLICIT_DEFINITION.search(text)
    if _RECURRENCE.search(text) and not _NOMINAL_DEFINITION.search(text):
        return True
    if (
        _TEXT_LABEL.search(text)
        or _TOKEN_OCCURRENCE.search(text)
        or (_LOCATION.search(text) and _TYPE_SETTING.search(text))
    ):
        # A description of the position of an object can define the object.
        # A report that its name appears at a particular place cannot.
        return not (_general_definition(text) or _NOMINAL_DEFINITION.search(text))
    return False


# A list of spaces, format controls or punctuation is not a statement.
_LEXICAL = re.compile(r"[^\W_]")


@dataclass(frozen=True, slots=True)
class StudySource:
    """One checked version and the text available for cross-note matching."""

    card: Candidate
    text: str


def _current_quotes(card: Candidate) -> Candidate:
    # Original evidence stays attached to the version. A replaced statement
    # must not supply an old alias or prerequisite for the edited claim.
    current = {
        "question": (card.question,),
        "support": (card.answer, *card.answer.splitlines()),
        "reason": (card.reason, *card.reason.splitlines()),
        "condition": card.conditions,
        "exception": card.exceptions,
    }
    refs = tuple(
        ref
        for ref in card.evidence
        if ref.usage in current
        and ref.role == ("user" if ref.usage == "question" else "assistant")
        and (ref.quote in current[ref.usage] or clean_list_prefix(ref.quote) in current[ref.usage])
    )
    return card if refs == card.evidence else card.model_copy(update={"evidence": refs})


def study_source(card: Candidate, *, manual: bool = False) -> StudySource | None:
    """Require both original roles and a complete, unmasked current claim.

    A confirmed edit can supply new wording. Otherwise match the exact
    statement, allowing only the list prefix stripped by extraction.
    """
    if (
        card.status == "incomplete"
        or not _LEXICAL.search(card.question)
        or not _LEXICAL.search(card.answer)
    ):
        return None
    text = "\n".join((card.question, card.answer, card.reason, *card.conditions, *card.exceptions))
    if contains_mask(text) or contains_mask(card.scope):
        return None
    question = support = False
    for ref in card.evidence:
        if not _LEXICAL.search(ref.quote):
            continue
        if (
            not manual
            and ref.usage in {"question", "support", "reason", "condition", "exception"}
            and contains_mask(ref.quote)
        ):
            return None
        if ref.role == "user" and ref.usage == "question":
            question |= (
                manual or ref.quote == card.question or clean_list_prefix(ref.quote) == card.question
            )
        if ref.role == "assistant" and ref.usage == "support":
            support |= manual or ref.quote == card.answer or clean_list_prefix(ref.quote) == card.answer
    if "\n" in card.answer:
        # Multi-step replies must follow one original passage. Tuple order
        # alone cannot prove the order of the underlying character spans.
        steps = [ref for ref in card.evidence if ref.role == "assistant" and ref.usage == "support"]
        if any(a.ref != b.ref or a.end > b.start for a, b in pairwise(steps)):
            return None
        if not support and len(steps) > 1:
            support = card.answer == "\n".join(e.quote for e in steps) or card.answer == "\n".join(
                clean_list_prefix(e.quote) for e in steps
            )
    if not (question and support):
        return None
    return StudySource(_current_quotes(card) if manual else card, text)


def definition_tail(tail: str) -> bool:
    # English predicates require a word break. Chinese text may be spaced.
    tail = tail.lstrip('”」》"、，,')
    start = _DEFINITION.match(tail) or _DEFINITION.match(tail.lstrip())
    return bool(start and len(start.string[start.end() :].strip("。,. ")) >= 3)


def defines(label: str, evidence: Evidence, *, checked: str = "") -> bool:
    if evidence.role != "assistant" or evidence.usage not in {"support", "reason"}:
        return False
    body = original = literal(evidence.quote)
    # English nouns may acquire a single initial capital at sentence start.
    names = (label, label.capitalize()) if len(label) >= 3 and label.islower() else (label,)
    if not body.startswith(names):
        body = DEFINITION_PREFIX.sub("", body, count=1).lstrip('“「《" ')
    if not body.startswith(names):
        return False
    # Only reuse a check on the identical, whole quotation from this call.
    return definition_tail(body[len(label) :]) and (original == checked or not mention_only(original))


def spelling_report(text: str) -> bool:
    """A word misspelled in a particular text does not define its referent."""
    report = _SPELLING_REPORT.fullmatch(text.rstrip(".。!！ "))
    if not report or _EXPLICIT_DEFINITION.search(text) or _GENERAL_TEXT.search(text):
        return False
    place = report["place"] or report["source"]
    return bool(
        place.endswith("上")
        or place.casefold().startswith("the ")
        or _LOCATION.search(place)
        or _SPECIFIC_TEXT.search(place)
    )


def mention_only(text: str) -> bool:
    return bool(
        "?" in text
        or "？" in text
        or text.rstrip("。.！! ").endswith(("吗", "呢", "么"))
        or _MENTION.search(text)
        or spelling_report(text)
        or _LABEL_ONLY.search(text.rstrip(".。!！ "))
        or _reports_use(text)
        or _REFERENCE_ONLY.fullmatch(text)
    )
