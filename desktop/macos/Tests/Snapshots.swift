import Foundation

extension Suite {
    static let sampleScope = Scope(
        id: "snapshot", label: "自然科学 · Science", kind: "snapshot", bound: false, enabled: true)

    static func samplePage(total: Int = 21, offset: Int = 0) -> Reply {
        var rows = [SnapshotItem]()
        let end = min(offset + 20, total)
        for number in offset..<end {
            let id = String(format: "%032d", Int32(number + 1))
            let title = number == 0 ? "潮汐 · Tides" : "Orbit · 轨道 \(number)"
            let excerpt = number == 0
                ? "为什么会有潮汐？ What causes tides?" : "What determines the period of an orbit?"
            let row = SnapshotItem(
                id: id, title: title, excerpt: excerpt,
                count: 4, firstAt: 1_700_000_000, lastAt: 1_700_000_999, undated: 0,
                redacted: 1, partial: number == 1, archived: number == 0)
            rows.append(row)
        }
        return Reply(
            ok: true, code: "ok", confirmation: String(repeating: "b", count: 64),
            revision: 3, total: total, offset: offset, skipped: 1, items: rows)
    }

    static func snapshots(folder: URL) throws {
        for language in [Language.zhHans, .en] {
            let copy = Copy(language)
            check(copy.snapshotTime.contains(copy("服务端时钟", "server clocks")))
            check(copy.problem("snapshot_partial").contains(copy("重新预览", "preview again")))
        }
        let rig = Rig()
        let (app, agent) = (rig.app, rig.agent)
        let source = sampleScope
        let file = folder.appendingPathComponent("fictional.json")
        rig.begin()
        app.refresh()
        let chat = Scope(id: "chat", label: "Chat", kind: "chat", bound: false, enabled: true)
        agent.reply(Reply(ok: true, code: "ok", scopes: [source, chat]))
        app.preview(file, in: chat)
        check(app.busy == nil && app.issue == "scope_denied")
        for name in ["data.rar", "example.zip.exe", "data.json.gz", "file"] {
            app.preview(folder.appendingPathComponent(name), in: source)
            check(app.busy == nil && app.issue == "invalid_snapshot")
        }
        try zipPreview(app, agent, source, folder)
        app.preview(file, in: source)
        check(agent.sent.last?.action == "preview" && app.snapshot != nil)
        guard let request = agent.sent.last else { exit(1) }
        let fields = try JSONSerialization.jsonObject(with: request.frame()) as? [String: Any]
        check(fields?.count == 5 && fields?["confirmation"] == nil)
        check(fields?["scope_id"] as? String == source.id && fields?["file"] as? String == file.path)
        check(fields?["personal"] as? Bool == true && fields?["offset"] as? Int == 0)
        app.dismissPreview()
        agent.discarded?(samplePage())
        check(app.busy == nil && app.snapshot == nil && !app.importUnconfirmed)
        check(rig.expiry.delay == nil)
        app.preview(file, in: source)
        agent.reply(samplePage())
        check(rig.expiry.delay == 1800)
        rig.expiry.fire()
        check(app.snapshot == nil && app.issue == "snapshot_changed" && agent.pending == nil)

        app.preview(file, in: source)
        agent.reply(samplePage(total: 0))
        check(app.snapshot?.page?.items.isEmpty == true && app.snapshot?.canUpload == false)
        app.dismissPreview()
        app.preview(file, in: source)
        agent.reply(samplePage())
        guard let view = app.snapshot, let first = view.page?.items.first?.id else { exit(1) }
        view.choose("forged", true)
        check(view.selected.isEmpty && !view.confirmed)
        view.choose(first, true)
        app.upload(view)
        check(agent.pending == nil && view.selected == [first])
        view.confirmed = true
        app.page(view, offset: 3)
        check(agent.pending == nil)
        app.page(view, offset: 20)
        check(agent.sent.last?.offset == 20 && agent.sent.last?.confirmation == view.page?.confirmation)
        agent.reply(samplePage(offset: 20))
        guard let second = view.page?.items.first?.id else { exit(1) }
        check(first != second && !view.confirmed)
        view.choose(second, true)
        check(view.messages == 8)
        view.confirmed = true
        app.upload(view)
        guard let send = agent.sent.last else { exit(1) }
        let payload = try JSONSerialization.jsonObject(with: send.frame()) as? [String: Any]
        check(app.snapshot == nil && app.busy == .snapshot)
        check(rig.expiry.delay == nil)
        check(rig.platform.interruptedImport)
        check(payload?.count == 8 && payload?["thread_ids"] as? [String] == [first, second])
        check(payload?["current_branch"] as? Bool == true && payload?["revision"] as? Int == 3)
        check(payload?["confirmation"] as? String == view.page?.confirmation && payload?["offset"] == nil)
        app.cancelImport()
        agent.discarded?(Reply(ok: true, code: "ok", skipped: 0, accepted: 1, duplicates: 0))
        check(app.lastImport == nil && app.importUnconfirmed && agent.pending == nil)
        let recovered = Rig(platform: rig.platform)
        recovered.begin()
        check(recovered.app.importUnconfirmed && recovered.app.snapshot == nil)
        check(recovered.agent.sent.map(\.action) == ["status"])
        recovered.app.stop()
        app.acknowledgeImportWarning()
        check(!app.importUnconfirmed && !rig.platform.interruptedImport)
        app.upload(view)
        check(agent.pending == nil)

        for success in [false, true] {
            app.preview(file, in: source)
            agent.reply(samplePage())
            guard let current = app.snapshot else { exit(1) }
            current.choose(first, true)
            current.confirmed = true
            app.upload(current)
            agent.reply(
                Reply(
                    ok: success, code: success ? "ok" : "partial", skipped: success ? 0 : 1, accepted: 2,
                    duplicates: success ? 2 : 1))
            check(app.lastImport?.complete == success && app.lastImport?.accepted == 2)
            check(app.importUnconfirmed != success && app.device.lastSync == nil)
            check(rig.platform.interruptedImport != success)
            check(app.issue == (success ? nil : "snapshot_partial"))
        }
        snapshotReceipts(app, agent, source, file)
        app.preview(file, in: source)
        agent.reply(samplePage())
        guard let changed = app.snapshot else { exit(1) }
        app.page(changed, offset: 20)
        var stale = samplePage(offset: 20)
        stale.revision = 4
        agent.reply(stale)
        check(app.snapshot == nil && app.issue == "invalid_reply")
        app.preview(file, in: source)
        agent.reply(.failure("snapshot_changed"))
        check(app.snapshot == nil && app.issue == "snapshot_changed")
        app.preview(file, in: source)
        agent.reply(samplePage())
        guard let fileChanged = app.snapshot else { exit(1) }
        fileChanged.choose(first, true)
        fileChanged.confirmed = true
        app.upload(fileChanged)
        agent.reply(Reply(ok: false, code: "snapshot_changed", skipped: 0, accepted: 0, duplicates: 0))
        check(!app.importUnconfirmed && !rig.platform.interruptedImport && app.lastImport == nil)
        check(
            SnapshotReceipt(Reply(ok: true, code: "ok", skipped: 0, accepted: 0, duplicates: 0), expected: 4)
                == nil)
        app.preview(file, in: source)
        app.pause(true)
        agent.reply(Reply(ok: true, code: "ok", paused: true))
        app.preview(file, in: source)
        check(app.snapshot == nil && app.paused && agent.pending == nil)
        app.stop()
        try snapshotBounds(file: file)
    }

