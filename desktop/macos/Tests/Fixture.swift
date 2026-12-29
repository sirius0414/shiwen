import Darwin
import Foundation

/// A temporary, offline process with the same framing as the shipped helper.
@main
enum Fixture {
    static func main() throws {
        let arguments = CommandLine.arguments
        guard arguments.count == 2 else { exit(2) }
        if arguments[1] == "child" {
            let marker = URL(fileURLWithPath: arguments[0])
                .deletingLastPathComponent().appendingPathComponent("test-child")
            try "\(getpid())".write(to: marker, atomically: true, encoding: .utf8)
            sleep(15)
            return
        }

        guard arguments[1] == "desktop", getpgrp() == getpid(),
            ProcessInfo.processInfo.environment["SHIWEN_TEST_SENTINEL"] == nil
        else { exit(3) }
        let data = FileHandle.standardInput.readDataToEndOfFile()
        guard data.last == 10, data.filter({ $0 == 10 }).count == 1,
            let payload = try JSONSerialization.jsonObject(with: data) as? [String: Any],
            let action = payload["action"] as? String
        else { exit(4) }
        FileHandle.standardError.write(Data("test-only diagnostic".utf8))

        switch action {
        case "status":
            print(#"{"ok":true,"code":"ok","paired":true,"pending":3,"background":true,"paused":false}"#)
        case "pair":
            guard payload["code"] as? String == "fictional code", payload.count == 3 else { exit(5) }
            print(#"{"ok":true,"code":"ok","paired":true}"#)
        case "sync":
            var child: pid_t = 0
            var argv = [strdup(arguments[0]), strdup("child"), nil]
            defer { for value in argv { free(value) } }
            if posix_spawn(&child, arguments[0], nil, nil, &argv, environ) != 0 { exit(6) }
            sleep(15)
        case "tick":
            sleep(15)
        case "bind":
            FileHandle.standardOutput.write(Data(repeating: 32, count: 1_048_577))
        case "open":
            print(#"{"ok":false,"code":"storage"}"#)
            exit(8)
        case "unpair":
            print(#"{"ok":true,"code":"ok"}"#)
            exit(9)
        case "refresh":
            print("untrusted input")
        default:
            exit(10)
        }
    }
}
