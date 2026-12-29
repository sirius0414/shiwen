using System.Globalization;

namespace Shiwen.Tray;

internal enum Language { System, Chinese, English }
internal enum LoginState { Off, Registered, Unavailable, Conflict }

internal sealed class Copy(Language language)
{
    internal Language Language { get; set; } = language;
    internal bool Chinese => Language == Language.Chinese ||
        (Language == Language.System && CultureInfo.CurrentUICulture.TwoLetterISOLanguageName == "zh");

    internal string T(string english, string chinese) => Chinese ? chinese : english;
    internal string App => T("Shiwen", "拾问");
    internal string Title => T("Shiwen · This PC", "拾问 · 本机设置");
    internal string Open => T("Open &Shiwen", "打开拾问(&S)");
    internal string Refresh => T("Check &connection", "检查连接(&C)");
    internal string Sync(SyncCoordinator sync) => sync.InProgress
        ? T("Co&ntinue sync", "继续同步(&N)") : T("Sync &now", "立即同步(&N)");
    internal string Toggle(bool blocked) => blocked
        ? T("&Resume sync", "恢复同步(&R)") : T("&Pause sync", "暂停同步(&P)");
    internal string RetryStop => T("Retry saving stop settings", "重试保存停止设置");

    internal string StopNotice(SyncCoordinator sync)
    {
        if (sync.PendingStop == SyncStop.None || !sync.Paired) return "";
        string state = sync.PendingStop switch
        {
            SyncStop.Background => T("Background sync is blocked in this tray.",
                "本次托盘已阻止后台同步。"),
            SyncStop.Pause => T("Sync is blocked in this tray.", "本次托盘已阻止同步。"),
            _ => T("Sync and background access are blocked in this tray.",
                "本次托盘已阻止同步和后台访问。")
        };
        return state + " " + (sync.StopSaveFailed
            ? T("Windows could not save this setting. Retry before quitting. Earlier settings may return after restart.",
                "Windows 未能保存停止设置，请在退出前重试。重启后可能沿用旧设置。")
            : T("The previous change was interrupted or unconfirmed. Retry to apply the stop to the collector.",
                "上次更改已中断或尚未确认。请重试，让采集器保存停止设置。"));
    }

    internal string Activity(SyncCoordinator sync)
    {
        if (sync.Active != null)
            return sync.Active switch
            {
                "tick" or "sync" => T("Checking for updates…", "正在检查更新…"),
                "refresh" => T("Checking the connection…", "正在检查连接…"),
                "pair" => T("Pairing this PC…", "正在配对这台电脑…"),
                "bind" => T("Checking project access…", "正在核对项目权限…"),
                "authorize" => T("Checking project permission…", "正在核验项目授权…"),
                "stop" => T("Turning off local access…", "正在关闭本机权限…"),
                "preview" => T("Preparing the local preview…", "正在本机生成预览…"),
                "snapshot" => T("Sending selected conversations…", "正在上传选定的会话…"),
                _ => T("Checking local settings…", "正在检查本机设置…")
            };
        if (!sync.Paired) return T("Connect this PC", "连接这台电脑");
        if (sync.PendingStop != SyncStop.None)
            return T("Check local stop settings", "请检查本机停止设置");
        if (sync.Issue == "unauthorized") return T("Device access denied", "设备授权被拒");
        if (sync.CollectionBlocked) return T("Sync paused", "同步已暂停");
        if (sync.Connected == false) return T("Server offline", "服务端离线");
        if (sync.Issue == "no_sync_scope") return T("No sync source", "暂无同步来源");
        if (sync.Issue == "snapshot_required") return T("Manual import only", "仅可手动导入");
        if (sync.Issue == "parent_required") return T("Main source required", "需授权常规来源");
        if (sync.Issue == "invalid_window") return T("No authorized time range", "暂无授权时段");
        if (sync.Issue != null) return T("Check sync settings", "请检查同步设置");
        if (sync.LastSyncIssue != null) return T("Check the previous sync", "请查看上次同步问题");
        if (sync.InProgress) return T("Sync unfinished", "同步尚未完成");
        if (sync.Connected == null) return T("Paired · Connection unchecked", "已配对 · 连接待检查");
        return sync.Background
            ? T("Connected · Background sync on", "已连接 · 已允许后台同步")
            : T("Connected · Manual sync", "已连接 · 手动同步");
    }

