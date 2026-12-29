import AppKit
import SwiftUI
import UniformTypeIdentifiers

@MainActor
final class SettingsForm: ObservableObject {
    struct Selection: Identifiable {
        var id: String { scope.id }
        let directory: URL
        let scope: Scope
    }

    struct Approval {
        let scope: Scope
        let permission: Permission
    }

    @Published var approval: Approval?
    @Published var requested: Set<Permission> = []
    @Published var server = ""
    @Published var code = ""
    @Published var confirmUnpair = false
    @Published var selection: Selection?

    func clearPairing() {
        code = ""
        server = ""
    }
}

@MainActor
struct Settings: View {
    private enum Destination: Hashable {
        case status, sources, permissions, options
    }

    @ObservedObject var desktop: Desktop
    @Environment(\.accessibilityReduceTransparency) private var opaque
    @Environment(\.accessibilityReduceMotion) private var still
    @Environment(\.colorSchemeContrast) private var contrast
    @Environment(\.colorScheme) private var scheme
    @ObservedObject var form: SettingsForm

    private var text: Copy { desktop.strings }
    private var busy: Bool { desktop.busy != nil || desktop.checkingTool }
    private var device: Device { desktop.device }
    private var solidControls: Bool { opaque || contrast == .increased || still }
    private static let logo = Bundle.main.url(forResource: "mark", withExtension: "svg")
        .flatMap { NSImage(contentsOf: $0) }

