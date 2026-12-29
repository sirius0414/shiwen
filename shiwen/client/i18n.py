"""Paired desktop command strings. Never print unknown server-provided text as an error."""

from __future__ import annotations

import locale
from dataclasses import dataclass

from ..contracts import Locale

_MESSAGES = {
    "integration_profile": (
        "自动注册仅使用本机默认设备目录。请为独立目录手动配置。",
        "Automatic registration uses the default device directory. Configure custom profiles manually.",
    ),
    "integration_command": (
        "请检查可信 PATH 中的拾问和 Git 安装，避免项目内同名程序。",
        "Check the trusted Shiwen and Git installations on PATH. Remove project-local command overrides.",
    ),
    "integration_exists": (
        "已有项目配置。请保留原文件，按使用说明手动合并。",
        "Project configuration already exists. Keep it and merge the documented entries manually.",
    ),
    "integration_changed": (
        "配置与注册时不符。请手动核对原文件。",
        "Configuration differs from the registration. Inspect the files manually.",
    ),
    "integration_git": (
        "无法确认项目配置在 Git 中未跟踪且已忽略。请检查仓库。",
        "Cannot verify that project settings are untracked and ignored. Check the repository.",
    ),
    "ok": ("已完成。", "Done."),
    "idle": (
        "本次检查没有可执行的同步任务。",
        "There was no sync task to run at this check.",
    ),
    "no_sync_scope": (
        "本机没有可同步的来源。请在网页检查设备授权。",
        "No sync source is available on this device. Check device access in the web app.",
    ),
    "offline": (
        "连不上服务端。请检查网络，稍后重试。",
        "Server unreachable. Check your connection and retry.",
    ),
    "invalid_server": (
        "需要 HTTPS 根地址，本机回环也可用 HTTP。",
        "Use an HTTPS origin. HTTP is allowed on loopback.",
    ),
    "invalid_reply": (
        "服务端响应无效，未确认保存。",
        "Invalid server reply. Saving was not confirmed.",
    ),
    "server_update": (
        "无法核对授权。请检查并升级拾问服务端后重试，待传批次已保留。",
        "Access couldn’t be checked. Check and update the Shiwen server, then retry. Queued batches are retained.",
    ),
    "invalid_pairing": ("请从网页获取新的配对码。", "Get a fresh pairing code from the web app."),
    "already_paired": (
        "本机已有配对。请先核对现有设备。",
        "Already paired. Check the existing device first.",
    ),
    "not_paired": ("请先配对本机。", "Pair this device first."),
    "unauthorized": (
        "设备授权已失效，已关闭本机后台同步。请在网页核对授权，可在本机解除配对。",
        "Device access was rejected. Background sync is off. Check access in the web app or unpair locally.",
    ),
    "paused": (
        "同步已暂停。请检查本机和服务端设置。",
        "Sync paused. Check this device and the server.",
    ),
    "background_denied": (
        "后台同步需本机和服务端分别允许。",
        "Enable background sync on both this device and the server.",
    ),
    "grant_changed": ("授权已变动。请刷新范围后重试。", "Access changed. Refresh the scope and retry."),
    "scope_denied": ("没有这个范围或操作的权限。", "This scope or action is not authorized."),
    "unsupported": ("当前没有可用的历史读取接口。", "No history reader is available for this source."),
    "partial": ("仍有未完成的区间。请查看覆盖状态。", "Some intervals are still open. Check coverage."),
    "invalid_project": (
        "请选择一个可访问的个人项目目录。",
        "Choose an accessible personal project directory.",
    ),
    "codex_unavailable": (
        "无法核对本机 Codex。请检查版本和账号。",
        "Cannot verify Codex. Check its version and account.",
    ),
    "codex_incomplete": (
        "有对话尚未结束、已中断或内容不全。已收到的提问会保留，未完成的回答不会作为完整答案收录。",
        "A turn is unfinished, interrupted or incomplete. Received questions are kept. Partial replies are not treated as final answers.",
    ),
    "codex_partial": (
        "未能核实全部 Codex 会话。可在提问记录查看已收到的内容，稍后补查。",
        "Some Codex threads could not be verified. Check Questions for received messages and scan again later.",
    ),
    "identity_changed": (
        "账号、工作区或目录与绑定不符。请核对来源。",
        "The account, workspace or folder differs from the binding. Check the source.",
    ),
    "binding_required": ("请先绑定本机项目目录。", "Bind the local project folder first."),
    "parent_required": (
        "请先在网页为本机授权同一项目的常规 Codex 来源，再绑定个人项目目录。",
        "First authorize this project's main Codex source for this device in the web app, then bind its folder.",
    ),
    "personal_required": (
        "仅限独占的个人资料，需显式确认 --personal。",
        "Only exclusive personal material is allowed. Confirm with --personal.",
    ),
    "storage": (
        "请检查本机存储权限和系统密钥库。",
        "Check local storage permissions and the system credential store.",
    ),
    "busy": ("同一来源已有待传批次。请稍后重试。", "A batch is already pending. Try again shortly."),
    "invalid_request": ("请用 --help 核对命令和参数。", "Check the command and arguments with --help."),
    "platform_unavailable": (
        "本机配对支持 macOS 和 Windows。",
        "Pairing is available on macOS and Windows.",
    ),
    "invalid_day": (
        "请指定授权日期内的一天，格式为 YYYY-MM-DD。",
        "Use an authorized day in YYYY-MM-DD format.",
    ),
    "invalid_window": (
        "尚无可同步的授权时间段。请检查开始日期。",
        "No valid sync interval. Check the start date.",
    ),
    "snapshot_required": (
        "手动快照不参与同步。请选择快照来源，用 preview 预览，再用 snapshot 确认导入。",
        "Manual snapshots are outside sync. Use preview with a snapshot scope, then confirm with snapshot.",
    ),
    "snapshot_zip_preview": (
        "请先用 preview 预览 ZIP，再用 snapshot 指定确认值、版本、当前分支和所选会话。不能整包导入。",
        "Run preview on the ZIP first. Use snapshot with the confirmation, revision, current branch and selected threads. Whole-archive import is unavailable.",
    ),
    "invalid_snapshot": (
        "请选择格式可识别的个人会话 JSON 或含会话 JSON 的 ZIP，先用 preview 预览。",
        "Select a supported personal conversation JSON or a ZIP containing conversation JSON. Run preview first.",
    ),
    "snapshot_size": (
        "单个 JSON 上限为 128 MiB。ZIP 上限为 2 GiB，其中符合条件的会话 JSON 解压后合计不能超过 128 MiB。",
        "A JSON file can be up to 128 MiB. A ZIP can be up to 2 GiB, with up to 128 MiB of matching conversation JSON in total after decompression.",
    ),
    "snapshot_changed": (
        "文件或授权已变化，或确认值已失效。请重新预览并确认。",
        "The file or grant changed, or the confirmation expired. Preview and confirm again.",
    ),
    "snapshot_interrupted": (
        (
            "快照导入中断。未收到回执的消息也可能已送达。快照不会自动补传。"
            "请先在网页核对消息和权限，再用 preview 预览原文件，重选相同会话并手动确认。重复消息会跳过。"
        ),
        (
            "Snapshot import interrupted. Messages may have arrived even without a receipt. "
            "Snapshots are never retried automatically. Check messages and access in the web app. "
            "Run preview on the original file, select the same conversations and confirm again. "
            "Duplicates are skipped."
        ),
    ),
    "snapshot_partial": (
        "快照未完整导入。请在网页核对已收录的消息、所选分支和授权。缺少新消息时，请核对时钟，稍后重新预览。快照不会自动补传。",
        (
            "Snapshot import was incomplete. Check the messages on the web, the selected branch "
            "and access. Missing recent messages? Check the clocks and preview again later. "
            "Snapshots are never retried automatically."
        ),
    ),
    "snapshot_time": (
        "预览开始那一秒及之后的消息暂不导入。缺少新消息时，请核对设备和服务端时钟，稍后重新预览。",
        (
            "Messages dated at or after the second the preview started are excluded. "
            "If recent messages are missing, check the device and server clocks and preview again later."
        ),
    ),
    "snapshot_update": (
        "无法核对快照授权。请升级服务端，再用 preview 重新预览并手动确认。快照不会自动补传。",
        (
            "Snapshot access could not be verified. Update the server, run preview and confirm again. "
            "Snapshots are never retried automatically."
        ),
    ),
    "snapshot_selection": (
        "请先预览，选择 1 到 100 个已显示的会话并明确确认仅导入当前分支。",
        "Preview first, choose 1–100 displayed conversations and confirm the current path only.",
    ),
    "snapshot_branch": (
        "请核对授权、日期和当前分支。缺少新消息时，请核对设备和服务端时钟，稍后重新预览。",
        (
            "Check access, dates and the current branch. If recent messages are missing, "
            "check the device and server clocks and preview again later."
        ),
    ),
    "missing_mcp": (
        "请安装可选的 client 依赖以启用 MCP。",
        "Install the optional client dependencies to enable MCP.",
    ),
    "review_refresh": (
        "请重新打开今日练习，核对题目和版本。",
        "Reload today's practice and check the item and version.",
    ),
    "confirm_change": (
        "请核对已保存的结果。确认更改时用当前 --version 和 --confirm。",
        "Check the saved result. To replace it, use the current --version and --confirm.",
    ),
    "hint_used": (
        "已看提示或答案。请确认自评是否准确。",
        "A hint or answer was viewed. Please verify your grade.",
    ),
    "rejected": (
        "操作未完成。请核对设置和授权。",
        "The operation did not finish. Check settings and access.",
    ),
}