    internal string Details(SyncCoordinator sync)
    {
        if (!sync.Paired)
            return T("Create a device in Data & Settings on the web, then enter its one-time code.",
                "在网页版的“数据与设置”中添加设备，再输入一次性配对码。");
        string last = sync.LastSync is long at
            ? DateTimeOffset.FromUnixTimeSeconds(at).ToLocalTime().ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture)
            : T("None yet", "暂无");
        string summary = T($"Last sync for automatic sources · {last}     Pending · {sync.Pending}",
            $"可自动读取来源的上次同步 · {last}     待补传 · {sync.Pending}")
            + Environment.NewLine
            + T("This time excludes Chat, Work and manual imports. Check coverage on the web.",
                "此时间不含普通 Chat、Work 和手动导入的副本。请在网页核对各来源的收录范围。");
        if (!sync.InProgress) return summary;
        string progress = sync.ConfirmedUnits == 0 && sync.ConfirmedBatches > 0
            ? T($"Unfinished windows · First thread still incomplete · Batches received {sync.ConfirmedBatches}",
                $"未完成时段 · 首个主会话尚未核对完，已确认 {sync.ConfirmedBatches} 批")
            : T($"Unfinished windows · Main threads fully checked {sync.ConfirmedUnits} · Batches received {sync.ConfirmedBatches}",
                $"未完成时段 · 已完整核对 {sync.ConfirmedUnits} 个主会话，已确认 {sync.ConfirmedBatches} 批");
        string action = sync.Busy || sync.Issue != null ? "" : sync.CollectionBlocked
            ? T("Resume sync to continue.", "请先恢复同步。")
            : sync.Background
            ? T("Shiwen will check again if the server allows background sync.", "服务端允许后台同步时，拾问会自动继续。")
            : T("Background sync is off. Choose Continue sync.", "本机未开启后台同步，请选择“继续同步”。");
        return summary + Environment.NewLine + progress +
            (action.Length == 0 ? "" : Environment.NewLine + action);
    }

    internal string Source(ScopeInfo item)
    {
        string state = !item.Enabled ? T("Disabled", "已停用") :
            item.Kind == "snapshot" ? T("Manual import", "手动导入") :
            item.Kind != "codex" ? T("View on web", "在网页查看") :
            item.Bound ? T("Linked", "已绑定") : T("Choose folder", "待选目录");
        string kind = item.Kind switch
        {
            "codex" => "Codex",
            "chat" => "Chat",
            "work" => "Work",
            "side" => T("Side chat", "侧边会话"),
            _ => T("Snapshot", "快照")
        };
        return $"{kind}  ·  {item.Label}  ·  {state}";
    }

    internal string Login(LoginState status) => status switch
    {
        LoginState.Registered => T("Registered. Windows Startup Apps can still disable launch.",
            "已登记。Windows 的“启动应用”设置仍可能禁止启动。"),
        LoginState.Conflict => T("A different installation is registered. Check Windows Startup Apps.",
            "另一个安装位置已登记，请检查 Windows 的“启动应用”设置。"),
        LoginState.Unavailable => T("Sign-in settings are unavailable. Check Windows permissions.",
            "无法访问登录启动设置，请检查 Windows 权限。"),
        _ => T("Launch at sign-in and background sync are separate permissions.",
            "登录时启动与后台同步需要分别允许。")
    };

    internal string Warning(SyncCoordinator sync)
    {
        if (sync.Issue is string current)
            return sync.SnapshotIssue ? SnapshotError(current, sync) : Error(current, sync);
        return sync.LastSyncIssue is string earlier
            ? T("Previous sync · ", "上次同步问题 · ") + Error(earlier, sync) : "";
    }

    internal string SnapshotTime => T(
        "Messages dated at or after the second the preview started are excluded. Check the device and server clocks and preview again later if needed.",
        "预览开始那一秒及之后的消息暂不导入。缺少新消息时，请核对设备和服务端时钟，稍后重新预览。");

    internal string SnapshotError(string code, SyncCoordinator? sync = null) => code switch
    {
        "offline" => T("The server is offline. Snapshot imports do not retry automatically.",
            "服务端离线，快照不会自动补传。"),
        "server_update" => T("Update the server, then preview the file again. Snapshot imports do not retry automatically.",
            "请先升级服务端，再手动预览文件。快照不会自动补传。"),
        "partial" => T("The import was incomplete. Missing recent messages? Check the clocks and preview again later.",
            "本次导入未完成。缺少新消息时，请核对时钟，稍后重新预览。"),
        _ => Error(code, sync)
    };

    internal string SnapshotReceipt(Reply result, long expected, SyncCoordinator sync)
    {
        bool valid = result.HasSnapshotCounts(expected);
        string counts = valid ? T(
            $"{result.Accepted} accepted · {result.Duplicates} duplicates · {result.Skipped} skipped",
            $"已接收 {result.Accepted} 条 · 重复 {result.Duplicates} 条 · 跳过 {result.Skipped} 条") : "";
        if (result.Ok && valid)
            return counts + "\n\n" + T("This selection does not establish complete history.",
                "本次仅导入所选会话，无法确认全部历史已经收录。");

        string error = result.Code == "cancelled" ? T("Transfer cancelled.", "上传已取消。") :
            result.Ok ? Error("protocol") : SnapshotError(result.Code, sync);
        if (!result.Ok && (result.Code is "invalid_snapshot" or "snapshot_size" or "snapshot_selection" or "snapshot_changed")
            && (result.Accepted ?? 0) == 0 && (result.Duplicates ?? 0) == 0 && (result.Skipped ?? 0) == 0)
            return error;
        if (valid) error += "\n" + T("Confirmed so far · ", "已确认的部分 · ") + counts;
        return error + "\n\n" + T(
            "Messages without a receipt may have arrived. Check the web app, then preview the file, select conversations and import again. Duplicates will be skipped.",
            "没有回执的消息也可能已送达。请先在网页核对，再重新预览文件、勾选对话并手动导入。重复消息会跳过。");
    }

    internal string Error(string code, SyncCoordinator? sync = null) => code switch
    {
        "offline" => T("No server response. Check your network and retry. Pending items stay on this PC.",
            "服务端未响应，请检查网络后重试。待补传项目保留在本机。"),
        "invalid_server" => T("Use an HTTPS origin or a local HTTP loopback address without a path.",
            "请使用 HTTPS 服务地址或本机 HTTP 回环地址，不含路径。"),
        "invalid_pairing" => T("Check the one-time code or create another in the web app.",
            "请检查一次性配对码，或在网页中重新生成。"),
        "unauthorized" when sync is { Paired: true, Background: false } =>
            T("The server denied device access. Background sync is off on this PC. The local pairing remains until you choose Disconnect.",
                "服务端拒绝了设备访问。本机后台同步已关闭，配对记录仍保留。可选择“解除配对”手动移除。"),
        "unauthorized" => T("Check this device's access in the web app before retrying.",
            "请在网页中检查本机的设备授权，再重试。"),
        "unpaired" => T("Pair this PC to continue.", "请先配对本机。"),
        "already_paired" => T("Already paired. Disconnect before changing servers.",
            "本机已配对，更换服务端前请先解除配对。"),
        "paused" => T("Resume local sync and check source permissions on the web.",
            "请恢复本机同步，并在网页中检查来源权限。"),
        "background_denied" => T("Check background permission on this PC and on the server.",
            "请分别核对本机与服务端的后台权限。"),
        "server_update" => T("This server could not verify access. Update the server first, then retry manually. Pending items stay on this PC.",
            "服务端无法核验访问权限。请先升级服务端，再手动重试。待补传项目保留在本机。"),
        "scope_denied" or "grant_changed" => T("Permissions changed. Refresh the list and check the source.",
            "授权已变更，请刷新列表并检查来源。"),
        "no_sync_scope" => T("No enabled sync source. Grant this PC access to a source in the web app, then check the connection.",
            "此设备没有已启用的同步来源。请在网页授权来源，再点击“检查连接”。"),
        "snapshot_required" => T("Only manual import is available. Select the snapshot source and choose Preview JSON or ZIP.",
            "当前仅可手动导入。请选择快照来源，再点击“预览 JSON 或 ZIP”。"),
        "parent_required" => T("To sync side threads, grant this PC access to the main Codex source for the same project.",
            "同步侧边会话前，请先为此设备授权同一项目的常规 Codex 来源。"),
        "invalid_window" => T("No authorized time range is available yet. Check the source start date in the web app.",
            "暂时没有可同步的授权时段。请在网页检查来源的起始日期。"),
        "unsupported" => T("Automatic access is unavailable for this source. Coverage is unconfirmed.",
            "此来源无法自动读取，收录范围尚未确认。"),
        "invalid_snapshot" => T("Choose one personal ChatGPT JSON or ZIP file on this PC. A ZIP must contain conversations.json or its numbered parts.",
            "请选择本机的一份个人 ChatGPT JSON 或 ZIP 文件。ZIP 中需有 conversations.json 或对应的编号分片。"),
        "snapshot_size" => T("A JSON file can be up to 128 MiB. A ZIP can be up to 2 GiB, with up to 128 MiB of conversation JSON in total after decompression.",
            "JSON 文件最大 128 MiB。ZIP 最大 2 GiB，解压后的对话 JSON 合计不得超过 128 MiB。"),
        "snapshot_changed" => T("The file or access changed, or the preview expired. Preview it again.",
            "文件或权限已变化，或预览已过期。请重新预览。"),
        "snapshot_selection" => T("Select 1–100 conversations from the current preview.",
            "请从当前预览中选择 1 至 100 个会话。"),
        "partial" => T("Scan incomplete. Check Questions on the web for received messages and Sources & coverage for details.",
            "尚未查全。已收到的内容可在网页的“提问记录”中查看，详情见“来源与覆盖”。"),
        "invalid_project" => T("Select the authorized personal Codex project folder for this account.",
            "请选择当前账号已授权的个人 Codex 项目目录。"),
        "codex_unavailable" => T("Check Codex access. If the CLI was updated, choose the trusted file again.",
            "请检查 Codex 的安装与权限。若已更新，请重新选择可信的命令行程序。"),
        "codex_selection" => T("Check the local codex.exe file and your Windows permissions, then select it again.",
            "请核对本机 codex.exe 文件和 Windows 权限，然后重新选择。"),
        "storage" => T("Check local storage and Credential Manager, then retry.",
            "请检查本机存储与凭据管理器后重试。"),
        "busy" => T("Local state is in use. Wait a moment and retry.", "本机数据正被使用，请稍后重试。"),
        "invalid_request" or "protocol" => T("Check that the desktop app and collector versions match.",
            "请检查桌面应用与采集器版本是否一致。"),
        "collector_missing" => T("The collector is missing. Reinstall the complete package.",
            "未找到采集器，请重新安装完整应用。"),
        "process" => T("The collector stopped. Check installation and access, then retry.",
            "采集器已停止，请检查安装与访问权限后重试。"),
        "timeout" => T("The operation timed out. Check the connection and retry.", "操作超时，请检查连接后重试。"),
        "browser" => T("Check your default browser, then try again.", "请检查默认浏览器后重试。"),
        "login" => T("The sign-in setting could not be saved. Check Windows permissions.",
            "未能保存登录启动设置，请检查 Windows 权限。"),
        "language" => T("Language changed for this session only.", "语言切换仅对本次运行生效。"),
        _ => T("Action incomplete. Check settings and retry.", "操作未完成，请检查设置后重试。")
    };
}
