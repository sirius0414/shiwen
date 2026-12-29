using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace Shiwen.Tray;

internal static partial class Program
{
    private static string TestExecutable => Path.Combine(AppContext.BaseDirectory,
        OperatingSystem.IsWindows() ? "Shiwen.Tray.Tests.exe" : "Shiwen.Tray.Tests");

    private static async Task<int> Main(string[] args)
    {
        if (args is ["--pending-fixture"]) return await PendingChild();
        if (args is ["desktop"]) return await StubAsync();
        if (args is ["--state", var path, "desktop"])
        {
            if (Path.GetFileName(path) != "empty" || Directory.Exists(path) ||
                Path.GetDirectoryName(path) != Environment.GetEnvironmentVariable("USERPROFILE") ||
                Environment.GetEnvironmentVariable("SHIWEN_CODEX_BIN") != null ||
                Environment.GetEnvironmentVariable("PYTHON_KEYRING_BACKEND") != "keyring.backends.fail.Keyring" ||
                await Console.In.ReadToEndAsync() != "{\"action\":\"status\"}\n") return 2;
            Console.WriteLine("""{"ok":true,"code":"ok","paired":false,"background":false,"pending":0}""");
            return 0;
        }
        if (args.Length != 0) return 2;
        var tests = new (string Name, Func<Task> Run)[]
        {
            ("origins", Origins),
            ("wire format", WireFormat),
            ("bilingual messages", Messages),
            ("local opt-in", Registration),
            ("Codex selection", Selection),
            ("Codex permission controls", ScopePermissions),
            ("portable installation", PortableInstallation),
            ("JSON and ZIP file limits", SnapshotFiles),
            ("snapshot consent and limits", SnapshotConsent),
            ("snapshot preview safety", SnapshotSafety),
            ("snapshot cancellation", SnapshotCancellation),
            ("snapshot receipt counts", SnapshotReceipts),
            ("snapshot failure and access refresh", SnapshotFailure),
            ("pair and disconnect", Enrollment),
            ("schedule and retries", Scheduling),
            ("empty plans and idle schedule checks", EmptyPlans),
            ("previous sync after reopening", PreviousSync),
            ("sync progress and manual continuation", Continuation),
            ("background continuation and cancellation", BackgroundContinuation),
            ("device access revoked", Revocation),
            ("permission changes", Permissions),
            ("unconfirmed stop and restart", StopRecovery),
            ("independent stop permissions", StopPermissions),
            ("interrupted stop and competing process", StopInterruption),
            ("stop fixture cleanup preserves failures", StopFixtureCleanup),
            ("stop storage unavailable", StopFailure),
            ("single flight", Serialization),
            ("pause and stop", PauseAndStop),
            ("collector operation deadlines", OperationDeadlines),
            ("child exchange", ProcessExchange),
            ("child cancellation", ProcessCancellation)
        };
        int failed = 0;
        foreach (var test in tests)
        {
            try
            {
                await test.Run().WaitAsync(TimeSpan.FromSeconds(30));
                Console.WriteLine($"PASS {test.Name}");
            }
            catch (Exception error)
            {
                failed++;
                IEnumerable<Exception> causes = error is AggregateException group
                    ? group.Flatten().InnerExceptions : [error];
                foreach (Exception cause in causes)
                {
                    Console.WriteLine($"FAIL {test.Name} ({cause.GetType().Name})");
                    // The code and line distinguish setup, checks and cleanup without exposing paths.
                    var frame = new StackTrace(cause, true).GetFrames().FirstOrDefault(f =>
                        f.GetMethod()?.DeclaringType?.Assembly == typeof(Program).Assembly &&
                        f.GetFileLineNumber() != 0);
                    Console.WriteLine($"0x{cause.HResult:X8} at source line {frame?.GetFileLineNumber()}");
                }
            }
        }
        return failed == 0 ? 0 : 1;
    }

    private static void Check(bool condition)
    {
        if (!condition) throw new InvalidOperationException();
    }

    private static Task Origins()
    {
        Check(Protocol.Origin("https://example.invalid/") == "https://example.invalid");
        Check(Protocol.Origin("HTTPS://EXAMPLE.INVALID:443") == "https://example.invalid");
        Check(Protocol.Origin("https://example.invalid:5000") == "https://example.invalid:5000");
        Check(Protocol.Origin("http://localhost") == "http://localhost");
        Check(Protocol.Origin("http://127.0.0.1:8888/") == "http://127.0.0.1:8888");
        Check(Protocol.Origin("http://[::1]/") == "http://[::1]");
        foreach (string candidate in new[]
        {
            "http://example.invalid", "http://127.1", "http://localhost.example.invalid",
            "https://example.invalid:0", "https://example.invalid/subdir", "https://example.invalid/./",
            "https://example.invalid//", "https://example.invalid#frag", "https://example.invalid?query",
            "https://example.invalid/@somewhere", "https://example.invalid%2f", "file:sample",
            "https://example.invalid\n", "https://name@example.invalid", "javascript:void(0)", ""
        })
            Check(Protocol.Origin(candidate) == null);
        return Task.CompletedTask;
    }

