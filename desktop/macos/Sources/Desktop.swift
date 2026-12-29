import Combine
import Foundation

enum LoginState: Sendable {
    case off, enabled, approval, unavailable
}

@MainActor
protocol Platform: AnyObject {
    var language: Language { get set }
    var pauseRequested: Bool { get set }
    var backgroundBlocked: Bool { get set }
    var interruptedImport: Bool { get set }
    var codexSelection: Data? { get set }
    var loginState: LoginState { get }
    func setLogin(_ enabled: Bool) throws
    func showLoginSettings()
    func open(_ origin: URL) -> Bool
}

@MainActor
protocol WakeTimer: AnyObject {
    func schedule(after seconds: Int, _ action: @escaping @MainActor () -> Void)
    func cancel()
}

@MainActor
final class CheckTimer: WakeTimer {
    private var task: Task<Void, Never>?

    func schedule(after seconds: Int, _ action: @escaping @MainActor () -> Void) {
        cancel()
        task = Task {
            do { try await Task.sleep(for: .seconds(seconds)) } catch { return }
            guard !Task.isCancelled else { return }
            action()
        }
    }

    func cancel() {
        task?.cancel()
        task = nil
    }
}

struct Device {
    var paired = false
    var paused = false
    var background = false
    var connected: Bool?
    var lastSync: Int64?
    var pending = 0
    var inProgress = false
    var confirmedUnits = 0
    var confirmedBatches = 0
    var scopes: [Scope]?

    mutating func apply(_ reply: Reply) {
        if reply.paired == false || reply.code == "unpaired" {
            self = Self()
            return
        }
        if let value = reply.paired { paired = value }
        if let value = reply.paused { paused = value }
        if let value = reply.background { background = value }
        if let value = reply.connected { connected = value }
        if reply.paired != nil || reply.inProgress != nil || reply.code == "unauthorized" {
            inProgress = reply.inProgress == true && reply.code != "unauthorized"
            confirmedUnits = inProgress ? (reply.confirmedUnits ?? 0) : 0
            confirmedBatches = inProgress ? (reply.confirmedBatches ?? 0) : 0
        }
        if let value = reply.lastSync, reply.idle != true, !inProgress || lastSync == nil {
            lastSync = value
        }
        if let value = reply.pending { pending = value }
        if let value = reply.scopes { scopes = value }
        if ["grant_changed", "unauthorized", "scope_denied"].contains(reply.code) { scopes = nil }
    }
}

@MainActor
final class Desktop: ObservableObject {
    private let collector: Collector
    private let timer: WakeTimer
    private let previewExpiry: WakeTimer
    private let platform: Platform
    private let selectTool: @Sendable (URL) throws -> Data
    private var validation: Task<Data?, Never>?
    private var running = false
    private var generation = 0
    private var awaitingTick = false
    private var awaitingRefresh = false
    private var offlineBackoff = 0
    private var syncIssue: String?
    private var previousIssue: String?
    @Published private(set) var device = Device()
    @Published private(set) var busy: Action?
    @Published private(set) var issue: String?
    @Published private(set) var ready = false
    @Published private(set) var login: LoginState = .off
    @Published private(set) var loginFailed = false
    @Published private(set) var checkingTool = false
    @Published private(set) var selectedTool: Bool
    @Published private(set) var stoppedEverywhere: Permission?
    @Published private(set) var snapshot: SnapshotSelection? {
        didSet { if snapshot == nil { previewExpiry.cancel() } }
    }
    @Published private(set) var lastImport: SnapshotReceipt?
    @Published private(set) var importUnconfirmed: Bool
    @Published var language: Language {
        didSet {
            platform.language = language
            changed?()
        }
    }
    var changed: (() -> Void)?

    var strings: Copy { Copy(language) }
    var issueMessage: String? {
        guard let issue else { return nil }
        let prefix = issue == previousIssue ? strings("上次同步 · ", "Previous sync · ") : ""
        return prefix + strings.problem(issue)
    }
    var paused: Bool { device.paused || platform.pauseRequested }
    var background: Bool { device.background && !platform.backgroundBlocked }
    var canSync: Bool { ready && device.paired && !paused }
    var canCheck: Bool { running && canSync && background }
    var collecting: Bool { busy == .sync || busy == .tick || busy == .preview || busy == .snapshot }

