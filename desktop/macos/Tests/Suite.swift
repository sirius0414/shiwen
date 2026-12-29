import AppKit
import Foundation

@MainActor
final class TestPlatform: Platform {
    var language: Language = .en
    var pauseRequested = false
    var backgroundBlocked = false
    var interruptedImport = false
    var codexSelection: Data?
    var loginState: LoginState = .off
    var loginRequests: [Bool] = []
    var opened: [URL] = []
    var allowBrowser = true
    var failLogin = false
    var showedSettings = false

    func setLogin(_ enabled: Bool) throws {
        loginRequests.append(enabled)
        if failLogin { throw CocoaError(.userCancelled) }
        loginState = enabled ? .approval : .off
    }

    func showLoginSettings() { showedSettings = true }

    func open(_ origin: URL) -> Bool {
        opened.append(origin)
        return allowBrowser
    }
}

@MainActor
final class TestTimer: WakeTimer {
    var delay: Int?
    var next: (@MainActor () -> Void)?

    func schedule(after seconds: Int, _ action: @escaping @MainActor () -> Void) {
        delay = seconds
        next = action
    }

    func cancel() {
        delay = nil
        next = nil
    }

    func fire() {
        let callback = next
        cancel()
        callback?()
    }
}

@MainActor
final class TestCollector: Collector {
    var sent: [Request] = []
    var pending: (@MainActor (Reply) -> Void)?
    var discarded: (@MainActor (Reply) -> Void)?

    func send(_ request: Request, then: @escaping @MainActor (Reply) -> Void) {
        Suite.check(pending == nil)
        sent.append(request)
        pending = then
    }

    func reply(_ value: Reply) {
        Suite.check(pending != nil)
        let completion = pending
        pending = nil
        completion?(value)
    }

    func stop() {
        discarded = pending
        pending = nil
    }
}

@MainActor
struct Rig {
    let agent = TestCollector()
    let timer = TestTimer()
    let expiry = TestTimer()
    let platform: TestPlatform
    let app: Desktop

    init(platform: TestPlatform = TestPlatform()) {
        self.platform = platform
        app = Desktop(collector: agent, timer: timer, platform: platform, previewExpiry: expiry)
    }

    func begin(paired: Bool = true, paused: Bool = false, background: Bool = false) {
        app.launch()
        Suite.check(agent.sent.map(\.action) == ["status"])
        agent.reply(Reply(ok: true, code: "ok", paired: paired, paused: paused, background: background))
        Suite.check(platform.loginRequests.isEmpty)
    }
}

@main
@MainActor
enum Suite {
    private static var count = 0

    static func check(_ expression: @autoclosure () -> Bool, line: Int = #line) {
        guard expression() else {
            print("FAILED / 未通过 · \(line)")
            exit(1)
        }
        count += 1
    }

    static func main() async throws {
        let arguments = CommandLine.arguments
        guard arguments.count >= 3 else { exit(2) }
        let scratch = URL(fileURLWithPath: arguments[1])
        let fixture = URL(fileURLWithPath: arguments[2])
        try transport()
        try lock(scratch)
        try await executable(scratch)
        try await scheduling()
        timerAndLifecycle()
        idleChecks()
        previousSync()
        progress()
        revocation()
        activationAndSafety()
        interactive(folder: scratch)
        try permissions(folder: scratch)
        try snapshots(folder: scratch)
        text()
        try await process(fixture)
        if arguments.contains("--views") {
            try Views.verify(scratch: scratch)
            try await Controls.verify()
        }
        if let index = arguments.firstIndex(of: "--bundle") {
            try await bundled(URL(fileURLWithPath: arguments[index + 1]))
        }
        print("Passed / 已通过 · \(count)")
    }

