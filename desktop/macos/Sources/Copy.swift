import Foundation

enum Language: String, CaseIterable, Identifiable {
    case system
    case zhHans = "zh-Hans"
    case en
    var id: String { rawValue }
}

struct Copy {
    private let chinese: Bool
    let locale: Locale

    init(_ language: Language, preferred: [String] = Locale.preferredLanguages) {
        let first = preferred.first?.lowercased() ?? ""
        let simplified = first == "zh" || first.hasPrefix("zh-hans") || ["zh-cn", "zh-sg"].contains(first)
        chinese = language == .zhHans || (language == .system && simplified)
        locale = Locale(identifier: chinese ? "zh-Hans" : "en")
    }

    func callAsFunction(_ zh: String, _ en: String) -> String { chinese ? zh : en }

    func date(_ time: Int64?, includeZone: Bool = true) -> String {
        guard let time else { return self("尚无完成记录", "No completed sync yet") }
        let date = Date(timeIntervalSince1970: TimeInterval(time))
        var style = Date.FormatStyle(date: .abbreviated, time: .shortened, locale: locale)
        style.timeZone = TimeZone(identifier: "Asia/Shanghai") ?? TimeZone(secondsFromGMT: 28_800) ?? .gmt
        return date.formatted(style) + (includeZone ? self(" · 北京时间", " · Beijing time") : "")
    }

    func pending(_ count: Int) -> String {
        let number = count.formatted(.number.locale(locale))
        return self("\(number) 批待上传", count == 1 ? "1 batch pending" : "\(number) batches pending")
    }

    func checked(_ device: Device) -> String {
        let units = device.confirmedUnits.formatted(.number.locale(locale))
        let batches = device.confirmedBatches.formatted(.number.locale(locale))
        let threads = device.confirmedUnits == 1 ? "1 root conversation" : "\(units) root conversations"
        let receipts = device.confirmedBatches == 1 ? "1 batch" : "\(batches) batches"
        if device.confirmedUnits == 0 {
            return self(
                "首个主会话尚未核对完 · 已确认 \(batches) 批",
                "Checking the first root conversation · \(receipts) acknowledged")
        }
        return self("已核对 \(units) 个主会话 · 已确认 \(batches) 批", "\(threads) checked · \(receipts) acknowledged")
    }

    func scope(_ kind: String) -> String {
        switch kind {
        case "codex": "Codex"
        case "side": self("Codex 侧边会话", "Codex side threads")
        case "chat": "Chat"
        case "work": "Work"
        case "snapshot": self("导入副本", "Imported snapshot")
        default: self("其他来源", "Other source")
        }
    }

    var app: String { self("拾问", "Shiwen") }
    var settings: String { self("桌面设置", "Desktop settings") }
    var syncMetric: String { self("可自动读取来源的上次同步", "Last sync for automatic sources") }
    var syncCoverage: String {
        self(
            "此时间仅适用于可自动读取的来源，不含普通 Chat、Work 和手动导入的副本。请在网页核对各来源的覆盖情况。",
            "This time covers sources that support automatic collection. It excludes Chat, Work and manual imports. Check each source on the web."
        )
    }
    var sync: String { self("立即同步", "Sync now") }
    var pause: String { self("暂停同步", "Pause sync") }
    var resume: String { self("恢复同步", "Resume sync") }
    var refresh: String { self("刷新连接", "Refresh connection") }
    var browser: String { self("在浏览器打开拾问", "Open Shiwen in browser") }
    var cancel: String { self("取消", "Cancel") }
    var quit: String { self("退出拾问", "Quit Shiwen") }
    var unpair: String { self("解除本机配对", "Unpair this Mac") }
    var stopImport: String { self("取消导入", "Cancel import") }
    var previewTitle: String { self("预览副本…", "Preview snapshot…") }
    var snapshotLimits: String {
        self(
            "JSON 最大 128 MiB。ZIP 最大 2 GiB，其中的对话 JSON 解压后合计最多 128 MiB。",
            "Choose a JSON file up to 128 MiB or a ZIP up to 2 GiB. Conversation JSON files in a ZIP can total up to 128 MiB uncompressed."
        )
    }
    var snapshotPrompt: String {
        self(
            "只选本人独有的个人副本。请勿选择组织、他人、混合或归属不明的资料。",
            "Choose only your personal data. Exclude organizational, shared, mixed or unverified files."
        ) + "\n" + snapshotLimits + "\n"
            + self(
                "预览前会向服务端核对授权，文件和预览内容只在本机处理。",
                "Shiwen checks access with your server. The file and preview stay on your Mac.")
    }
    var snapshotTime: String {
        self(
            "预览开始那一秒及之后的消息暂不导入。缺少新消息时，请核对设备和服务端时钟，稍后重新预览。",
            "Messages dated at or after the second the preview started are excluded. Check the device and server clocks and preview again later if needed."
        )
    }