    init(
        collector: Collector, timer: WakeTimer, platform: Platform, previewExpiry: WakeTimer = CheckTimer(),
        selectTool: @escaping @Sendable (URL) throws -> Data = { try CodexCLI.pin($0) }
    ) {
        self.collector = collector
        self.timer = timer
        self.previewExpiry = previewExpiry
        self.platform = platform
        self.language = platform.language
        self.selectTool = selectTool
        self.selectedTool = platform.codexSelection != nil
        self.importUnconfirmed = platform.interruptedImport
    }

    func launch() {
        guard !running else { return }
        running = true
        reloadLoginState()
        submit(Request(.status))
    }

    func reloadLoginState() {
        login = platform.loginState
    }

    func setLogin(_ enabled: Bool) {
        loginFailed = false
        do { try platform.setLogin(enabled) } catch { loginFailed = true }
        reloadLoginState()
        changed?()
    }

    func showLoginSettings() { platform.showLoginSettings() }

    func chooseCodex(_ file: URL) {
        guard running, ready, device.paired, busy == nil, !checkingTool else { return }
        checkingTool = true
        changed?()
        let task = Task.detached(priority: .userInitiated) { [selectTool] in
            try? selectTool(file)
        }
        validation = task
        Task { [weak self] in
            let selection = await task.value
            guard let self, !task.isCancelled, running else { return }
            checkingTool = false
            validation = nil
            if let selection {
                platform.codexSelection = selection
                selectedTool = true
                issue = syncIssue
            } else {
                issue = "codex_signature"
            }
            changed?()
            if awaitingTick { check() }
        }
    }

    func clearCodex() {
        guard running, busy == nil, !checkingTool else { return }
        platform.codexSelection = nil
        selectedTool = false
        if issue == "codex_signature" { issue = syncIssue }
        changed?()
    }

    func wake() {
        guard running else { return }
        if !ready {
            if busy == nil { submit(Request(.status)) }
            return
        }
        if canCheck && !collecting { check() }
    }

    func stop() {
        running = false
        interrupt()
    }

    func refresh() {
        if collecting {
            awaitingRefresh = true
        } else if busy == nil {
            submit(Request(ready && device.paired ? .refresh : .status))
        }
    }

    func pair(server: String, code: String) {
        guard ready, !device.paired, busy == nil else { return }
        let origin = server.trimmingCharacters(in: .whitespacesAndNewlines)
        let key = code.trimmingCharacters(in: .whitespacesAndNewlines)
        guard serverOrigin(origin) != nil else {
            show("invalid_server")
            return
        }
        guard !key.isEmpty, key.utf8.count <= 512 else {
            show("invalid_pairing")
            return
        }
        submit(.pair(server: origin, code: key))
    }

    func bindConfirmed(_ scope: Scope, directory: URL, permissions: Set<Permission> = []) {
        guard busy == nil, ready, device.paired, scope.canBind, directory.isFileURL,
            device.scopes?.contains(scope) == true, permissions.allSatisfy(scope.serverAllows)
        else {
            show("invalid_project")
            return
        }
        submit(.bind(scope: scope.id, directory: directory, permissions: permissions))
    }

    func authorizeConfirmed(_ permission: Permission, in scope: Scope) {
        guard running, ready, device.paired, busy == nil, !checkingTool else { return }
        guard scope.bound, scope.serverAllows(permission), device.scopes?.contains(scope) == true else {
            show("scope_denied")
            return
        }
        submit(.authorize(scope: scope.id, permission))
    }

    func preview(_ file: URL, in scope: Scope) {
        guard running, canSync, busy == nil, !checkingTool, snapshot == nil else { return }
        guard device.scopes?.contains(scope) == true, scope.canImport else {
            show("scope_denied")
            return
        }
        guard let selection = SnapshotSelection(scope: scope, file: file),
            let request = selection.request(offset: 0)
        else {
            show("invalid_snapshot")
            return
        }
        snapshot = selection
        previewExpiry.schedule(after: 1800) { [weak self, weak selection] in
            guard let self, let selection, snapshot === selection else { return }
            dismissPreview()
            show("snapshot_changed")
        }
        submit(request)
    }

    func page(_ selection: SnapshotSelection, offset: Int) {
        guard running, canSync, busy == nil, !checkingTool, snapshot === selection,
            let request = selection.request(offset: offset)
        else { return }
        submit(request)
    }