    private static Task OperationDeadlines()
    {
        Check(CollectorProcess.Deadline(Command.Sync()) == TimeSpan.FromMinutes(30));
        Check(CollectorProcess.Deadline(Command.Tick()) == TimeSpan.FromMinutes(30));
        var preview = Command.Preview("scope-1", "collection.json", 0, null);
        var upload = Command.Upload("scope-1", "collection.json", new string('a', 64), 1, [new string('b', 32)], 2);
        Check(CollectorProcess.Deadline(preview) == TimeSpan.FromMinutes(12));
        Check(CollectorProcess.Deadline(upload) == TimeSpan.FromMinutes(12));
        Check(CollectorProcess.Deadline(Command.Status()) == TimeSpan.FromSeconds(90));
        Check(CollectorProcess.Deadline(Command.Refresh()) == TimeSpan.FromSeconds(90));
        return Task.CompletedTask;
    }

    private static Task WireFormat()
    {
        static string Json(Command command) => Encoding.UTF8.GetString(Protocol.Encode(command));
        Check(Json(Command.Status()) == "{\"action\":\"status\"}");
        Check(Json(Command.Pause(true)) == "{\"action\":\"configure\",\"paused\":true}");
        Check(Json(Command.AllowBackground(false)) == "{\"action\":\"configure\",\"background\":false}");
        Check(Json(Command.Unpair()) == "{\"action\":\"unpair\",\"confirm\":true}");
        using var project = JsonDocument.Parse(Protocol.Encode(Command.Bind(Project("scope-1"), "geometry")));
        Check(project.RootElement.GetProperty("personal").GetBoolean());
        Check(project.RootElement.GetProperty("scope_id").GetString() == "scope-1");
        Check(!project.RootElement.TryGetProperty("background", out _));
        Check(!project.RootElement.TryGetProperty("allow_lookup", out _));
        Check(!project.RootElement.TryGetProperty("allow_review", out _));
        Check(Protocol.Decode("""{"ok":false,"code":"offline"}"""u8, 1).Code == "offline");
        Check(!Protocol.Decode("""{"ok":true,"code":"ok"}"""u8, 1).Ok);
        Check(!Protocol.Decode("""{"ok":true,"code":"ok"} {}"""u8, 0).Ok);
        Check(!Protocol.Decode("""{"ok":true,"ok":false,"code":"ok"}"""u8, 0).Ok);
        Check(!Protocol.Decode("""{"ok":true,"code":"ok","pending":-1}"""u8, 0).Ok);
        Check(!Protocol.Decode("""{"ok":true,"code":"ok","in_progress":true,"confirmed_units":-1}"""u8, 0).Ok);
        Check(!Protocol.Decode("""{"ok":true,"code":"ok","in_progress":false,"confirmed_batches":8}"""u8, 0).Ok);
        Check(!Protocol.Decode("""{"ok":true,"code":"ok","paired":false,"in_progress":true}"""u8, 0).Ok);
        Check(!Protocol.Decode("""{"ok":false,"code":"paused","paired":true,"idle":true}"""u8, 0).Ok);
        Check(!Protocol.Decode("""{"ok":true,"code":"ok","paired":false,"idle":true}"""u8, 0).Ok);
        Check(!Protocol.Decode("""{"ok":true,"code":"ok","paired":true,"idle":true,"scopes":[]}"""u8, 0).Ok);
        Check(Protocol.Decode("""{"ok":true,"code":"ok","confirmed_units":0,"confirmed_batches":0}"""u8, 0).Ok);
        Check(!Protocol.Decode("""{"ok":true,"code":"ok","scopes":[null]}"""u8, 0).Ok);
        Check(!Protocol.Decode("""
            {"ok":true,"code":"ok","scopes":[
                {"id":"same","label":"A","kind":"snapshot","enabled":true,"bound":false},
                {"id":"same","label":"B","kind":"codex","enabled":true,"bound":false}]}
            """u8, 0).Ok);
        Check(!Protocol.Decode("""{"ok":true,"code":"ok","last_sync":32503680000}"""u8, 0).Ok);
        Check(!Protocol.Decode(new byte[Protocol.MaxBytes + 1], 0).Ok);
        return Task.CompletedTask;
    }

