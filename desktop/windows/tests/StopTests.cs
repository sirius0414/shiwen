using System.Diagnostics;
using System.Text;

namespace Shiwen.Tray;

internal static partial class Program
{
    private sealed class StopMemory : ISyncStops
    {
        public SyncStop Pending { get; set; }
        public bool Denied { get; set; }
        public void Save(SyncStop value)
        {
            if (Denied) throw new UnauthorizedAccessException();
            Pending = value;
        }
    }

    private static async Task StopRecovery()
    {
        var collector = new Simulated((command, _) => Task.FromResult(command.Action switch
        {
            "configure" when command.Paused == true => Reply.Failure("storage"),
            _ => State(command.Background ?? true)
        }));
        var root = Directory.CreateTempSubdirectory("shiwen-control-");
        try
        {
            using (var store = new SyncStops(root.FullName))
            using (var sync = new SyncCoordinator(collector, store))
            {
                await sync.RunAsync(Command.Status());
                Check(sync.CanTick);
                await sync.RunAsync(Command.Pause(true));
                Check(!sync.CanTick && store.Pending == SyncStop.Pause);
                await sync.RunAsync(Command.AllowBackground(false));
                await sync.RunAsync(Command.AllowBackground(true));
                Check(!sync.CanTick && !sync.CanSync && store.Pending == SyncStop.Pause);
            }
            using var reopened = new SyncStops(root.FullName);
            using var current = new SyncCoordinator(collector, reopened);
            await current.RunAsync(Command.Status());
            Check(!current.CanSync && !current.CanTick && current.PendingStop == SyncStop.Pause);
            Check((await current.RunAsync(Command.Tick())).Code == "paused");
            Check(new Copy(Language.Chinese).StopNotice(current).Contains("中断"));
            Check(new Copy(Language.English).StopNotice(current).Contains("interrupted"));
            await current.RunAsync(Command.Pause(false));
            Check(current.CanTick && reopened.Pending == SyncStop.None);
        }
        finally { root.Delete(recursive: true); }
    }

    private static async Task StopPermissions()
    {
        var store = new StopMemory();
        var collector = new Simulated((command, _) => Task.FromResult(command.Action switch
        {
            "configure" when command.Background == false && command.Paused == null => Reply.Failure("timeout"),
            "unpair" => Reply.Failure("process"),
            _ => State(command.Background ?? true, command.Paused ?? false)
        }));
        using (var sync = new SyncCoordinator(collector, store))
        {
            await sync.RunAsync(Command.Status());
            await sync.RunAsync(Command.AllowBackground(false));
            await sync.RunAsync(Command.Pause(true));
            await sync.RunAsync(Command.Pause(false));
            Check(sync.CanSync && !sync.CanTick && store.Pending == SyncStop.Background);
        }
        using var next = new SyncCoordinator(collector, store);
        await next.RunAsync(Command.Status());
        Check(!next.CanTick && next.CanSync && !next.Background);
        await next.RunAsync(Command.AllowBackground(true));
        Check(next.CanTick && store.Pending == SyncStop.None);
        await next.RunAsync(Command.Unpair());
        Check(!next.CanSync && !next.CanTick && store.Pending == SyncStop.Both);
        Command retry = Command.RetryStop(next.PendingStop);
        Check(Encoding.UTF8.GetString(Protocol.Encode(retry)) ==
            """{"action":"configure","paused":true,"background":false}""");
        Check((await next.RunAsync(retry)).Ok);
        Check(next.Paired && next.Paused && !next.Background && store.Pending == SyncStop.None);

        var release = new TaskCompletionSource<Reply>(TaskCreationOptions.RunContinuationsAsynchronously);
        var delayed = new Simulated((request, _) => request.Paused == false
            ? release.Task : Task.FromResult(request.Paused == true ? Reply.Failure("timeout") : State()));
        using var queued = new SyncCoordinator(delayed, store);
        await queued.RunAsync(Command.Status());
        var resume = queued.RunAsync(Command.Pause(false));
        var stop = queued.RunAsync(Command.Pause(true));
        Check(store.Pending == SyncStop.Pause);
        release.SetResult(State());
        await Task.WhenAll(resume, stop);
        Check(store.Pending == SyncStop.Pause && !queued.CanTick);
    }

