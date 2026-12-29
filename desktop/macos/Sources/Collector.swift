import Darwin
import Foundation

@MainActor
protocol Collector {
    func send(_ request: Request, then: @escaping @MainActor (Reply) -> Void)
    /// Stop the whole group and discard the pending completion.
    func stop()
}

@MainActor
final class BundledCollector: Collector {
    private let executable: URL?
    private let codexSelection: @MainActor () -> Data?
    private var job: CollectorJob?

    init(bundle: Bundle = .main, codexSelection: @escaping @MainActor () -> Data? = { nil }) {
        self.codexSelection = codexSelection
        let resources = bundle.resourceURL?.resolvingSymlinksInPath()
        let target = resources?.appendingPathComponent("collector/shiwen-client")
        executable = target?.resolvingSymlinksInPath() == target ? target : nil
    }

    func send(_ request: Request, then: @escaping @MainActor (Reply) -> Void) {
        guard job == nil else {
            then(.failure("busy"))
            return
        }
        guard let executable, FileManager.default.isExecutableFile(atPath: executable.path) else {
            then(.failure("collector"))
            return
        }
        let collection = [Action.sync.rawValue, Action.tick.rawValue].contains(request.action)
        let checksIdentity =
            collection || [Action.bind.rawValue, Action.authorize.rawValue].contains(request.action)
        let selection = checksIdentity ? codexSelection() : nil
        let upload = request.action == Action.snapshot.rawValue
        let next = CollectorJob(
            executable: executable, timeout: collection || upload ? 1800 : 90, selection: selection)
        job = next
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let reply = next.run(request)
            Task { @MainActor in
                guard let self, self.job === next else { return }
                self.job = nil
                then(reply)
            }
        }
    }

    func stop() {
        job?.stop()
        job = nil
    }
}

/// The lock protects spawn, reaping and cancellation, so a stale PID is never signalled.
/// Each job is launched exactly once and owns its process group and both pipes.
final class CollectorJob: @unchecked Sendable {
    private let executable: URL
    private let selection: Data?
    private let timeout: TimeInterval
    private let lock = NSLock()
    private var pid: pid_t = 0
    private var stopped = false

    init(executable: URL, timeout: TimeInterval, selection: Data? = nil) {
        self.executable = executable
        self.selection = selection
        self.timeout = timeout
    }

    func run(_ request: Request) -> Reply {
        guard let input = try? request.frame() else { return .failure("invalid_request") }
        var source: [Int32] = [-1, -1]
        var result: [Int32] = [-1, -1]
        defer {
            stop()
            for fd in source + result where fd >= 0 { close(fd) }
        }
        guard pipe(&source) == 0, pipe(&result) == 0,
            fcntl(source[1], F_SETNOSIGPIPE, 1) == 0,
            fcntl(source[1], F_SETFL, O_NONBLOCK) == 0,
            fcntl(result[0], F_SETFL, O_NONBLOCK) == 0,
            spawn(stdin: source[0], stdout: result[1])
        else { return .failure("collector") }
        close(source[0])
        source[0] = -1
        close(result[1])
        result[1] = -1

        var output = Data()
        var buffer = [UInt8](repeating: 0, count: 16_384)
        var written = 0
        let deadline = ContinuousClock.now.advanced(by: .seconds(timeout))
        while ContinuousClock.now < deadline && !lock.withLock({ stopped }) {
            var fds = [
                pollfd(fd: source[1], events: Int16(POLLOUT), revents: 0),
                pollfd(fd: result[0], events: Int16(POLLIN), revents: 0),
            ]
            if poll(&fds, 2, result[0] == -1 ? 10 : 200) < 0 {
                if errno == EINTR { continue }
                return .failure("collector")
            }
            if fds[0].revents != 0 {
                let n = input.withUnsafeBytes { bytes in
                    write(source[1], bytes.baseAddress?.advanced(by: written), input.count - written)
                }
                if n > 0 { written += n }
                if n < 0 && errno != EAGAIN && errno != EINTR { return .failure("collector") }
                if written == input.count {
                    close(source[1])
                    source[1] = -1
                }
            }
            if fds[1].revents != 0 {
                let n = read(result[0], &buffer, buffer.count)
                if n < 0 && errno != EAGAIN && errno != EINTR { return .failure("collector") }
                if n > 0 {
                    guard output.count + n <= 1_048_576 else { return .failure("invalid_reply") }
                    output.append(buffer, count: n)
                } else if n == 0 {
                    close(result[0])
                    result[0] = -1
                }
            }
            if result[0] == -1, let clean = finished() {
                return Reply.decode(output, exitedCleanly: clean && written == input.count)
            }
        }
        return .failure("timeout")
    }

    private func spawn(stdin: Int32, stdout: Int32) -> Bool {
        var attrs: posix_spawnattr_t?
        var actions: posix_spawn_file_actions_t?
        guard posix_spawnattr_init(&attrs) == 0 else { return false }
        defer { posix_spawnattr_destroy(&attrs) }
        guard posix_spawn_file_actions_init(&actions) == 0 else { return false }
        defer { posix_spawn_file_actions_destroy(&actions) }
        let flags = Int16(POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_CLOEXEC_DEFAULT)
        guard posix_spawnattr_setflags(&attrs, flags) == 0,
            posix_spawnattr_setpgroup(&attrs, 0) == 0,
            posix_spawn_file_actions_adddup2(&actions, stdin, STDIN_FILENO) == 0,
            posix_spawn_file_actions_adddup2(&actions, stdout, STDOUT_FILENO) == 0,
            posix_spawn_file_actions_addopen(&actions, STDERR_FILENO, _PATH_DEVNULL, O_WRONLY, 0) == 0
        else { return false }
        let environment = ProcessInfo.processInfo.environment
        let allowed = ["HOME", "CODEX_HOME", "PATH", "TMPDIR", "LANG", "LC_ALL", "CFFIXED_USER_HOME"]
        let variables =
            allowed.compactMap { key in environment[key].map { key + "=" + $0 } }
            + CodexCLI.variables(selection)
        func duplicate(_ value: String) -> UnsafeMutablePointer<CChar>? {
            value.withCString { strdup($0) }
        }
        var args = [executable.path, "desktop"].map(duplicate) + [nil]
        var env = variables.map(duplicate) + [nil]
        defer { for value in args + env { free(value) } }
        guard args.dropLast().allSatisfy({ $0 != nil }), env.dropLast().allSatisfy({ $0 != nil })
        else { return false }
        return lock.withLock {
            guard !stopped, pid == 0 else { return false }
            var child: pid_t = 0
            guard posix_spawn(&child, executable.path, &actions, &attrs, &args, &env) == 0
            else { return false }
            pid = child
            return true
        }
    }

    private func finished() -> Bool? {
        lock.withLock {
            guard pid > 0 else { return false }
            // Keep the leader unreaped until any remaining descendants are stopped.
            var info = siginfo_t()
            if waitid(P_PID, id_t(pid), &info, WEXITED | WNOHANG | WNOWAIT) != 0 {
                if errno == EINTR { return nil }
                return false
            }
            if info.si_pid == 0 { return nil }
            kill(-pid, SIGKILL)
            var status: Int32 = 0
            var waited: pid_t = 0
            repeat { waited = waitpid(pid, &status, 0) } while waited < 0 && errno == EINTR
            pid = 0
            return waited > 0 && status == 0
        }
    }

    func stop() {
        lock.withLock {
            stopped = true
            guard pid > 0 else { return }
            kill(-pid, SIGKILL)
            while waitpid(pid, nil, 0) < 0 && errno == EINTR {}
            pid = 0
        }
    }
}
