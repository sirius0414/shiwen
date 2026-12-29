using System.Text;
using System.Text.Json;

namespace Shiwen.Tray;

internal static partial class Program
{
    private static string SyntheticFile => Path.Combine(Path.GetTempPath(), "synthetic.json");

    private static string PageBody(int offset = 0, int total = 101, long revision = 9,
        int skipped = 2, char token = 'a', bool repeat = false, int redacted = 1)
    {
        return JsonSerializer.Serialize(new
        {
            ok = true,
            code = "ok",
            confirmation = new string(token, 64),
            revision,
            skipped,
            offset,
            total,
            items = Enumerable.Range(offset, Math.Min(20, total - offset)).Select(n => new
            {
                id = (repeat ? 0 : n).ToString("x32"),
                title = "测试 · Synthetic " + n,
                excerpt = "Synthetic\u202e text",
                count = 2,
                first_at = 10,
                last_at = 11,
                undated = 0,
                redacted,
                partial = false,
                archived = true
            })
        });
    }

    private static Reply Page(string json) => Protocol.Decode(Encoding.UTF8.GetBytes(json), 0);

    private static void MustReject(Func<Command> create)
    {
        bool rejected = false;
        try { create(); }
        catch (InvalidOperationException) { rejected = true; }
        Check(rejected);
    }

    private static SnapshotSelection SelectionFixture() =>
        new(Project("fixture") with { Kind = "snapshot" }, SyntheticFile);

    private static Task SnapshotFiles()
    {
        const long json = 128L * 1024 * 1024;
        const long zip = 2L * 1024 * 1024 * 1024;
        Check(SnapshotSelection.FileIssue("sample.json", json) == null);
        Check(SnapshotSelection.FileIssue("sample.JSON", json + 1) == "snapshot_size");
        Check(SnapshotSelection.FileIssue("sample.ZiP", zip) == null);
        Check(SnapshotSelection.FileIssue("sample.zip", zip + 1) == "snapshot_size");
        Check(SnapshotSelection.FileIssue("sample.zip", 0) == "invalid_snapshot");
        foreach (string file in new[] { "file", "data.zip.lnk", "data.json.txt", "archive.zip ", "data.gz" })
            Check(SnapshotSelection.FileIssue(file, 1) == "invalid_snapshot");

        // A path can only be sent as a preview until a verified selection is available.
        string path = Path.Combine(Path.GetTempPath(), "光学 # sample.ZIP");
        using var choice = new SnapshotSelection(Project("fixture") with { Kind = "snapshot" }, path);
        MustReject(choice.ConfirmUpload);
        var preview = choice.Preview(0);
        Check(preview.Personal == true && preview.File == path && preview.ThreadIds == null);
        Check(choice.AcceptPage(Page(PageBody(total: 2)), 0));
        MustReject(choice.ConfirmUpload);
        Check(choice.Toggle(1, true));
        var upload = choice.ConfirmUpload();
        Check(upload.Personal == true && upload.CurrentBranch == true && upload.File == path);
        Check(upload.ThreadIds is { Length: 1 } && upload.ThreadIds[0] == 1.ToString("x32"));
        MustReject(choice.ConfirmUpload);
        return Task.CompletedTask;
    }

    private static Task SnapshotConsent()
    {
        using var selections = SelectionFixture();
        MustReject(selections.ConfirmUpload);
        MustReject(() => selections.Preview(20));
        using var preview = JsonDocument.Parse(Protocol.Encode(selections.Preview(0)));
        var first = preview.RootElement;
        Check(first.GetProperty("action").GetString() == "preview" && first.GetProperty("personal").GetBoolean());
        Check(first.GetProperty("file").GetString() == SyntheticFile && first.GetProperty("offset").GetInt32() == 0);
        Check(!first.TryGetProperty("thread_ids", out _) && !first.TryGetProperty("confirmation", out _));
        for (int i = 0; i <= 100; i += 20)
        {
            if (i > 0)
            {
                Command next = selections.Preview(i);
                Check(next.Confirmation == new string('a', 64) && next.Offset == i);
            }
            Check(selections.AcceptPage(Page(PageBody(i)), i));
            if (i == 0) MustReject(selections.ConfirmUpload);
            if (i == 100) break;
            for (int j = 0; j < 20; ++j)
            {
                Check(!selections.Selected(j) && selections.Toggle(j, true));
                Check(selections.Selected(j));
            }
        }
        Check(!selections.HasNext && !selections.Toggle(0, true));
        Check(selections.Count == 100 && selections.Messages == 200);
        Check(selections.Preview(80).Offset == 80 && selections.AcceptPage(Page(PageBody(80)), 80));
        Check(selections.Selected(1) && selections.Toggle(1, false));
        Check(selections.Count == 99 && selections.Messages == 198);
        var command = selections.ConfirmUpload();
        Check(command.ExpectedMessages == 198);
        using var send = JsonDocument.Parse(Protocol.Encode(command));
        var payload = send.RootElement;
        Check(!payload.TryGetProperty("expected_messages", out _));
        Check(payload.GetProperty("personal").GetBoolean() && payload.GetProperty("current_branch").GetBoolean());
        Check(payload.GetProperty("revision").GetInt64() == 9 && payload.GetProperty("action").GetString() == "snapshot");
        Check(payload.GetProperty("thread_ids").GetArrayLength() == 99 && !payload.TryGetProperty("offset", out _));
        Check(!payload.ToString().Contains("Synthetic ") && selections.Items.Length == 0);
        MustReject(selections.ConfirmUpload);
        MustReject(() => selections.Preview(0));
        return Task.CompletedTask;
    }

