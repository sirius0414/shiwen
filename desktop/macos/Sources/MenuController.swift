import AppKit
import SwiftUI

@MainActor
final class MenuController: NSObject, NSApplicationDelegate, NSMenuDelegate, NSWindowDelegate {
    private let desktop: Desktop
    private var status: NSStatusItem?
    private var window: NSWindow?
    private var signals: [DispatchSourceSignal] = []
    private var firstCheck = true
    private var menuLocale: String?

    init(desktop: Desktop) { self.desktop = desktop }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        status = item
        let menu = NSMenu()
        menu.delegate = self
        item.menu = menu
        desktop.changed = { [weak self] in self?.update() }
        NSWorkspace.shared.notificationCenter.addObserver(
            self, selector: #selector(wake(_:)), name: NSWorkspace.didWakeNotification, object: nil)
        for number in [SIGINT, SIGTERM] {
            signal(number, SIG_IGN)
            let source = DispatchSource.makeSignalSource(signal: number, queue: .main)
            source.setEventHandler { NSApp.terminate(nil) }
            source.resume()
            signals.append(source)
        }
        desktop.launch()
    }

    func applicationWillTerminate(_ notification: Notification) {
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        desktop.changed = nil
        desktop.stop()
        for signal in signals { signal.cancel() }
    }

    func applicationDidBecomeActive(_ notification: Notification) {
        desktop.reloadLoginState()
        if status != nil { update() }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showSettings()
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    @objc private func wake(_ notification: Notification) { desktop.wake() }
    @objc private func refresh() { desktop.refresh() }
    @objc private func sync() { desktop.sync() }
    @objc private func togglePause() { desktop.pause(!desktop.paused) }
    @objc private func openBrowser() { desktop.open() }
    @objc private func quit() { NSApp.terminate(nil) }

    @objc private func showSettings() {
        desktop.reloadLoginState()
        let panel = window ?? makeWindow()
        window = panel
        if #available(macOS 14.0, *) {
            NSApp.activate()
        } else {
            NSApp.activate(ignoringOtherApps: true)
        }
        panel.makeKeyAndOrderFront(nil)
    }

    func makeWindow() -> NSWindow {
        let panel = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 580, height: 670),
            styleMask: [.titled, .closable, .resizable, .miniaturizable],
            backing: .buffered, defer: false)
        panel.title = desktop.strings.settings
        panel.delegate = self
        panel.isRestorable = false
        panel.isReleasedWhenClosed = false
        panel.contentView = NSHostingView(rootView: Settings(desktop: desktop, form: SettingsForm()))
        panel.contentMinSize = NSSize(width: 490, height: 400)
        panel.center()
        return panel
    }

    func windowWillClose(_ notification: Notification) {
        if let panel = notification.object as? NSWindow,
            let host = panel.contentView as? NSHostingView<Settings>
        {
            _ = panel.makeFirstResponder(nil)
            host.rootView.form.clearPairing()
        }
        if notification.object as? NSWindow === window {
            desktop.dismissPreview()
            window = nil
        }
    }

    private func update() {
        let text = desktop.strings
        let title = text.app + " · " + desktop.summary
        let image = NSImage(systemSymbolName: desktop.symbol, accessibilityDescription: title)
        image?.isTemplate = true
        status?.button?.image = image
        status?.button?.title = image == nil ? text.app : ""
        status?.button?.toolTip = title
        status?.button?.setAccessibilityLabel(title)
        window?.title = text.settings
        if menuLocale != text.locale.identifier {
            NSApp.mainMenu = applicationMenu()
            menuLocale = text.locale.identifier
        }
        if firstCheck && desktop.busy == nil {
            firstCheck = false
            if !desktop.device.paired || !desktop.ready { showSettings() }
        }
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        menu.autoenablesItems = false
        let text = desktop.strings
        let idle = desktop.busy == nil && !desktop.checkingTool
        menu.addItem(command(desktop.summary, nil, enabled: false))
        if desktop.issue != nil || desktop.importUnconfirmed || desktop.loginFailed {
            menu.addItem(command(text("查看异常…", "Review issue…"), #selector(showSettings)))
        }
        if desktop.device.paired {
            let date = text.date(desktop.device.lastSync)
            let last =
                desktop.device.lastSync == nil ? date : text.syncMetric + " · " + date
            menu.addItem(command(last, nil, enabled: false))
            menu.addItem(command(text.pending(desktop.device.pending), nil, enabled: false))
            if desktop.device.inProgress {
                menu.addItem(command(text.checked(desktop.device), nil, enabled: false))
            }
            menu.addItem(.separator())
            menu.addItem(command(text.browser, #selector(openBrowser), "o", enabled: idle))
            menu.addItem(
                command(
                    desktop.syncTitle, #selector(sync), "s", shift: true, enabled: idle && desktop.canSync))
            menu.addItem(
                command(
                    desktop.paused ? text.resume : text.pause, #selector(togglePause),
                    "p", shift: true, enabled: idle || desktop.collecting))
            menu.addItem(command(text.refresh, #selector(refresh), "r", enabled: idle || desktop.collecting))
        }
        menu.addItem(.separator())
        menu.addItem(command(text.settings + "…", #selector(showSettings), ","))
        menu.addItem(command(text.quit, #selector(quit), "q"))
    }

    private func command(
        _ title: String, _ action: Selector?, _ key: String = "",
        shift: Bool = false, enabled: Bool = true
    ) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
        item.target = self
        item.isEnabled = enabled
        if shift { item.keyEquivalentModifierMask = [.command, .shift] }
        return item
    }

    /// Provide standard responder-chain commands for text fields in an accessory app.
    func applicationMenu() -> NSMenu {
        let text = desktop.strings
        let menu = NSMenu()
        let app = NSMenu(title: text.app)
        app.addItem(command(text.settings + "…", #selector(showSettings), ","))
        app.addItem(command(text.quit, #selector(quit), "q"))
        menu.addItem(withTitle: text.app, action: nil, keyEquivalent: "").submenu = app

        let edit = NSMenu(title: text("编辑", "Edit"))
        let entries = [
            (text("撤销", "Undo"), "undo:", "z"),
            (text("重做", "Redo"), "redo:", "Z"),
            (text("剪切", "Cut"), "cut:", "x"),
            (text("复制", "Copy"), "copy:", "c"),
            (text("粘贴", "Paste"), "paste:", "v"),
            (text("全选", "Select All"), "selectAll:", "a"),
        ]
        for (title, action, key) in entries {
            edit.addItem(withTitle: title, action: NSSelectorFromString(action), keyEquivalent: key)
        }
        menu.addItem(withTitle: edit.title, action: nil, keyEquivalent: "").submenu = edit
        let window = NSMenu(title: text("窗口", "Window"))
        window.addItem(
            withTitle: text("关闭", "Close"), action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        menu.addItem(withTitle: window.title, action: nil, keyEquivalent: "").submenu = window
        return menu
    }
}