    private static Task Messages()
    {
        var zh = new Copy(Language.Chinese);
        var en = new Copy(Language.English);
        foreach (string code in new[]
        {
            "offline", "invalid_server", "invalid_pairing", "unauthorized", "unpaired", "already_paired",
            "paused", "background_denied", "scope_denied", "grant_changed", "unsupported", "partial",
            "no_sync_scope", "snapshot_required", "parent_required", "invalid_window",
            "invalid_project", "codex_unavailable", "storage", "busy", "invalid_request", "process",
            "protocol", "timeout", "collector_missing", "browser", "login", "language", "codex_selection",
            "invalid_snapshot", "snapshot_size", "snapshot_changed", "snapshot_selection", "server_update"
        })
        {
            Check(zh.Error(code) != en.Error(code));
            Check(zh.Error(code) != zh.Error("unknown"));
            Check(en.Error(code) != en.Error("unknown"));
        }
        Check(!en.Error("omit-me").Contains("omit-me"));
        Check(!zh.Error("omit-me").Contains("omit-me"));
        return Task.CompletedTask;
    }

    private sealed class LoginEntry : ILoginEntry
    {
        public string? Value { get; set; }
        public int Writes { get; private set; }
        public bool Denied { get; set; }
        public string? Get() => Denied ? throw new UnauthorizedAccessException() : Value;
        public void Set(string command) { Value = command; Writes++; }
        public void Remove() { Value = null; Writes++; }
    }

    private static ScopeInfo Project(string id) => new()
    {
        Id = id,
        Label = "Geometry",
        Kind = "codex",
        Enabled = true,
        Bound = false,
        CanReview = true,
        CanLookup = true
    };

    private static async Task ScopePermissions()
    {
        ScopeInfo project = Project("one");
        using var binding = JsonDocument.Parse(Protocol.Encode(Command.Bind(project, "folder", true)));
        Check(binding.RootElement.GetProperty("allow_review").GetBoolean());
        Check(!binding.RootElement.TryGetProperty("allow_lookup", out _));
        using var disabled = JsonDocument.Parse(Protocol.Encode(Command.Bind(project, "folder", lookup: false)));
        Check(!disabled.RootElement.GetProperty("allow_lookup").GetBoolean());
        var linked = project with { Bound = true };
        var allow = Command.Authorize(linked, Access.Lookup);
        using var grant = JsonDocument.Parse(Protocol.Encode(allow));
        Check(grant.RootElement.GetProperty("personal").GetBoolean() && allow.UsesCodex);
        Check(grant.RootElement.GetProperty("permission").GetString() == "lookup");
        Check(!grant.RootElement.TryGetProperty("directory", out _));
        foreach (var scope in new[]
        {
            project, linked with { CanLookup = false }, linked with { Enabled = false },
            linked with { Kind = "side" }, linked with { Kind = "work" }, linked with { Kind = "chat" }
        })
        {
            bool failed = false;
            try { Command.Authorize(scope, Access.Lookup); }
            catch (InvalidOperationException) { failed = true; }
            Check(failed);
        }
        var current = Protocol.Decode("""
            {"ok":true,"code":"ok","paired":true,"paused":false,"background":false,"scopes":[
              {"id":"one","label":"A","kind":"codex","enabled":true,"bound":true,
              "can_review":true,"can_lookup":true,"allow_review":true,"allow_lookup":true},
              {"id":"two","label":"B","kind":"codex","enabled":true,"bound":true,
              "can_review":true,"can_lookup":true,"allow_review":true,"allow_lookup":true}
            ]}
            """u8, 0);
        var replies = new Queue<Reply>([current, Reply.Failure("busy"), State(false), State(false)]);
        var collector = new Simulated((_, _) => Task.FromResult(replies.Dequeue()));
        using var sync = new SyncCoordinator(collector);
        await sync.RunAsync(Command.Refresh());
        Check(sync.Scopes.All(scope => scope.AllowLookup && scope.AllowReview));
        var stop = Command.Stop(Access.Lookup, "one");
        Check(!stop.UsesCodex && !stop.StopsCollection);
        await sync.RunAsync(stop);
        Check(sync.Issue == "busy" && sync.Scopes[0].AllowLookup);
        await sync.RunAsync(stop);
        Check(!sync.Scopes[0].AllowLookup && sync.Scopes[1].AllowLookup && sync.CanSync);
        var all = Command.Stop(Access.Review);
        Check(Encoding.UTF8.GetString(Protocol.Encode(all)) == """{"action":"stop","permission":"review"}""");
        await sync.RunAsync(all);
        Check(sync.LastStopped == "review" && sync.Scopes.All(scope => !scope.AllowReview));
        Check(sync.Scopes[1].AllowLookup && sync.CanSync && !sync.CanTick);
        Check(collector.Actions.SequenceEqual(["refresh", "stop", "stop", "stop"]));
    }

    private static CodexSelection FixtureSelection()
    {
        string drive = string.Concat('Z', ':', '\\');
        string name = drive + @"Synthetic Tool\codex.EXE";
        return CodexSelection.Decode(Encoding.UTF8.GetBytes(new string('a', 64) + "\n" + name));
    }

