import CryptoKit
import Foundation
import Security

/// An explicitly selected executable is pinned by bookmark and file digest.
/// No executable or containing folder is added to the search path.
struct CodexCLI: Codable, Sendable {
    private let bookmark: Data
    private let digest: String

    typealias Validator = @Sendable (URL) -> Bool

    private struct Version: Equatable {
        let device: dev_t
        let inode: ino_t
        let bytes: off_t
        let seconds: Int
        let nanoseconds: Int

        init(_ file: URL) throws {
            var info = stat()
            guard file.isFileURL, file.lastPathComponent == "codex",
                lstat(file.path, &info) == 0, (info.st_mode & S_IFMT) == S_IFREG,
                info.st_size > 0, info.st_mode & 0o002 == 0,
                FileManager.default.isExecutableFile(atPath: file.path),
                try file.resourceValues(forKeys: [.volumeIsLocalKey]).volumeIsLocal == true
            else { throw CocoaError(.fileReadNoPermission) }
            device = info.st_dev
            inode = info.st_ino
            bytes = info.st_size
            seconds = info.st_ctimespec.tv_sec
            nanoseconds = info.st_ctimespec.tv_nsec
        }
    }

    static func pin(_ file: URL, verify: Validator = signedByOpenAI) throws -> Data {
        let target = file.resolvingSymlinksInPath()
        let before = try Version(target)
        guard verify(target) else { throw CocoaError(.fileReadNoPermission) }
        let stream = try FileHandle(forReadingFrom: target)
        defer { try? stream.close() }
        var hash = SHA256()
        while let chunk = try stream.read(upToCount: 1_048_576), !chunk.isEmpty {
            try Task.checkCancellation()
            hash.update(data: chunk)
        }
        let fingerprint = hash.finalize().map { String(format: "%02x", $0) }.joined()
        let data = try target.bookmarkData(
            options: [.minimalBookmark, .withoutImplicitSecurityScope], includingResourceValuesForKeys: nil,
            relativeTo: nil)
        guard try Version(target) == before else { throw CocoaError(.fileReadUnknown) }
        return try PropertyListEncoder().encode(Self(bookmark: data, digest: fingerprint))
    }

    static func variables(_ choice: Data?, verify: Validator = signedByOpenAI) -> [String] {
        guard let choice else { return [] }
        var stale = false
        guard let item = try? PropertyListDecoder().decode(Self.self, from: choice),
            let file = try? URL(
                resolvingBookmarkData: item.bookmark, options: [.withoutUI, .withoutMounting],
                relativeTo: nil, bookmarkDataIsStale: &stale),
            !stale, (try? Version(file)) != nil, verify(file)
        else {
            // An unreadable selection must not silently re-enable PATH lookup.
            return ["SHIWEN_CODEX_BIN=", "SHIWEN_CODEX_SHA256="]
        }
        return [
            "SHIWEN_CODEX_BIN=" + file.resolvingSymlinksInPath().path, "SHIWEN_CODEX_SHA256=" + item.digest,
        ]
    }

    private static func signedByOpenAI(_ file: URL) -> Bool {
        var code: SecStaticCode?
        var requirement: SecRequirement?
        let policy = #"anchor apple generic and certificate leaf[subject.OU] = "2DC432GLL2""#
        let flags = SecCSFlags(rawValue: kSecCSCheckAllArchitectures | kSecCSStrictValidate)
        guard SecStaticCodeCreateWithPath(file as CFURL, [], &code) == errSecSuccess, let code,
            SecRequirementCreateWithString(policy as CFString, [], &requirement) == errSecSuccess,
            let requirement
        else { return false }
        return SecStaticCodeCheckValidity(code, flags, requirement) == errSecSuccess
    }
}
