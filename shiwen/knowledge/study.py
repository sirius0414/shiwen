"""Context gates for prerequisite suggestions. Never use these to merge knowledge."""

from __future__ import annotations

import re
import sys
from collections.abc import Hashable, Iterator
from dataclasses import dataclass, field
from itertools import pairwise
from typing import TYPE_CHECKING

from .policy import TOPICS
from .text import identifier

if TYPE_CHECKING:
    from .wiki import ArticleNote


# Only use subject cues present in the supplied text. A predicted topic, the
# study term alone, or a common word like "index" cannot establish a setting.
_CUES = {
    "computing": r"计算机|软件|应用程序|程序设计|编程|编译|电脑|操作系统|环境变量|循环变量|局部变量|数组|函数调用|代码|"
    r"\b(?:computers?|computing|workstations?|software|programs?|programming|compilers?|(?:local|loop|environment) variables?|arrays?|source code|subroutines?)\b",
    "databases": r"数据库|数据表|查询计划|数据行|关系表|\b(?:databases?|sql|queries|query plan)\b",
    "numerical": r"数值|数列|排序|有序序列|数轴|数集|数据集|数表|数理|算术|数学|"
    r"\b(?:mathematics|arithmetic|numeric(?:al)?|ordered sequences?|number lines?|datasets?)\b",
    "trees": r"二叉树|查找树|平衡树|树结构|\b(?:binary|search|balanced) trees?\b",
    "graphs": r"图论|邻接(?:矩阵|表)|(?:有向|无向|加权|拓扑|网络|二分)图|"
    r"\b(?:graph theory|adjacency (?:list|matri(?:x|ces))|(?:directed|undirected|weighted|bipartite) graphs?|network diagrams?)\b",
    "sets": r"集合论|集合的?(?:语言|运算|元素|关系)|(?:两|多|不同|有限|空)个?集合|子集|"
    r"\b(?:set theory|membership of a set|subsets?|two sets|set operations?)\b",
    "duration": r"时间单位|时长|计时|钟表|秒针|时针|分针|表盘|"
    r"\b(?:stopwatches|stopwatch|units? of time|clocks?|time units?|chronometers?|elapsed time)\b",
    "capacity": r"容量单位|容积|体积|量杯|液量|(?:\d|[一二三四五六七八九十半])(?:升|毫升|公升)(?:的|水|液体)|"
    r"\b(?:measuring cups?|lit(?:er|re)s?|millilit(?:er|re)s?|fluid ounces?|volume units?)\b",
    "fractions": r"分数(?:线|单位|运算)?|分母|等分|份数|"
    r"\b(?:fractions?|denominators?|equal parts?|fraction bar)\b",
    "music": r"音乐|乐理|乐谱|乐曲|旋律|和弦|音符|乐器|节拍|拍子|和声|歌声|歌手|节奏|合唱|演唱|钢琴|提琴|"
    r"\b(?:music(?:al)?|melod(?:y|ies|ic)|chords?|musicians?|harmony|octaves?|rhythm|singing|singers?|vocals?|choirs?|"
    r"pianos?|violins?|violas?|cellos?|guitars?|trombones?|orchestras?|musical notation|steady beat|beats? per minute)\b",
    "printing": r"印刷|排版|基线|打印|印刷品|行文|字体|字形|字间|版式|[一两几多]行字|文字(?:的)?基线|相邻文字(?:之间)?|排(?:列)?(?:一段|两行)?文字|\b(?:typography|typesetting|print(?:ing|ers?)|fonts?|typefaces?|glyphs?|baselines?|letterforms?|lines? of (?:type|text)|spac(?:ing|e) between (?:letters|lines)|arrange (?:a |this |the )?line|page of text)\b",
    "books": r"书籍|书末|书后|工具书|词典|书本|页码|出版|(?<!天)文学|"
    r"\b(?:books?|publishing|literature|literary|dictionar(?:y|ies)|encyclopedias?)\b",
    "geography": r"(?<!控)制图|地理|地图|地形|等高线|海拔|地势|\b(?:maps?|cartography|contours?|relief shading|sea level|height|geograph\w*|topograph\w*)\b",
    "geology": r"岩石|石头|矿物|矿石|晶体|地质|地层|山崖|地壳|结晶|沉积岩|"
    r"\b(?:geolog\w*|crystals?|minerals?|rocks?|sandstone|sediment\w*)\b",
    "fluids": r"液体|气体|流体|液面|水面|液滴|水滴|气泡|浮力|表面张力|水压|"
    r"(?:水|油|墨汁)(?:沿着?|顺着?)[^。！？，,；;\n]{1,16}(?:流|移动|渗|爬升)|"
    r"\b(?:liquids?|fluids?|gases|droplets?|buoyant|hydraulics?|displac\w+ (?:air|water)|surface tension|(?:water|oil|ink) (?:flows|seeps|travels) (?:along|through|into))\b",
    "motion": r"受力|矢量|物体|推力|加速|动量|牛顿|引力|重力|速度|运动方向|"
    r"\b(?:acceleration|momentum|gravity|friction|velocity|vector sum|newtons?)\b",
    "waves": r"光线|光源|光学|波长|光束|声波|电磁波|机械波|波动(?:理论|方程|光学)|波速|波形|折射|"
    r"\b(?:(?:bend\w*|refract\w*|visible|scatter\w*) light|light beams?|rays?|lenses|lens|waves?|waveforms?|wavelengths?|optics|beam of light)\b",
    "garden": r"花园|花坛|植株|种植|园艺|植物|果树|盆栽|浇水|菜园|树苗|"
    r"\b(?:plant(?:s|ing)?|garden(?:s|ing)?|botany|seedlings?|foliage|flower beds?)\b",
    "calendar": r"公历|农历|历法|日历|闰年|平年|\b(?:calendars?|leap years?|weekdays?)\b",
    "electricity": r"电路|电压|电流|电阻|电荷|电池|电源|电学|\b(?:electri\w+|voltage|batter(?:y|ies)|circuits?|electricians?|bulbs?)\b",
    "ocean": r"海洋|海水|海平面|潮汐|海上|航海|\b(?:oceans?|seas?|rivers?|sailors?|nautical|maritime|seabed)\b",
    "literature": r"小说|韵律|诗歌|诗词|韵脚|修辞|叙事|\b(?:poe(?:m|ms|try|tic)|novels?|rhymes?|rhetoric|literary)\b",
    "performance": r"表演|戏剧|话剧|舞台|演员|观众|戏曲|喜剧|幽默|笑料|笑话|\b(?:drama|stage acting|performers?|actors?|theat(?:er|re))\b",
    "audio": r"听觉|声学|扬声器|响度|扩音器|声压|声强|\b(?:acoustics?|decibels?|loudness|loudspeakers?|sound pressure|audio)\b",
    "cinema": r"电影|影片|剪辑|银幕|运镜|\b(?:cinema|movies?|film(?:making| editing)?)\b",
    "imaging": r"数字图像|图像处理|像素|分辨率|图层|\b(?:digital imaging|image processing|image layers?|pixels?|image sensors?)\b",
    "art": r"绘画|素描|油画|水彩|画布|色调|色彩|"
    r"\b(?:painting|artwork|illustrations?|art|hues?|gr[ea]yscale|pigments?|paints?|watercolou?rs?|(?:in|of|on) (?:a |the )?(?:drawing|sketch))\b",
    "grammar": r"句法|语法|修饰语|句子|主语|谓语|宾语|\b(?:syntax|grammar|adjectives?|adverbs?|predicates?)\b",
    "weather": r"气象|天气|气候|气温|湿度|降雨|气压|水汽|云层|降水|大气|\b(?:climate|weather|meteorology|humidity|rainfall)\b",
    "astronomy": TOPICS["astronomy"].pattern.pattern
    + r"|月相|地球|太阳|月光|\b(?:solar|lunar|sunlight|sun|celestial|hemispheres?)\b",
    "mechanics": r"机械|力学|螺纹|齿轮|电机|带轮|传动|传递运动|\b(?:mechanics|mechanical|screw threads?|gears?|displacements?)\b",
    "economics": r"金融|经济学|证券|财务|市场价格|\b(?:financ(?:e|ial)|economic[s]?|accounting|stock market)\b",
    "chemistry": r"化学|化合物|化学式|分子式|元素周期表|\b(?:chemistry|chemical|compounds?|periodic table)\b",
}
_FIELDS = {name: re.compile(cue, re.IGNORECASE) for name, cue in _CUES.items()}
_FIELDS.update(
    {
        name: TOPICS[name].pattern
        for name in (
            "optics",
            "calculus",
            "geometry",
            "probability",
            "food",
            "language",
        )
    }
)