    private static async Task<int> PendingChild()
    {
        string? root = Environment.GetEnvironmentVariable("SHIWEN_STOP_FIXTURE");
        if (root == null || !Path.GetFileName(root).StartsWith("shiwen-stop-", StringComparison.Ordinal) ||
            !Directory.Exists(root) || Directory.EnumerateFileSystemEntries(root).Any()) return 2;
        using var stops = new SyncStops(root);
        var collector = new Simulated(async (command, token) =>
        {
            if (command.Action == "configure")
            {
                Console.WriteLine("awaiting-confirmation");
                await Task.Delay(Timeout.Infinite, token);
            }
            return State();
        });
        using var sync = new SyncCoordinator(collector, stops);
        await sync.RunAsync(Command.Status());
        await sync.RunAsync(Command.RetryStop(SyncStop.Both));
        return 3;
    }

    private static async Task StopInterruption()
    {
        var root = Directory.CreateTempSubdirectory("shiwen-stop-");
        try
        {
            var start = new ProcessStartInfo(TestExecutable)
            {
                UseShellExecute = false,
                RedirectStandardOutput = true,
                // The child must not hold its disposable state directory as its Windows cwd.
                WorkingDirectory = AppContext.BaseDirectory
            };
            start.ArgumentList.Add("--pending-fixture");
            start.Environment["SHIWEN_STOP_FIXTURE"] = root.FullName;
            using (var child = Process.Start(start) ?? throw new InvalidOperationException())
            using (var output = child.StandardOutput)
            {
                try
                {
                    Check(await output.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(10))
                        == "awaiting-confirmation");
                    string control = Path.Combine(root.FullName, "Shiwen", "Tray");
                    Check(File.Exists(Path.Combine(control, "pause.pending")));
                    Check(File.Exists(Path.Combine(control, "background.pending")));
                    try
                    {
                        using var other = new SyncStops(root.FullName);
                        throw new InvalidOperationException();
                    }
                    catch (IOException error) when (!OperatingSystem.IsWindows() ||
                        error.HResult == unchecked((int)0x80070020)) { } // ERROR_SHARING_VIOLATION
                    Check(!child.HasExited);
                }
                finally
                {
                    if (!child.HasExited) child.Kill();
                    await child.WaitForExitAsync();
                }
            }
            using var reopened = new SyncStops(root.FullName);
            var collector = new Simulated((_, _) => Task.FromResult(State()));
            using var sync = new SyncCoordinator(collector, reopened);
            await sync.RunAsync(Command.Status());
            Check(!sync.CanTick && !sync.CanSync && reopened.Pending == SyncStop.Both);
            await sync.RunAsync(Command.Pause(false));
            Check(!sync.CanTick && sync.CanSync && reopened.Pending == SyncStop.Background);
            await sync.RunAsync(Command.AllowBackground(true));
            Check(sync.CanTick && reopened.Pending == SyncStop.None);
        }
        finally { root.Delete(recursive: true); }
    }

    private static async Task StopFailure()
    {
        var store = new StopMemory { Denied = true };
        bool fail = true;
        var collector = new Simulated((command, _) => Task.FromResult(command.Action == "configure" && fail
            ? Reply.Failure("storage") : State(command.Background ?? true, command.Paused ?? false)));
        using var sync = new SyncCoordinator(collector, store);
        await sync.RunAsync(Command.Status());
        await sync.RunAsync(Command.Pause(true));
        Check(!sync.CanTick && !sync.CanSync && sync.StopSaveFailed);
        Check(new Copy(Language.Chinese).StopNotice(sync).Contains("重启"));
        Check(new Copy(Language.English).StopNotice(sync).Contains("restart"));
        store.Denied = false;
        await sync.RunAsync(Command.RetryStop(sync.PendingStop));
        Check(!sync.StopSaveFailed && store.Pending == SyncStop.Pause);
        fail = false;
        store.Denied = true;
        await sync.RunAsync(Command.Pause(false));
        Check(sync.StopSaveFailed && !sync.CanSync && store.Pending == SyncStop.Pause);
        store.Denied = false;
        await sync.RunAsync(Command.RetryStop(sync.PendingStop));
        Check(sync.Paused && !sync.StopSaveFailed && store.Pending == SyncStop.None);
        var root = Directory.CreateTempSubdirectory("shiwen-stop-invalid-");
        try
        {
            using (var initial = new SyncStops(root.FullName)) initial.Save(SyncStop.Pause);
            string marker = Path.Combine(root.FullName, "Shiwen", "Tray", "pause.pending");
            File.WriteAllText(marker, "unexpected");
            try
            {
                using var refused = new SyncStops(root.FullName);
                throw new InvalidOperationException();
            }
            catch (IOException) { }
            Check(File.ReadAllText(marker) == "unexpected");
        }
        finally { root.Delete(recursive: true); }
    }
}
