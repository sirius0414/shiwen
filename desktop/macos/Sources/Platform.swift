import AppKit
import Darwin
import ServiceManagement

@MainActor
final class SystemPlatform: Platform {
    private let preferences = UserDefaults.standard

    var language: Language {
        get { Language(rawValue: preferences.string(forKey: "language") ?? "") ?? .system }
        set { preferences.set(newValue.rawValue, forKey: "language") }
    }

    var pauseRequested: Bool {
        get { preferences.bool(forKey: "pauseRequested") }
        set { preferences.set(newValue, forKey: "pauseRequested") }
    }

    var backgroundBlocked: Bool {
        get { preferences.bool(forKey: "backgroundBlocked") }
        set { preferences.set(newValue, forKey: "backgroundBlocked") }
    }

    var interruptedImport: Bool {
        get { preferences.bool(forKey: "interruptedImport") }
        set { preferences.set(newValue, forKey: "interruptedImport") }
    }

    var codexSelection: Data? {
        get {
            guard preferences.object(forKey: "codexSelection") != nil else { return nil }
            return preferences.data(forKey: "codexSelection") ?? Data()
        }
        set { preferences.set(newValue, forKey: "codexSelection") }
    }

    var loginState: LoginState {
        switch SMAppService.mainApp.status {
        case .enabled: .enabled
        case .requiresApproval: .approval
        case .notRegistered: .off
        default: .unavailable
        }
    }

    func setLogin(_ enabled: Bool) throws {
        if enabled {
            try SMAppService.mainApp.register()
        } else {
            try SMAppService.mainApp.unregister()
        }
    }

    func showLoginSettings() {
        SMAppService.openSystemSettingsLoginItems()
    }

    func open(_ origin: URL) -> Bool {
        NSWorkspace.shared.open(origin)
    }
}

/// Lives for the lifetime of the app. The OS drops the lock on abnormal termination.
final class InstanceLock {
    enum Failure: Error { case running, unavailable }
    private let descriptor: Int32

    init(folder: URL) throws {
        try FileManager.default.createDirectory(
            at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        var attributes = stat()
        guard lstat(folder.path, &attributes) == 0, (attributes.st_mode & S_IFMT) == S_IFDIR,
            attributes.st_uid == getuid(), attributes.st_mode & 0o022 == 0
        else { throw Failure.unavailable }
        let file = folder.appendingPathComponent("desktop.lock")
        let fd = Darwin.open(file.path, O_WRONLY | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0o600)
        guard fd >= 0 else { throw Failure.unavailable }
        var info = stat()
        guard fstat(fd, &info) == 0, (info.st_mode & S_IFMT) == S_IFREG,
            info.st_uid == getuid(), info.st_nlink == 1, info.st_mode & 0o077 == 0
        else {
            close(fd)
            throw Failure.unavailable
        }
        if flock(fd, LOCK_EX | LOCK_NB) != 0 {
            let occupied = errno == EWOULDBLOCK
            close(fd)
            throw occupied ? Failure.running : Failure.unavailable
        }
        descriptor = fd
    }

    deinit { close(descriptor) }
}