    func upload(_ selection: SnapshotSelection) {
        guard running, canSync, busy == nil, !checkingTool, snapshot === selection,
            device.scopes?.contains(selection.scope) == true, let request = selection.uploadRequest()
        else { return }
        snapshot = nil
        lastImport = nil
        importUnconfirmed = false
        // A crash or quit can occur after the server accepted part of a snapshot.
        // Only this flag goes into the app's preferences.
        platform.interruptedImport = true
        submit(request, expectedMessages: selection.messages)
    }

    func dismissPreview() {
        snapshot = nil
        if busy == .preview { cancelImport() }
    }

    func cancelImport() {
        guard busy == .preview || busy == .snapshot else { return }
        interrupt()
        if canCheck {
            timer.schedule(after: 30) { [weak self] in self?.check() }
        }
    }

    func acknowledgeImportWarning() {
        guard running, importUnconfirmed, busy != .snapshot else { return }
        importUnconfirmed = false
        platform.interruptedImport = false
        if issue == "snapshot_partial" { issue = syncIssue }
        changed?()
    }

    func disable(_ permission: Permission, in scope: Scope? = nil) {
        guard running, ready, device.paired, busy == nil || collecting else { return }
        if let scope, device.scopes?.contains(where: { $0.id == scope.id }) != true {
            show("scope_denied")
            return
        }
        if collecting || checkingTool { interrupt() }
        submit(.stop(scope: scope?.id, permission))
    }

    func unpairConfirmed() {
        guard ready, device.paired, busy == nil else { return }
        submit(.unpairConfirmed)
    }

    func open() {
        guard ready, device.paired, busy == nil else { return }
        submit(Request(.open))
    }

    func sync() {
        guard canSync, busy == nil else { return }
        submit(Request(.sync))
    }

    func pause(_ value: Bool) {
        guard running, ready, device.paired, busy == nil || (value && collecting) else { return }
        if value {
            // Keep the stop decision across restarts even if the helper cannot save it.
            platform.pauseRequested = true
            interrupt()
        }
        submit(.configure(paused: value))
    }

    func setBackground(_ enabled: Bool) {
        guard running, ready, device.paired, busy == nil || (!enabled && collecting) else { return }
        if !enabled {
            platform.backgroundBlocked = true
            interrupt()
        }
        submit(.configure(background: enabled))
    }

    private func show(_ code: String) {
        if code == previousIssue { previousIssue = nil }
        issue = code
        changed?()
    }

    private func interrupt() {
        if busy == .snapshot { importUnconfirmed = true }
        snapshot = nil
        generation += 1
        validation?.cancel()
        validation = nil
        checkingTool = false
        timer.cancel()
        awaitingTick = false
        awaitingRefresh = false
        collector.stop()
        busy = nil
        changed?()
    }

    private func check() {
        guard canCheck else { return }
        if busy != nil || checkingTool {
            awaitingTick = true
            return
        }
        submit(Request(.tick))
    }

    private func submit(_ request: Request, expectedMessages: Int = 0) {
        guard running, busy == nil, !checkingTool, let action = Action(rawValue: request.action) else {
            return
        }
        if [.status, .sync, .tick, .configure, .unpair, .stop].contains(action) {
            timer.cancel()
            awaitingTick = false
        }
        busy = action
        generation += 1
        let current = generation
        let paused = request.paused
        let background = request.background
        let permission = request.permission
        let scopeID = request.scopeID
        let offset = request.offset
        if [.bind, .unpair, .authorize, .stop, .refresh].contains(action) { stoppedEverywhere = nil }
        changed?()
        collector.send(request) { [weak self] response in
            guard let self, running, current == generation else { return }
            let reply = response.checked(for: action)
            busy = nil
            receive(
                reply, for: action, paused: paused, background: background, offset: offset,
                expectedMessages: expectedMessages)
            if reply.ok, device.paired, let permission {
                if action == .stop && scopeID == nil { stoppedEverywhere = permission }
                if var sources = device.scopes, action == .stop || reply.scopes == nil {
                    for index in sources.indices where scopeID == nil || scopeID == sources[index].id {
                        sources[index].setLocal(permission, action == .authorize)
                    }
                    device.scopes = sources
                }
            }
        }
    }

