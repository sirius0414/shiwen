import AppKit
import SwiftUI

/// Hidden application-owned windows and in-memory text only.
@MainActor
enum Controls {
    private enum Failure: Error { case missingControl }
    private static func descendants<T: NSView>(_ kind: T.Type, of root: NSView) -> [T] {
        if let result = root as? T { return [result] }
        return root.subviews.flatMap { descendants(kind, of: $0) }
    }

    private static func settle(_ window: NSWindow) async throws {
        try await Task.sleep(for: .milliseconds(50))
        window.contentView?.layoutSubtreeIfNeeded()
        Suite.check(!window.isVisible)
    }

    static func verify() async throws {
        for language in [Language.zhHans, .en] {
            try await pairing(language)
            try await switches(language)
        }
    }

    private static func pairing(_ language: Language) async throws {
        let rig = Rig()
        rig.app.language = language
        rig.begin(paired: false)
        let controller = MenuController(desktop: rig.app)
        let panel = controller.makeWindow()
        defer { rig.app.stop() }
        panel.setContentSize(NSSize(width: 490, height: 400))
        try await settle(panel)
        guard let view = panel.contentView as? NSHostingView<Settings> else {
            throw Failure.missingControl
        }
        let fields = descendants(NSTextField.self, of: view).filter(\.isEditable)
        guard let address = fields.first(where: { !($0 is NSSecureTextField) }),
            let code = fields.first(where: { $0 is NSSecureTextField })
        else { throw Failure.missingControl }
        let form = view.rootView.form
        let text = rig.app.strings
        Suite.check(address.cell?.accessibilityLabel() == text("服务端地址", "Server address"))
        Suite.check(code.cell?.accessibilityLabel() == text("一次性配对码", "One-time pairing code"))
        Suite.check(code.cell?.accessibilitySubrole() == .secureTextField)
        Suite.check(panel.makeFirstResponder(address))
        guard let editor = address.currentEditor() as? NSTextView else {
            throw Failure.missingControl
        }
        let insertion = NSRange(location: NSNotFound, length: 0)
        editor.setMarkedText("shi", selectedRange: NSRange(location: 3, length: 0),
                             replacementRange: insertion)
        try await settle(panel)
        Suite.check(editor.hasMarkedText() && form.server.isEmpty)
        editor.insertText("拾问", replacementRange: insertion)
        try await settle(panel)
        Suite.check(form.server == "拾问")
        editor.selectAll(nil)
        editor.insertText("https://example.invalid", replacementRange: insertion)
        try await settle(panel)
        Suite.check(form.server == "https://example.invalid")
        let selected = NSRange(location: 2, length: 3)
        editor.setSelectedRange(selected)
        rig.app.language = language == .en ? .zhHans : .en
        try await settle(panel)
        Suite.check(editor.selectedRange() == selected)
        Suite.check(code.cell?.accessibilityLabel() == rig.app.strings("一次性配对码", "One-time pairing code"))
        editor.doCommand(by: #selector(NSResponder.insertTab(_:)))
        try await settle(panel)
        guard let secret = code.currentEditor() as? NSTextView else {
            throw Failure.missingControl
        }
        let sample = UUID().uuidString
        let item = NSPasteboardItem()
        Suite.check(item.setString(sample, forType: .string))
        secret.insertText(item.string(forType: .string) ?? "", replacementRange: insertion)
        try await settle(panel)
        Suite.check(form.code == sample && !secret.allowsUndo)
        secret.selectAll(nil)
        Suite.check(!(code.cell?.accessibilityValue() as? String ?? "").contains(sample))
        Suite.check(!(secret.accessibilitySelectedText() ?? "").contains(sample))
        secret.doCommand(by: #selector(NSResponder.insertBacktab(_:)))
        try await settle(panel)
        Suite.check(address.currentEditor() != nil)
        Suite.check(panel.makeFirstResponder(code))
        code.currentEditor()?.doCommand(by: #selector(NSResponder.insertNewline(_:)))
        try await settle(panel)
        Suite.check(rig.agent.sent.map(\.action) == ["status", "pair"])
        Suite.check(rig.agent.sent.last?.code == sample)
        Suite.check(form.code.isEmpty && code.stringValue.isEmpty && !code.isEnabled)
        rig.agent.reply(.failure("invalid_pairing"))
        try await settle(panel)
        Suite.check(rig.app.issue == "invalid_pairing" && code.isEnabled)
        Suite.check(panel.makeFirstResponder(code))
        (code.currentEditor() as? NSTextView)?.insertText(sample, replacementRange: insertion)
        try await settle(panel)
        Suite.check(!form.code.isEmpty)
        panel.close()
        try await settle(panel)
        Suite.check(form.code.isEmpty && form.server.isEmpty && code.stringValue.isEmpty)
        Suite.check(rig.agent.sent.count == 2)
    }

    private static func switches(_ language: Language) async throws {
        let rig = Rig()
        rig.app.language = language
        rig.platform.loginState = .approval
        rig.begin()
        let controller = MenuController(desktop: rig.app)
        let panel = controller.makeWindow()
        defer { panel.close(); rig.app.stop() }
        try await settle(panel)
        guard let root = panel.contentView else { throw Failure.missingControl }
        let controls = descendants(NSSwitch.self, of: root)
        let text = rig.app.strings
        let backgroundName = text("允许本机后台同步", "Allow background sync on this Mac")
        let loginName = text("登录时打开拾问", "Open Shiwen at login")
        guard let background = controls.first(where: { $0.accessibilityLabel() == backgroundName }),
            let login = controls.first(where: { $0.accessibilityLabel() == loginName })
        else { throw Failure.missingControl }
        Suite.check(background.state == .off && login.state == .on)
        Suite.check(login.accessibilityHelp()?.contains(text("等待系统批准", "Waiting for approval")) == true)
        rig.platform.loginState = .unavailable
        rig.app.reloadLoginState()
        try await settle(panel)
        Suite.check(!login.isEnabled && login.state == .off && login.accessibilityHelp() == nil)
        _ = background.accessibilityPerformPress()
        try await settle(panel)
        Suite.check(rig.agent.sent.last?.action == "configure" && rig.agent.sent.last?.background == true)
        rig.agent.reply(Reply(ok: true, code: "ok", background: true))
        rig.agent.reply(Reply(ok: true, code: "ok", nextCheck: 30, idle: true))
        try await settle(panel)
        Suite.check(background.state == .on && rig.app.canCheck)
        Suite.check(rig.platform.loginRequests.isEmpty)
    }
}