    private static func snapshotReceipts(
        _ app: Desktop, _ agent: TestCollector, _ source: Scope, _ file: URL
    ) {
        func upload(_ reply: Reply) {
            app.preview(file, in: source)
            agent.reply(samplePage())
            guard let view = app.snapshot, let first = view.page?.items.first else { exit(1) }
            check(view.selected.isEmpty && !view.confirmed)
            view.choose(first.id, true)
            app.page(view, offset: 20)
            agent.reply(samplePage(offset: 20))
            guard let last = view.page?.items.last else { exit(1) }
            view.choose(last.id, true)
            view.confirmed = true
            app.upload(view)
            check(app.busy == .snapshot && app.snapshot == nil)
            agent.reply(reply)
            check(agent.pending == nil && app.device.lastSync == nil)
        }
        for reply in [
            Reply(ok: true, code: "ok", skipped: 0, accepted: 4, duplicates: 3),
            Reply(ok: true, code: "ok", skipped: 0, accepted: 0, duplicates: 9),
            Reply(ok: true, code: "ok", skipped: 1, accepted: 7, duplicates: 0),
            Reply(ok: true, code: "ok", skipped: 0, accepted: 8),
            Reply(ok: true, code: "ok", skipped: 0, accepted: .max, duplicates: .max),
            Reply(ok: true, code: "offline", skipped: 0, accepted: 8, duplicates: 0),
        ] {
            upload(reply)
            check(app.importUnconfirmed && app.lastImport == nil && app.issue == "invalid_reply")
            app.acknowledgeImportWarning()
        }
        upload(Reply(ok: false, code: "offline", skipped: 0, accepted: 4, duplicates: 0))
        check(app.importUnconfirmed && app.lastImport?.complete == false && app.lastImport?.accepted == 4)
        app.acknowledgeImportWarning()
        upload(Reply(ok: true, code: "ok", skipped: 0, accepted: 0, duplicates: 8))
        check(!app.importUnconfirmed && app.lastImport?.complete == true && app.lastImport?.duplicates == 8)
        app.preview(file, in: source)
        agent.reply(.failure("server_update"))
        check(app.issue == "snapshot_update" && app.snapshot == nil && !app.importUnconfirmed)
    }