_ALIASES = {
    "unpaired": "not_paired",
    "identity_unavailable": "codex_unavailable",
    "unsafe_folder": "storage",
    "vault_unavailable": "storage",
    "invalid_state": "storage",
    "pending": "busy",
    "no_history_provider": "unsupported",
    "snapshot_shape": "invalid_snapshot",
    "snapshot_id": "invalid_snapshot",
    "snapshot_incomplete": "partial",
    "snapshot_scope": "scope_denied",
    "unknown_time": "partial",
    "source_truncated": "partial",
    "review_stale": "review_refresh",
    "review_unavailable": "review_refresh",
    "review_deferred": "review_refresh",
    "grade_conflict": "confirm_change",
}

_TERMS = {
    "success": ("已接收", "Received"),
    "partial": ("部分接收", "Partly received"),
    "offline": ("来源离线", "Source offline"),
    "denied": ("来源未获准", "Source denied"),
    "unsupported": ("没有读取接口", "No reader"),
    "preview": ("仅预览", "Preview only"),
    "missing": ("缺失", "Missing"),
    "unreadable": ("无法读取", "Unreadable"),
    "error": ("未完成", "Incomplete"),
    "body": ("脱敏正文", "Redacted text"),
    "summary": ("脱敏摘录", "Redacted excerpts"),
    "chat": ("普通 Chat", "Chat"),
    "work": ("Work", "Work"),
    "codex": ("Codex", "Codex"),
    "side": ("Codex 侧边", "Codex side thread"),
    "snapshot": ("手动快照", "Manual snapshot"),
    "independent": ("独立想起", "Recalled independently"),
    "assisted": ("提示后想起", "Recalled with help"),
    "miss": ("没想起", "Could not recall"),
    "due": ("到了复习时间", "Due for review"),
    "important": ("已标为重要", "Marked as important"),
    "repeated": ("曾多次提问", "Asked more than once"),
    "new": ("新知识", "New material"),
    "focus": ("符合当前目标", "Matches your current goal"),
    "manual": ("主动练习", "Practice you selected"),
    "forgot": ("你曾标记为忘记", "You marked this as forgotten"),
    "advance": ("已多次独立想起，试试进阶题", "Repeated independent recall. Try the next level"),
    "retry": ("再试一次同类题", "Try the same exercise type again"),
    "simplify": ("上次未能想起，先试基础题", "After a miss, start with a simpler exercise"),
    "consolidate": ("巩固上次题型", "Consolidate with the previous exercise type"),
}


