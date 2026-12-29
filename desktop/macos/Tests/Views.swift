import AppKit
import SwiftUI

/// Offscreen only. Uses the in-memory platform and never starts the app delegate.
@MainActor
enum Views {
    static func verify(scratch: URL) throws {
        let host = NSApplication.shared
        host.setActivationPolicy(.prohibited)
        let first = Rig()
        first.begin(paired: false)
        let initialForm = SettingsForm()
        let firstWindow = MenuController(desktop: first.app).makeWindow()
        for lang in [Language.en, Language.zhHans] {
            first.app.language = lang
            let view = NSHostingView(rootView: Settings(desktop: first.app, form: initialForm))
            firstWindow.contentView = view
            firstWindow.setContentSize(NSSize(width: 490, height: 600))
            view.layoutSubtreeIfNeeded()
            Suite.check(view.bounds.width == 490 && view.bounds.height == 600)
            try image(view, target: scratch.appendingPathComponent("first-\(lang.rawValue).png"))
        }
        firstWindow.close()
        first.app.stop()
        try permissions(scratch: scratch)
        let rig = Rig()
        rig.begin(background: true)
        let app = rig.app
        let menu = NSMenu()
        let controller = MenuController(desktop: app)
        let form = SettingsForm()
        form.server = "https://example.invalid"
        controller.menuNeedsUpdate(menu)
        Suite.check(menu.items.contains { $0.title == app.strings.pause && $0.isEnabled })
        Suite.check(menu.items.contains { $0.title == app.strings.sync && !$0.isEnabled })
        let main = controller.applicationMenu()
        Suite.check(
            main.items.contains { item in
                item.submenu?.items.contains { $0.keyEquivalent == "v" } == true
            })
        let scopes = [
            Scope(
                id: "one", label: "Astronomy", kind: "codex", bound: true, enabled: true,
                canLookup: true, canReview: true, allowLookup: false, allowReview: true),
            Scope(id: "two", label: "潮汐 · Tides", kind: "chat", bound: false, enabled: true),
        ]
        rig.agent.reply(
            Reply(
                ok: false, code: "partial", connected: true, pending: 1,
                lastSync: 1_700_000_000, nextCheck: 45, scopes: scopes))
        Suite.check(rig.timer.delay == 45)
        for lang in [Language.en, Language.zhHans] {
            app.language = lang
            Suite.check(form.server == "https://example.invalid")
            controller.menuNeedsUpdate(menu)
            Suite.check(menu.items.contains { $0.title == app.strings.sync && $0.isEnabled })
            Suite.check(menu.items.contains { $0.title.hasPrefix(app.strings.syncMetric) })
            Suite.check(menu.items.contains { $0.title == app.strings.quit && $0.keyEquivalent == "q" })
            let confirmation = SettingsForm.Selection(
                directory: scratch.appendingPathComponent("Sample"),
                scope: Scope(
                    id: "example", label: "Astronomy", kind: "codex", bound: false, enabled: true,
                    canLookup: true, canReview: true))
            let bindPanel = controller.makeWindow()
            let bindView = NSHostingView(
                rootView: Settings(desktop: app, form: form)
                    .bindingSheet(confirmation)
                    .background(Color(nsColor: .windowBackgroundColor))
                    .environment(\.colorScheme, .light))
            bindPanel.contentView = bindView
            bindPanel.setContentSize(bindView.fittingSize)
            bindView.layoutSubtreeIfNeeded()
            Suite.check(form.requested.isEmpty)
            try image(bindView, target: scratch.appendingPathComponent("binding-\(lang.rawValue).png"))
            bindPanel.close()
            for dark in [false, true] {
                let panel = controller.makeWindow()
                panel.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
                let identifier = "\(lang.rawValue)-\(dark ? "dark" : "light")"
                let body = Settings(desktop: app, form: SettingsForm())
                    .environment(\.colorScheme, dark ? .dark : .light)
                let view = NSHostingView(rootView: body)
                panel.contentView = view
                panel.setContentSize(NSSize(width: 540, height: 660))
                view.layoutSubtreeIfNeeded()
                Suite.check(view.bounds.width == 540 && view.bounds.height == 660)
                try image(view, target: scratch.appendingPathComponent(identifier + ".png"))
                panel.close()
                Suite.check(!controller.applicationShouldTerminateAfterLastWindowClosed(host))
                Suite.check(rig.timer.delay == 45)
            }
        }
        rig.timer.fire()
        Suite.check(app.busy == .tick)
        func activate(_ title: String) {
            controller.menuNeedsUpdate(menu)
            guard let item = menu.items.first(where: { $0.title == title && $0.isEnabled }),
                let action = item.action
            else {
                Suite.check(false)
                return
            }
            Suite.check(host.sendAction(action, to: item.target, from: item))
        }
        activate(app.strings.pause)
        Suite.check(app.busy == .configure && rig.agent.sent.last?.paused == true)
        rig.agent.reply(Reply(ok: true, code: "ok", paused: true))
        app.language = .en
        activate(app.strings.resume)
        Suite.check(rig.agent.sent.last?.paused == false)
        rig.agent.reply(Reply(ok: true, code: "ok", paused: false))
        rig.agent.reply(Reply(ok: true, code: "ok"))
        for (title, action) in [
            (app.strings.sync, Action.sync), (app.strings.refresh, .refresh),
            (app.strings.browser, .open),
        ] {
            activate(title)
            Suite.check(app.busy == action)
            rig.agent.reply(Reply(ok: true, code: "ok", server: "https://example.invalid"))
        }
        Suite.check(rig.platform.opened.count == 1)
        app.sync()
        rig.agent.reply(
            Reply(
                ok: true, code: "ok", paired: true, background: false, connected: true, pending: 0,
                nextCheck: 30, inProgress: true, confirmedUnits: 1200, confirmedBatches: 19))
        Suite.check(app.device.inProgress && rig.timer.delay == nil)
        controller.menuNeedsUpdate(menu)
        Suite.check(menu.items.contains { $0.title == app.syncTitle && $0.isEnabled })
        Suite.check(menu.items.contains { $0.title == app.strings.checked(app.device) })
        try statusImages(app, controller, scratch, "progress")
        app.sync()
        rig.agent.reply(
            Reply(
                ok: true, code: "ok", paired: true, background: false, connected: true, pending: 0,
                nextCheck: 30, inProgress: true, confirmedUnits: 0, confirmedBatches: 2))
        try statusImages(app, controller, scratch, "long-thread")
        app.refresh()
        rig.agent.reply(
            Reply(ok: false, code: "unauthorized", paired: true, background: false, pending: 0))
        Suite.check(app.issue == "device_revoked" && app.device.scopes == nil && rig.timer.delay == nil)
        Suite.check(app.device.pending == 0 && !app.device.background && app.device.paired)
        try statusImages(app, controller, scratch, "revoked")
        let restart = Rig()
        restart.app.launch()
        restart.agent.reply(
            Reply(
                ok: true, code: "ok", paired: true, paused: false, background: false,
                lastSyncIssue: "snapshot_required"))
        try statusImages(restart.app, MenuController(desktop: restart.app), scratch, "previous")
        restart.app.stop()
        Suite.check(!host.windows.contains(where: { $0.isVisible }))
        app.stop()
    }

