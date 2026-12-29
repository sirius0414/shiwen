import Foundation

/// Only the operation kind survives after handing the request to the collector.
enum Action: String, Sendable {
    case status, pair, refresh, open, bind, configure, sync, tick, unpair, authorize, stop
    case preview, snapshot
}

enum Permission: String, Codable, CaseIterable, Identifiable, Sendable {
    case lookup, review
    var id: String { rawValue }
}

struct Request: Encodable, Sendable {
    let action: String
    private(set) var server: String?
    private(set) var code: String?
    private(set) var scopeID: String?
    private(set) var directory: String?
    private(set) var personal: Bool?
    private(set) var permission: Permission?
    private(set) var allowReview: Bool?
    private(set) var allowLookup: Bool?
    private(set) var paused: Bool?
    private(set) var background: Bool?
    private(set) var confirm: Bool?
    private(set) var file: String?
    private(set) var offset: Int?
    private(set) var confirmation: String?
    private(set) var revision: Int?
    private(set) var threadIDs: [String]?
    private(set) var currentBranch: Bool?

    enum CodingKeys: String, CodingKey {
        case action, server, code, directory, personal, paused, background, confirm, permission
        case file, offset, confirmation, revision
        case threadIDs = "thread_ids"
        case currentBranch = "current_branch"
        case scopeID = "scope_id"
        case allowReview = "allow_review"
        case allowLookup = "allow_lookup"
    }

    init(_ kind: Action) {
        action = kind.rawValue
    }

    static func pair(server: String, code: String) -> Self {
        var request = Self(.pair)
        request.server = server
        request.code = code
        return request
    }

    static func bind(scope: String, directory: URL, permissions: Set<Permission> = []) -> Self {
        var request = Self(.bind)
        request.scopeID = scope
        request.directory = directory.path
        request.personal = true
        if permissions.contains(.lookup) { request.allowLookup = true }
        if permissions.contains(.review) { request.allowReview = true }
        return request
    }

    static func authorize(scope: String, _ permission: Permission) -> Self {
        var request = Self(.authorize)
        request.scopeID = scope
        request.personal = true
        request.permission = permission
        return request
    }

    static func stop(scope: String?, _ permission: Permission) -> Self {
        var request = Self(.stop)
        request.scopeID = scope
        request.permission = permission
        return request
    }

    static func configure(paused: Bool? = nil, background: Bool? = nil) -> Self {
        var request = Self(.configure)
        request.paused = paused
        request.background = background
        return request
    }

    static func preview(scope: String, file: URL, offset: Int, confirmation: String?) -> Self {
        var request = Self(.preview)
        request.scopeID = scope
        request.personal = true
        request.file = file.path
        request.offset = offset
        request.confirmation = confirmation
        return request
    }

    static func snapshot(scope: String, file: URL, page: SnapshotPage, selected: Set<String>) -> Self {
        var request = Self(.snapshot)
        request.scopeID = scope
        request.file = file.path
        request.personal = true
        request.currentBranch = true
        request.threadIDs = selected.sorted()
        request.confirmation = page.confirmation
        request.revision = page.revision
        return request
    }

    static var unpairConfirmed: Self {
        var request = Self(.unpair)
        request.confirm = true
        return request
    }

    func frame() throws -> Data {
        var line = try JSONEncoder().encode(self)
        line.append(0x0A)
        guard line.count <= 32_768 else { throw WireError.invalidRequest }
        return line
    }
}

enum WireError: Error {
    case invalidRequest
}

struct Scope: Decodable, Identifiable, Sendable, Equatable {
    let id: String
    let label: String
    let kind: String
    let bound: Bool
    let enabled: Bool
    var canLookup: Bool?
    var canReview: Bool?
    var allowLookup: Bool?
    var allowReview: Bool?

    enum CodingKeys: String, CodingKey {
        case id, label, kind, bound, enabled
        case canLookup = "can_lookup"
        case canReview = "can_review"
        case allowLookup = "allow_lookup"
        case allowReview = "allow_review"
    }

    var canBind: Bool { enabled && (kind == "codex" || kind == "side") }
    var canImport: Bool { enabled && kind == "snapshot" }