_RELATION_DIAGRAM = re.compile(
    r"(?:关系|连接|连通性|邻接)(?:的)?图|"
    r"\b(?:(?:relationship|connectivity|dependency) diagrams?|(?:diagram|graph) of (?:relationships|connections|dependencies))\b",
    re.IGNORECASE,
)
_CONNECTED = re.compile(
    r"相连|连成|可达|连通|路径|\b(?:linked|(?:dis)?connected|(?:un)?reachable|paths?)\b",
    re.IGNORECASE,
)

_EN_POST = re.compile(
    r"(?P<question>.+?)\s+(?:in|for|on|within|under|during|at|used (?:with|in|on|by))"
    r"\s+(?:(?:an?|the)\s+)?(?P<field>[^?？]{2,46})$",
    re.IGNORECASE,
)
# In "the meaning of a noun" the grammatical wrapper supplies no field.
# Object qualifiers apply only to a named head, after more explicit contexts.
_EN_OBJECT = re.compile(
    r"^(?P<question>(?:(?:what is|define|explain) )?(?:(?:the|an?) )?"
    r"(?!(?:meaning|definition|sense|idea|concept|purpose|name|use|function) of )"
    r"[a-z][a-z-]{1,30}) of (?:an?|the) (?P<field>[\w -]{2,46})$",
    re.IGNORECASE,
)
_EN_PRE = re.compile(
    r"^in\s+(?:(?:an?|the)\s+)?(?P<field>[^,，]{2,42})[,，]\s*(?P<question>.+)$", re.IGNORECASE
)
_EN_INFIX = re.compile(
    r"^(?P<question>(?:what (?:does|do)|how (?:is|are)) .{2,64}?)\s+"
    r"(?:in|within|for|on)\s+(?:(?:an?|the)\s+)?(?P<field>[^?？,，]{2,46})"
    r"(?P<suffix> (?:mean|refer to|signify|defined))$",
    re.IGNORECASE,
)
_CN_LEAD = re.compile(r"^(?:在|就)?(?P<field>[\w -]{2,24}?)(?:中|里|领域)[，,]\s*(?P<body>.+)$")
_CN_INFIX = re.compile(r"^(?P<question>[\w -]{1,32}?)在(?P<field>[\w -]{2,24}?)(?:中|里)$")
_ASIDE = re.compile(
    r"一般|这里|本文|上文|本题|这段话|这种情况|(?:this|the|our) (?:case|example|context|text)|"
    r"general|short|brief|other words|fact|practice|summary",
    re.IGNORECASE,
)
# Topic naming and evidence of an explanation have different requirements.
# A term in "Why is X highlighted?" may name a topic, but the answer need not
# explain X. Keep this grammar separate from the one used for topic identity.
_CN_PREFIX = r"^(?:请问[，,]?\s*)?(?:什么(?:是|叫(?:作|做)?)|何为|怎样理解|如何理解|请解释(?:一下)?|解释一下|怎样定义|如何定义|怎样解释|如何解释|请你?定义(?:一下)?|定义一下)"
_CN_OPENING = re.compile(_CN_PREFIX)
_CN_SUFFIX = (
    r"(?:具体)?(?:是什么意思|是什么|指(?:代)?什么|指的是什么|表示什么|"
    r"(?:怎么|如何|怎样)(?:理解|解释|定义)|作何解释|有什么(?:含义|意义)|"
    r"的(?:意思|意义|含义|本义|定义|用途|作用|原理)是什么)"
)
ASKS_MEANING = re.compile(
    _CN_PREFIX + r"\s*(.{1,42})$|^(?:请问[，,]?\s*)?(.{1,42}?)" + _CN_SUFFIX + r"$"
    r"|^(?:(?:(?:can|could|would) you (?:please )?|please )?"
    r"(?:explain|define|describe)(?: the meaning of)?|what (?:is|are)(?: meant by)?|what do we mean by)\s+(.{2,86})$"
    r"|^how (?:is|are) (?:the )?(?:term|word|expression) (.{2,64}?) used$"
    r"|^how (?:is|are) (.{2,64}?) defined$"
    r"|^how (?:would|do) you define (.{2,64})$"
    r"|^what (?:does|do)\s+(.{2,64}?)\s+(?:mean|refer to|signify|denote|stand for)$"
    r"|^how (?:does|do)\s+(.{2,64}?)\s+(?:work|function)$",
    re.IGNORECASE,
)
_CN_PRE = re.compile(
    r"^(?P<prep>在|从)?(?P<field>[\w -]{2,24}?)(?:中|里|领域|学科)"
    r"(?P<delimiter>(?:(?:所)?(?:说|指|讲|提到))?的|[，,]|\s+)?\s*(?P<question>.+)$"
)
_CN_POST = re.compile(
    r"^(?P<word>[^，,？?]{1,30}?)在(?P<field>[\w -]{2,24}?)(?:中|里)(?:的)?"
    rf"(?P<suffix>{_CN_SUFFIX})$"
)
_COMPOUND_CONTEXT = re.compile(
    r"借用|活动|讲义|例句|课程|(?<=\w)[和与及](?=\w)|"
    r"\b(?:of|and|for|or|with|course|project|lesson)\b",
    re.IGNORECASE,
)