    private static async Task Selection()
    {
        var choice = FixtureSelection();
        Check(choice != CodexSelection.Invalid && choice.FileName!.EndsWith("codex.EXE"));
        Check(CodexSelection.Decode(choice.Encode()).FileName == choice.FileName);
        var broken = choice.Encode();
        broken[0] = (byte)'A';
        Check(CodexSelection.Decode(broken) == CodexSelection.Invalid);
        broken[0] = (byte)'a';
        broken[66] = 255;
        Check(CodexSelection.Decode(broken) == CodexSelection.Invalid);
        Check(CodexSelection.Decode([]) == CodexSelection.Invalid);
        Check(!CodexSelection.Eligible("codex.exe"));
        foreach (string suffix in new[] { "codex.bat", "codex.exe:alt", @"sub\..\codex.exe",
            "hidden\u202e\\codex.exe", "codex.exe ", @"a. \codex.exe" })
            Check(!CodexSelection.Eligible(choice.FileName![..3] + suffix));
        var env = new Dictionary<string, string?> { ["PATH"] = "kept" };
        Check(choice.Apply(env) && env["SHIWEN_CODEX_BIN"] == choice.FileName &&
            env["SHIWEN_CODEX_SHA256"] == choice.Digest && env["PATH"] == "kept");
        Check(CodexSelection.Default.Apply(env) && env.Count == 1);
        Check(!CodexSelection.Invalid.Apply(env) && env.Count == 1);
        int loads = 0;
        var runner = new CollectorProcess(TestExecutable, Attach, () =>
        {
            ++loads;
            return loads == 1 ? choice : CodexSelection.Invalid;
        });
        Check((await runner.SendAsync(Command.Sync(), default)).Ok);
        Check((await runner.SendAsync(Command.Tick(), default)).Code == "codex_selection");
        Check((await runner.SendAsync(Command.Stop(Access.Lookup), default)).Ok && loads == 2);
    }

    private static Task Registration()
    {
        var entry = new LoginEntry();
        var registration = new LoginRegistration(entry, "Sample App.exe");
        Check(registration.Read() == LoginState.Off && entry.Writes == 0);
        Check(registration.Apply(true) && entry.Value == "\"Sample App.exe\" --at-login");
        Check(registration.Apply(true) && entry.Writes == 1);
        Check(registration.Apply(false) && entry.Value == null);
        entry.Value = "other installation";
        Check(!registration.Apply(true) && !registration.Apply(false) && entry.Writes == 2);
        entry.Denied = true;
        Check(registration.Read() == LoginState.Unavailable && !registration.Apply(true));
        return Task.CompletedTask;
    }

    private sealed class Simulated(Func<Command, CancellationToken, Task<Reply>> respond) : ICollector
    {
        internal List<string> Actions { get; } = [];
        internal int Count;
        internal int Peak;

        public async Task<Reply> SendAsync(Command command, CancellationToken token)
        {
            Actions.Add(command.Action);
            Peak = Math.Max(Peak, Interlocked.Increment(ref Count));
            try { return await respond(command, token); }
            finally { Interlocked.Decrement(ref Count); }
        }
    }

    private static Reply State(bool background = true, bool paused = false, int next = 120) => new()
    {
        Ok = true,
        Code = "ok",
        Paired = true,
        Paused = paused,
        Background = background,
        NextCheck = next,
        LastSync = 100,
        Pending = 2,
        Connected = true
    };

    private static async Task Enrollment()
    {
        var collector = new Simulated((command, _) => Task.FromResult(command.Action switch
        {
            "pair" => State(false),
            "refresh" => Protocol.Decode("""
                {"ok":true,"code":"ok","scopes":[
                  {"id":"one","label":"几何","kind":"codex","enabled":true,"bound":false},
                  {"id":"two","label":"Notes","kind":"chat","enabled":true,"bound":false}
                ]}
                """u8, 0),
            _ => new Reply { Ok = true, Code = "ok", Paired = false }
        }));
        using var sync = new SyncCoordinator(collector);
        Check(!sync.CanSync && !sync.CanTick);
        Check(!(await sync.RunAsync(Command.Tick())).Ok && collector.Actions.Count == 0);
        await sync.RunAsync(Command.Pair("https://example.invalid", "example"));
        Check(collector.Actions.SequenceEqual(["pair", "refresh"]));
        Check(sync.CanSync && !sync.CanTick && sync.Scopes.Count == 2);
        Check(sync.Scopes[0].CanBind && !sync.Scopes[1].CanBind);
        Check(!(await sync.RunAsync(Command.Tick())).Ok && collector.Actions.Count == 2);
        await sync.RunAsync(Command.Unpair());
        Check(!sync.Paired && !sync.CanSync && sync.Pending == 0 && sync.LastSync == null);
        Check(sync.Scopes.Count == 0 && sync.Connected == null);
    }