    var body: some View {
        VStack(spacing: 0) {
            header.padding(20)
            if desktop.busy == .snapshot {
                Button(text.stopImport, role: .destructive) { desktop.cancelImport() }
                    .padding(.bottom, 12)
            }
            if desktop.importUnconfirmed {
                Text(text.unconfirmedImport)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 20)
                Button(text("已在网页核对", "I checked the web app")) { desktop.acknowledgeImportWarning() }
                    .padding(.top, 6)
                    .padding(.bottom, 12)
            }
            if let message = desktop.issueMessage,
                desktop.issue != "snapshot_partial" || !desktop.importUnconfirmed
            {
                Label(message, systemImage: "exclamationmark.triangle.fill")
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 12))
                    .padding(.horizontal, 20)
                    .padding(.bottom, 12)
            }
            Divider()
            ScrollViewReader { reader in
                if desktop.ready && device.paired {
                    navigation(reader)
                    Divider()
                }
                ScrollView {
                    content.padding(20)
                }
            }
        }
        .frame(minWidth: 490, minHeight: 400)
        .background(Color(nsColor: .windowBackgroundColor))
        .environment(\.locale, text.locale)
        .controlSize(.large)
        .onDisappear { form.clearPairing() }
        .alert(text("解除这台 Mac 的配对？", "Unpair this Mac?"), isPresented: $form.confirmUnpair) {
            Button(text.cancel, role: .cancel) {}
            Button(text.unpair, role: .destructive) { desktop.unpairConfirmed() }
        } message: {
            Text(
                text(
                    "这会清除本机待上传内容和目录绑定。已上传的内容不会清除。请另在网页撤销设备授权。",
                    "This removes pending uploads and folder links on this Mac. Uploaded data stays on the server. Revoke device access separately on the web."
                ))
        }
        .sheet(item: $form.selection) { selection in
            bindingSheet(selection)
        }
        .sheet(
            item: Binding(
                get: { desktop.snapshot },
                set: { if $0 == nil { desktop.dismissPreview() } }
            )
        ) { selection in
            SnapshotView(desktop: desktop, selection: selection)
        }
        .alert(
            text("确认个人项目并开启授权？", "Confirm personal project access"),
            isPresented: Binding(
                get: { form.approval != nil }, set: { if !$0 { form.approval = nil } }
            ), presenting: form.approval
        ) { item in
            Button(text.cancel, role: .cancel) {}
            Button(text("确认开启", "Enable")) {
                desktop.authorizeConfirmed(item.permission, in: item.scope)
            }
        } message: { item in
            Text(
                verbatim: item.scope.label + " · " + text.name(item.permission) + "\n"
                    + text.explanation(item.permission))
        }
    }

    private func navigation(_ reader: ScrollViewProxy) -> some View {
        HStack {
            jumpButton(text("同步", "Sync"), to: .status, reader)
            Spacer()
            jumpButton(text("本机来源", "Sources"), to: .sources, reader)
            Spacer()
            jumpButton(text("本机授权", "Permissions"), to: .permissions, reader)
            Spacer()
            jumpButton(text("运行方式", "Run options"), to: .options, reader)
        }
        .padding(.horizontal, 16)
        .frame(minHeight: 40)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(text("前往设置分区", "Jump to settings section"))
    }

    private func jumpButton(_ label: String, to destination: Destination, _ reader: ScrollViewProxy)
        -> some View
    {
        let dark = scheme == .dark
        let tint =
            dark ? Color(red: 0.56, green: 0.90, blue: 0.84) : Color(red: 0.045, green: 0.40, blue: 0.37)
        return Button {
            reader.scrollTo(destination, anchor: .top)
        } label: {
            Text(label)
                .font(.body.weight(.medium))
                .foregroundStyle(tint)
                .padding(.horizontal, 8)
                .frame(minHeight: 36)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityHint(text("跳到此分区", "Jump to this section"))
    }

    func bindingSheet(_ item: SettingsForm.Selection) -> some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(text("确认是个人项目？", "Confirm personal project")).font(.title2.bold())
            Text(
                verbatim: text(
                    "将「\(item.directory.lastPathComponent)」绑定到「\(item.scope.label)」。仅限个人对话。同步时会读取该目录下获准的问答，并上传到已配对服务端。绑定不会开启后台同步。",
                    "Link “\(item.directory.lastPathComponent)” to “\(item.scope.label)”. Personal conversations only. Sync reads authorized Q&A in this folder and uploads it to the paired server. Linking leaves background settings unchanged."
                ))
            ForEach(Permission.allCases) { permission in
                if item.scope.serverAllows(permission) && !item.scope.localAllows(permission) {
                    Toggle(
                        text.name(permission),
                        isOn: Binding(
                            get: { form.requested.contains(permission) },
                            set: { value in
                                if value {
                                    form.requested.insert(permission)
                                } else {
                                    form.requested.remove(permission)
                                }
                            }
                        )
                    )
                    .toggleStyle(.checkbox)
                    Text(text.explanation(permission)).font(.callout)
                }
            }
            HStack {
                Spacer()
                Button(text.cancel, role: .cancel) { form.selection = nil }
                    .keyboardShortcut(.cancelAction)
                Button(text("确认并绑定", "Confirm and link")) {
                    desktop.bindConfirmed(item.scope, directory: item.directory, permissions: form.requested)
                    form.selection = nil
                }
                .buttonStyle(.borderedProminent)
                .disabled(busy)
            }
        }
        .padding(24)
        .frame(width: 465)
        .fixedSize(horizontal: false, vertical: true)
    }

    var header: some View {
        HStack(spacing: 14) {
            if let icon = Self.logo {
                Image(nsImage: icon).resizable().frame(width: 48, height: 48).accessibilityHidden(true)
            }
            VStack(alignment: .leading, spacing: 3) {
                Text(text.app).font(.title2.bold())
                Label(desktop.summary, systemImage: desktop.symbol)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .accessibilityElement(children: .combine)
            Spacer(minLength: 0)
            Picker(text("语言", "Language"), selection: $desktop.language) {
                Text(text("跟随系统", "Use system")).tag(Language.system)
                Text("简体中文").tag(Language.zhHans)
                Text("English").tag(Language.en)
            }
            .labelsHidden()
            .fixedSize()
            .accessibilityLabel(text("界面语言", "Interface language"))
        }
    }

    var content: some View {
        VStack(alignment: .leading, spacing: 18) {
            if desktop.ready && device.paired {
                activity.id(Destination.status)
                sources.id(Destination.sources)
                permissions.id(Destination.permissions)
            } else if desktop.ready {
                connect
            } else if !busy {
                Button(text("重试", "Retry")) { desktop.refresh() }
            }
            options.id(Destination.options)
            if device.paired {
                Button(text.unpair + "…", role: .destructive) { form.confirmUnpair = true }
                    .disabled(busy)
                    .frame(maxWidth: .infinity, alignment: .trailing)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func pairNow() {
        guard !busy, !form.server.isEmpty, !form.code.isEmpty else { return }
        desktop.pair(server: form.server, code: form.code)
        form.code = ""
    }

    private var connect: some View {
        section(text("连接服务端", "Connect to your server")) {
            Text(
                text(
                    "请在可信的拾问网页中打开「数据与设置」，为这台 Mac 选择来源并生成一次性配对码。",
                    "On your trusted Shiwen site, open Data & Settings. Choose sources for this Mac and generate a one-time pairing code."
                ))
            VStack(alignment: .leading, spacing: 6) {
                let label = text("服务端地址", "Server address")
                Text(label).accessibilityHidden(true)
                NamedEntry(label, text: $form.server, prompt: "https://example.invalid", submit: pairNow)
                    .disabled(busy)
            }
            VStack(alignment: .leading, spacing: 6) {
                let label = text("一次性配对码", "One-time pairing code")
                Text(label).accessibilityHidden(true)
                NamedEntry(label, text: $form.code, prompt: "••••••", secure: true, submit: pairNow)
                    .privacySensitive()
                    .disabled(busy)
            }
            Button(text("配对这台 Mac", "Pair this Mac"), action: pairNow)
                .buttonStyle(ActionStyle(primary: true))
                .disabled(busy || form.server.isEmpty || form.code.isEmpty)
                .keyboardShortcut(.defaultAction)
        }
    }

    private var activity: some View {
        section(text("同步状态", "Sync status")) {
            metric(text.syncMetric, text.date(device.lastSync))
            Text(text.syncCoverage)
                .font(.callout)
                .foregroundStyle(.primary.opacity(0.78))
                .fixedSize(horizontal: false, vertical: true)
            metric(text("本机队列", "Local queue"), text.pending(device.pending))
            if device.inProgress {
                metric(text("未完成时段", "Current window"), text.checked(device))
                Text(continuation)
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let receipt = desktop.lastImport {
                Text(text.receipt(receipt)).fixedSize(horizontal: false, vertical: true)
            }
            Divider()
            actions
            Button {
                desktop.open()
            } label: {
                Label(text.browser, systemImage: "arrow.up.right.square").frame(minHeight: 30)
            }
            .disabled(busy)
            .keyboardShortcut("o")
        }
    }

    private var continuation: String {
        if desktop.paused {
            return text("已保留进度。恢复同步后可继续。", "Progress saved. Resume sync to continue.")
        }
        if desktop.canCheck {
            return text("已保留进度，后台将继续检查。", "Progress saved. Background checks will continue.")
        }
        return text(
            "已保留进度。选择“继续同步”接着检查。", "Progress saved. Choose Continue sync to pick up where you left off.")
    }

    private func metric(_ title: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(title)
            Spacer(minLength: 12)
            Text(verbatim: value).fontWeight(.medium).multilineTextAlignment(.trailing)
        }
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder
    private var actions: some View {
        #if compiler(>=6.2)
            if #available(macOS 26.0, *), !solidControls {
                plainActions
                    .padding(5)
                    .glassEffect(.regular, in: .rect(cornerRadius: 24))
            } else {
                plainActions
            }
        #else
            plainActions
        #endif
    }

    @ViewBuilder
    private var plainActions: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 10) {
                syncButton
                pauseButton
            }.fixedSize()
            VStack(alignment: .leading, spacing: 8) {
                syncButton
                pauseButton
            }
        }
    }

    private var syncButton: some View {
        Button {
            desktop.sync()
        } label: {
            Label(desktop.syncTitle, systemImage: "arrow.triangle.2.circlepath").frame(minHeight: 30)
        }
        .buttonStyle(ActionStyle(primary: true))
        .disabled(!desktop.canSync || busy)
        .keyboardShortcut("s", modifiers: [.command, .shift])
    }

    private var pauseButton: some View {
        let dark = scheme == .dark
        return Button {
            desktop.pause(!desktop.paused)
        } label: {
            HStack(spacing: 8) {
                Image(systemName: desktop.paused ? "play.fill" : "pause.fill").accessibilityHidden(true)
                Text(desktop.paused ? text.resume : text.pause)
            }
            .foregroundStyle(dark ? Color.white : Color.black)
        }
        .buttonStyle(ActionStyle(primary: false, dark: dark))
        .disabled(busy && !desktop.collecting)
        .keyboardShortcut("p", modifiers: [.command, .shift])
    }

    private var sources: some View {
        section(text("本机来源", "Sources on this Mac")) {
            Button(text.refresh) { desktop.refresh() }
                .disabled(busy && !desktop.collecting)
                .keyboardShortcut("r")
            if let scopes = device.scopes {
                if scopes.isEmpty {
                    Text(text("请在网页为这台 Mac 授权来源。", "Authorize sources for this Mac on the web."))
                } else if scopes.contains(where: { $0.canBind && !$0.bound }) {
                    Text(
                        text(
                            "请先绑定个人项目目录，再同步。侧边会话还需先绑定同一目录的主项目。",
                            "Link your personal project folder before syncing. For side threads, link the main project in the same folder first."
                        )
                    )
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
                }
                ForEach(scopes) { scope in
                    Divider()
                    HStack(spacing: 12) {
                        VStack(alignment: .leading, spacing: 3) {
                            Text(verbatim: scope.label).font(.headline)
                            Text(text.scope(scope.kind) + " · " + scopeSummary(scope))
                                .font(.callout).foregroundStyle(.primary.opacity(0.78))
                        }
                        .accessibilityElement(children: .combine)
                        Spacer()
                        if scope.canBind {
                            let title =
                                scope.bound ? text("核验目录", "Verify folder") : text("绑定目录", "Link folder")
                            Button(title + "…") { choose(scope) }
                                .fixedSize().disabled(busy)
                                .accessibilityLabel(title + " · " + scope.label)
                        } else if scope.canImport {
                            let title = text.previewTitle
                            Button(title) { chooseSnapshot(scope) }
                                .fixedSize().disabled(busy || !desktop.canSync)
                                .accessibilityLabel(title + " · " + scope.label)
                        }
                    }
                    if scope.canImport {
                        Text(
                            desktop.paused
                                ? text("恢复同步后可手动导入。", "Resume sync to import a file.")
                                : text(
                                    "仅限本人独有的 JSON 或 ZIP 副本。导入前须在本机确认对话。副本不会自动更新。",
                                    "Use only your own JSON or ZIP file. Select conversations locally before importing. Snapshots do not update automatically."
                                )
                        )
                        .font(.callout).foregroundStyle(.primary.opacity(0.78))
                        .fixedSize(horizontal: false, vertical: true)
                    }
                    if scope.kind == "codex" && scope.bound {
                        ForEach(Permission.allCases) { permission in
                            permissionControl(permission, scope: scope)
                        }
                    }
                }
            } else {
                Text(
                    text(
                        "刷新连接可核对授权并绑定个人 Codex 目录。",
                        "Refresh to review permissions and link personal Codex folders."))
            }
            Divider()
            VStack(alignment: .leading, spacing: 9) {
                let status =
                    desktop.selectedTool ? text("已手动选择", "Selected locally") : text("自动查找", "Automatic")
                Text("Codex CLI · " + status).font(.headline)
                Text(
                    text(
                        "自动查找失败时，可指定官方命令行程序。更新后请重新选择。",
                        "If automatic detection fails, select the official executable. Select it again after updates."
                    )
                )
                .font(.callout).foregroundStyle(.primary.opacity(0.78))
                HStack {
                    Button(text("选择程序…", "Choose executable…")) { chooseCodex() }
                    if desktop.selectedTool {
                        Button(text("恢复自动查找", "Use automatic detection")) { desktop.clearCodex() }
                    }
                }.disabled(busy)
            }
        }
    }

    private func permissionControl(_ permission: Permission, scope: Scope) -> some View {
        let enabled = scope.localAllows(permission)
        let available = scope.serverAllows(permission)
        let title = enabled ? text("关闭", "Disable") : text("开启…", "Enable…")
        let state = text.permissionState(permission, in: scope)
        return HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 3) {
                Text(text.name(permission))
                Text(state).foregroundStyle(.primary.opacity(0.78)).font(.callout)
            }
            .accessibilityElement(children: .combine)
            Spacer()
            Button(title) {
                if enabled {
                    desktop.disable(permission, in: scope)
                } else {
                    form.approval = .init(scope: scope, permission: permission)
                }
            }
            .fixedSize()
            .accessibilityLabel(title + " · " + text.name(permission) + " · " + scope.label)
            .accessibilityValue(state)
            .disabled(enabled ? busy && !desktop.collecting : busy || !available)
        }
    }

    private var permissions: some View {
        section(text("本机授权", "Local permissions")) {
            Text(
                text(
                    "查库和复习需分别授权，并配置可信的本机钩子。关闭查库或撤销设备只能停止后续查询，已交给 Codex 的内容无法收回。",
                    "Lookup and review each need permission and a trusted local hook. Disabling lookup or revoking this device stops future searches. Context already shared with Codex cannot be recalled."
                )
            )
            .fixedSize(horizontal: false, vertical: true)
            Text(text.explanation(.review)).font(.callout).foregroundStyle(.primary.opacity(0.78))
            Text(
                text(
                    "以下操作离线也可用，影响这台 Mac 上的所有项目。",
                    "These controls work offline and affect every project on this Mac."))
            ViewThatFits(in: .horizontal) {
                HStack { stopButtons }.fixedSize()
                VStack(alignment: .leading, spacing: 8) { stopButtons }
            }.disabled(busy && !desktop.collecting)
            if let permission = desktop.stoppedEverywhere {
                Label(
                    text.name(permission) + " · " + text("本机已全部关闭", "Disabled on this Mac"),
                    systemImage: "checkmark.circle")
            }
        }
    }

    @ViewBuilder
    private var stopButtons: some View {
        Button(text("关闭本机全部查库", "Disable all lookup")) { desktop.disable(.lookup) }
        Button(text("关闭本机全部复习", "Disable all review prompts")) { desktop.disable(.review) }
    }

    private func scopeSummary(_ scope: Scope) -> String {
        if !scope.enabled { return text("已停用", "Disabled") }
        if !scope.canBind {
            return scope.kind == "snapshot"
                ? text("仅手动导入", "Manual import only")
                : text("暂无自动读取入口", "Automatic collection unavailable")
        }
        return scope.bound ? text("已绑定", "Linked") : text("未绑定", "Not linked")
    }

    private func choose(_ scope: Scope) {
        guard let window = NSApp.keyWindow else { return }
        let panel = NSOpenPanel()
        panel.title = text("选择个人项目目录", "Choose your personal project folder")
        panel.prompt = text("选择", "Choose")
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = false
        panel.allowsMultipleSelection = false
        panel.beginSheetModal(for: window) { response in
            if response == .OK, let url = panel.url {
                form.requested = []
                form.selection = SettingsForm.Selection(directory: url, scope: scope)
            }
        }
    }

    private func chooseCodex() {
        guard let window = NSApp.keyWindow else { return }
        let panel = NSOpenPanel()
        panel.title = text("选择官方 Codex 命令", "Choose the official Codex CLI")
        panel.prompt = text("核验并使用", "Verify and use")
        panel.message = text(
            "选择名为 codex 的本机可执行文件。拾问会检查 OpenAI 签名，并在本机保存文件书签和摘要。",
            "Choose the local codex executable. Shiwen checks its OpenAI signature and saves a file bookmark and digest on this Mac."
        )
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.canCreateDirectories = false
        panel.treatsFilePackagesAsDirectories = true
        panel.allowsMultipleSelection = false
        panel.beginSheetModal(for: window) { response in
            if response == .OK, let file = panel.url { desktop.chooseCodex(file) }
        }
    }

    private func chooseSnapshot(_ scope: Scope) {
        guard let window = NSApp.keyWindow else { return }
        let panel = NSOpenPanel()
        panel.title = text("选择个人对话副本", "Choose a personal conversation snapshot")
        panel.prompt = text("确认个人副本并预览", "Confirm personal file and preview")
        panel.message = text.snapshotPrompt
        panel.allowedContentTypes = [.json, .zip]
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.canCreateDirectories = false
        panel.allowsMultipleSelection = false
        panel.resolvesAliases = false
        panel.beginSheetModal(for: window) { response in
            if response == .OK, let file = panel.url { desktop.preview(file, in: scope) }
        }
    }

    private var options: some View {
        section(text("运行方式", "Run options")) {
            if desktop.ready && device.paired {
                NamedToggle(
                    text("允许本机后台同步", "Allow background sync on this Mac"),
                    isOn: Binding(
                        get: { desktop.background }, set: { desktop.setBackground($0) }
                    )
                )
                .disabled(busy && !(desktop.busy == .tick && desktop.background))
                Text(
                    text(
                        "网页也需授权。关闭设置或浏览器后，拾问仍在菜单栏运行。退出拾问会停止本机采集。",
                        "Web permission is also required. Closing Settings or the browser leaves Shiwen running in the menu bar. Quitting stops collection on this Mac."
                    )
                )
                .font(.callout).foregroundStyle(.primary.opacity(0.78))
                Divider()
            }
            let approval = text(
                "等待系统批准，当前不会在登录时启动。", "Waiting for approval. Launch at login is currently off.")
            NamedToggle(
                text("登录时打开拾问", "Open Shiwen at login"),
                help: desktop.login == .approval ? approval : nil,
                isOn: Binding(
                    get: { desktop.login == .enabled || desktop.login == .approval },
                    set: { desktop.setLogin($0) }
                )
            )
            .disabled(desktop.login == .unavailable)
            if desktop.loginFailed || desktop.login == .unavailable {
                Text(
                    text(
                        "无法设置登录项。请确认应用已安装并检查系统设置。",
                        "Can’t manage the login item. Check the app installation and System Settings."))
            } else if desktop.login == .approval {
                Text(approval)
            }
            if desktop.loginFailed || desktop.login == .approval || desktop.login == .unavailable {
                Button(text("打开登录项设置", "Open Login Items settings")) { desktop.showLoginSettings() }
            }
        }
    }

    private func section<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(title).font(.headline).accessibilityAddTraits(.isHeader)
            content()
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 16))
        .overlay(RoundedRectangle(cornerRadius: 16).strokeBorder(Color(nsColor: .separatorColor)))
    }
}

private struct ActionStyle: ButtonStyle {
    @Environment(\.isEnabled) private var enabled
    let primary: Bool
    var dark = false
    private let accent = Color(red: 0.045, green: 0.40, blue: 0.37)

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.body.weight(.medium))
            .padding(.horizontal, 18)
            .frame(minHeight: 44)
            .foregroundStyle(primary || dark ? Color.white : Color.black)
            .background(primary ? accent : Color(white: dark ? 0.28 : 0.90), in: Capsule())
            .contentShape(Capsule())
            .opacity(enabled ? (configuration.isPressed ? 0.8 : 1) : 0.50)
    }
}