def context_fields(*quotes: str) -> tuple[str, ...]:
    """Small set of explicit field markers, independent of locale and ranking."""
    text = "\n".join(quotes)
    fields = tuple(name for name, cue in _FIELDS.items() if cue.search(text))
    if (
        "printing" not in fields
        and re.search(r"\btype sizes?\b", text, re.IGNORECASE)
        and re.search(r"\b(?:page|layout|print|font|label|poster|text|design)\b", text, re.IGNORECASE)
    ):
        fields = (*fields, "printing")
    if "graphs" not in fields and _RELATION_DIAGRAM.search(text) and _CONNECTED.search(text):
        return (*fields, "graphs")
    return fields


def _general_field(name: str) -> str:
    """Allow a qualified subject to use a definition in the parent field only."""
    name = re.sub(
        r"^(?:English|Chinese)\s+(?=phonetics$|grammar$|syntax$)", "", name, flags=re.IGNORECASE
    )
    name = re.sub(r"^(?:digital|print|web)\s+(?=typography$)", "", name, flags=re.IGNORECASE)
    name = re.sub(r"^(?:平面|立体)(?=几何$)|^(?:汉语|英语|中文|英文)(?=语法$)", "", name)
    return re.sub(r"^(音乐|music)(?:理论| theory)$", r"\1", name, flags=re.IGNORECASE)


def _field_key(name: str) -> str:
    return identifier("field", name.lower() if name.istitle() or name == name.capitalize() else name)


def _field_name(name: str) -> tuple[str, ...]:
    """Match a named context outside the built-in subjects by exact label."""
    name = " ".join(name.split())
    general = _general_field(name)
    return (_field_key(name), *(key for key, cue in _FIELDS.items() if cue.fullmatch(general)))