    func serverAllows(_ permission: Permission) -> Bool {
        enabled && kind == "codex" && (permission == .lookup ? canLookup : canReview) == true
    }

    func localAllows(_ permission: Permission) -> Bool {
        (permission == .lookup ? allowLookup : allowReview) == true
    }

    mutating func setLocal(_ permission: Permission, _ enabled: Bool) {
        if permission == .lookup { allowLookup = enabled } else { allowReview = enabled }
    }
}

struct Reply: Decodable, Sendable {
    let ok: Bool
    let code: String
    var paired: Bool?
    var paused: Bool?
    var background: Bool?
    var connected: Bool?
    var pending: Int?
    var lastSync: Int64?
    var nextCheck: Int?
    var scopes: [Scope]?
    var server: String?
    var confirmation: String?
    var revision: Int?
    var total: Int?
    var offset: Int?
    var skipped: Int?
    var items: [SnapshotItem]?
    var accepted: Int?
    var duplicates: Int?
    var inProgress: Bool?
    var confirmedUnits: Int?
    var confirmedBatches: Int?
    var idle: Bool?
    var lastSyncIssue: String?

    enum CodingKeys: String, CodingKey {
        case ok, code, paired, paused, background, connected, pending, scopes, server, idle
        case confirmation, revision, total, offset, skipped, items, accepted, duplicates
        case lastSync = "last_sync"
        case nextCheck = "next_check"
        case inProgress = "in_progress"
        case confirmedUnits = "confirmed_units"
        case confirmedBatches = "confirmed_batches"
        case lastSyncIssue = "last_sync_issue"
    }

    static func failure(_ code: String) -> Self { Self(ok: false, code: code) }

    var previousSyncIssue: String? {
        guard ok, paired == true, let lastSyncIssue,
            [
                "unsupported", "partial", "invalid_project", "codex_unavailable", "server_update",
                "offline", "parent_required", "snapshot_required", "no_sync_scope", "invalid_window",
            ].contains(lastSyncIssue)
        else { return nil }
        return lastSyncIssue
    }

    func checked(for action: Action) -> Self {
        guard idle == true else { return self }
        guard action == .tick, ok, code == "ok", scopes == nil else { return .failure("invalid_reply") }
        return self
    }

    static func decode(_ data: Data, exitedCleanly: Bool) -> Self {
        guard data.count <= 1_048_576,
            let response = try? JSONDecoder().decode(Self.self, from: data),
            response.code.utf8.count <= 64,
            (response.pending ?? 0) >= 0,
            (0...32_503_680_000).contains(response.lastSync ?? 0)
        else { return .failure("collector") }
        if !exitedCleanly {
            return .failure(response.ok ? "collector" : response.code)
        }
        if response.inProgress == true {
            guard (response.confirmedUnits ?? -1) >= 0, (response.confirmedBatches ?? 0) > 0,
                response.paired != false
            else { return .failure("invalid_reply") }
        } else if (response.confirmedUnits ?? 0) != 0 || (response.confirmedBatches ?? 0) != 0 {
            return .failure("invalid_reply")
        }
        if let scopes = response.scopes {
            guard scopes.count <= 100,
                Set(scopes.map(\.id)).count == scopes.count,
                scopes.allSatisfy({
                    !$0.id.isEmpty && $0.id.utf8.count <= 192 && $0.label.count <= 128
                        && !$0.label.unicodeScalars.contains(where: {
                            CharacterSet.controlCharacters.contains($0)
                        })
                })
            else { return .failure("invalid_reply") }
        }
        return response
    }
}

func serverOrigin(_ text: String) -> URL? {
    guard text.utf8.count <= 2048,
        text.utf8.allSatisfy({ $0 > 32 && $0 < 127 }),
        !text.contains(where: { "\\@%?#".contains($0) }),
        let parts = URLComponents(string: text),
        let host = parts.host?.lowercased(), !host.isEmpty,
        let scheme = parts.scheme?.lowercased(),
        parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
        parts.path.isEmpty || parts.path == "/",
        (1...65_535).contains(parts.port ?? 1),
        scheme == "https" || (scheme == "http" && ["localhost", "127.0.0.1", "[::1]", "::1"].contains(host))
    else { return nil }
    return parts.url
}