    var unconfirmedImport: String {
        self(
            "未确认全部保存。没有回执的消息也可能已送达。请先在网页核对，再重新预览文件、勾选对话并手动导入。重复消息会跳过。",
            "Messages without a receipt may have arrived. Check the web app, then preview the file, select conversations and import again. Duplicates will be skipped."
        )
    }

    func receipt(_ value: SnapshotReceipt) -> String {
        let state = value.complete ? self("副本导入", "Snapshot import") : self("已确认的部分", "Confirmed so far")
        return state + " · "
            + self(
                "接收 \(value.accepted) 条，重复 \(value.duplicates) 条，跳过 \(value.skipped) 条",
                "\(value.accepted) accepted, \(value.duplicates) duplicates, \(value.skipped) skipped"
            )
    }

    func name(_ item: Permission) -> String {
        item == .lookup ? self("答前查库", "Before-answer lookup") : self("复习提醒与自评", "Review prompts and ratings")
    }

    func permissionState(_ item: Permission, in scope: Scope) -> String {
        switch (scope.localAllows(item), scope.serverAllows(item)) {
        case (true, true): self("本机已允许", "Allowed on this Mac")
        case (false, true): self("本机未允许", "Off on this Mac")
        case (true, false): self("本机已允许，网页未启用", "Allowed on this Mac, unavailable on the web")
        case (false, false): self("请先在网页授权", "Web permission required")
        }
    }

    func explanation(_ item: Permission) -> String {
        switch item {
        case .lookup:
            self(
                "查库会将当前问题发送至已配对服务端，并把相关历史交给 Codex。停用或撤销设备只能停止后续查询，已共享的内容无法收回。",
                "Lookup sends your question to the paired server and relevant history to Codex. Disabling it or revoking the device stops future queries. Shared context cannot be recalled."
            )
        case .review:
            self(
                "配置并信任本机钩子后，到达提醒时间的首次普通提问可收到复习清单。明确回复的自评会保存到服务端。没有提问时不会主动唤起 Codex。",
                "With a configured, trusted local hook, the first regular question after the reminder time can bring up a review list. Explicit ratings are saved to your server. Shiwen won’t start Codex on its own."
            )
        }
    }

    func progress(_ action: Action) -> String {
        switch action {
        case .status: self("正在读取本机状态", "Checking local status")
        case .pair: self("正在配对", "Pairing")
        case .refresh: self("正在核对连接", "Checking connection")
        case .open: self("正在打开浏览器", "Opening browser")
        case .bind: self("正在验证个人项目", "Verifying personal project")
        case .configure: self("正在保存本机设置", "Saving local settings")
        case .sync, .tick: self("正在检查并同步", "Checking for updates")
        case .unpair: self("正在解除配对", "Unpairing")
        case .authorize: self("正在核验本机授权", "Checking local permission")
        case .stop: self("正在关闭本机授权", "Disabling local permission")
        case .preview: self("正在本机核对副本", "Checking snapshot on this Mac")
        case .snapshot: self("正在导入所选对话", "Importing selected conversations")
        }
    }