    private static func statusImages(
        _ app: Desktop, _ controller: MenuController, _ scratch: URL, _ name: String
    ) throws {
        for lang in [Language.en, Language.zhHans] {
            app.language = lang
            let dark = lang == .zhHans
            let panel = controller.makeWindow()
            panel.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            let view = NSHostingView(
                rootView: Settings(desktop: app, form: SettingsForm())
                    .environment(\.colorScheme, dark ? .dark : .light))
            panel.contentView = view
            panel.setContentSize(NSSize(width: 490, height: 600))
            view.layoutSubtreeIfNeeded()
            Suite.check(view.bounds.width == 490 && view.bounds.height == 600)
            try image(view, target: scratch.appendingPathComponent("\(name)-\(lang.rawValue).png"))
            panel.close()
        }
    }

    private static func permissions(scratch: URL) throws {
        let rig = Rig()
        rig.begin()
        let controller = MenuController(desktop: rig.app)
        let status = SettingsForm()
        rig.app.refresh()
        let source = Scope(
            id: "sample", label: "Biology", kind: "codex", bound: true, enabled: true,
            canLookup: true, canReview: true, allowLookup: true, allowReview: true)
        let link = Scope(id: "example", label: "海洋 · Oceans", kind: "codex", bound: false, enabled: true)
        rig.agent.reply(Reply(ok: true, code: "ok", scopes: [link, source, Suite.sampleScope]))
        rig.app.disable(.review)
        rig.agent.reply(Reply(ok: true, code: "ok"))
        Suite.check(rig.app.stoppedEverywhere == .review)
        Suite.check(rig.app.device.scopes?.last?.allowReview == false)
        for lang in [Language.en, Language.zhHans] {
            rig.app.language = lang
            let panel = controller.makeWindow()
            panel.appearance = NSAppearance(named: .aqua)
            let content = Settings(desktop: rig.app, form: status).content
                .padding(20).frame(width: 490)
                .fixedSize(horizontal: false, vertical: true)
                .background(Color(nsColor: .windowBackgroundColor))
                .controlSize(.large)
                .environment(\.locale, rig.app.strings.locale)
                .environment(\.colorScheme, .light)
            let view = NSHostingView(rootView: content)
            panel.contentView = view
            panel.setContentSize(view.fittingSize)
            view.layoutSubtreeIfNeeded()
            Suite.check(view.bounds.width == 490 && view.bounds.height > 660)
            try image(view, target: scratch.appendingPathComponent("access-\(lang.rawValue).png"))
            panel.close()
            guard
                let selection = SnapshotSelection(
                    scope: Suite.sampleScope,
                    file: scratch.appendingPathComponent(lang == .en ? "example.json" : "example.zip"))
            else { throw CocoaError(.fileReadUnknown) }
            Suite.check(selection.load(Suite.samplePage(), offset: 0))
            Suite.check(selection.selected.isEmpty && !selection.confirmed)
            if let first = selection.page?.items.first { selection.choose(first.id, true) }
            Suite.check(!selection.canUpload)
            let preview = controller.makeWindow()
            let dark = lang == .zhHans
            preview.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            let body = SnapshotView(desktop: rig.app, selection: selection)
                .background(Color(nsColor: .windowBackgroundColor))
                .environment(\.colorScheme, dark ? .dark : .light)
            let previewView = NSHostingView(rootView: body)
            preview.contentView = previewView
            preview.setContentSize(previewView.fittingSize)
            previewView.layoutSubtreeIfNeeded()
            Suite.check(previewView.bounds.width == 490 && previewView.bounds.height == 580)
            try image(previewView, target: scratch.appendingPathComponent("snapshot-\(lang.rawValue).png"))
            preview.close()
        }
        Suite.check(rig.platform.loginRequests.isEmpty && rig.platform.opened.isEmpty)
        rig.app.stop()
    }

    private static func image(_ view: NSView, target: URL) throws {
        guard let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds)
        else { throw CocoaError(.fileWriteUnknown) }
        view.cacheDisplay(in: view.bounds, to: bitmap)
        guard let data = bitmap.representation(using: .png, properties: [:])
        else { throw CocoaError(.fileWriteUnknown) }
        Suite.check(bitmap.pixelsWide >= Int(view.bounds.width))
        Suite.check(bitmap.pixelsHigh >= Int(view.bounds.height))
        Suite.check(data.count > 4096)
        try data.write(to: target)
    }
}