    private static Task SnapshotSafety()
    {
        foreach (string body in new[]
        {
            PageBody(20, revision: 10), PageBody(20, skipped: 3), PageBody(20, token: 'b'),
            PageBody(20, total: 120), PageBody(20, repeat: true), PageBody(20, redacted: 3)
        })
        {
            using var selections = SelectionFixture();
            Check(selections.AcceptPage(Page(PageBody()), 0));
            Check(!selections.Items[0].Summary(new Copy(Language.English)).Contains('\u202e'));
            Check(selections.Toggle(0, true));
            Check(!selections.AcceptPage(Page(body), 20) && selections.Count == 0);
            MustReject(selections.ConfirmUpload);
        }
        using var empty = SelectionFixture();
        Check(empty.AcceptPage(Page(PageBody(total: 0)), 0) && !empty.Toggle(0, true));
        MustReject(empty.ConfirmUpload);
        bool rejected = false;
        try { using var invalid = new SnapshotSelection(Project("codex"), SyntheticFile); }
        catch (ArgumentException) { rejected = true; }
        Check(rejected);
        return Task.CompletedTask;
    }

    private static async Task SnapshotCancellation()
    {
        var scope = Project("fixture") with { Kind = "snapshot" };
        var collector = new Simulated(async (command, token) =>
        {
            if (command.IsSnapshot) await Task.Delay(20_000, token);
            return new Reply
            {
                Ok = true,
                Code = "ok",
                Paired = true,
                Paused = command.Paused ?? false,
                Background = false,
                Scopes = [scope]
            };
        });
        using var selection = SelectionFixture();
        using var sync = new SyncCoordinator(collector);
        Check(!(await sync.RunAsync(selection.Preview(0))).Ok);
        await sync.RunAsync(Command.Status());
        Check((await sync.RunAsync(Command.Preview("other", SyntheticFile, 0, null))).Code == "scope_denied");
        var ongoing = sync.RunAsync(selection.Preview(0));
        sync.CancelSnapshot();
        Check((await ongoing).Code == "cancelled" && sync.CanSync);
        Check(selection.AcceptPage(Page(PageBody()), 0) && selection.Toggle(0, true));
        var upload = sync.RunAsync(selection.ConfirmUpload());
        await sync.RunAsync(Command.Pause(true));
        Check((await upload).Code == "cancelled" && sync.Paused && !sync.CanSync);
        using var replacement = SelectionFixture();
        Check((await sync.RunAsync(replacement.Preview(0))).Code == "paused");
        Check(collector.Actions.SequenceEqual(["status", "preview", "snapshot", "configure"]));
    }