    private static func zipPreview(
        _ app: Desktop, _ agent: TestCollector, _ source: Scope, _ folder: URL
    ) throws {
        let archive = folder.appendingPathComponent("fictional.ZIP")
        app.preview(archive, in: source)
        guard let request = agent.sent.last, let view = app.snapshot else { exit(1) }
        let fields = try JSONSerialization.jsonObject(with: request.frame()) as? [String: Any]
        check(fields?.count == 5 && fields?["action"] as? String == "preview")
        check(fields?["personal"] as? Bool == true && fields?["file"] as? String == archive.path)
        agent.reply(samplePage(total: 1))
        check(view.selected.isEmpty && !view.canUpload)
        guard let item = view.page?.items.first else { exit(1) }
        view.choose(item.id, true)
        app.upload(view)
        check(agent.pending == nil)
        view.confirmed = true
        app.upload(view)
        guard let upload = agent.sent.last else { exit(1) }
        let payload = try JSONSerialization.jsonObject(with: upload.frame()) as? [String: Any]
        check(payload?["action"] as? String == "snapshot" && payload?["file"] as? String == archive.path)
        check(payload?["thread_ids"] as? [String] == [item.id])
        check(payload?["current_branch"] as? Bool == true && payload?["personal"] as? Bool == true)
        agent.reply(.failure("snapshot_size"))
        check(app.issue == "snapshot_size" && app.snapshot == nil && !app.importUnconfirmed)
        app.preview(folder.appendingPathComponent("fictional.zip"), in: source)
        check(app.busy == .preview)
        agent.reply(.failure("invalid_snapshot"))
        check(app.issue == "invalid_snapshot" && app.snapshot == nil)
    }

    private static func snapshotBounds(file: URL) throws {
        guard let view = SnapshotSelection(scope: sampleScope, file: file) else { exit(1) }
        for page in 0...5 {
            let offset = page * 20
            check(view.load(samplePage(total: 101, offset: offset), offset: offset))
            for item in view.page?.items ?? [] { view.choose(item.id, true) }
        }
        check(view.selected.count == 100)
        view.confirmed = true
        let upload = try view.uploadRequest()?.frame()
        check(upload != nil && (upload?.count ?? 0) < 32768)
        let prefix = "{\"ok\":true,\"code\":\"ok\",\"confirmation\":\"" + String(repeating: "a", count: 64)
        let id = String(repeating: "1", count: 32)
        let frame =
            prefix + """
                ","revision":1,"offset":0,"total":1,"skipped":0,"items":[{"id":"\(id)","title":"title","excerpt":"excerpt","count":3,"undated":3,"redacted":1,"partial":true,"archived":false}]}
                """
        func parse(_ input: String) -> SnapshotPage? {
            SnapshotPage(
                Reply.decode(Data(input.utf8), exitedCleanly: true), expectedOffset: 0, previous: nil)
        }
        check(parse(frame)?.items.first?.firstAt == nil && parse(frame)?.items.first?.redacted == 1)
        for (old, new) in [
            (id, "invalid"), (#""revision":1"#, #""revision":0"#),
            (#""undated":3"#, #""undated":4"#), (#""offset":0"#, #""offset":20"#),
            (#""total":1"#, #""total":2"#), (#""title":"title""#, #""title":"bad\ntext""#),
            (#""excerpt":"excerpt""#, #""excerpt":""# + String(repeating: "a", count: 241) + "\""),
        ] { check(parse(frame.replacingOccurrences(of: old, with: new)) == nil) }
        var repeated = samplePage(total: 2)
        guard let item = repeated.items?.first else { exit(1) }
        repeated.items = [item, item]
        check(SnapshotPage(repeated, expectedOffset: 0, previous: nil) == nil)
    }
}