def _split_context(question: str) -> tuple[str, str | None]:
    """Split a possible field qualifier without losing the full question."""
    text = re.sub(r"^请问[，,]?\s*", "", question.rstrip("?？!！。. "))
    match = (
        _EN_PRE.fullmatch(text)
        or _EN_INFIX.fullmatch(text)
        or _EN_POST.fullmatch(text)
        or _EN_OBJECT.fullmatch(text)
    )
    if match:
        short = match["question"] + (match["suffix"] if match.re is _EN_INFIX else "")
    elif match := _CN_POST.fullmatch(text):
        short = match["word"] + match["suffix"]
    else:
        # Keep the question opener separate so location particles inside a
        # noun cannot cause the opener itself to be interpreted as a field.
        opening = _CN_OPENING.match(text)
        prefix = opening[0] if opening else ""
        match = _CN_PRE.fullmatch(text[len(prefix) :])
        if not match or re.search(r"如何|怎样|为什么|为何|什么|怎么", match["field"]):
            return text, None
        short = prefix + match["question"]
    name = match["field"]
    if len(name.split()) > 4 or _COMPOUND_CONTEXT.search(name):
        return text, None
    if match.re is _CN_PRE and not (match["prep"] or match["delimiter"]):
        return text, None
    return short, " ".join(name.split())


def definition_context(question: str) -> tuple[str, tuple[str, ...] | None]:
    short, name = _split_context(question)
    return short, _field_name(name) if name else None


def _reply_field(name: str) -> tuple[str, ...] | None:
    if len(name.split()) > 4 or _COMPOUND_CONTEXT.search(name) or _ASIDE.fullmatch(name):
        return None
    return _field_name(name)


def reply_context(answer: str) -> tuple[str, tuple[str, ...] | None]:
    """Always examine the subject after a leading prepositional clause."""
    if match := _EN_PRE.fullmatch(answer):
        return match["question"], _reply_field(match["field"])
    if match := _CN_LEAD.fullmatch(answer):
        return match["body"], _reply_field(match["field"])
    return answer, None


def subject_context(subject: str) -> tuple[str, tuple[str, ...] | None]:
    match = _EN_POST.fullmatch(subject) or _EN_OBJECT.fullmatch(subject) or _CN_INFIX.fullmatch(subject)
    if match:
        return match["question"], _reply_field(match["field"])
    return subject, None


def answer_subject(subject: str, restriction: tuple[str, ...], asked: list[str]) -> str:
    """Allow the answer to repeat the exact discipline from the question."""
    short, name = _split_context(subject)
    if name and _field_key(name) == restriction[0]:
        return short
    for term in asked:
        prefix = subject.removesuffix(" " + term)
        if prefix != subject and _field_key(prefix) == restriction[0]:
            return term
    return subject


def compound_heads(phrase: str) -> Iterator[tuple[str, str]]:
    """Possible field and noun boundaries. Callers must verify both halves."""
    if re.fullmatch(r"[\u3400-\u9fff]{4,42}", phrase):
        for cut in range(2, min(len(phrase) - 1, 25)):
            yield phrase[:cut], phrase[cut:]
    elif _ORDINARY_WORDS.fullmatch(phrase):
        for match in re.finditer(" ", phrase):
            yield phrase[: match.start()], phrase[match.end() :]


def abbreviated_subject(asked: list[str], subject: str) -> tuple[str, ...] | None:
    """The answer names the head verbatim, leaving its modifier in the question."""
    for phrase in asked:
        for prefix, noun in compound_heads(phrase):
            if noun == subject:
                return _field_name(prefix)
    return None


_WORDS = re.compile(r"[a-z]{4,}|[\u3400-\u9fff]+")
_COMMON_WORDS = """
about after almost also among another around because before being below between both called
could describe different does each even every example first from have help into just kind know
learn make many means more much must need only other over part point question refers right
same should show some such term than that their them then there these they this those through
time under understand used using very what when where which while will with would your
define defined definition during else explain like mean meaning often relative still theory
"""
_STOP = frozenset(_COMMON_WORDS.split())
_STOP_PAIRS = frozenset(
    [
        "各自",
        "展开",
        "理论",
        "不同",
        "方法",
        "情况",
        "通过",
        "过程",
        "表示",
        "说明",
        "概念",
        "相同",
        "解释",
        "定义",
        "意思",
        "含义",
        "理解",
    ]
)
_PARTICLES = frozenset(
    "的地得是了我你它他她们这那被把所与或和并再为什么会要想怎样如在以有对因而上下一二三几其从个让先只之能到用中里不很更同出于来去指当"
)
_PREREQUISITE_TEXT = re.compile(
    r"^(?:需要)?先(?:学习|理解|懂得)|^(?:you need to )?first (?:understand|learn)", re.IGNORECASE
)
_STUDY_ACTIVITY = re.compile(
    r"复习|预习|阅读|读懂|学习|掌握|练习|例子|例题|示例|讲义|教材|课文|本章|章节|概念|术语|"
    r"\b(?:chapters?|lessons?|courses?|notes?|examples?|exercises?|terms?|concepts?|"
    r"study(?:ing)?|review(?:ing)?|read(?:ing)?|practice|practi[cs]ing|master(?:ing)?)\b",
    re.IGNORECASE,
)
_NO_FIELD = re.compile(
    r"(?:这里|原文|题目|材料|例题|这段话|题干|本题)?(?:并没[有]?|没[有]?|未|没有|尚未|不)"
    r"(?:说明|透露|指出|给出|交代|提供|指明|指定)(?:更多|具体|是哪个|所属|足够的?|相应的?)?"
    r"(?:学科|背景|上下文|语境|领域|含义)|"
    r"(?:具体|准确)?(?:含义|意思|词义|解释)(?:取决于|要看|需看)(?:具体|所在)?(?:学科|背景|语境|上下文|领域)|"
    r"(?:建议|可以)?(?:先|再)?(?:读|看|阅读|复习)(?:一遍|一下)?(?:材料|例子|讲义|课文|原文|教材)|"
    r"(?:the |this )?(?:text|passage|lesson|exercises?|notes?|example|question|prompt) "
    r"(?:(?:does?|did) not (?:specify|identify|indicate|state)|(?:offers?|gives?|provides?) no)"
    r" (?:(?:further|additional|specific|the|a) )?(?:context|field|subject|background)|"
    r"(?:the )?(?:exact )?(?:meaning|sense|definition|interpretation) (?:depends on|varies with) "
    r"(?:the )?(?:field|context|subject|discipline)|"
    r"(?:the )?(?:surrounding |original |relevant )?(?:context|background|subject|field|meaning)"
    r" (?:is|was) (?:missing|unclear|unknown|unavailable|absent|not (?:given|specified))|"
    r"(?:re)?read (?:the |this )?(?:handout|notes?|passage|chapter|examples?)(?: again)?",
    re.IGNORECASE,
)