    private static async Task Scheduling()
    {
        var replies = new Queue<Reply>(
        [
            State(), State(next: 10), State(),
            Reply.Failure("offline"), Reply.Failure("offline"), Reply.Failure("offline"),
            State(next: 2000), State(paused: true), State()
        ]);
        using var sync = new SyncCoordinator(new Simulated((_, _) => Task.FromResult(replies.Dequeue())));
        var clock = new TickSchedule();
        var now = DateTimeOffset.UnixEpoch;
        async Task<int?> Invoke(Command command, int elapsed = 0)
        {
            bool before = sync.CanTick;
            now = now.AddSeconds(elapsed);
            Reply result = await sync.RunAsync(command);
            return clock.After(command, result, sync, before, now);
        }

        Check(await Invoke(Command.Status()) == 100);
        Check(await Invoke(Command.Tick()) == 30_000);
        Check(await Invoke(Command.Open(), 12) == 18_000);
        Check(await Invoke(Command.Tick()) == 600_000);
        Check(sync.Paired && sync.Pending == 2 && sync.LastSync == 100 && sync.Issue == "offline");
        Check(await Invoke(Command.Tick()) == 1_200_000);
        Check(await Invoke(Command.Tick()) == 1_800_000);
        Check(await Invoke(Command.Tick()) == 1_800_000 && sync.Issue == null);
        Check(await Invoke(Command.Pause(true)) == null);
        Check(await Invoke(Command.Pause(false)) == 100);
    }

    private static async Task EmptyPlans()
    {
        var idle = Protocol.Decode("""
            {"ok":true,"code":"ok","paired":true,"connected":true,"paused":false,
             "background":true,"last_sync":125,"next_check":78,"idle":true}
            """u8, 0);
        var en = new Copy(Language.English);
        var zh = new Copy(Language.Chinese);
        foreach (string code in new[] { "no_sync_scope", "snapshot_required", "parent_required", "invalid_window" })
        {
            var replies = new Queue<Reply>([
                new Reply { Ok = true, Code = "ok", Paired = true, Paused = false, Background = true,
                    LastSync = 100, Scopes = [Project("earlier")] },
                new Reply { Ok = false, Code = code, Paired = true, Paused = false, Background = true,
                    Connected = true, LastSync = 100 }, idle, idle, State()
            ]);
            using var sync = new SyncCoordinator(new Simulated((_, _) => Task.FromResult(replies.Dequeue())));
            await sync.RunAsync(Command.Refresh());
            Check(sync.CanTick && sync.Scopes.Count == 1);
            Check(!(await sync.RunAsync(Command.Sync())).Ok && sync.Issue == code);
            if (code == "no_sync_scope") Check(sync.Scopes.Count == 0 && sync.SourcesLoaded);
            string warning = en.Activity(sync);
            Check(warning != zh.Activity(sync) && warning != "Check sync settings");
            var tick = Command.Tick();
            Reply result = await sync.RunAsync(tick);
            Check(result.Ok && result.Idle == true && sync.Connected == true);
            Check(sync.Issue == code && en.Activity(sync) == warning && sync.LastSync == 100);
            Check(new TickSchedule().After(tick, result, sync, true, DateTimeOffset.UnixEpoch) == 78_000);
            Check((await sync.RunAsync(Command.Sync())).Code == "protocol" && sync.LastSync == 100);
            Check((await sync.RunAsync(Command.Sync())).Ok && sync.Issue == null);
        }
        using var blank = new SyncCoordinator(new Simulated((cmd, _) => Task.FromResult(
            cmd.Action == "tick" ? idle : new Reply
            {
                Ok = true, Code = "ok", Paired = true, Paused = false, Background = true
            })));
        await blank.RunAsync(Command.Status());
        Check((await blank.RunAsync(Command.Tick())).Ok && blank.LastSync == null);
    }

    private static async Task PreviousSync()
    {
        var en = new Copy(Language.English);
        var zh = new Copy(Language.Chinese);
        var status = Protocol.Decode("""
            {"ok":true,"code":"ok","paired":true,"paused":true,"background":true,
             "last_sync":124,"last_sync_issue":"snapshot_required"}
            """u8, 0);
        var replies = new Queue<Reply>([status, State(), State(),
            new Reply { Ok = true, Code = "ok", Paired = true, Idle = true }, State()]);
        using var sync = new SyncCoordinator(new Simulated((_, _) => Task.FromResult(replies.Dequeue())));
        Check((await sync.RunAsync(Command.Status())).Ok && sync.Paused && sync.Issue == null);
        Check(sync.LastSyncIssue == "snapshot_required" && sync.LastSync == 124);
        Check(en.Warning(sync).StartsWith("Previous sync") && zh.Warning(sync).StartsWith("上次同步问题"));
        Check(en.Details(sync).Contains("excludes Chat, Work") && zh.Details(sync).Contains("不含普通 Chat"));
        Check((await sync.RunAsync(Command.Pause(false))).Ok);
        Check((await sync.RunAsync(Command.Refresh())).Ok);
        Check((await sync.RunAsync(Command.Tick())).Idle == true && sync.LastSyncIssue == "snapshot_required");
        Check((await sync.RunAsync(Command.Sync())).Ok && sync.LastSyncIssue == null && zh.Warning(sync) == "");

        foreach (string value in new[] { "unauthorized", "unknown", "unexpected details" })
        {
            using var other = new SyncCoordinator(new Simulated((_, _) => Task.FromResult(
                new Reply { Ok = true, Paired = true, Code = "ok", LastSyncIssue = value })));
            Check((await other.RunAsync(Command.Status())).Ok && other.LastSyncIssue == null);
            Check(en.Warning(other) == "");
        }
    }