    private static func transport() throws {
        for valid in [
            "https://example.invalid", "https://example.invalid:9443/", "http://localhost:8800",
            "http://127.0.0.1", "http://[::1]:3000/",
        ] {
            check(serverOrigin(valid) != nil)
        }
        for invalid in [
            "https://", "file:note", "http://example.invalid", "http://localhost.evil.invalid",
            "http://user@localhost", "https://user:pass@example.invalid",
            "https://example.invalid/extra", "https://example.invalid?code=1", "https://example.invalid#tag",
            "https://example.invalid:0", "https://example.invalid:65536", "http://localhost\\bad",
            "http://local%68ost", "https://example.invalid\n", "javascript:void(0)", "",
        ] {
            check(serverOrigin(invalid) == nil)
        }
        let configure = try Request.configure(paused: true).frame()
        let object = try JSONSerialization.jsonObject(with: configure) as? [String: Any]
        check(object?.count == 2 && object?["paused"] as? Bool == true)
        check(configure.last == 10)
        let invalid = Request.pair(server: "", code: String(repeating: "x", count: 33_000))
        check((try? invalid.frame()) == nil)
        let scope = #"{"id":"example","kind":"codex","label":"Test","bound":false,"enabled":true}"#
        let repeated = #"{"ok":true,"code":"ok","scopes":[\#(scope),\#(scope)]}"#
        check(!Reply.decode(Data(repeated.utf8), exitedCleanly: true).ok)
        check(!Reply.decode(Data(#"{"ok":true,"code":"ok","pending":-1}"#.utf8), exitedCleanly: true).ok)
        check(!Reply.decode(Data(#"{"ok":true,"code":"ok"} {}"#.utf8), exitedCleanly: true).ok)
        let timed = Reply.decode(
            Data(#"{"ok":true,"code":"ok","last_sync":17,"next_check":41}"#.utf8), exitedCleanly: true)
        check(timed.lastSync == 17 && timed.nextCheck == 41)
        let progress =
            #"{"ok":true,"code":"ok","in_progress":true,"confirmed_units":21,"confirmed_batches":4}"#
        let active = Reply.decode(Data(progress.utf8), exitedCleanly: true)
        check(active.inProgress == true && active.confirmedUnits == 21 && active.confirmedBatches == 4)
        let first = Reply.decode(
            Data(progress.replacingOccurrences(of: "21", with: "0").utf8), exitedCleanly: true)
        check(first.inProgress == true && first.confirmedUnits == 0 && first.confirmedBatches == 4)
        for invalid in [
            #"{"ok":true,"code":"ok","in_progress":true}"#,
            #"{"ok":true,"code":"ok","in_progress":true,"confirmed_batches":4}"#,
            #"{"ok":true,"code":"ok","in_progress":true,"confirmed_units":0,"confirmed_batches":0}"#,
            #"{"ok":true,"code":"ok","in_progress":true,"confirmed_units":-1,"confirmed_batches":4}"#,
            #"{"ok":true,"code":"ok","in_progress":false,"confirmed_units":4}"#,
            #"{"ok":true,"code":"ok","confirmed_batches":9}"#,
        ] {
            check(!Reply.decode(Data(invalid.utf8), exitedCleanly: true).ok)
        }
        let binding = try Request.bind(scope: "sample", directory: FileManager.default.temporaryDirectory)
            .frame()
        let fields = try JSONSerialization.jsonObject(with: binding) as? [String: Any]
        check(fields?["scope_id"] as? String == "sample")
        check(fields?["personal"] as? Bool == true)
        check(fields?["allow_lookup"] == nil && fields?["allow_review"] == nil)
    }

    private static func lock(_ directory: URL) throws {
        let root = directory.appendingPathComponent("lease")
        var first: InstanceLock? = try InstanceLock(folder: root)
        check(first != nil)
        do {
            _ = try InstanceLock(folder: root)
            check(false)
        } catch InstanceLock.Failure.running { check(true) }
        first = nil
        _ = try InstanceLock(folder: root)
        let unsafe = directory.appendingPathComponent("unsafe-lease")
        try? FileManager.default.removeItem(at: unsafe)
        try FileManager.default.createSymbolicLink(at: unsafe, withDestinationURL: root)
        check((try? InstanceLock(folder: unsafe)) == nil)
    }

    private static func executable(_ directory: URL) async throws {
        let candidate = directory.appendingPathComponent("codex")
        try Data("synthetic executable".utf8).write(to: candidate)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: candidate.path)
        check(CodexCLI.variables(nil).isEmpty)
        check((try? CodexCLI.pin(candidate, verify: { _ in false })) == nil)
        let selection = try CodexCLI.pin(candidate, verify: { _ in true })
        let values = CodexCLI.variables(selection, verify: { _ in true })
        check(values.count == 2)
        check(values[0] == "SHIWEN_CODEX_BIN=" + candidate.resolvingSymlinksInPath().path)
        check(
            values[1].hasPrefix("SHIWEN_CODEX_SHA256=") && values[1].split(separator: "=").last?.count == 64)
        let blocked = ["SHIWEN_CODEX_BIN=", "SHIWEN_CODEX_SHA256="]
        check(CodexCLI.variables(selection, verify: { _ in false }) == blocked)
        check(CodexCLI.variables(Data(), verify: { _ in true }) == blocked)

        let system = TestPlatform()
        let agent = TestCollector()
        let timer = TestTimer()
        let desktop = Desktop(collector: agent, timer: timer, platform: system) { file in
            try CodexCLI.pin(file, verify: { _ in true })
        }
        desktop.launch()
        agent.reply(Reply(ok: true, code: "ok", paired: true, paused: false, background: true))
        agent.reply(Reply(ok: true, code: "ok"))
        desktop.chooseCodex(candidate)
        timer.fire()
        check(desktop.checkingTool && desktop.busy == nil)
        for _ in 0..<100 where desktop.checkingTool { try await Task.sleep(for: .milliseconds(10)) }
        check(desktop.selectedTool && system.codexSelection != nil && desktop.busy == .tick)
        agent.reply(Reply(ok: true, code: "ok"))
        desktop.clearCodex()
        check(!desktop.selectedTool && system.codexSelection == nil)
        try FileManager.default.removeItem(at: candidate)
        check(CodexCLI.variables(selection, verify: { _ in true }) == blocked)
        desktop.chooseCodex(candidate)
        for _ in 0..<100 where desktop.checkingTool { try await Task.sleep(for: .milliseconds(10)) }
        check(desktop.issue == "codex_signature" && !desktop.selectedTool)
        desktop.stop()
    }

    private static func scheduling() async throws {
        let clock = CheckTimer()
        var signals = 0
        clock.schedule(after: 0) { signals += 8 }
        clock.schedule(after: 0) { signals += 1 }
        for _ in 0..<100 where signals == 0 { try await Task.sleep(for: .milliseconds(10)) }
        check(signals == 1)
        clock.schedule(after: 0) { signals += 16 }
        clock.cancel()
        try await Task.sleep(for: .milliseconds(20))
        check(signals == 1)
    }

    private static func timerAndLifecycle() {
        let rig = Rig()
        rig.begin(background: true)
        let (app, agent, timer) = (rig.app, rig.agent, rig.timer)
        check(app.busy == .tick && agent.sent.count == 2)
        app.launch()
        app.wake()
        app.sync()
        app.refresh()
        app.refresh()
        check(agent.sent.count == 2)
        agent.reply(Reply(ok: true, code: "ok", connected: true, lastSync: 600, nextCheck: 4))
        check(app.busy == .refresh && timer.delay == 30)
        timer.fire()
        agent.reply(Reply(ok: true, code: "ok", connected: true))
        check(app.busy == .tick)
        agent.reply(Reply(ok: false, code: "offline", connected: false, pending: 4, nextCheck: 600))
        check(timer.delay == 600 && app.device.connected == false)
        timer.fire()
        agent.reply(.failure("offline"))
        check(timer.delay == 1200 && app.device.pending == 4 && app.device.lastSync == 600)
        timer.fire()
        agent.reply(.failure("offline"))
        check(timer.delay == 1800)
        app.wake()
        check(app.busy == .tick && timer.delay == nil)
        agent.reply(Reply(ok: true, code: "ok", connected: true, pending: 0, lastSync: 900, nextCheck: 50))
        check(timer.delay == 50 && app.issue == nil && app.device.pending == 0)
        app.open()
        agent.reply(Reply(ok: true, code: "ok", server: "https://example.invalid"))
        check(timer.delay == 50 && rig.platform.opened.count == 1)
        timer.fire()
        app.pause(true)
        check(app.busy == .configure && agent.sent.last?.paused == true && app.paused)
        agent.discarded?(Reply(ok: true, code: "ok", paused: false, lastSync: 999))
        check(app.device.lastSync == 900 && app.busy == .configure)
        agent.reply(Reply(ok: true, code: "ok", paused: true))
        app.wake()
        app.sync()
        check(app.busy == nil && !app.canCheck && timer.delay == nil)
        app.pause(false)
        agent.reply(Reply(ok: true, code: "ok", paused: false))
        check(app.busy == .tick)
        app.stop()
        check(agent.pending == nil && timer.delay == nil && !app.canCheck)
        agent.discarded?(Reply(ok: true, code: "ok", lastSync: 999))
        app.wake()
        check(app.busy == nil && app.device.lastSync == 900)
        let restarted = Rig(platform: rig.platform)
        restarted.begin(background: true)
        check(restarted.app.busy == .tick)
        restarted.app.stop()
    }

    private static func idleChecks() {
        let rig = Rig()
        let (app, agent, timer) = (rig.app, rig.agent, rig.timer)
        rig.begin(background: true)
        agent.reply(Reply(ok: true, code: "ok", connected: true, lastSync: 600))
        let idle = Reply.decode(
            Data(#"{"ok":true,"code":"ok","idle":true,"last_sync":999,"next_check":45}"#.utf8),
            exitedCleanly: true)
        check(idle.idle == true && idle.checked(for: .tick).ok)
        check(!idle.checked(for: .sync).ok && !idle.checked(for: .preview).ok)
        check(!Reply(ok: false, code: "partial", idle: true).checked(for: .tick).ok)
        check(!Reply(ok: true, code: "ok", scopes: [], idle: true).checked(for: .tick).ok)
        timer.fire()
        agent.reply(idle)
        check(timer.delay == 45 && app.device.lastSync == 600 && app.issue == nil)
        for code in ["no_sync_scope", "snapshot_required", "parent_required", "invalid_window", "partial"] {
            app.sync()
            check(app.busy == .sync)
            agent.reply(.failure(code))
            check(app.issue == code)
            timer.fire()
            agent.reply(idle)
            check(app.issue == code && app.device.lastSync == 600 && timer.delay == 45)
            app.refresh()
            agent.reply(Reply(ok: true, code: "ok", connected: true))
            check(app.issue == code)
        }
        app.sync()
        agent.reply(idle)
        check(app.issue == "invalid_reply" && app.device.lastSync == 600)
        timer.fire()
        agent.reply(Reply(ok: true, code: "ok", connected: true, lastSync: 900))
        check(app.issue == nil && app.device.lastSync == 900)
        app.stop()
    }

    private static func previousSync() {
        let rig = Rig()
        let (app, agent, timer) = (rig.app, rig.agent, rig.timer)
        app.launch()
        let state =
            #"{"ok":true,"code":"ok","paired":true,"background":true,"paused":false,"last_sync_issue":"snapshot_required"}"#
        agent.reply(Reply.decode(Data(state.utf8), exitedCleanly: true))
        check(app.ready && app.busy == .tick && app.issue == "snapshot_required")
        check(app.issueMessage?.hasPrefix("Previous sync · ") == true && app.device.connected == nil)
        agent.reply(Reply(ok: true, code: "ok", connected: true, nextCheck: 50, idle: true))
        check(timer.delay == 50 && app.issueMessage?.hasPrefix("Previous sync · ") == true)
        app.language = .zhHans
        check(app.issueMessage?.hasPrefix("上次同步 · ") == true)
        app.refresh()
        agent.reply(Reply(ok: true, code: "ok", lastSyncIssue: "offline"))
        check(app.issue == "snapshot_required" && app.issueMessage?.hasPrefix("上次同步 · ") == true)
        app.sync()
        agent.reply(.failure("snapshot_required"))
        check(app.issueMessage == app.strings.problem("snapshot_required"))
        app.sync()
        agent.reply(Reply(ok: true, code: "ok", connected: true, lastSync: 900))
        check(app.issueMessage == nil && app.device.lastSync == 900)
        app.stop()
        for code in [
            "unsupported", "partial", "invalid_project", "codex_unavailable", "server_update",
            "offline", "parent_required", "snapshot_required", "no_sync_scope", "invalid_window",
        ] {
            check(Reply(ok: true, code: "ok", paired: true, lastSyncIssue: code).previousSyncIssue == code)
        }
        check(Reply(ok: true, code: "ok", paired: false, lastSyncIssue: "partial").previousSyncIssue == nil)
        check(Reply(ok: true, code: "ok", paired: true, lastSyncIssue: "unknown").previousSyncIssue == nil)
        let failure = Reply(ok: false, code: "storage", paired: true, lastSyncIssue: "partial")
        check(failure.previousSyncIssue == nil)
        let invalid = Rig()
        invalid.app.launch()
        invalid.agent.reply(
            Reply(
                ok: true, code: "ok", paired: true, paused: false, background: false,
                lastSyncIssue: "invalid_project"))
        check(invalid.app.issueMessage?.hasPrefix("Previous sync · ") == true)
        invalid.app.bindConfirmed(sampleScope, directory: FileManager.default.temporaryDirectory)
        check(invalid.app.issueMessage == invalid.app.strings.problem("invalid_project"))
        invalid.app.stop()
    }

    private static func progress() {
        let rig = Rig()
        let (app, agent, timer) = (rig.app, rig.agent, rig.timer)
        app.launch()
        agent.reply(
            Reply(
                ok: true, code: "ok", paired: true, paused: false, background: false,
                lastSync: 600, inProgress: true, confirmedUnits: 1, confirmedBatches: 1))
        check(app.summary == "Sync in progress" && app.syncTitle == "Continue sync")
        check(app.strings.checked(app.device) == "1 root conversation checked · 1 batch acknowledged")
        check(timer.delay == nil && app.busy == nil && app.canSync)
        app.sync()
        agent.reply(
            Reply(
                ok: true, code: "ok", paired: true, background: false, connected: true,
                lastSync: 999, nextCheck: 30, inProgress: true, confirmedUnits: 75, confirmedBatches: 3))
        check(app.issue == nil && app.device.lastSync == 600 && timer.delay == nil)
        app.language = .zhHans
        check(app.summary == "同步尚未完成" && app.syncTitle == "继续同步")
        check(app.strings.checked(app.device) == "已核对 75 个主会话 · 已确认 3 批")
        app.sync()
        agent.reply(.failure("server_update"))
        check(app.issue == "server_update" && app.device.inProgress)
        app.sync()
        agent.reply(Reply(ok: true, code: "ok", paired: true, connected: true, lastSync: 1200))
        check(app.issue == nil && app.syncTitle == app.strings.sync && app.device.lastSync == 1200)
        check(!app.device.inProgress && app.device.confirmedBatches == 0 && app.device.confirmedUnits == 0)
        app.stop()

        let auto = Rig()
        auto.begin(background: true)
        auto.agent.reply(
            Reply(
                ok: true, code: "ok", paired: true, nextCheck: 30,
                inProgress: true, confirmedUnits: 0, confirmedBatches: 4))
        check(auto.timer.delay == 30 && auto.app.summary == "Sync in progress")
        check(
            auto.app.strings.checked(auto.app.device)
                == "Checking the first root conversation · 4 batches acknowledged")
        auto.app.language = .zhHans
        check(auto.app.strings.checked(auto.app.device) == "首个主会话尚未核对完 · 已确认 4 批")
        auto.timer.fire()
        check(auto.app.busy == .tick)
        auto.agent.reply(Reply(ok: false, code: "unauthorized", paired: true, background: false))
        check(auto.timer.delay == nil && !auto.app.device.inProgress)
        auto.app.stop()
    }

    private static func permissions(folder: URL) throws {
        let rig = Rig()
        let (app, agent) = (rig.app, rig.agent)
        rig.begin()
        app.disable(.review)
        check(agent.sent.last?.permission == .review && agent.sent.last?.scopeID == nil)
        agent.reply(Reply(ok: true, code: "ok"))
        check(app.stoppedEverywhere == .review)
        app.refresh()
        let scope =
            #"{"id":"sun","kind":"codex","label":"Solar","bound":true,"enabled":true,"can_lookup":true,"can_review":true,"allow_lookup":true,"allow_review":false}"#
        let response = #"{"ok":true,"code":"ok","scopes":[\#(scope)]}"#
        let reply = Reply.decode(Data(response.utf8), exitedCleanly: true)
        agent.reply(reply)
        guard let source = app.device.scopes?.first else {
            check(false)
            return
        }
        check(source.serverAllows(.review) && source.localAllows(.lookup) && !source.localAllows(.review))
        check(Copy(.en).permissionState(.review, in: source) == "Off on this Mac")
        check(Copy(.zhHans).permissionState(.lookup, in: source) == "本机已允许")
        var inactive = source
        inactive.canReview = false
        inactive.canLookup = false
        check(Copy(.en).permissionState(.review, in: inactive) == "Web permission required")
        check(Copy(.zhHans).permissionState(.lookup, in: inactive) == "本机已允许，网页未启用")
        app.authorizeConfirmed(.review, in: source)
        check(agent.sent.last?.action == "authorize" && agent.sent.last?.personal == true)
        check(agent.sent.last?.scopeID == "sun" && agent.sent.last?.permission == .review)
        agent.reply(Reply(ok: true, code: "ok"))
        check(app.device.scopes?.first?.localAllows(.review) == true)
        app.disable(.lookup, in: source)
        check(agent.sent.last?.scopeID == "sun" && agent.sent.last?.action == "stop")
        agent.reply(Reply(ok: true, code: "ok"))
        check(app.device.scopes?.first?.localAllows(.review) == true)
        check(app.device.scopes?.first?.localAllows(.lookup) == false)
        app.disable(.review)
        agent.reply(.failure("storage"))
        check(app.stoppedEverywhere == nil && app.device.scopes?.first?.localAllows(.review) == true)
        app.sync()
        app.disable(.review)
        check(agent.discarded != nil && app.busy == .stop)
        agent.reply(Reply(ok: true, code: "ok"))
        check(app.stoppedEverywhere == .review && app.device.scopes?.first?.localAllows(.review) == false)
        app.refresh()
        let side = Scope(
            id: "child", label: "Side", kind: "side", bound: true, enabled: true,
            canLookup: true, canReview: true)
        agent.reply(Reply(ok: true, code: "ok", scopes: [source, side]))
        app.authorizeConfirmed(.lookup, in: side)
        check(app.busy == nil && app.issue == "scope_denied")
        app.bindConfirmed(side, directory: folder, permissions: [.review])
        check(app.busy == nil && app.issue == "invalid_project")
        app.bindConfirmed(source, directory: folder, permissions: [.review])
        guard let request = agent.sent.last else {
            check(false)
            return
        }
        let fields = try JSONSerialization.jsonObject(with: request.frame()) as? [String: Any]
        check(fields?["allow_review"] as? Bool == true && fields?["allow_lookup"] == nil)
        agent.reply(reply)
        app.refresh()
        agent.reply(Reply(ok: true, code: "ok", scopes: []))
        check(app.device.scopes == [])
        app.authorizeConfirmed(.review, in: source)
        check(app.busy == nil && app.issue == "scope_denied")
        app.refresh()
        agent.reply(reply)
        app.refresh()
        agent.reply(Reply(ok: false, code: "unauthorized", scopes: [source]))
        check(app.device.scopes == nil && app.issue == "unauthorized")
        app.stop()
    }

    private static func revocation() {
        let rig = Rig()
        rig.begin(background: true)
        let (app, agent, timer) = (rig.app, rig.agent, rig.timer)
        app.refresh()
        agent.reply(
            Reply(
                ok: false, code: "unauthorized", paired: true, background: false, connected: true, pending: 2)
        )
        check(app.issue == "device_revoked" && app.device.paired && app.device.pending == 2)
        check(!app.background && !app.canCheck && timer.delay == nil && app.busy == nil)
        app.wake()
        check(agent.sent.map(\.action) == ["status", "tick"])
        app.unpairConfirmed()
        check(agent.sent.last?.action == "unpair")
        agent.reply(Reply(ok: true, code: "ok", paired: false, background: false))
        check(!app.device.paired && app.issue == nil)
        app.stop()
        for incomplete in [
            Reply.failure("unauthorized"),
            Reply(ok: false, code: "unauthorized", paired: true),
            Reply(ok: false, code: "unauthorized", paired: true, background: true),
            Reply(ok: false, code: "unauthorized", background: false),
        ] {
            let other = Rig()
            other.begin(background: true)
            other.agent.reply(incomplete)
            check(other.app.issue == "unauthorized")
            other.app.stop()
        }
    }

    private static func activationAndSafety() {
        let rig = Rig()
        rig.begin()
        let (app, agent, platform) = (rig.app, rig.agent, rig.platform)
        check(!app.canCheck && app.canSync && app.busy == nil)
        app.setLogin(true)
        check(platform.loginRequests == [true] && !app.canCheck && app.login == .approval)
        platform.loginState = .enabled
        app.reloadLoginState()
        check(app.login == .enabled)
        platform.failLogin = true
        app.setLogin(false)
        check(app.loginFailed && app.login == .enabled)
        app.showLoginSettings()
        check(platform.showedSettings)
        app.setBackground(true)
        check(agent.sent.last?.background == true && !app.canCheck)
        agent.reply(Reply(ok: true, code: "ok", background: true))
        check(app.busy == .tick)
        app.setBackground(false)
        check(!app.canCheck && agent.sent.last?.background == false)
        agent.reply(.failure("storage"))
        check(!app.canCheck && platform.backgroundBlocked && rig.timer.delay == nil)
        app.stop()
        platform.loginRequests = []
        let next = Rig(platform: platform)
        next.begin(background: true)
        check(!next.app.canCheck && next.app.busy == nil)
        next.app.sync()
        next.app.pause(true)
        next.agent.reply(.failure("storage"))
        check(platform.pauseRequested && !next.app.canSync)
        next.app.stop()
        let denied = Rig(platform: platform)
        denied.begin(background: true)
        check(denied.app.paused && !denied.app.canCheck && !denied.app.canSync)
        let error = Rig()
        error.app.launch()
        error.agent.reply(Reply(ok: true, code: "ok", paired: true, background: true))
        check(!error.app.ready && !error.app.canCheck && error.app.issue == "invalid_reply")
        error.app.refresh()
        error.agent.reply(Reply(ok: true, code: "ok", paired: true, paused: true, background: true))
        check(error.app.ready && error.app.paused && !error.app.canCheck)
    }

    private static func interactive(folder: URL) {
        let rig = Rig()
        rig.begin(paired: false)
        let (app, agent) = (rig.app, rig.agent)
        app.sync()
        app.open()
        check(agent.sent.count == 1)
        app.pair(server: "file:invalid", code: "fictional")
        check(app.issue == "invalid_server" && agent.sent.count == 1)
        app.pair(server: "https://example.invalid", code: "   ")
        check(app.issue == "invalid_pairing" && agent.sent.count == 1)
        app.pair(server: "https://example.invalid", code: "fictional")
        check(app.busy == .pair)
        agent.reply(Reply(ok: true, code: "ok", paired: true))
        check(app.busy == .refresh)
        let scope = Scope(id: "one", label: "Fictional", kind: "codex", bound: false, enabled: true)
        let other = Scope(id: "two", label: "Fictional", kind: "chat", bound: false, enabled: true)
        agent.reply(Reply(ok: true, code: "ok", scopes: [scope, other]))
        app.bindConfirmed(other, directory: folder)
        check(app.issue == "invalid_project" && app.busy == nil)
        app.bindConfirmed(scope, directory: folder)
        check(agent.sent.last?.personal == true && agent.sent.last?.scopeID == "one")
        agent.reply(.failure("scope_denied"))
        check(app.device.scopes == nil && app.issue == "scope_denied")
        app.bindConfirmed(scope, directory: folder)
        check(app.busy == nil)
        app.open()
        agent.reply(Reply(ok: true, code: "ok", server: "https://example.invalid/?secret=test"))
        check(rig.platform.opened.isEmpty && app.issue == "invalid_server")
        rig.platform.allowBrowser = false
        app.open()
        agent.reply(Reply(ok: true, code: "ok", server: "https://example.invalid"))
        check(app.issue == "browser")
        app.sync()
        agent.reply(Reply(ok: false, code: "partial", pending: 3, lastSync: 123))
        app.refresh()
        agent.reply(Reply(ok: true, code: "ok", connected: true))
        check(app.issue == "partial" && app.device.pending == 3)
        app.unpairConfirmed()
        check(agent.sent.last?.confirm == true)
        agent.reply(Reply(ok: true, code: "ok", paired: false, paused: false, background: false))
        check(!app.device.paired && app.device.pending == 0 && app.device.lastSync == nil)
    }

    private static func text() {
        check(Copy(.system, preferred: ["zh-Hans-CN"]).app == "拾问")
        check(Copy(.system, preferred: ["de-DE"]).app == "Shiwen")
        let zh = Copy(.zhHans)
        let en = Copy(.en)
        check(zh.date(1_700_000_000) != en.date(1_700_000_000))
        check(zh.date(1_700_000_000).hasSuffix("北京时间"))
        check(en.date(1_700_000_000).hasSuffix("Beijing time"))
        check(!en.date(1_700_000_000, includeZone: false).contains("Beijing"))
        check(en.pending(1) == "1 batch pending" && en.pending(2) == "2 batches pending")
        check(!en.problem("untrusted input").contains("untrusted"))
        for copy in [zh, en] {
            check(copy.syncCoverage.contains("Chat") && copy.syncCoverage.contains("Work"))
            check(copy.previewTitle.contains("…"))
            check(copy.snapshotPrompt.contains("JSON") && copy.snapshotPrompt.contains("ZIP"))
            check(copy.problem("invalid_snapshot").contains("conversations.json"))
            check(copy.problem("snapshot_size").contains("128 MiB"))
            check(copy.problem("snapshot_size").contains("2 GiB"))
            let guidance = ["no_sync_scope", "snapshot_required", "parent_required", "invalid_window"]
                .map(copy.problem)
            check(Set(guidance).count == 4 && !guidance.contains(copy.problem("unknown")))
        }
        for code in [
            "offline", "invalid_server", "invalid_pairing", "unauthorized", "device_revoked", "unpaired",
            "already_paired", "paused", "background_denied", "scope_denied", "grant_changed",
            "unsupported", "partial", "invalid_project", "codex_unavailable", "storage", "server_update",
            "busy", "invalid_request", "invalid_reply", "collector", "timeout", "browser", "codex_signature",
            "invalid_snapshot", "snapshot_size", "snapshot_changed", "snapshot_selection", "snapshot_partial",
            "no_sync_scope", "snapshot_required", "parent_required", "invalid_window",
        ] {
            check(zh.problem(code) != en.problem(code))
            check(zh.problem(code) != zh.problem("?") && en.problem(code) != en.problem("?"))
        }
    }

    private static func process(_ executable: URL) async throws {
        func execute(_ request: Request, timeout: TimeInterval = 3) -> Reply {
            CollectorJob(executable: executable, timeout: timeout).run(request)
        }
        check(execute(Request(.status)).pending == 3)
        check(execute(.pair(server: "https://example.invalid", code: "fictional code")).ok)
        check(execute(Request(.open)).code == "storage")
        check(!execute(.unpairConfirmed).ok)
        check(!execute(Request(.refresh)).ok)
        check(execute(Request(.bind)).code == "invalid_reply")
        check(execute(Request(.tick), timeout: 0.08).code == "timeout")
        let cancelled = CollectorJob(executable: executable, timeout: 3)
        cancelled.stop()
        check(!cancelled.run(Request(.status)).ok)

        let marker = executable.deletingLastPathComponent().appendingPathComponent("test-child")
        try? FileManager.default.removeItem(at: marker)
        let group = CollectorJob(executable: executable, timeout: 3)
        let task = Task.detached { group.run(Request(.sync)) }
        var child: pid_t = 0
        for _ in 0..<100 {
            if let contents = try? String(contentsOf: marker, encoding: .utf8),
                let pid = pid_t(contents), pid > 1
            {
                child = pid
                break
            }
            try await Task.sleep(for: .milliseconds(20))
        }
        check(child > 1 && kill(child, 0) == 0)
        group.stop()
        let result = await task.value
        check(!result.ok)
        for _ in 0..<100 {
            if kill(child, 0) != 0 { break }
            try await Task.sleep(for: .milliseconds(20))
        }
        check(kill(child, 0) != 0 && errno == ESRCH)
        try FileManager.default.removeItem(at: marker)
    }

    private static func bundled(_ bundleURL: URL) async throws {
        guard let bundle = Bundle(url: bundleURL) else { exit(1) }
        let collector = BundledCollector(bundle: bundle)
        let reply: Reply = await withCheckedContinuation { continuation in
            collector.send(Request(.status)) { continuation.resume(returning: $0) }
        }
        check(reply.ok && reply.pending == 3)
        collector.stop()
    }
}