def _detail_text(text: str) -> str:
    """A statement that context is missing is not subject matter."""
    return "\n".join(
        piece
        for clause in re.split(r"[。！？.!?;\n；]", text)
        if (piece := clause.strip()) and not _NO_FIELD.fullmatch(piece)
    )


def _words(text: str) -> tuple[str, ...]:
    """Keep a bounded vocabulary of independent context, never sentence text."""
    result = {}
    for word in _WORDS.findall(text.lower()):
        if word.isascii():
            if word in _STOP:
                continue
            if word.endswith("s") and len(word) > 4 and not word.endswith(("ss", "is", "us")):
                word = word[:-1]
            if word not in _STOP:
                result[word] = None
        else:
            for a, b in pairwise(word):
                if a not in _PARTICLES and b not in _PARTICLES and a + b not in _STOP_PAIRS:
                    result[a + b] = None
                if len(result) >= 24:
                    break
        if len(result) >= 24:
            break
    return tuple(result)


def _without_labels(text: str, terms: tuple[str, ...]) -> str:
    for term in sorted(terms, key=len, reverse=True):
        value = re.escape(term)
        if term.isascii():
            value = rf"(?<![A-Za-z0-9_]){value}(?![A-Za-z0-9_])"
        text = re.sub(value, " ", text, flags=re.IGNORECASE)
    return text


# Two different descriptions can express the same relation. These patterns
# only corroborate a separate word. They never establish a discipline.
_EXTREMES = (
    ("minimum", "maximum"),
    ("nearest", "farthest"),
    ("smallest", "largest"),
    ("shortest", "longest"),
    ("lowest", "highest"),
    ("earliest", "latest"),
    ("slowest", "fastest"),
    ("coldest", "hottest"),
    ("最小", "最大"),
    ("最少", "最多"),
    ("最低", "最高"),
    ("最短", "最长"),
    ("最早", "最晚"),
    ("最慢", "最快"),
    ("最冷", "最热"),
    ("下限", "上限"),
)
_EXTREME_WORD = re.compile(
    "|".join(rf"\b{word}\b" if word.isascii() else word for pair in _EXTREMES for word in pair),
    re.IGNORECASE,
)
_DEPICT = re.compile(
    r"描绘|描画|绘制|画(?:成|出|在)|绘图|写生|"
    r"\b(?:draw(?:ing|n|s)?|depict(?:ion|ing|ed|s)?|represent(?:ation|ing|ed|s)?|sketch(?:es|ing|ed)?)\b",
    re.IGNORECASE,
)
_MEDIUM = re.compile(
    r"纸上|纸面|画布|画面|屏幕|平面|"
    r"\b(?:canvas|paper|pages?|screens?|flat surfaces?|picture planes?)\b",
    re.IGNORECASE,
)
# A definition in the right field may still describe the inverse operation.
# Require both endpoints to be stated. A lone "to" cannot supply a direction.
_DIRECTION = re.compile(
    r"\bfrom\s+(?:(?:a|an|the)\s+)?(?P<left>[\w-]{1,24}(?: [\w-]{1,24}){0,2}?)"
    r"\s+(?:to|into)\s+(?:(?:a|an|the)\s+)?(?P<right>[\w-]{1,24}(?: [\w-]{1,24}){0,2})"
    r"(?=\s*(?:[?.!,;:\n]|$))"
    r"|(?:从|由)(?P<start>[\w-]{1,16}?)(?:(?:转移|移动|转换|转化|输送|传递|迁移|切换|复制|拷贝|流|运|移|传|转|寄|送)?[到至]|变成|转成)"
    r"(?P<end>[\w-]{1,16}?)(?=时|后|[吗呢？。！，；：,;?!\n]|$)",
    re.IGNORECASE,
)
_EXCLUSIVE = re.compile(
    r"\b(?:for|in|on|under) (?:the )?([\w-]{2,24}(?: [\w-]{2,24}){0,3}?) (?:use )?only\b|"
    r"\b(?:only (?:for|in|on|under)|limited to) (?:the )?([\w-]{2,24}(?: [\w-]{2,24}){0,3}?)"
    r"(?=\s*(?:use\b|[?.!,;:\n]|$))|"
    r"(?:仅限于?|只(?:适用|用于)于?)([\w-]{1,18}?)(?=使用|适用|时|下|[吗呢？。！，；：,;?!\n]|$)",
    re.IGNORECASE,
)


