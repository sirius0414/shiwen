import Combine
import Foundation

private func token(_ value: String, length: Int) -> Bool {
    value.utf8.count == length && value.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
}

struct SnapshotItem: Decodable, Identifiable, Sendable {
    let id: String
    let title: String
    let excerpt: String
    let count: Int
    let firstAt: Int64?
    let lastAt: Int64?
    let undated: Int
    let redacted: Int
    let partial: Bool
    let archived: Bool

    enum CodingKeys: String, CodingKey {
        case id, title, excerpt, count, undated, redacted, partial, archived
        case firstAt = "first_at"
        case lastAt = "last_at"
    }

    var valid: Bool {
        guard token(id, length: 32), (1...Int(Int32.max)).contains(count), (0...count).contains(undated),
            (0...count).contains(redacted),
            title.unicodeScalars.count <= 80, excerpt.unicodeScalars.count <= 240,
            (0..<32_503_680_000).contains(firstAt ?? 0),
            (0..<32_503_680_000).contains(lastAt ?? 0)
        else { return false }
        if let firstAt, let lastAt, firstAt > lastAt { return false }
        let forbidden = CharacterSet.newlines.union(.controlCharacters).subtracting(
            CharacterSet(charactersIn: "\u{200D}"))
        return title.rangeOfCharacter(from: forbidden) == nil
            && excerpt.rangeOfCharacter(from: forbidden) == nil
    }
}

struct SnapshotPage {
    static let size = 20
    let confirmation: String
    let revision: Int
    let offset: Int
    let total: Int
    let skipped: Int
    let items: [SnapshotItem]

    init?(_ reply: Reply, expectedOffset: Int, previous: Self?) {
        guard reply.ok, let confirmation = reply.confirmation, token(confirmation, length: 64),
            let revision = reply.revision, revision > 0,
            let total = reply.total, (0...1_000_000).contains(total),
            let skipped = reply.skipped, skipped >= 0,
            let offset = reply.offset, offset == expectedOffset, offset.isMultiple(of: Self.size),
            (0..<max(1, total)).contains(offset),
            let items = reply.items, items.count == min(Self.size, total - offset),
            items.allSatisfy(\.valid), Set(items.map(\.id)).count == items.count
        else { return nil }
        if let previous {
            guard previous.confirmation == confirmation, previous.revision == revision,
                previous.total == total, previous.skipped == skipped
            else { return nil }
        }
        self.confirmation = confirmation
        self.revision = revision
        self.offset = offset
        self.total = total
        self.skipped = skipped
        self.items = items
    }
}

/// Only counts survive dismissal of the temporary preview.
struct SnapshotReceipt {
    let accepted: Int
    let duplicates: Int
    let skipped: Int
    let complete: Bool

    init?(_ reply: Reply, expected: Int) {
        guard expected > 0, reply.ok == (reply.code == "ok"),
            let accepted = reply.accepted, let duplicates = reply.duplicates, let skipped = reply.skipped,
            accepted >= 0, accepted <= expected, duplicates >= 0, duplicates <= expected - accepted,
            skipped >= 0, skipped <= expected - accepted - duplicates,
            !reply.ok || (skipped == 0 && accepted + duplicates == expected)
        else { return nil }
        self.accepted = accepted
        self.duplicates = duplicates
        self.skipped = skipped
        self.complete = reply.ok
    }
}

/// Keeps one page of redacted text, opaque selections, and the file URL in memory until dismissal.
@MainActor
final class SnapshotSelection: ObservableObject, Identifiable {
    static let limit = 100
    let scope: Scope
    private let file: URL
    @Published private(set) var page: SnapshotPage?
    @Published private var counts: [String: Int] = [:]
    var selected: Set<String> { Set(counts.keys) }
    var messages: Int { counts.values.reduce(0, +) }
    @Published var confirmed = false

    init?(scope: Scope, file: URL) {
        guard scope.canImport, file.isFileURL, (file.host ?? "").isEmpty,
            ["json", "zip"].contains(file.pathExtension.lowercased()), file.path.utf8.count <= 4096
        else { return nil }
        self.scope = scope
        self.file = file
    }

    func request(offset: Int) -> Request? {
        if let page {
            guard (0..<page.total).contains(offset),
                abs(offset - page.offset) == SnapshotPage.size
            else { return nil }
        } else if offset != 0 {
            return nil
        }
        return .preview(scope: scope.id, file: file, offset: offset, confirmation: page?.confirmation)
    }

    func load(_ reply: Reply, offset: Int) -> Bool {
        guard let next = SnapshotPage(reply, expectedOffset: offset, previous: page),
            next.items.allSatisfy({ counts[$0.id] == nil || counts[$0.id] == $0.count })
        else { return false }
        page = next
        confirmed = false
        return true
    }

    func choose(_ id: String, _ value: Bool) {
        guard let item = page?.items.first(where: { $0.id == id }) else { return }
        if value {
            guard counts.count < Self.limit else { return }
            counts[id] = item.count
        } else {
            counts.removeValue(forKey: id)
        }
        confirmed = false
    }

    var canUpload: Bool {
        confirmed && page != nil && !counts.isEmpty && counts.count <= Self.limit
    }

    func uploadRequest() -> Request? {
        guard canUpload, let page else { return nil }
        return .snapshot(scope: scope.id, file: file, page: page, selected: selected)
    }
}