    private static async Task Continuation()
    {
        var unfinished = Protocol.Decode("""
            {"ok":true,"code":"ok","paired":true,"paused":false,"connected":true,
             "background":false,"pending":0,"last_sync":101,"next_check":30,
             "in_progress":true,"confirmed_units":17,"confirmed_batches":4}
            """u8, 0);
        var replies = new Queue<Reply>([
            State(false), unfinished, Reply.Failure("process"),
            new Reply { Ok = true, Code = "ok", Paired = true, Paused = false,
                Background = false, LastSync = 113, InProgress = false }
        ]);
        var collector = new Simulated((_, _) => Task.FromResult(replies.Dequeue()));
        using var sync = new SyncCoordinator(collector);
        var zh = new Copy(Language.Chinese);
        var en = new Copy(Language.English);
        await sync.RunAsync(Command.Status());
        var request = Command.Sync();
        Reply reply = await sync.RunAsync(request);
        Check(reply.Ok && sync.InProgress && sync.Pending == 0 && sync.LastSync == 100);
        Check(sync.NextCheck == 30 && !sync.CanTick && sync.CanSync);
        Check(new TickSchedule().After(request, reply, sync, false, DateTimeOffset.UnixEpoch) == null);
        Check(zh.Activity(sync) == "同步尚未完成" && en.Activity(sync) == "Sync unfinished");
        Check(zh.Sync(sync).Contains("继续同步") && en.Sync(sync).Replace("&", "") == "Continue sync");
        Check(zh.Details(sync).Contains("17 个主会话") && zh.Details(sync).Contains("4 批"));
        Check(en.Details(sync).Contains("Background sync is off") && zh.Details(sync).Contains("本机未开启"));
        Check((await sync.RunAsync(Command.Tick())).Code == "background_denied");
        await sync.RunAsync(Command.Sync());
        Check(sync.InProgress && sync.ConfirmedUnits == 17 && sync.ConfirmedBatches == 4);
        Check((await sync.RunAsync(Command.Sync())).Ok);
        Check(!sync.InProgress && sync.ConfirmedUnits == 0 && sync.ConfirmedBatches == 0);
        Check(sync.LastSync == 113 && !zh.Details(sync).Contains("主会话") && zh.Sync(sync).Contains("立即同步"));
        Check(collector.Actions.SequenceEqual(["status", "sync", "sync", "sync"]));
    }

    private static async Task BackgroundContinuation()
    {
        static Reply Progress(int units, int batches, bool paused = false) => new()
        {
            Ok = true,
            Code = "ok",
            Paired = true,
            Paused = paused,
            Background = true,
            InProgress = true,
            ConfirmedUnits = units,
            ConfirmedBatches = batches,
            NextCheck = 30
        };
        var replies = new Queue<Reply>([
            Protocol.Decode("""
                {"ok":true,"code":"ok","paired":true,"paused":false,"background":true,
                 "in_progress":true,"confirmed_units":0,"confirmed_batches":1,"next_check":30}
                """u8, 0),
            Progress(5, 2), Progress(5, 2, true), Progress(5, 2),
            new Reply { Ok = false, Code = "unauthorized", Paired = true, Background = false,
                Paused = false, Pending = 0 }
        ]);
        using var sync = new SyncCoordinator(new Simulated((_, _) => Task.FromResult(replies.Dequeue())));
        await sync.RunAsync(Command.Status());
        Check(sync.CanTick && sync.InProgress && sync.ConfirmedUnits == 0 && sync.LastSync == null);
        Check(sync.ConfirmedBatches == 1 && new Copy(Language.English).Activity(sync) == "Sync unfinished");
        Check(new Copy(Language.Chinese).Details(sync).Contains("首个主会话尚未核对完，已确认 1 批"));
        Check(new Copy(Language.English).Details(sync).Contains("First thread still incomplete"));
        var tick = Command.Tick();
        var clock = new TickSchedule();
        var now = DateTimeOffset.UnixEpoch;
        Reply progress = await sync.RunAsync(tick);
        Check(clock.After(tick, progress, sync, true, now) == 30_000);
        Check(sync.ConfirmedUnits == 5 && sync.ConfirmedBatches == 2 && sync.LastSync == null);
        Check(new Copy(Language.Chinese).Details(sync).Contains("自动继续"));
        await sync.RunAsync(Command.Pause(true));
        Check(!sync.CanTick && sync.InProgress && sync.ConfirmedUnits == 5);
        Check(new Copy(Language.English).Details(sync).Contains("Resume sync"));
        await sync.RunAsync(Command.Pause(false));
        Check(sync.CanTick && sync.InProgress);
        Reply denied = await sync.RunAsync(tick);
        Check(!sync.CanTick && !sync.InProgress && sync.ConfirmedBatches == 0);
        Check(clock.After(tick, denied, sync, true, now) == null);
    }

