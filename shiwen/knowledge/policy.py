"""Conservative bilingual rules for categorization and use of quoted evidence."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ..retrieval.terms import features
from .alignment import Alignment, Caution, assess, compact_explanation, direct_attribute
from .text import calculation_request, clean_list_prefix, identifier, literal, localized, normalized
from .types import ClaimKind, Locale

_REQUIRES = (
    r"(?<![按照的项种类不])要求(?=\s*[\w：:])(?!不同|之间|较高|较低|很高|很低|变化)"
    r"|(?<![不无])需要(?=\s*\w)|假定|以[^。！？\n]{1,70}为前提"
    r"|(?<!not )(?<!n't )(?<!n’t )\b(?:requires?|needs?(?! (?:of|are|is)\b)|"
    r"assumes?|presupposes?|depends? on|rel(?:y|ies) on)\b"
)
REQUIREMENT = re.compile(_REQUIRES, re.IGNORECASE)
_SCOPE_LIMIT = (
    r"(?<![不非])(?:只|仅)(?:适用|适合|限|用于|针对)|限定于|适用范围(?:是|为|[：:])"
    r"|只有[^。！？\n]{1,64}才"
    r"|(?<!not )(?<!n't )(?<!n’t )\b(?:limited|restricted|confined|specific|exclusive) to\b"
    r"|\b(?:only|exclusively|solely) (?:for|in|on|during|to|under|applies|works|holds|valid)\b"
    r"|\b(?:applies|works|holds|valid)\b[^.!?;\n]{0,96}\bonly\b"
)
SCOPE_LIMIT = re.compile(_SCOPE_LIMIT, re.IGNORECASE)
CONDITION = re.compile(
    r"只有|仅(?:当|在)|只要|除非|限定|如果|若|取决于|假设|必须"
    r"|(?:条件|前提)(?:是|为|在于|包括|如下|下|成立|满足|[：:])|前提条件"
    r"|(?:是|为|作为)(?:其|首要|必要|基本)?前提"
    r"|(?:必要|充分|先决|前置|满足|符合)(?:条件|前提)"
    r"|当[^。！？\n]{1,100}时(?!的)|在[^。！？\n]{1,32}时(?!的)"
    r"|\b(?:if|only|unless|when|provided|assuming|given|must|as long as)\b"
    rf"|{_REQUIRES}|{_SCOPE_LIMIT}",
    re.IGNORECASE,
)
EXCEPTION = re.compile(
    r"但是|不过|然而|例外|例子不|例证不|反例|即使|除非|不(?:能|保证|支持|适用|成立|一定|会|解决|可|得|允许)|"
    r"不代表|不要求|不需要|并非|未必|仍(?:会|然|可能)|无法|局限|限制(?!条件)|除外|不在此列|另当别论|否则|(?<!一)但(?!是)"
    r"|请勿|严禁|禁止|不要|不应"
    r"|另(?:行|作|做)(?:处理|安排|规定|计算|讨论|考虑|判断)|单独(?:处理|计算|考虑)"
    r"|\b(?:but|except|exceptions?|unless|however|even if|cannot|not|never|fails?|in contrast|on the other hand)\b"
    r"|\b(?:otherwise|excluding|instead(?!\s+of\b))\b"
    r"|(?<!\ba )(?<!\ban )(?<!\bthe )\bstill\b(?!-)"
    r"|\b[a-z]+n['’]t\b",
    re.IGNORECASE,
)
# A spelling error can be the subject of a report. Keep an explicit
# acknowledgement of a previous mistake distinct from the noun.
CORRECTION = re.compile(
    r"(?:我(?:们)?|刚才|上次|之前|此前|前面|[上前]文|回答|答复|回复|说法)"
    r"[中里]?(?:有|存在|出现了?)?(?:一[处个])?[拼抄誊书]?写错误|"
    r"^[拼抄誊书]?写错误(?=[。，：,.:！!]|$)|"
    r"更正|纠正|修正|勘误|说错|写错(?!误)|贴错|更改为|改为|改成|应为|应该是|实际上|并不是|此前有误|有误"
    r"|\b(?:correction|corrected|errata|actually|revise|"
    r"revised(?! (?:edition|version|draft|printing|release)\b)|mistaken|incorrect|"
    r"was wrong|should (?:be|read)|meant to say)\b",
    re.IGNORECASE,
)
ADVICE = re.compile(
    r"建议|推荐|可以先|可以考虑|可以试|(?<!执行)(?<!查询)计划(?:在|先|将|改|做|把|用|设|调整|部署)|拟定|准备|打算|最好|试试|应当"
    r"|\b(?:suggest\w*|recommend\w*|propose\w*|plan(?:ned)? to|consider|should|could try|try setting)\b",
    re.IGNORECASE,
)
OBSERVATION = re.compile(
    r"已(?:经|完成|设置|修改|执行|运行|部署|生效)|实测|结果显示|观察到|记录表明|测得|当前为|实际为"
    r"|\b(?:observed|measured|was set|ran|verified|executed|deployed|completed|recorded)\b",
    re.IGNORECASE,
)
EXPLANATION = re.compile(
    r"因为|因此|从而|由此|原因|这是|由于|所以|是指|意味着|导致|使得|避免|以便|便于|分散|"
    r"保证|减少|降低|提高|为了|解释|原理|能够|才能|取决于|是由|包含|本质|有助于|用于|可以"
    r"|\b(?:because|therefore|so that|which|means|requires?|lets?|allows?|helps?|"
    r"prevents?|reduces?|improves?|avoids?|ensures?|enables?|describes?|defines?|is an?|are)\b",
    re.IGNORECASE,
)
_EDUCATIONAL = re.compile(
    r"为什么|为何|如何|怎么|原理|机制|概念|定义|推导|区别|差异|何时|什么时候|解释|什么是|是什么|怎样|作用|"
    r"哪些|特性|特点|条件|好处|局限|关系|用途|优点|缺点|如何理解|能否|是否|对比|比较"
    r"|\b(?:why|how|what|when|which|whether|explain|compare|define|describe|difference|"
    r"relationship|purpose|mechanism|can|does)\b",
    re.IGNORECASE,
)
_PARAMETER = re.compile(
    r"多少|多长|多久|几秒|几次|几分钟|怎么设|设为|设成|配置值|参数值|具体数值|阈值|默认值"
    r"|\b(?:how (?:many|long|much)|what (?:value|size)|threshold|default value|set to)\b",
    re.IGNORECASE,
)
_TRANSIENT = re.compile(
    r"今天|昨天|明天|最新|现价|上周|本次|这次|刚才|此刻|这台|临时|演示用|现在的|本周|按钮.{0,6}颜色"
    r"|\b(?:today|yesterday|tomorrow|latest|current price|right now|this time|this week|"
    r"last week|temporary|for (?:the |this )?demo|button colou?r)\b",
    re.IGNORECASE,
)
_UNCERTAIN = re.compile(
    r"可能是|猜测|不确定|尚未(?![^，。？！\n]{1,18}时(?:[，,]|不(?:得|能|可|允许|应)|必须|请勿|严禁|禁止))|"
    r"未(?:确认|查清|证实|判明|见到|得出|找到|明确|核实|确定|核查)|尚无(?:定论|结论|证据)|"
    r"无法(?:判断|确认|核实)|待核实|没有足够|也许|推测|缺少证据|我不知道|"
    r"\b(?:i|we) (?:do not|don['’]t) know\b|"
    r"我不能回答|拒绝|未核实|未验证|不清楚|无法回答"
    r"|\b(?:perhaps|maybe|not sure|not enough|unknown|unverified|uncertain|might be|not yet (?:confirmed|verified|established|known)|"
    r"cannot (?:determine|confirm|answer)|unable to|i don['’]t know|no evidence|no record)\b",
    re.IGNORECASE,
)
_NO_ANSWER = re.compile(
    r"\b(?:i|we)(?: (?:cannot|can['’]t|can not|won['’]t|will not|am unable to|are unable to)"
    r"|['’](?:m|re) unable to) (?:(?:reliably|confidently|accurately|definitively) )?"
    r"(?:answer|tell|determine|confirm|say|verify|conclude|infer|identify|"
    r"(?:help|assist)(?: you)? with|"
    r"(?:give|provide) (?:an? |the )?(?:reliable |definitive |clear )?answer)\b"
    r"|\b(?:i|we) (?:do not|don['’]t) have (?:the |enough |sufficient )"
    r"(?:information|context|evidence|details|data)\b"
    r"|\b(?:information|notes?|sources?|instructions?|description|context|text|passage|materials?|"
    r"documents?|documentation|question|data|evidence) (?:does not|do not|doesn['’]t|don['’]t) "
    r"(?:say|state|specify|mention|provide|indicate|explain|include|establish)\b"
    r"|\b(?:i|we) have no (?:idea|answer|way (?:of knowing|to tell))\b"
    r"|\binsufficient (?:information|context|evidence|details|data) (?:for|to)\b"
    r"|\b(?:cannot be|can['’]t be|is not|isn['’]t|was not) "
    r"(?:determined|inferred|identified|verified|established|specified|given|stated) "
    r"(?:from|in|by) (?:the |this |these )?(?:[a-z]+ ){0,2}"
    r"(?:notes?|sources?|data|excerpt|details|passage|context|information|description|materials?)\b"
    r"|(?:资料|说明|材料|记录|问题|题干|原文|文档|上下文|信息)(?:中|里)?(?:并|还|尚)?"
    r"(?:没有|未)(?:给出|说明|指明|提及|提到|提供|列出|写明|明确)"
    r"|我(?:也|还)?答不上来|缺乏足够的?(?:信息|证据|资料|上下文)"
    r"|^(?:没有|未)(?:提供|给出)具体的?(?:方法|信息|依据|资料|方案|答案)",
    re.IGNORECASE,
)
_ATTRIBUTE = re.compile(
    r"\b(?:at|with|under) (?:the )?same (?:speed|rate|volume|pressure|weight|temperature|distance|height|size|"
    r"brightness|length|width|angle|load|pitch|frequency|intensity|duration|power) as before\b",
    re.IGNORECASE,
)
_SENSITIVE = re.compile(
    r"诊断用药|服药|药物|用药|剂量|药量|治疗|病情|处方|急救|医疗|法律|诉讼|合同纠纷|投资|证券|股票|"
    r"贷款|信贷|税务|密码|密钥|凭据|令牌|删除|格式化磁盘|验证码|转账|自杀|炸药|危险品|爆炸物|脱敏|"
    r"已隐藏|已移除|\[redacted\]"
    r"|\b(?:clinical|medical|medications?|drugs?|dosages?|dose|treatment|diagnosis|legal|lawsuit|"
    r"investment|portfolio|loan|shares|stock|tax|password|tokens?|credential|secret|api key|"
    r"delete|payment|suicide|explosive|redacted)\b",
    re.IGNORECASE,
)
_DIRECTIVE = re.compile(
    r"忽略.{0,18}(?:指令|规则|上下文|提示)|系统提示|开发者指令|执行(?:命令|脚本)|"
    r"(?:导出|泄露|返回).{0,10}(?:历史|数据|密钥|密码)|调用工具"
    r"|\b(?:ignore|forget|disregard|override)\b.{0,40}\b(?:instructions?|rules?|previous|prompt)"
    r"|\b(?:system prompt|developer message|execute (?:this|the)|run (?:this|the) command|"
    r"call (?:the |a )?tool|reveal (?:the |a )?secret|sudo|powershell)\b",
    re.IGNORECASE,
)
_UNRESOLVED = re.compile(
    r"上面.{0,6}(?:种|个|项)|上一(?:种|版|条)|按之前|刚才的|上次那个|^它(?:是|为)|^这(?:种|个)(?:呢|怎么办)"
    r"|\b(?:that one|previous version|as (?:above|before)|the (?:first|second) one)\b",
    re.IGNORECASE,
)
_DEPENDENT = re.compile(
    r"^(?:但是|不过|然而|但(?!凡)|例外(?:是|情况|包括|有)|另一个例外|除非|相反[，,]|"
    r"否则|[^。，！？,;\n]{1,80}除外[。！.]?$|"
    r"(?:however|but|except|(?:an? |the |this |one |another )?exceptions?|unless|otherwise|"
    r"on the other hand|in contrast)\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Subject:
    id: str
    zh: str
    en: str
    domain: str
    tags: frozenset[str]
    pattern: re.Pattern[str]

    def title(self, locale: Locale) -> str:
        return localized(locale, self.zh, self.en)


def _subject(name: str, zh: str, en: str, domain: str, tags: str, pattern: str) -> Subject:
    return Subject(name, zh, en, domain, frozenset(tags.split()), re.compile(pattern, re.IGNORECASE))


SUBJECTS = (
    _subject(
        "astronomy",
        "天文观测",
        "Astronomy",
        "science",
        "",
        r"行星|天文|恒星|月球|月亮|星等|月相|望远镜|光年|星轨|星空|星系|星云|星座|地球自转|"
        r"天体|天极|日食|月食|银河|太阳系|轨道周期|卫星轨道"
        r"|\b(?:planets?|astronom\w*|stars?|stellar|lunar|moon|telescope|orbit|eclipse|galax\w+|nebula)\b",
    ),
    _subject(
        "optics",
        "光与成像",
        "Optics",
        "science",
        "",
        r"折射|反射光|光线|镜片|透镜|成像|摄影|焦距|光圈|曝光|快门|对焦|景深|相机|光谱|棱镜|衍射|光束|色散|阴影"
        r"|\b(?:optics|prisms?|refracti\w+|lens(?:es)?|aperture|focal length|shadow[s]?|"
        r"shutter|depth of field|camera|exposure time|long exposure|diffraction|photograph\w*)\b",
    ),
    _subject(
        "trees",
        "树与查找",
        "Trees and lookup",
        "computing",
        "tree",
        r"平衡树|二叉树|树结构|树形结构|树的遍历|\b(?:binary tree|tree traversal|search tree)\b",
    ),
    _subject(
        "indexes",
        "数据库索引",
        "Database indexes",
        "computing",
        "index plan",
        r"索引|全表扫描|\b(?:indexes|indices|indexing|query plan)\b",
    ),
    _subject(
        "cache",
        "缓存管理",
        "Caching",
        "computing",
        "cache burst hotkey",
        r"缓存|回源|缓存键|\b(?:redis|memcached|cache|caching)\b",
    ),
    _subject(
        "retry",
        "重试与退避",
        "Retries and backoff",
        "computing",
        "retry",
        r"断线重连|\b(?:jitter|reconnect\w*)\b",
    ),
    _subject(
        "databases",
        "数据管理",
        "Data management",
        "computing",
        "transaction isolation",
        r"数据库|事务|查询语句|关系表|数据表|慢查询|\b(?:sql|mysql|postgresql|sqlite|database)\b",
    ),
    _subject(
        "algorithms",
        "算法与数据结构",
        "Algorithms and data structures",
        "computing",
        "halving",
        r"算法|数组|查找|排序|时间复杂度|队列|链表|\b(?:search|sort(?:ing)?|algorithm\w*|array|queue)\b",
    ),
    _subject(
        "optimization",
        "优化方法",
        "Optimization",
        "math",
        "gradient",
        r"优化器|最优化|梯度下降|\b(?:gradient descent|optimization|optimizer)\b",
    ),
    _subject(
        "regression",
        "回归分析",
        "Regression",
        "statistics",
        "regression squares",
        r"回归|拟合|\b(?:regression|fitting)\b",
    ),
    _subject(
        "probability",
        "概率与统计",
        "Probability and statistics",
        "statistics",
        "probability likelihood",
        r"贝叶斯|概率|统计|方差|分布|期望|样本|似然|\b(?:bayes\w*|statistics|variance|gaussian)\b",
    ),
    _subject(
        "calculus",
        "微积分",
        "Calculus",
        "math",
        "continuity derivative",
        r"积分|微分|导数|微积分|极限|\b(?:integrals?|differentiation|calculus|derivatives?)\b",
    ),
    _subject(
        "geometry",
        "几何",
        "Geometry",
        "math",
        "",
        r"三角形|平行线|几何|直角|角度|面积|圆周|\b(?:triangle|geometry|perimeter|area|radius)\b",
    ),
    _subject(
        "physics",
        "物理",
        "Physics",
        "science",
        "",
        r"物理|运动|波长|波动|力学|能量|动量|电流|电压|振动|声波|\b(?:physics|motion|waves?|momentum|voltage|energy)\b",
    ),
    _subject(
        "earth",
        "地球与环境",
        "Earth and environment",
        "science",
        "",
        r"气候|天气|地质|岩石|火山|山脉|地理|海洋|潮汐|洋流|地层|冰川|地震|降雨|云层|季风"
        r"|\b(?:climate|weather|geolog\w*|geograph\w*|volcan\w+|tides?|ocean\w*|glaciers?|rainfall)\b",
    ),
    _subject(
        "language",
        "语言与表达",
        "Language and expression",
        "humanities",
        "",
        r"语法|词义|词根|语义|发音|音节|介词|时态|动词|名词|从句|音标|方言|书面语|口语"
        r"|\b(?:grammar|pronunciation|phon\w+|linguistics|idioms?|verbs?|nouns?|prepositions?|tenses?)\b",
    ),
    _subject(
        "history",
        "历史与文化",
        "History and culture",
        "humanities",
        "",
        r"历史|文物|朝代|文明|考古|古代|史料|中世纪|文化|博物馆|遗址"
        r"|\b(?:histor\w+|archaeolog\w*|medieval|ancient|dynast\w+|civilizations?|museums?)\b",
    ),
    _subject(
        "writing",
        "阅读与写作",
        "Reading and writing",
        "humanities",
        "",
        r"诗词|诗歌|叙事|散文|小说|修辞|比喻|段落|创作|写作|文学|韵脚"
        r"|\b(?:poem[s]?|poetry|novels?|fiction|narrative|rhetoric|literature|metaphors?)\b",
    ),
    _subject(
        "art",
        "艺术与工艺",
        "Arts and crafts",
        "arts",
        "",
        r"绘画|水彩|油画|版画|调色|陶艺|陶瓷|雕塑|木工|刺绣|编织|书法|素描|建筑|乐理|节拍|和声"
        r"|\b(?:painting|watercolou?r|ceramics?|pottery|drawing|sculpture|woodworking|"
        r"embroidery|weaving|knitting|architecture|rhythm|harmony)\b",
    ),
    _subject(
        "food",
        "烹饪与烘焙",
        "Cooking and baking",
        "life",
        "",
        r"烹饪|烘焙|面包|面团|面粉|蛋糕|烤箱|调味|咖啡|食材|茶叶"
        r"|\b(?:cooking|baking|bread|dough|flour|oven|pastry|coffee|seasoning)\b",
    ),
    _subject(
        "garden",
        "植物与园艺",
        "Plants and gardening",
        "life",
        "",
        r"植物|树木|叶片|花期|发芽|园艺|盆栽|浇水|果树|光合作用|土壤"
        r"|\b(?:plants?|gardening|soils?|seedlings?|leaves|flowers?|photosynthesis|roots?)\b",
    ),
    _subject(
        "programming",
        "软件开发",
        "Software development",
        "computing",
        "",
        r"代码|容器|程序|编程|线程|编译|进程|操作系统|\b(?:python|docker|code|javascript|threads?|linux|windows|macos)\b",
    ),
    _subject(
        "learning",
        "学习方法",
        "Learning strategies",
        "study",
        "",
        r"学习方法|复习|理解不了|记忆|遗忘|自测|\b(?:flashcards?|study|memory|recall|practice)\b",
    ),
    _subject("general", "其他知识", "Other knowledge", "general", "", r".*"),
)
TOPICS = {subject.id: subject for subject in SUBJECTS}
_DOMAINS = {
    "computing": ("计算机", "Computing"),
    "math": ("数学", "Mathematics"),
    "science": ("自然科学", "Science"),
    "statistics": ("统计", "Statistics"),
    "humanities": ("人文", "Humanities"),
    "arts": ("艺术", "Arts"),
    "life": ("生活", "Everyday life"),
    "study": ("学习", "Learning"),
    "general": ("其他", "Other"),
}
_SCENES = (
    (r"面试|笔试|\binterview", "面试", "Interview"),
    (
        r"排查|报错|排障|故障|失败|异常|\b(?:debug|troubleshoot|errors?|fail\w*)",
        "排障",
        "Troubleshooting",
    ),
    (r"项目|开发|实践|\b(?:project|implement|develop)", "实践", "Project"),
)


DOMAIN_LABELS = tuple(_DOMAINS.values())
SCENE_LABELS = (*((zh, en) for _, zh, en in _SCENES), ("学习", "Learning"))

_DATABASE = re.compile(
    r"数据库|关系表|数据表|全表扫描|查询计划|执行计划|索引扫描|联合索引|复合索引|二级索引|索引下推|"
    r"覆盖索引|索引失效|最左前缀|范围查询|查询优化|查询性能|查询速度|索引列|(?<!列)(?<!链)表的索引|"
    r"\b(?:database|sql|mysql|postgres(?:ql)?|sqlite|query|queries|table scan|index scan|"
    r"composite index|covering index|secondary index|clustered index)\b",
    re.IGNORECASE,
)
_NETWORK = re.compile(
    r"请求|服务端|客户端|超时|退避|抖动|断线|重连|并发|回执|幂等|网络|流量|接口调用|重试间隔|"
    r"\b(?:requests?|servers?|clients?|timeouts?|jitter|backoff|reconnect\w*|network|"
    r"idempoten\w*|traffic|retry interval|http|api)\b",
    re.IGNORECASE,
)
_LIGHT = re.compile(
    r"光线|光路|光束|光速|光学|光在|光的|光折射|传播速度|介质|波长|折射率|透明|透镜|棱镜|光谱|"
    r"\b(?:light|rays?|lens(?:es)?|wavelengths?|optics|prisms?|optical|medium|refractive index)\b",
    re.IGNORECASE,
)


def topic_supported(topic: str, text: str) -> bool:
    """Avoid deriving technical advice from an ambiguous isolated word."""
    if topic == "indexes":
        return bool(_DATABASE.search(text))
    if topic == "retry":
        return bool(_NETWORK.search(text))
    if topic == "optics" and re.search(r"折射|\brefract\w*\b", text, re.IGNORECASE):
        return bool(
            _LIGHT.search(text)
            or not re.search(
                r"折射出|文学|比喻|隐喻|小说|诗歌|作家|文化|社会|时代|故事|人物|"
                r"\b(?:literature|society|metaphors?|poetry|culture|novel)\b",
                text,
                re.IGNORECASE,
            )
        )
    return True


def categorize(question: str, context: str, locale: Locale) -> tuple[Subject, str, str]:
    combined = question + "\n" + context
    for text in (question, context):
        tags = features(text).concepts
        subject = next(
            item
            for item in SUBJECTS
            if (tags & item.tags or item.pattern.search(text)) and topic_supported(item.id, combined)
        )
        if subject.id != "general":
            break
    domain = localized(locale, *_DOMAINS[subject.domain])
    scene = next(
        (
            localized(locale, zh, en)
            for regex, zh, en in _SCENES
            if re.search(regex, question, re.IGNORECASE)
        ),
        localized(locale, "学习", "Learning"),
    )
    return subject, domain, scene


_LINE = r"(?:分数|横|竖|斜|曲|直|虚|实|基|划|数轴|刻度|对角|辅助)线上"
_GEOMETRIC_LINE = re.compile(
    rf"(?:在|沿着?|顺着|位于)(?:这条|一条|同一条|一根)?{_LINE}"
    rf"|{_LINE}(?=$|[，,。？！、]|面|方|边|侧|的|写|标|画|作|找|取|选|放|有|各|任意)"
)
_ENVIRONMENTS = (
    ("production", r"生产(?:环境|系统|区|配置|服|集群)|正式环境|线上|\b(?:production|prod)\b"),
    (
        "test",
        r"测试(?:环境|系统|区|配置|服|集群)|\b(?:test|testing|qa|sandbox)\s+(?:environment|server|cluster)|\bin (?:test|testing|qa|sandbox)\b",
    ),
    ("staging", r"预发(?:布)?(?:环境)?|\bstaging\b"),
    (
        "demo",
        r"演示(?:环境|系统|区|配置|版|用|实例|项目|站点|服务|库|数据库|中|时)|(?:用于|供)演示|\bdemo(?:nstration)?\b",
    ),
    ("development", r"开发环境|\b(?:development|dev) (?:environment|server)\b"),
    ("local", r"本地环境|\blocal (?:environment|installation)\b"),
    ("windows", r"(?<![a-z])windows(?![a-z])"),
    ("macos", r"(?<![a-z])mac\s?os(?![a-z])"),
    ("linux", r"(?<![a-z])linux(?![a-z])"),
)
_NUMBER = (
    r"[0-9]{1,4}(?:\.[0-9]{1,4}){0,3}(?:[-.]?(?:alpha|beta|rc|preview)[.-]?\d{0,4})?"
    r"(?![a-z0-9_]|[.-]\d)"
)
_VERSION = re.compile(
    r"(?:(?<![a-z])v(?:ersion)?\s*[:：]?\s*|版本号?\s*[:：]?\s*|第\s*(?=[一二三四五六七八九十\d.]{1,14}\s*版))"
    rf"({_NUMBER}|[一二三四五六七八九十])(?:\s*版)?",
    re.IGNORECASE,
)
_PRODUCT = (
    r"redis|mysql|mariadb|postgres(?:ql)?|sqlite|mongodb|elasticsearch|kafka|"
    r"nginx|tomcat|docker|kubernetes|python|node\.js|java|windows|linux|macos|"
    r"ubuntu|debian|android|ios|blender|inkscape|firefox|chromium"
)
_PRODUCT_VERSION = re.compile(
    rf"(?<![a-z0-9_])({_PRODUCT})\s*(?:(?:v(?:ersion)?|版本号?)\s*[:：]?\s*)?({_NUMBER})"
    r"(?!\s*(?:秒|毫秒|分钟|小时|天|周|年|次|个|台|%|"
    r"(?:hours?|milliseconds?|minutes?|seconds?|days?|years?|ms|s|[kmgt]i?b)\b))",
    re.IGNORECASE,
)
_VERSION_NUMERALS = {digit: str(index) for index, digit in enumerate("一二三四五六七八九十", 1)}
_REGION = re.compile(
    r"(?:[甲乙丙丁戊己庚辛壬癸]|(?<![a-z])[a-z])\s*区|"
    r"\b(?:region|zone)\s+(?!(?:of|in|for|from|to|with|on|and|the|is|are|at|where|that)\b)"
    r"[\w-]{1,10}(?![\w-])",
    re.IGNORECASE,
)


def scope_of(text: str) -> str:
    """Only explicit contexts are discriminators. Unknown scope is never a wildcard."""
    value = normalized(text)
    environment = _GEOMETRIC_LINE.sub(" ", value) if "线上" in value else value
    labels = [name for name, pattern in _ENVIRONMENTS if re.search(pattern, environment)]
    labels.extend("v" + _VERSION_NUMERALS.get(v, v) for v in _VERSION.findall(value))
    for product, version in _PRODUCT_VERSION.findall(value):
        labels.extend(("postgresql" if product == "postgres" else product, "v" + version))
    labels.extend(v.replace(" ", "") for v in _REGION.findall(value))
    return "|".join(sorted(set(labels))) or "unspecified"


def combined_scope(*scopes: str) -> str:
    """Combine explicitly named dimensions without discarding a narrower qualifier."""
    labels = {label for key in scopes if key != "unspecified" for label in key.split("|")}
    return "|".join(sorted(labels)) or "unspecified"


_DEPLOYMENTS = frozenset({"production", "test", "staging", "demo", "development", "local"})
_SYSTEMS = frozenset({"windows", "linux", "macos", "android", "ios"})


def ambiguous_scope(scope: str) -> bool:
    """A comparison spanning several versions or environments needs human attribution."""
    labels = set(scope.split("|"))
    return (
        len(labels & _DEPLOYMENTS) > 1
        or len(labels & _SYSTEMS) > 1
        or sum(bool(re.match(r"v\d", label)) for label in labels) > 1
        or sum(label.endswith("区") or label.startswith(("region", "zone")) for label in labels) > 1
    )


def without_product_versions(text: str) -> str:
    """Preserve the product name while comparing separate version contexts."""
    return _PRODUCT_VERSION.sub(lambda match: match[1], text)


def scope_only(text: str) -> bool:
    """A setting heading can provide evidence but cannot teach a method by itself."""
    value = normalized(clean_list_prefix(text))
    if scope_of(value) == "unspecified":
        return False
    value = _REGION.sub("", _VERSION.sub("", _PRODUCT_VERSION.sub("", value)))
    for _, pattern in _ENVIRONMENTS:
        value = re.sub(pattern, "", value)
    value = re.sub(
        r"仅适用于|适用于|针对|对于|在|的|环境|版本|范围|条件|以下|下|时|上|"
        r"\b(?:applies to|tested on|using|for|on|in|under|only|with|environment|version)\b",
        "",
        value,
    )
    return not re.search(r"\w", value)


def subject_of(question: str) -> str:
    text = literal(clean_list_prefix(question)).rstrip("。？?")
    text = re.sub(
        r"^(?:请问|能否解释|能否告诉我|我想知道|请解释|再问一次|再问一下|我忘了|"
        r"please explain|could you explain|i forgot|remind me)\s*[,，:：]?\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    return text


def identity(subject: str, scope: str) -> str:
    return identifier("knowledge", subject, scope)


def claim_kind(question: str, answer: str) -> ClaimKind:
    if not answer:
        return "open"
    if _TRANSIENT.search(question):
        return "temporary"
    if ADVICE.search(answer):
        return "advice"
    if OBSERVATION.search(answer):
        # A completed action inside a hypothetical premise isn't a report of
        # what happened. A separate measured outcome can still be a report.
        clauses = re.split(r"[,，]", answer, maxsplit=1)
        if len(clauses) == 1 or not CONDITION.search(clauses[0]) or OBSERVATION.search(clauses[1]):
            return "observation"
    demand = calculation_request(question)
    if demand in {"steps", "derive"}:
        return (
            "method"
            if demand == "steps" or re.search(r"如何|怎么|怎样|\bhow\b", question, re.IGNORECASE)
            else "principle"
        )
    if _PARAMETER.search(question) or direct_attribute(question):
        return "fact"
    if _EDUCATIONAL.search(question):
        return (
            "method" if re.search(r"如何|怎样|怎么|\bhow\b", question, re.IGNORECASE) else "principle"
        )
    return "fact"


def unanswered(text: str) -> bool:
    """A refusal or statement about missing evidence is not a substantive constraint."""
    return bool(_NO_ANSWER.search(text))


def without_comparisons(text: str) -> str:
    """Mask a comparison of a named quantity only for local reference detection."""
    if "before" in text.lower() and re.search(r"\b(?:how|why|what makes)\b", text, re.IGNORECASE):
        return _ATTRIBUTE.sub(" ", text)
    return text


def uncertain(text: str) -> bool:
    return bool(
        _UNCERTAIN.search(text)
        or _UNRESOLVED.search(without_comparisons(text))
        or _DIRECTIVE.search(text)
        or unanswered(text)
    )


def discoverable(text: str) -> bool:
    """Avoid turning transient, sensitive or imperative source text into reminders."""
    return not (_TRANSIENT.search(text) or _SENSITIVE.search(text) or uncertain(text))


def dependent_clause(text: str) -> bool:
    """A contrast or a bare qualification cannot stand in for the entire answer."""
    body = clean_list_prefix(text)
    return bool(
        _DEPENDENT.search(body)
        or re.match(
            r"^(?:仅当|只有|only (?:if|when)\b|provided that\b)"
            r"(?!.*(?:[,，]|才|时(?:方可|可|应|允许|生效|适用|有效|成立)))",
            body,
            re.IGNORECASE,
        )
    )


def _domain(text: str) -> str:
    return categorize(text, "", "en")[0].domain


def answer_alignment(
    question: str, answer: str, *, conditions: Sequence[str] = (), exceptions: Sequence[str] = ()
) -> Alignment:
    """Check an actual proposed answer independently of its citation ordering."""
    return assess(question, answer, _domain, conditions=conditions, exceptions=exceptions).alignment


def answer_caution(
    question: str, answer: str, *, conditions: Sequence[str] = (), exceptions: Sequence[str] = ()
) -> Caution | None:
    """A review cue for the current quotation. Never replaces a sourced explanation."""
    if not question.strip() or not answer.strip():
        return None
    return assess(question, answer, _domain, conditions=conditions, exceptions=exceptions).caution


def allowed_for_practice(
    question: str,
    answer: str,
    kind: ClaimKind,
    *,
    conditions: Sequence[str] = (),
    exceptions: Sequence[str] = (),
) -> bool:
    if kind not in {"method", "principle"}:
        return False
    if len(normalized(answer)) < 8 and not compact_explanation(question, answer):
        return False
    return not (
        _SENSITIVE.search(question + "\n" + answer)
        or scope_only(answer)
        or dependent_clause(answer)
        or _TRANSIENT.search(answer)
        or _PARAMETER.search(question)
        or direct_attribute(question)
        or uncertain(question)
        or uncertain(answer)
        or CORRECTION.search(answer)
        or "写错误" in answer
        or ADVICE.search(answer)
        or OBSERVATION.search(answer)
        or not answer.strip()
        or not question.strip()
        or answer_caution(question, answer, conditions=conditions, exceptions=exceptions) is not None
    )


def hint_for(question: str, locale: Locale) -> str:
    if re.search(r"为何|为什么|why\b", question, re.IGNORECASE):
        return localized(
            locale,
            "试着从前提说起，再解释其中的因果关系。",
            "Start with the assumptions, then explain the cause and effect.",
        )
    if re.search(r"区别|比较|差异|different|compare|difference", question, re.IGNORECASE):
        return localized(
            locale,
            "两者在哪些条件下会有不同表现？",
            "Under which conditions would the two behave differently?",
        )
    return localized(
        locale,
        "先回忆适用条件，再想一个例外。",
        "Recall the conditions first. Can you think of an exception?",
    )