    private func receive(
        _ reply: Reply, for action: Action, paused: Bool?, background: Bool?, offset: Int?,
        expectedMessages: Int
    ) {
        let previouslyAllowed = canCheck
        device.apply(reply)
        var code: String? = reply.ok ? nil : reply.code
        if code == "unauthorized", reply.paired == true, reply.background == false {
            code = "device_revoked"
            syncIssue = code
            awaitingRefresh = false
        } else if syncIssue == "device_revoked", reply.ok, reply.idle != true,
            reply.connected == true || device.background
        {
            syncIssue = nil
        }
        var checkNow = false
        if action == .status {
            ready = reply.ok && reply.paired != nil && reply.paused != nil && reply.background != nil
            if !ready { code = code ?? "invalid_reply" }
            if ready {
                previousIssue = reply.previousSyncIssue
                syncIssue = previousIssue
            }
            checkNow = ready
        }
        if action == .configure && reply.ok {
            if let paused, reply.paused == paused { platform.pauseRequested = false }
            if let background, reply.background == background { platform.backgroundBlocked = false }
            if (paused != nil && paused != reply.paused)
                || (background != nil && background != reply.background)
            {
                code = "invalid_reply"
            }
            checkNow = code == nil
        }
        if action == .open && reply.ok {
            if let origin = reply.server.flatMap(serverOrigin), device.paired {
                if !platform.open(origin) { code = "browser" }
            } else {
                code = "invalid_server"
            }
        }
        if let selection = snapshot, !canSync || device.scopes?.contains(selection.scope) != true {
            snapshot = nil
            code = code ?? "snapshot_changed"
        }
        if (action == .preview || action == .snapshot) && code == "server_update" {
            code = "snapshot_update"
        }
        if action == .preview {
            if !reply.ok {
                snapshot = nil
            } else if let offset, snapshot?.load(reply, offset: offset) != true {
                snapshot = nil
                code = code ?? "invalid_reply"
            }
        }
        if action == .snapshot {
            let refused =
                ["invalid_snapshot", "snapshot_size", "snapshot_selection", "snapshot_changed"]
                .contains(reply.code) && !reply.ok && (reply.accepted ?? 0) == 0
                && (reply.duplicates ?? 0) == 0 && (reply.skipped ?? 0) == 0
            lastImport = refused ? nil : SnapshotReceipt(reply, expected: expectedMessages)
            importUnconfirmed = !refused && (!reply.ok || lastImport == nil)
            platform.interruptedImport = importUnconfirmed
            if reply.ok && lastImport == nil { code = "invalid_reply" }
            if code == "partial" { code = "snapshot_partial" }
        }
        if !device.paired {
            syncIssue = nil
            previousIssue = nil
            snapshot = nil
            lastImport = nil
            if reply.ok && reply.paired == false {
                importUnconfirmed = false
                platform.interruptedImport = false
            }
            if action == .unpair && reply.ok {
                platform.codexSelection = nil
                selectedTool = false
            }
            if reply.ok && reply.paired == false {
                platform.pauseRequested = false
                platform.backgroundBlocked = false
            }
        } else if action == .sync || (action == .tick && reply.idle != true) {
            syncIssue = code
            previousIssue = nil
        }
        if let code, code == previousIssue { previousIssue = nil }
        if action == .pair && reply.ok && device.paired { awaitingRefresh = true }
        if (action != .open && reply.idle != true) || code != nil { issue = code ?? syncIssue }
        changed?()

        if canCheck {
            if code == "offline" {
                offlineBackoff = min(1800, max(60, offlineBackoff * 2, reply.nextCheck ?? 0))
                awaitingTick = false
            } else if reply.connected == true {
                offlineBackoff = 0
            }
            if checkNow || (!previouslyAllowed && code == nil) {
                awaitingTick = true
            } else if [.configure, .unpair, .sync, .tick, .stop].contains(action) || code == "offline" {
                let wait = max(30, offlineBackoff, min(reply.nextCheck ?? 300, 1800))
                timer.schedule(after: wait) { [weak self] in self?.check() }
            }
        } else {
            timer.cancel()
            awaitingTick = false
        }
        if awaitingRefresh {
            awaitingRefresh = false
            if device.paired {
                submit(Request(.refresh))
                return
            }
        }
        if awaitingTick { check() }
    }
}