    func problem(_ code: String) -> String {
        switch code {
        case "offline":
            self("无法连接服务端。请检查网络和服务端状态后重试。", "Can’t connect. Check the network and server, then retry.")
        case "invalid_server":
            self(
                "请输入 HTTPS 地址。本机回环地址也可用 HTTP。请省略路径。",
                "Enter an HTTPS origin without a path. HTTP is allowed on loopback only.")
        case "invalid_pairing":
            self("配对码无效或已过期。请在网页生成新码。", "This code is invalid or expired. Generate a new code on the web.")
        case "unauthorized":
            self(
                "设备授权失效。请在网页检查设备，必要时重新配对。",
                "Device access expired. Check the device on the web and pair again if needed.")
        case "device_revoked":
            self(
                "设备授权失效。本机后台同步已停止，配对仍保留。可手动选择“解除本机配对”。",
                "Device access ended. Background sync is off on this Mac. Pairing is retained. Choose “Unpair this Mac” to remove it."
            )
        case "server_update":
            self(
                "请核对服务端版本，升级后手动同步。待上传批次仍保留。",
                "Check the server version and sync manually after updating. Pending batches are kept."
            )
        case "unpaired":
            self("本机未配对。请先连接服务端。", "This Mac isn’t paired. Connect to your server first.")
        case "already_paired":
            self("本机已配对。请刷新连接。", "This Mac is already paired. Refresh the connection.")
        case "paused":
            self("同步已暂停。请检查本机与网页的同步设置。", "Sync is paused. Check local and web settings.")
        case "background_denied":
            self("后台同步未获准。请检查本机和网页的后台授权。", "Background sync needs permission on this Mac and on the web.")
        case "scope_denied", "grant_changed":
            self("来源授权有变。请在网页核对后刷新连接。", "Source permissions changed. Review them on the web and refresh.")
        case "no_sync_scope":
            self(
                "本机未启用自动同步来源。请在网页授权来源，再刷新连接。",
                "No automatic sources are enabled on this Mac. Authorize a source on the web, then refresh.")
        case "snapshot_required":
            self(
                "本机仅获准手动导入。请在“本机来源”选择“预览副本”，再确认要导入的对话。",
                "Only manual import is enabled. Choose “Preview snapshot” under “Sources on this Mac”, then select conversations to import."
            )
        case "parent_required":
            self(
                "请先在网页授权同一项目的常规 Codex 会话，再在本机绑定该目录。",
                "Authorize regular Codex threads for the same project on the web, then link the folder on this Mac."
            )
        case "invalid_window":
            self(
                "当前没有获准同步的时间段。请在网页核对来源的授权日期。",
                "No time period is authorized for sync. Check the source dates on the web.")
        case "unsupported":
            self(
                "此来源暂不支持自动读取。请在网页检查来源状态。",
                "This source doesn’t support automatic collection. Check its status on the web.")
        case "partial":
            self(
                "尚未查全。已收到的内容可在网页的“提问记录”中查看，详情见“来源与覆盖”。",
                "Scan incomplete. Check Questions on the web for received messages and Sources & coverage for details."
            )
        case "invalid_project":
            self(
                "请先绑定获准的个人 Codex 目录，侧边会话还需绑定主项目。",
                "Link an authorized personal Codex folder. Side threads also need their main project.")
        case "invalid_snapshot":
            self(
                "请选择本人独有的对话 JSON 或包含 conversations.json 或其数字分片的 ZIP。请勿使用链接或混合资料。",
                "Choose your own conversation JSON or a ZIP with conversations.json or its numbered parts. Avoid links and mixed data."
            )
        case "snapshot_size":
            snapshotLimits
        case "snapshot_changed":
            self(
                "文件或授权已变化，或预览已过期。请刷新后重新选择。",
                "The file or permission changed, or the preview expired. Refresh and select again.")
        case "snapshot_selection":
            self("请重新预览并选择 1 至 100 条对话。", "Preview again and choose 1 to 100 conversations.")
        case "snapshot_partial":
            self(
                "副本未完整导入。请在网页核对记录。缺少新消息时，请核对时钟，稍后重新预览。",
                "Snapshot import was incomplete. Check the web app. Missing recent messages? Check the clocks and preview again later."
            )
        case "snapshot_update":
            self(
                "请先升级服务端，再手动预览文件。副本不会自动补传。",
                "Update the server, then preview the file again. Snapshot imports do not retry automatically.")
        case "codex_unavailable":
            self(
                "无法核验 Codex。请检查个人账号和命令行工具。手动选择的程序更新后需重新选择。",
                "Can’t verify Codex. Check the CLI and personal sign-in. Select the executable again after updates."
            )
        case "codex_signature":
            self(
                "未更改选择。请使用 OpenAI 签名且名为 codex 的本机可执行文件。",
                "Selection unchanged. Choose the local codex executable signed by OpenAI.")
        case "storage":
            self(
                "无法访问本机存储。请检查磁盘空间和钥匙串后重试。",
                "Local storage is unavailable. Check free space and Keychain, then retry.")
        case "busy":
            self("本机任务尚未完成。请稍后重试。", "Another task is in progress. Try again shortly.")
        case "invalid_request", "invalid_reply", "collector":
            self(
                "采集工具未正常响应。请重试或重新安装完整应用。",
                "The collector didn’t respond correctly. Retry or reinstall the complete app.")
        case "timeout":
            self("本次操作已超时并停止。请检查连接后重试。", "The task timed out and stopped. Check the connection and retry.")
        case "browser":
            self("无法打开浏览器。请检查默认浏览器设置。", "Can’t open the browser. Check your default browser settings.")
        default:
            self("未能完成操作。请刷新连接后重试。", "Couldn’t complete the task. Refresh the connection and retry.")
        }
    }
}

extension Desktop {
    var syncTitle: String {
        device.inProgress ? strings("继续同步", "Continue sync") : strings.sync
    }

    var summary: String {
        let text = strings
        if let busy { return text.progress(busy) }
        if checkingTool { return text("正在核验程序签名", "Verifying the executable") }
        if !ready { return text("本机状态待检查", "Local status unknown") }
        if !device.paired { return text("尚未配对", "Not paired") }
        if paused { return text("同步已暂停", "Sync paused") }
        if device.connected == false { return text("服务端离线", "Server offline") }
        if issue != nil || importUnconfirmed { return text("请检查同步状态", "Check sync status") }
        if device.inProgress { return text("同步尚未完成", "Sync in progress") }
        if device.connected == nil { return text("已配对，连接待核对", "Paired, connection unverified") }
        return background ? text("后台同步已开启", "Background sync on") : text("仅手动同步", "Manual sync only")
    }

    var symbol: String {
        if busy != nil || checkingTool { return "arrow.triangle.2.circlepath" }
        if issue != nil || importUnconfirmed || device.connected == false || loginFailed {
            return "exclamationmark.triangle"
        }
        if paused { return "pause.circle" }
        if device.inProgress { return "clock.arrow.circlepath" }
        return "book.closed"
    }
}
