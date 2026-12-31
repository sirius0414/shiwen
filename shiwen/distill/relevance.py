"""Identify high-confidence records locally. Leave ambiguous intents to the reader."""

from __future__ import annotations

import re

from ..knowledge.text import classify
from .validation import project_lookup

_CHAT = re.compile(
    r"(?:嗯+|好(?:的|了|吧|嘞)?|明白(?:了)?|收到|知道了|对的|没问题|谢谢(?:你)?|辛苦了|"
    r"没错|可以(?:了)?|确认|同意|继续(?:吧)?|就这样|你好|再见|"
    r"ok(?:ay)?|sounds good|got it|thank(?:s| you)|please continue|yes|no|go ahead|hello|bye)"
    r"[\s。.!！,，~～]*",
    re.IGNORECASE,
)
_NOW = re.compile(
    r"今天|今日|今[晚早]|明[天早晚]|昨天|后天|现在|当前|此刻|目前|这周|周末|实时|最新|"
    r"\b(?:today|tomorrow|yesterday|tonight|now|current(?:ly)?|latest|this weekend|right now)\b",
    re.IGNORECASE,
)
_LIVE = re.compile(
    r"天气|气温|会?下[雨雪]|刮风吗|几度|空气质量|路况|堵车|股价|汇率|油价|票价|比分|几点|几号|星期几|周几|"
    r"\b(?:weather|forecast|temperature|rain|snow|traffic|score|stock price|exchange rate|"
    r"what (?:time|day|date))\b",
    re.IGNORECASE,
)
_LIVE_QUERY = re.compile(
    r"^(?:帮我|请)?(?:查一下|查查|查下|看看)?(?:天气(?:怎么样|如何|预报)?|几点了|星期几|几号)[？?。 ]*$"
    r"|^(?:what(?:'s| is) the weather(?: like)?|what time is it)[ ?.]*$",
    re.IGNORECASE,
)
_STATUS = re.compile(
    r"^(?:现在|目前|这次|刚才)?(?:进度|进展|状态|任务|部署|安装|上传|下载|配置|备份|测试|更新|编译|"
    r"构建|处理|执行|服务|服务器|连接|运行|搞|做|改|修复).{0,14}"
    r"(?:如何|怎么样|正常吗|成功了?吗|完成了?吗|好了?吗|完了?吗|了吗|了没|到哪(?:儿|一步)?了)[?？。.!！ ]*$"
    r"|^(?:are (?:we|you) (?:done|finished)|what(?: is|'s) (?:the )?(?:current )?(?:status|progress)|"
    r"did (?:it|the (?:build|deployment|job)) (?:work|finish|succeed))[ ?.!\s]*$",
    re.IGNORECASE,
)
_TASK = re.compile(
    r"^(?:(?:能不能|能否|可以|你能|能|可否)?(?:麻烦|请)?你?(?:直接|先|再|现在|顺便)?"
    r"(?:帮我|帮忙|替我|给我|为我)?(?:直接|先|再|重新)?(?:把.{1,56}?)?"
    r"(?:配置|部署|安装|卸载|执行|运行|重启|启动|关掉|关闭|打开|提交|推送|发布|上传|下载|"
    r"修改|改一下|更新|重命名|创建|删掉|删除|清空|备份|导入|导出|保存|发送|转发|提醒我|"
    r"预约|订一[张个位]|设置|截图|截[一下张]|打包|构建|修复|修一下|跑一[遍下]|重新跑|"
    r"生成一[张份个]|写一[份封个]|翻译一[下段]|整理一[下份]|截个图|发给我|新建|添加|调整|去掉|"
    r"检查一下|看一下|优化一下|验证一下|改成|开发一下|试一下|重做|安排))"
    r"|^(?:(?:can|could|would|will) you )?(?:please )?(?:configure|set up|deploy|install|uninstall|"
    r"run|execute|restart|start|stop|open|close|send|save|commit|push|upload|download|update|create|"
    r"delete|remove|rename|export|import|back up|schedule|book|remind me|take a screenshot|"
    r"generate|write|translate|fix|build)\b",
    re.IGNORECASE,
)
_DIRECTED = re.compile(
    r"(?:帮我|替我|你[先把去给来帮再]|麻烦你?|发给我|请(?:你|把|将|按|直接)|"
    r"(?:走|跑|做|试|执行)一遍|(?:看|试|改|检查|更新|处理|调整|做|跑|写|修|加|验证)一下|"
    r"(?:按|照).{1,24}(?:方案|计划).{0,16}(?:做|改|开发|实现|执行)|"
    r"^(?:可以|好|行)[，, ]*(?:继续|开始|请|就按)|^(?:先|再|开始|继续)(?:开发|执行|处理|做|改|部署)|"
    r"\b(?:for me|go ahead|proceed with|please (?:check|do|apply|use|proceed|send))\b)",
    re.IGNORECASE,
)
_IMPERATIVE = re.compile(
    r"^(?:请|麻烦|帮忙|[帮为替给]我|把|你|先|直接|再|能否|能不能|可否|可以|现在|重新|"
    r"(?:please|can you|could you|would you|will you)\b)",
    re.IGNORECASE,
)
_SCOPED = re.compile(
    r"(?:本|此|这个|这套|该|当前(?:的)?|我们(?:的)?)\s*(?:项目|仓库|代码库|工程|应用|系统)|"
    r"\b(?:this|our|current)\s+(?:project|repo|repository|codebase|app|application|system)\b",
    re.IGNORECASE,
)
_FACT = re.compile(
    r"使用|用的|是不是|有没有|是否|吗[?？。 ]*$|哪个|哪种|哪些|多少|"
    r"\b(?:is|does|has|which|what|uses?)\b",
    re.IGNORECASE,
)
_QUESTION = re.compile(
    r"为什么|为啥|为何|原因|如何|怎么(?!样|了)|怎样|什么是|是什么|什么意思|什么叫|"
    r"介绍|讲解|理解|了解|说说|讲一讲|举例|科普|概念|定义|意义|判断|探讨|"
    r"有什么|区别|原理|机制|规律|解释|说明|步骤|方法|教我|讲讲|分析|推导|证明|对比|比较|"
    r"影响|注意事项|是否需要|何时|一般|通常|如果|好处|优缺点|适用|有什么用|特性|的作用|有何|"
    r"\b(?:why|how (?!is (?:the )?weather|(?:hot|cold) is)|what (?:causes|does|is a|is an)|"
    r"teach|explain|steps|method|compare|difference|reason|derive|prove|mechanism|when should|"
    r"explanation|describe|definition|define|help me understand)\b",
    re.IGNORECASE,
)
_LESSON = re.compile(
    r"因为|原因(?:是|在于)|根因|原理|意味着|区别在|之所以|取决于|用于|表示的是|导致|"
    r"本质|常见原因|常见做法|是(?:一种|一类)|作用是|目的是|可以通过|判断依据|一般步骤|"
    r"通常|一般来说|适用于|只有在|除非|如果.{1,80}(?:就|则|需要|应)|"
    r"第[一二三四五六七八九十\d]+步|(?:^|\n)\s*(?:配置|操作|排查|解决|具体)?(?:步骤|方法|教程)[一二\d：:]|"
    r"\b(?:because|caused by|root cause|depends on|means that|in general|typically|"
    r"only (?:when|if)|unless|to avoid|how to|step [12])\b",
    re.IGNORECASE,
)
_METHOD = re.compile(
    r"(?:先|首先).{1,96}(?:再|然后|最后)|\bfirst\b.{1,140}\b(?:then|next)\b|"
    r"(?:可以|可用|建议)(?:先|通过|使用|按以下|打开|选择|检查|采用)|"
    r"(?:^|\n)\s*(?:[-*]|\d+[.、)])\s*(?:打开|进入|选择|检查|添加|设置|运行|执行|"
    r"open|select|choose|check|run|set|add)",
    re.IGNORECASE,
)
_PLAN = re.compile(
    r"(?:我(?:会|将|准备|已)?先|我先去|已经先|已先)|\bi(?:'ll| will| have| already)? first\b",
    re.IGNORECASE,
)
_RECEIPT = re.compile(
    r"(?:^|[。！.! \n，,*])(?:我(?:已经|已|会先|把|先|确认了|检查了)|已(?:经)?(?:为你|帮你)?"
    r"(?:成功|完成|更新|配置|部署|改|补|加|实现|执行|设置|安装|发送|提交|生成|处理|保存|创建|"
    r"调整|删除|修复|验证|修好|检查|添加|按|推送|切换|确认|打包|重启|启动|关闭|写入)|搞定|完成了|"
    r"改好了|改完了|做好了|操作成功|正在处理|测试通过|验证通过)|"
    r"\b(?:done|completed|successfully|i have|i've|has been|finished|implemented|deployed|fixed)\b",
    re.IGNORECASE,
)