def _constraints(text: str) -> dict:
    """Retain comparable boundaries as vetoes only, never as positive evidence."""
    pairs = {}
    for match in _DIRECTION.finditer(text):
        origin, destination = (identifier("endpoint", v) for v in match.groups() if v)
        if origin != destination:
            pairs[origin, destination] = None
        if len(pairs) == 4:
            break
    limits = {
        identifier("exclusive", next(v for v in m.groups() if v)) for m in _EXCLUSIVE.finditer(text)
    }
    return {"study_direction": tuple(pairs), "study_only": tuple(sorted(limits))[:4]}


def _clues(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Count a phrase only once, even when several of its words overlap."""
    extrema = {m[0].lower() for m in _EXTREME_WORD.finditer(text)}
    roles = []
    if extrema and any(a in extrema and b in extrema for a, b in _EXTREMES):
        roles.append("endpoints")
        text = _EXTREME_WORD.sub(" ", text)
    if _DEPICT.search(text) and _MEDIUM.search(text):
        roles.append("depiction")
        text = _MEDIUM.sub(" ", _DEPICT.sub(" ", text))
    return _words(text), tuple(roles)


# A definition can use language from a neighbouring discipline. This only
# prevents a false veto. These words cannot establish a link on their own.
_RELATED_VOCABULARY = {
    "motion": {"duration", "numerical", "mechanics"},
    "mechanics": {"motion", "fluids"},
    "music": {"audio", "waves"},
    "audio": {"waves"},
    "optics": {"waves", "geometry"},
    "waves": {"optics"},
    "computing": {"numerical", "trees", "graphs", "databases"},
    "capacity": {"fluids", "numerical", "geometry"},
    "duration": {"numerical", "calendar"},
    "fractions": {"numerical"},
    "graphs": {"numerical", "trees", "computing"},
    "databases": {"numerical", "trees", "computing"},
    "trees": {"computing"},
    "calculus": {"numerical", "geometry"},
    "probability": {"numerical"},
    "geometry": {"numerical"},
    "geography": {"geometry"},
    "grammar": {"language"},
    "language": {"grammar"},
}


def compatible_reply(restriction: tuple[str, ...], answer: str, terms: tuple[str, ...]) -> bool:
    """Check an explicit context before accepting a definition of its subject."""
    body, reply = reply_context(answer)
    if reply and reply[0] != restriction[0]:
        return False
    return _compatible_fields(restriction, set(context_fields(_without_labels(body, terms))))


def _compatible_fields(restriction: tuple[str, ...], cues: set[str]) -> bool:
    required = set(restriction[1:])
    if not required:
        return True
    if not cues or required & cues:
        return True
    return any(cues <= _RELATED_VOCABULARY.get(key, set()) for key in required)


def study_context(
    question: str,
    answer: str,
    reason: str,
    terms: tuple[str, ...],
    *,
    instructions: tuple[str, ...] = (),
    conditions: tuple[str, ...] = (),
    exceptions: tuple[str, ...] = (),
) -> dict:
    """Use a named discipline first, then the specific topic of the reply."""
    short, explicit = _split_context(question)
    parent = ""
    if explicit and (
        _EN_PRE.fullmatch(question.rstrip("?？!！。. "))
        or not _EN_POST.fullmatch(question.rstrip("?？!！。. "))
        or ASKS_MEANING.fullmatch(short)
    ):
        field = _field_key(explicit)
        general = _general_field(explicit)
        if explicit != general:
            parent = _field_key(general)
    else:
        field = ""
    prompt = _without_labels(question, terms)
    detail = _without_labels(
        "\n".join(
            t for t in (answer, reason) if t not in instructions and not _PREREQUISITE_TEXT.match(t)
        ),
        terms,
    )
    # An instructional clause may name the discipline, but telling someone
    # to learn or look up a term is not a second clue about its meaning.
    headings = context_fields(prompt, _without_labels("\n".join(instructions), terms))
    content = context_fields(detail)
    # A book catalog in a database can mention both publishing and computing.
    # Do not give incidental subject words precedence over the actual answer.
    if len(headings) > 1 and content:
        fields = content
    else:
        fields = tuple(dict.fromkeys((*headings, *content)))
    # Context comes from what the person is studying. Repeated directions to
    # read a chapter or review an example do not identify a sense of a word.
    detail = _STUDY_ACTIVITY.sub(" ", _detail_text(detail))
    words, patterns = _clues(detail + "\n" + _STUDY_ACTIVITY.sub(" ", prompt))
    return {
        "study_fields": fields,
        "study_detail": content,
        "study_frame": field,
        "study_parent": parent,
        # The same wording may describe incompatible cases. Keep the boundary
        # between prerequisites and exceptions in the statement identity.
        "study_statement": identifier(
            "definition", answer, reason, len(conditions), *conditions, *exceptions
        ),
        # A bare instruction may still invite a comparison of homonyms. Once
        # a setting or a distinct explanation is present, ground every option
        # in that context instead of filling empty slots by recency.
        "study_focused": bool(field or fields or patterns or _words(detail)),
        "study_words": words,
        "study_patterns": patterns,
        **_constraints("\n".join((question, answer, reason, *conditions, *exceptions))),
    }


_ORDINARY_WORDS = re.compile(r"[A-Za-z][a-z]{2,}(?:[ -][A-Za-z][a-z]{1,}){1,5}")
_HEADING = re.compile(r"[A-Z]{4,}(?: [A-Z]{4,}){1,5}")


def study_key(term: str) -> str:
    """Permit sentence and title case for spelled-out words only.

    Never use this key for topic IDs, source matching, or knowledge identity.
    Mixed-case names, abbreviations, formulae and short units stay literal.
    """
    return term.lower() if _ORDINARY_WORDS.fullmatch(term) or _HEADING.fullmatch(term) else term


def _specific_name(term: str) -> bool:
    """An intact multi-word concept or case-sensitive identifier is stronger than a bare word."""
    return bool(
        re.fullmatch(r"[A-Za-z]{2,}(?:[ -][A-Za-z]+){1,6}", term)
        or re.fullmatch(r"[A-Z]{3,}|[A-Za-z]+[a-z][A-Z][A-Za-z]+", term)
    )


@dataclass(slots=True)
class MaskBudget:
    """Extra sparse masks retained across all terms in one projection."""

    remaining: int = 2 * 1024 * 1024

    def reserve(self, mask: int) -> bool:
        size = sys.getsizeof(mask, self.remaining + 1)
        if size > self.remaining:
            return False
        self.remaining -= size
        return True


@dataclass(slots=True)
class _Postings:
    """Keep dense masks and a bounded set of costly sparse intersections."""

    rows: dict[Hashable, list[int] | int] = field(default_factory=dict)
    budget: MaskBudget | None = None

    def add(self, clue: Hashable, position: int) -> None:
        current = self.rows.get(clue)
        if current is None:
            self.rows[clue] = [position]
        elif isinstance(current, int):
            self.rows[clue] = current | (1 << position)
        else:
            current.append(position)

    def mask(self, clue: Hashable) -> int:
        current = self.rows.get(clue)
        if current is None:
            return 0
        if isinstance(current, int):
            return current
        if len(current) <= 8:
            mask = 0
            for position in current:
                mask |= 1 << position
        else:
            data = bytearray(1 + current[-1] // 8)
            for position in current:
                data[position // 8] |= 1 << (position % 8)
            mask = int.from_bytes(data, "little")
        # Construction precedes lookup. Leave rare words as short lists,
        # but avoid rebuilding long lists just below the density threshold.
        if mask.bit_length() <= 32 * len(current) or (
            len(current) > 8 and self.budget is not None and self.budget.reserve(mask)
        ):
            self.rows[clue] = mask
        return mask


def _meaning(note: ArticleNote) -> tuple[str, str, frozenset[str]]:
    # Equivalent copies may occupy many rows, but count as one choice.
    return (
        note.study_statement,
        note.study_frame,
        frozenset() if note.study_frame else frozenset(note.study_fields),
    )


@dataclass(slots=True)
class DefinitionIndex:
    """Rank all explanations of one term within one visibility and version scope.

    Each bit refers to one input in recency order. Intersect evidence before
    choosing examples, so a strong match cannot disappear behind newer partial
    hits. The desktop client, knowledge identity and grades never use this index.
    """

    notes: list[ArticleNote] = field(default_factory=list)
    positions: dict[str, int] = field(default_factory=dict)
    frames: _Postings = field(default_factory=_Postings)
    words: _Postings = field(default_factory=_Postings)
    phrases: _Postings = field(default_factory=_Postings)
    statements: _Postings = field(default_factory=_Postings)
    directions: _Postings = field(default_factory=_Postings)
    limits: _Postings = field(default_factory=_Postings)
    fields: dict[str, int] = field(default_factory=dict)
    patterns: dict[str, int] = field(default_factory=dict)
    required: dict[str, int] = field(default_factory=dict)
    modifiers: dict[str, int] = field(default_factory=dict)
    usable: int = 0
    framed: int = 0
    qualified: int = 0
    compound: int = 0
    classified: int = 0
    limited: int = 0
    budget: MaskBudget = field(default_factory=MaskBudget, kw_only=True)

    def __post_init__(self) -> None:
        for postings in (
            self.frames,
            self.words,
            self.phrases,
            self.statements,
            self.directions,
            self.limits,
        ):
            postings.budget = self.budget

    def add_compound(self, note: ArticleNote, prefix: str, frames: set[str] | None) -> None:
        """Check an entire modifier and exclude it from the corroborating words."""
        if note.knowledge_id in self.positions:
            return
        context = _field_name(prefix)
        detail = set(note.study_detail)
        if not _compatible_fields(context, detail):
            return
        named = frames and context[0] in frames
        shared = detail.intersection(context[1:])
        if not named and not shared:
            return
        position = 1 << len(self.notes)
        self.compound |= position
        for name in shared:
            self.modifiers[name] = self.modifiers.get(name, 0) | position
        modifier = set(_words(prefix))
        self.add(
            note.model_copy(
                update={
                    "study_frame": context[0],
                    "study_words": tuple(w for w in note.study_words if w not in modifier),
                }
            )
        )

    def add(self, note: ArticleNote) -> None:
        if note.knowledge_id in self.positions:
            return
        position = len(self.notes)
        self.positions[note.knowledge_id] = position
        self.notes.append(note)
        flag = 1 << position
        if note.usable:
            self.usable |= flag
        if note.study_frame:
            self.framed |= flag
            self.frames.add(note.study_frame, position)
        self.statements.add(_meaning(note), position)
        for direction in note.study_direction:
            self.directions.add(direction, position)
        if note.study_only:
            self.limited |= flag
            for limit in note.study_only:
                self.limits.add(limit, position)
        for word in note.study_words:
            self.words.add(word, position)
        for pattern in note.study_patterns:
            self.patterns[pattern] = self.patterns.get(pattern, 0) | flag
        if note.study_fields:
            self.classified |= flag
        for name in note.study_fields:
            self.fields[name] = self.fields.get(name, 0) | flag
        if note.definition_fields:
            self.qualified |= flag
            for name in note.definition_fields[1:]:
                self.required[name] = self.required.get(name, 0) | flag
            # Keep a preposition that belongs to the complete term, e.g.
            # "change in velocity". The shorter head has no such exemption.
            for term in note.concept_terms:
                match = _EN_POST.fullmatch(term) or _EN_OBJECT.fullmatch(term)
                if (
                    match
                    and _specific_name(term)
                    and note.definition_fields[0] == _field_key(match["field"])
                ):
                    self.phrases.add(study_key(term), position)

    def _excluded(self, source: ArticleNote) -> int:
        excluded = 0
        position = self.positions.get(source.knowledge_id)
        if position is not None:
            excluded |= 1 << position
        for origin, destination in source.study_direction:
            excluded |= self.directions.mask((destination, origin))
        if source.study_only and self.limited:
            unmatched = self.limited
            for limit in source.study_only:
                unmatched &= ~self.limits.mask(limit)
            excluded |= unmatched
        return excluded

    def _levels(self, source: ArticleNote, term: str) -> tuple[int, ...]:
        """Disjoint masks in descending order of independent evidence."""
        remaining = ((1 << len(self.notes)) - 1) & ~self._excluded(source)

        exact = qualified = 0
        if source.study_frame:
            exact = remaining & self.frames.mask(source.study_frame)
            qualified = remaining & self.frames.mask(source.study_parent) & ~self.compound
            remaining &= ~self.framed
        left = set(source.study_fields)
        # Explicit qualifiers were checked in full above. For an unqualified
        # source, the modifier and the explanation must both identify its
        # subject, and a separate word must corroborate this below.
        possible = 0
        if not source.study_frame:
            for name in left:
                possible |= self.modifiers.get(name, 0)
        remaining &= ~self.compound | possible
        explicit = self.phrases.mask(study_key(term))
        shared = 0
        contains_left = remaining
        for name in left:
            explicit |= self.required.get(name, 0)
            shared |= self.fields.get(name, 0)
            contains_left &= self.fields.get(name, 0)
        qualified |= remaining & explicit
        remaining &= ~self.qualified
        if not remaining:
            return exact, qualified, 0, 0, 0, 0

        # Disjoint subjects cannot support one another. A held citation must
        # match the entire field set, including incidental fields.
        if left:
            remaining &= shared | ~self.classified
        equal = contains_left
        fits_detail = remaining
        for name, mask in self.fields.items():
            if name not in left:
                equal &= ~mask
            if name not in source.study_detail:
                fits_detail &= ~mask
        remaining &= self.usable | equal

        # Two independent words, or one plus a shared subject, establish a
        # stronger connection than an unqualified subject match.
        once = twice = 0
        for word in source.study_words:
            hits = self.words.mask(word)
            twice |= once & hits
            once |= hits
        remaining &= ~self.compound | once
        corroborated = shared
        for pattern in source.study_patterns:
            corroborated |= self.patterns.get(pattern, 0)
        contextual = remaining & (twice | (corroborated & once))
        remaining &= ~contextual
        topical = remaining & shared & (contains_left | fits_detail)
        remaining &= ~topical
        specific = remaining if _specific_name(term) else 0
        return exact, qualified, contextual, topical, specific, remaining & ~specific

    def _first(self, mask: int) -> ArticleNote:
        return self.notes[(mask & -mask).bit_length() - 1]

    def _choices(self, mask: int) -> tuple[ArticleNote, ArticleNote | None]:
        first = self._first(mask)
        others = mask & ~self.statements.mask(_meaning(first))
        return first, self._first(others) if others else None

    def lookup(self, source: ArticleNote, term: str) -> tuple[ArticleNote | None, tuple[str, ...]]:
        levels = self._levels(source, term)
        # A held citation may retire a reminder but never supersede usable
        # evidence. A tie between distinct meanings needs the reader's judgment.
        for visibility in (self.usable, ~self.usable):
            for band in levels[:-1]:
                if choices := band & visibility:
                    first, second = self._choices(choices)
                    if second is None:
                        return first, ()
                    return None, (first.knowledge_id, second.knowledge_id) if first.usable else ()
        possible = levels[-1] & self.usable
        # A definition limited to one discipline cannot answer an unspecified
        # question. It can be compared with other senses if the question has
        # no conflicting setting. This never enters a coverage or link band.
        if not (source.study_frame or source.study_fields or source.study_patterns):
            possible |= self.qualified & self.usable & ~self.compound & ~self._excluded(source)
        if not possible:
            return None, ()
        # A single clue can support manual inspection without implying that
        # the definition applies. Check each reference, including a sole hit.
        hints = 0
        if source.study_focused or possible.bit_count() > 1:
            for name in source.study_fields:
                hints |= self.fields.get(name, 0)
            for pattern in source.study_patterns:
                hints |= self.patterns.get(pattern, 0)
            for word in source.study_words:
                hints |= self.words.mask(word)
        if source.study_focused:
            possible &= hints
        options = []
        while possible and len(options) < 2:
            note = self._first((possible & hints) or possible)
            options.append(note.knowledge_id)
            possible &= ~self.statements.mask(_meaning(note))
        return None, tuple(options)
