import SwiftUI

@MainActor
struct SnapshotView: View {
    @ObservedObject var desktop: Desktop
    @ObservedObject var selection: SnapshotSelection
    private var text: Copy { desktop.strings }
    private var busy: Bool { desktop.busy != nil || desktop.checkingTool }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(text("预览个人副本", "Preview personal snapshot")).font(.title2.bold())
            Text(verbatim: text("来源 · ", "Source · ") + selection.scope.label)
                .font(.headline).lineLimit(2)
            Text(
                text(
                    "只导入所选对话的当前分支。文件和预览留在本机。时间为北京时间，预览 30 分钟后失效。",
                    "Only selected current branches are imported. The file and preview stay on your Mac. Times use Beijing time. The preview expires in 30 minutes."
                )
            ).fixedSize(horizontal: false, vertical: true)
            if let page = selection.page {
                body(page)
            } else {
                VStack(spacing: 12) {
                    ProgressView()
                    Text(text.progress(.preview))
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            Divider()
            footer
        }
        .padding(22)
        .frame(width: 490, height: 580)
        .controlSize(.large)
        .environment(\.locale, text.locale)
        .privacySensitive()
    }

    @ViewBuilder
    private func body(_ page: SnapshotPage) -> some View {
        Text(
            text(
                "可选 \(page.total) 条对话 · 跳过 \(page.skipped) 条不在范围内或无法核对的对话",
                "\(page.total) available · \(page.skipped) outside scope or unverified"
            )
        ).font(.callout)
        if page.skipped > 0 || page.items.contains(where: \.partial) {
            Text(text.snapshotTime)
                .font(.callout)
                .fixedSize(horizontal: false, vertical: true)
        }
        if page.items.isEmpty {
            Label(
                text("没有符合条件的当前分支。", "No eligible current branches."), systemImage: "doc.text.magnifyingglass"
            )
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(page.items) { item in
                        if item.id != page.items.first?.id { Divider() }
                        row(item)
                    }
                }.padding(14)
            }
            .id(page.offset)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 14))
            .disabled(busy)
            HStack {
                if page.total > SnapshotPage.size {
                    Button(text("上一页", "Previous")) {
                        desktop.page(selection, offset: page.offset - SnapshotPage.size)
                    }.disabled(busy || page.offset == 0)
                    Text("\(page.offset + 1)–\(page.offset + page.items.count)")
                    Button(text("下一页", "Next")) {
                        desktop.page(selection, offset: page.offset + SnapshotPage.size)
                    }.disabled(busy || page.offset + page.items.count >= page.total)
                }
                Spacer()
                if busy { ProgressView().controlSize(.small).accessibilityLabel(desktop.summary) }
                let count = selection.selected.count
                Text(text("已选 \(count) / 100", "\(count) / 100 selected")).monospacedDigit()
            }
            Toggle(
                text(
                    "确认所选对话仅属于我个人，并同意上传当前分支。",
                    "I confirm these are my personal conversations and agree to upload the current branches."),
                isOn: $selection.confirmed
            )
            .toggleStyle(.checkbox)
            .fixedSize(horizontal: false, vertical: true)
            .disabled(busy || selection.selected.isEmpty)
        }
    }

    private func row(_ item: SnapshotItem) -> some View {
        let chosen = selection.selected.contains(item.id)
        let name = item.title.isEmpty ? text("无标题对话", "Untitled conversation") : item.title
        return Toggle(
            isOn: Binding(
                get: { selection.selected.contains(item.id) },
                set: { selection.choose(item.id, $0) }
            )
        ) {
            VStack(alignment: .leading, spacing: 5) {
                Text(verbatim: name).font(.headline)
                if !item.excerpt.isEmpty {
                    Text(verbatim: item.excerpt).fixedSize(horizontal: false, vertical: true)
                }
                Text(verbatim: details(item)).font(.callout).foregroundStyle(.primary.opacity(0.78))
                    .fixedSize(horizontal: false, vertical: true)
                if item.partial {
                    Label(
                        text("内容不完整，请核对后选择", "Partial content. Review before selecting."),
                        systemImage: "exclamationmark.triangle"
                    )
                    .font(.callout)
                }
            }.frame(maxWidth: .infinity, alignment: .leading)
        }
        .toggleStyle(.checkbox)
        .disabled(!chosen && selection.selected.count >= SnapshotSelection.limit)
    }

    private func details(_ item: SnapshotItem) -> String {
        var fields = [text("\(item.count) 条消息", item.count == 1 ? "1 message" : "\(item.count) messages")]
        if let first = item.firstAt {
            let date = text.date(first, includeZone: false)
            if let last = item.lastAt, last > first {
                fields.append(date + " – " + text.date(last, includeZone: false))
            } else {
                fields.append(date)
            }
        }
        if item.undated > 0 { fields.append(text("\(item.undated) 条时间未知", "\(item.undated) undated")) }
        if item.redacted > 0 { fields.append(text("\(item.redacted) 条已脱敏", "\(item.redacted) redacted")) }
        if item.archived { fields.append(text("已归档", "Archived")) }
        return fields.joined(separator: " · ")
    }

    private var footer: some View {
        HStack {
            Spacer()
            Button(text.cancel, role: .cancel) { desktop.dismissPreview() }
                .keyboardShortcut(.cancelAction)
            Button(text("导入所选对话", "Import selected conversations")) {
                desktop.upload(selection)
            }
            .buttonStyle(.borderedProminent)
            .disabled(busy || !selection.canUpload)
        }
    }
}