    private static async Task SnapshotReceipts()
    {
        var source = Project("fixture") with { Kind = "snapshot" };
        var replies = new Queue<Reply>([
            State(false), new Reply { Ok = true, Code = "ok", Scopes = [source] }
        ]);
        using var sync = new SyncCoordinator(new Simulated((_, _) => Task.FromResult(replies.Dequeue())));
        await sync.RunAsync(Command.Status());
        await sync.RunAsync(Command.Refresh());
        async Task<Reply> Send(Reply receipt)
        {
            using var chosen = SelectionFixture();
            Check(chosen.AcceptPage(Page(PageBody()), 0) && !chosen.Selected(0) && chosen.Toggle(0, true));
            Check(chosen.AcceptPage(Page(PageBody(20)), 20) && chosen.Toggle(0, true));
            var message = chosen.ConfirmUpload();
            Check(message.ExpectedMessages == 4 && chosen.Count == 0);
            replies.Enqueue(receipt);
            var result = await sync.RunAsync(message);
            Check(replies.Count == 0 && !sync.Busy && sync.CanSync);
            return result;
        }

        foreach (var (accepted, duplicates, skipped) in new (int?, int, int)[]
        {
            (null, 4, 0), (0, 0, 0), (2, 1, 0), (2, 3, 0), (3, 0, 1), (int.MaxValue, int.MaxValue, 0)
        })
        {
            var invalid = await Send(new Reply
            {
                Ok = true, Code = "ok", Accepted = accepted, Duplicates = duplicates, Skipped = skipped
            });
            Check(!invalid.Ok && invalid.Code == "protocol" && sync.SnapshotIssue);
        }
        var refused = await Send(new Reply
        {
            Ok = false, Code = "snapshot_changed", Accepted = 0, Duplicates = 0, Skipped = 0
        });
        var lost = await Send(new Reply { Ok = false, Code = "offline", Accepted = 2, Duplicates = 0, Skipped = 0 });
        Check(lost.Code == "offline" && lost.HasSnapshotCounts(4) && sync.SnapshotIssue);
        var repeated = await Send(new Reply { Ok = true, Code = "ok", Accepted = 0, Duplicates = 4, Skipped = 0 });
        Check(repeated.Ok && !sync.SnapshotIssue && sync.Issue == null);
        var complete = await Send(new Reply { Ok = true, Code = "ok", Accepted = 1, Duplicates = 3, Skipped = 0 });
        Check(complete.Ok && !sync.SnapshotIssue);
        foreach (Language language in new[] { Language.English, Language.Chinese })
        {
            var copy = new Copy(language);
            Check(copy.SnapshotReceipt(refused, 4, sync) == copy.SnapshotError("snapshot_changed", sync));
            string interrupted = copy.SnapshotReceipt(lost, 4, sync);
            Check(interrupted.Contains(copy.T("Confirmed so far", "已确认的部分")));
            Check(interrupted.Contains(copy.T("Check the web app", "先在网页核对")));
            Check(copy.SnapshotReceipt(repeated, 4, sync).Contains(copy.T("4 duplicates", "重复 4 条")));
            Check(copy.SnapshotError("server_update") != copy.Error("server_update"));
        }
    }

    private static async Task SnapshotFailure()
    {
        var source = Project("fixture") with { Kind = "snapshot" };
        var replies = new Queue<Reply>([
            State(false), new Reply { Ok = true, Code = "ok", Scopes = [source] },
            Reply.Failure("offline"), Reply.Failure("scope_denied"),
            new Reply { Ok = true, Code = "ok", Scopes = [] }, Reply.Failure("offline")
        ]);
        using var selection = SelectionFixture();
        using var sync = new SyncCoordinator(new Simulated((_, _) => Task.FromResult(replies.Dequeue())));
        await sync.RunAsync(Command.Status());
        Check(!sync.SourcesLoaded);
        await sync.RunAsync(Command.Refresh());
        Check(sync.SourcesLoaded && sync.Scopes.Count == 1);
        await sync.RunAsync(selection.Preview(0));
        Check(sync.SnapshotIssue && sync.Issue == "offline");
        foreach (Language language in new[] { Language.English, Language.Chinese })
        {
            var copy = new Copy(language);
            Check(copy.SnapshotError("offline") != copy.Error("offline"));
            Check(copy.SnapshotError("partial") != copy.Error("partial"));
            Check(copy.SnapshotTime.Contains(copy.T("server clocks", "服务端时钟")));
            Check(copy.SnapshotError("partial").Contains(copy.T("preview again", "重新预览")));
        }
        await sync.RunAsync(selection.Preview(0));
        Check(sync.SnapshotIssue && !sync.SourcesLoaded && sync.Scopes.Count == 0);
        await sync.RunAsync(Command.Refresh());
        Check(sync.SourcesLoaded && sync.Scopes.Count == 0 && !sync.SnapshotIssue && sync.Issue == null);
        Check((await sync.RunAsync(selection.Preview(0))).Code == "scope_denied");
        await sync.RunAsync(Command.Sync());
        Check(!sync.SnapshotIssue && sync.Issue == "offline" && replies.Count == 0);
    }
}