def record_reason(question: str, replies: list[str]) -> str:
    """A requested action can still contain a lesson in the question or any reply."""
    cue = question.strip().lstrip("#>*- ").strip()
    if not cue:
        return ""
    chat = _CHAT.fullmatch(cue)
    status = _STATUS.search(cue)
    live = _LIVE_QUERY.match(cue) or (_NOW.search(cue) and _LIVE.search(cue))
    directed = _DIRECTED.search(cue)
    task = _TASK.match(cue)
    scoped = _SCOPED.search(cue) and _FACT.search(cue)
    query = re.sub(r"(?:天气|气温|路况|空气质量|行情|进度|进展|状态)如何", "", cue)
    if _QUESTION.search(query):
        return ""
    receipt = all(_RECEIPT.search(reply) for reply in replies)
    if not (chat or status or live or task or scoped or receipt):
        return ""
    if any(
        _LESSON.search(reply) or (_METHOD.search(reply) and not _PLAN.match(reply.strip()))
        for reply in replies
    ):
        return ""
    if scoped and (project_lookup(cue, "\n".join(replies)) or len(cue) <= 120):
        return "project_fact"
    if chat:
        return "conversation_only" if sum(map(len, replies)) <= 120 or receipt else ""
    if status or live:
        return "current_status"
    kind = classify(cue)
    if receipt and (task or directed or kind == "request"):
        return "one_off_task"
    if task and (directed or _IMPERATIVE.match(cue)) and sum(map(len, replies)) <= 180:
        return "one_off_task"
    return ""