    private static async Task Revocation()
    {
        var replies = new Queue<Reply>(
        [
            new Reply { Ok = true, Code = "ok", Paired = true, Background = true, Paused = false,
                Scopes = [Project("fixture")] },
            new Reply { Ok = false, Code = "unauthorized", Paired = true, Background = false,
                Paused = false, Pending = 0 },
            new Reply { Ok = true, Code = "ok", Paired = false }
        ]);
        var collector = new Simulated((_, _) => Task.FromResult(replies.Dequeue()));
        using var sync = new SyncCoordinator(collector);
        var en = new Copy(Language.English);
        var zh = new Copy(Language.Chinese);
        await sync.RunAsync(Command.Refresh());
        Check(sync.CanTick && sync.SourcesLoaded && sync.Scopes.Count == 1);
        Check(en.Error("unauthorized", sync) == en.Error("unauthorized"));
        var tick = Command.Tick();
        Reply denied = await sync.RunAsync(tick);
        Check(denied.Code == "unauthorized" && sync.Paired && !sync.CanTick && !sync.Background);
        Check(!sync.SourcesLoaded && sync.Scopes.Count == 0 && sync.Pending == 0);
        Check(new TickSchedule().After(tick, denied, sync, true, DateTimeOffset.UnixEpoch) == null);
        Check(en.Activity(sync) == "Device access denied" && zh.Activity(sync) == "设备授权被拒");
        Check(en.Error(denied.Code, sync).Contains("Disconnect"));
        Check(zh.SnapshotError(denied.Code, sync).Contains("解除配对"));
        Check((await sync.RunAsync(Command.Tick())).Code == "background_denied");
        Check((await sync.RunAsync(Command.Unpair())).Ok && !sync.Paired);
        Check(collector.Actions.SequenceEqual(["refresh", "tick", "unpair"]));
    }

    private static async Task Permissions()
    {
        using var incomplete = new SyncCoordinator(new Simulated((_, _) => Task.FromResult(
            new Reply { Ok = false, Code = "storage", Paired = true, Background = true })));
        await incomplete.RunAsync(Command.Status());
        Check(!incomplete.CanTick && !incomplete.CanSync);

        var collector = new Simulated((command, _) => Task.FromResult(command.Action switch
        {
            "configure" when command.Paused == true => Reply.Failure("storage"),
            "configure" when command.Background == false => State(false),
            _ => State()
        }));
        using var sync = new SyncCoordinator(collector);
        await sync.RunAsync(Command.Status());
        Check(sync.CanTick);
        await sync.RunAsync(Command.Pause(true));
        Check(!sync.CanTick && !sync.CanSync && sync.Issue == "storage");
        await sync.RunAsync(Command.Pause(false));
        Check(sync.CanTick);
        await sync.RunAsync(Command.AllowBackground(false));
        Check(!sync.CanTick && sync.CanSync);
        Check(!(await sync.RunAsync(Command.Tick())).Ok);
        Check(collector.Actions.Count == 4);
    }

    private static async Task Serialization()
    {
        var collector = new Simulated(async (_, token) =>
        {
            await Task.Delay(5, token);
            return State();
        });
        using var sync = new SyncCoordinator(collector);
        await sync.RunAsync(Command.Status());
        await Task.WhenAll(sync.RunAsync(Command.Tick()), sync.RunAsync(Command.Refresh()),
            sync.RunAsync(Command.Bind(Project("one"), "geometry")));
        Check(collector.Peak == 1 && collector.Actions.Count == 4);
    }

    private static async Task PauseAndStop()
    {
        var collector = new Simulated(async (command, token) =>
        {
            if (command.Collects) await Task.Delay(Timeout.Infinite, token);
            return State(paused: command.Paused == true);
        });
        using var sync = new SyncCoordinator(collector);
        await sync.RunAsync(Command.Status());
        var running = sync.RunAsync(Command.Tick());
        Check(sync.Busy);
        var queued = sync.RunAsync(Command.Sync());
        await sync.RunAsync(Command.Pause(true));
        Check((await running).Code == "cancelled" && (await queued).Code == "paused");
        Check(!sync.CanTick && collector.Actions.SequenceEqual(["status", "tick", "configure"]));
        await sync.RunAsync(Command.Pause(false));
        var manual = sync.RunAsync(Command.Sync());
        sync.Dispose();
        Check((await manual).Code == "cancelled" && collector.Count == 0);
        Check((await sync.RunAsync(Command.Status())).Code == "cancelled");
    }