@dataclass(frozen=True, slots=True)
class Language:
    code: Locale

    @classmethod
    def select(cls, choice: str | None = None) -> Language:
        if choice is None:
            try:
                choice = locale.getlocale()[0] or "en"
            except (ValueError, locale.Error):
                choice = "en"
        return cls("zh-CN" if choice.lower().startswith("zh") else "en")

    def __call__(self, zh: str, en: str) -> str:
        return zh if self.code == "zh-CN" else en

    def message(self, code: str) -> str:
        if code.startswith("codex_") and code not in _MESSAGES:
            code = "codex_unavailable"
        return self(*_MESSAGES.get(_ALIASES.get(code, code), _MESSAGES["rejected"]))

    def term(self, key: str) -> str:
        return self(*_TERMS.get(key, ("其他", "Other")))

    def flag(self, value: bool) -> str:
        return self("开", "on") if value else self("关", "off")

    def help(self) -> str:
        lines = [
            self("拾问 · 桌面采集与复习", "Shiwen · Desktop collection and practice"),
            "shiwen-client [--lang zh-CN|en] [--state DIR] COMMAND",
            "",
            "pair --server URL [--code-stdin]  "
            + self("输入一次性配对码", "Enter a one-time pairing code"),
            "status                             "
            + self("查看连接和授权范围", "Show the connection and scopes"),
            "bind --scope ID --project DIR --personal [--allow-lookup] [--allow-review]",
            "                                  "
            + self(
                "确认独占个人目录及目录会话首句预览权限",
                "Confirm exclusive personal use and access to first-message previews",
            ),
            "stop-lookup --scope ID           "
            + self("立即关闭本机查库", "Disable lookup on this device"),
            "stop-review --scope ID           "
            + self("立即关闭本机复习提醒和回复", "Disable review reminders and replies on this device"),
            "integrate --scope ID --project DIR [--remove] --confirm",
            "                                  "
            + self("新建或移除本项目的拾问配置", "Create or remove Shiwen settings for this project"),
            "sync [--scope ID] [--day YYYY-MM-DD]",
            "                                  "
            + self("手动同步或按北京时间补查", "Sync now or backfill a Beijing calendar day"),
            "pause | resume                    "
            + self("本机暂停或恢复同步", "Pause or resume sync on this device"),
            "background --enable | --disable   "
            + self("设置本机后台许可", "Set background access on this device"),
            "run [--once]                      "
            + self("按服务端计划轮询，Ctrl+C 停止", "Poll the schedule. Stop with Ctrl+C"),
            "preview --scope ID --file FILE --personal [--confirmation VALUE --offset N]",
            "                                  "
            + self(
                "本机预览脱敏的个人会话 JSON 或 ZIP", "Preview a redacted personal JSON or ZIP locally"
            ),
            "    " + self.message("snapshot_size"),
            "    "
            + self(
                "按可见消息时间从新到旧排列。时间相同保留文件顺序，全部无时间的会话排在最后。",
                "Newest visible message first. Ties keep file order. Fully undated conversations appear last.",
            ),
            "    " + self.message("snapshot_time"),
            "snapshot --scope ID --file FILE --personal",
            "    [--confirmation VALUE --revision N --current-branch --thread ID ...]",
            "                                  "
            + self(
                "ZIP 必须先预览并确认所选会话。仅独立 JSON 支持整份导入。",
                "For ZIP, preview and confirm selected threads first. Only standalone JSON supports whole-file import.",
            ),
            "hook (--scope ID | --bound)       " + self("接收答前事件", "Handle a pre-answer event"),
            "mcp (--scope ID | --bound) [--session-id ID]  "
            + self("启动只读 MCP 标准流工具", "Run the read-only MCP stdio tool"),
            "today [--claim]                   "
            + self("查看或领取今日练习", "View or claim today's practice"),
            "review --id ID --version N --action ACTION [--confirm]",
            "    hint | hint2 | reveal | skip | resume | independent | assisted | miss",
            "                                  "
            + self(
                "提示、再提示、揭晓、跳过、恢复、独立想起、提示后想起、没想起",
                "Hint, second hint, reveal, skip, resume, independent recall, assisted recall, miss",
            ),
            "delivered --day YYYY-MM-DD        "
            + self("确认清单已送达", "Acknowledge delivery of a claimed list"),
            "unpair --confirm                  "
            + self("清除本机配对、绑定和待传数据", "Clear local pairing, bindings and pending data"),
        ]
        return "\n".join(lines)