    private sealed class TestAttachment : IDisposable
    {
        public void Dispose() { }
    }

    private static IDisposable Attach(Process process) =>
        OperatingSystem.IsWindows() ? WindowsJob.Attach(process) : new TestAttachment();

    private static async Task ProcessExchange()
    {
        var runner = new CollectorProcess(TestExecutable, Attach);
        Reply reply = await runner.SendAsync(Command.Pair("https://example.invalid", "模拟配对"), default);
        Check(reply.Ok && reply.Paired == true);
        Check((await runner.SendAsync(Command.Open(), default)).Code == "offline");
        Check((await runner.SendAsync(Command.Refresh(), default)).Code == "protocol");
        Check((await runner.SendAsync(Command.Status(), default)).Code == "process");
        var absent = new CollectorProcess("not-an-absolute-executable", Attach);
        Check((await absent.SendAsync(Command.Status(), default)).Code == "collector_missing");
    }

    private static async Task PortableInstallation()
    {
        DirectoryInfo folder = Directory.CreateTempSubdirectory("shiwen-test-");
        try
        {
            string tray = Path.Combine(folder.FullName, "Shiwen.Tray.exe");
            string collector = Path.Combine(folder.CreateSubdirectory("collector").FullName, "shiwen-client.exe");
            string manifest = Path.Combine(folder.FullName, "SHA256SUMS");
            File.WriteAllBytes(tray, [1, 2, 3]);
            File.WriteAllBytes(collector, [4, 5, 6]);
            static string Hash(string path) => Convert.ToHexStringLower(SHA256.HashData(File.ReadAllBytes(path)));
            string entries = $"{Hash(tray)}  Shiwen.Tray.exe\n{Hash(collector)}  collector/shiwen-client.exe\n";
            File.WriteAllText(manifest, entries);
            Check(InstallationCheck.VerifyManifest(folder.FullName));
            File.WriteAllText(manifest, entries + $"{Hash(tray)}  ../outside\n");
            Check(!InstallationCheck.VerifyManifest(folder.FullName));
            File.WriteAllText(manifest, entries + entries);
            Check(!InstallationCheck.VerifyManifest(folder.FullName));
            File.WriteAllText(manifest, entries);
            File.AppendAllText(collector, "changed");
            Check(!InstallationCheck.VerifyManifest(folder.FullName));
            Check(await InstallationCheck.ProbeAsync(TestExecutable, Attach));
        }
        finally
        {
            folder.Delete(recursive: true);
        }
    }

    private static async Task ProcessCancellation()
    {
        using var stop = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        using var done = new ManualResetEventSlim();
        var runner = new CollectorProcess(TestExecutable, process =>
        {
            process.EnableRaisingEvents = true;
            process.Exited += (_, _) => done.Set();
            return Attach(process);
        });
        var running = runner.SendAsync(Command.Tick(), stop.Token);
        await Task.Delay(200);
        stop.Cancel();
        try
        {
            await running;
            throw new InvalidOperationException();
        }
        catch (OperationCanceledException) { }
        Check(done.Wait(TimeSpan.FromSeconds(3)));
    }

    // The child is this synthetic fixture. It never starts Shiwen, a browser or a local service.
    private static async Task<int> StubAsync()
    {
        using var input = new MemoryStream();
        await Console.OpenStandardInput().CopyToAsync(input);
        byte[] bytes = input.ToArray();
        if (bytes.Length < 2 || bytes[0] != '{' || bytes[^1] != '\n') return 2;
        using JsonDocument body = JsonDocument.Parse(bytes);
        var json = body.RootElement;
        switch (json.GetProperty("action").GetString())
        {
            case "sync":
            case "stop":
                var selection = json.GetProperty("action").GetString() == "sync"
                    ? FixtureSelection() : CodexSelection.Default;
                if (Environment.GetEnvironmentVariable("SHIWEN_CODEX_BIN") != selection.FileName ||
                    Environment.GetEnvironmentVariable("SHIWEN_CODEX_SHA256") != selection.Digest) return 2;
                Console.WriteLine("""{"ok":true,"code":"ok"}""");
                return 0;
            case "pair":
                if (json.GetProperty("code").GetString() != "模拟配对") return 2;
                Console.Error.Write(new string('x', 200_000));
                Console.WriteLine("""{"ok":true,"code":"ok","paired":true}""");
                return 0;
            case "open":
                Console.WriteLine("""{"ok":false,"code":"offline"}""");
                return 1;
            case "refresh":
                Console.Write(new string('x', Protocol.MaxBytes + 1));
                return 0;
            case "tick":
                await Task.Delay(20_000);
                return 0;
            default:
                Console.WriteLine("""{"ok":true,"code":"ok"}""");
                return 1;
        }
    }
}
