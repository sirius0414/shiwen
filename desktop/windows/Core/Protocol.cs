using System.Text.Json;
using System.Text.Json.Serialization;

namespace Shiwen.Tray;

internal enum Access { Review, Lookup }

internal sealed class Command
{
    private Command(string action) => Action = action;

    public string Action { get; }
    public string? Server { get; private init; }
    public string? Code { get; private init; }
    public string? ScopeId { get; private init; }
    public string? Directory { get; private init; }
    public bool? Personal { get; private init; }
    public bool? Paused { get; private init; }
    public bool? Background { get; private init; }
    public bool? Confirm { get; private init; }
    public bool? AllowReview { get; private init; }
    public bool? AllowLookup { get; private init; }
    public string? Permission { get; private init; }
    public string? File { get; private init; }
    public string? Confirmation { get; private init; }
    public bool? CurrentBranch { get; private init; }
    public long? Revision { get; private init; }
    public int? Offset { get; private init; }
    public string[]? ThreadIds { get; private init; }
    // Keep only the preview total for local receipt checks. This is not a wire field.
    [JsonIgnore] internal long ExpectedMessages { get; private init; }

    internal static Command Status() => new("status");
    internal static Command Open() => new("open");
    internal static Command Refresh() => new("refresh");
    internal static Command Sync() => new("sync");
    internal static Command Tick() => new("tick");
    internal static Command Pause(bool paused) => new("configure") { Paused = paused };
    internal static Command AllowBackground(bool enabled) => new("configure") { Background = enabled };
    internal static Command RetryStop(SyncStop pending) => pending switch
    {
        SyncStop.Pause => Pause(true),
        SyncStop.Background => AllowBackground(false),
        SyncStop.Both => new Command("configure") { Paused = true, Background = false },
        _ => throw new ArgumentOutOfRangeException(nameof(pending))
    };
    internal static Command Pair(string origin, string code) => new("pair") { Server = origin, Code = code };
    internal static Command Bind(ScopeInfo scope, string folder, bool? review = null, bool? lookup = null)
    {
        if (!scope.CanBind || review == true && !scope.CanReview || lookup == true && !scope.CanLookup)
            throw new InvalidOperationException();
        return new Command("bind")
        {
            ScopeId = scope.Id,
            Directory = folder,
            Personal = true,
            AllowReview = review,
            AllowLookup = lookup
        };
    }
    private static string Name(Access access) => access == Access.Review ? "review" : "lookup";
    internal static Command Authorize(ScopeInfo scope, Access access)
    {
        if (!scope.Bound || !scope.CanAllow(access)) throw new InvalidOperationException();
        return new Command("authorize") { ScopeId = scope.Id, Permission = Name(access), Personal = true };
    }
    internal static Command Stop(Access access, string? id = null) =>
        new("stop") { ScopeId = id, Permission = Name(access) };
    internal static Command Preview(string id, string file, int offset, string? confirmation) =>
        new("preview") { ScopeId = id, File = file, Personal = true, Offset = offset, Confirmation = confirmation };
    internal static Command Upload(string id, string file, string confirmation, long revision,
        string[] ids, long expectedMessages) =>
        new("snapshot")
        {
            ScopeId = id,
            File = file,
            Personal = true,
            CurrentBranch = true,
            Confirmation = confirmation,
            Revision = revision,
            ThreadIds = ids,
            ExpectedMessages = expectedMessages
        };
    internal static Command Unpair() => new("unpair") { Confirm = true };

    internal SyncStop Controls => Action is "unpair" or "pair" ? SyncStop.Both :
        (Paused.HasValue ? SyncStop.Pause : SyncStop.None) |
        (Background.HasValue ? SyncStop.Background : SyncStop.None);
    internal bool StopsCollection => Paused == true || Background == false || Action == "unpair";
    internal bool Collects => Action is "sync" or "tick";
    internal bool UsesCodex => Collects || Action is "bind" or "authorize";
    internal bool IsSnapshot => Action is "preview" or "snapshot";
}

internal sealed record ScopeInfo
{
    public required string Id { get; init; }
    public required string Label { get; init; }
    public required string Kind { get; init; }
    public required bool Enabled { get; init; }
    public required bool Bound { get; init; }
    public bool CanReview { get; init; }
    public bool CanLookup { get; init; }
    public bool AllowReview { get; init; }
    public bool AllowLookup { get; init; }

    internal bool CanBind => Kind == "codex" && Enabled;
    internal bool CanImport => Kind == "snapshot" && Enabled;
    internal bool CanAllow(Access access) =>
        CanBind && (access == Access.Review ? CanReview : CanLookup);
    internal bool Allowed(Access access) => access == Access.Review ? AllowReview : AllowLookup;
    public override string ToString() => nameof(ScopeInfo);
    internal bool IsValid =>
        Id is { Length: > 0 and <= 192 } && Label is { Length: > 0 and <= 200 }
        && Id.All(c => char.IsAsciiLetterOrDigit(c) || "_.:@+-".Contains(c))
        && !Label.Any(char.IsControl)
        && Kind is "chat" or "work" or "side" or "snapshot" or "codex";
}

internal sealed class Reply
{
    public required bool Ok { get; init; }
    public required string Code { get; init; }
    public bool? Paired { get; init; }
    public bool? Paused { get; init; }
    public bool? Background { get; init; }
    public bool? Connected { get; init; }
    public long? LastSync { get; init; }
    public string? LastSyncIssue { get; init; }
    public int? Pending { get; init; }
    public int? NextCheck { get; init; }
    public bool? Idle { get; init; }
    public bool? InProgress { get; init; }
    public long? ConfirmedUnits { get; init; }
    public long? ConfirmedBatches { get; init; }
    public ScopeInfo[]? Scopes { get; init; }
    public string? Server { get; init; }
    public string? Confirmation { get; init; }
    public long? Revision { get; init; }
    public int? Total { get; init; }
    public int? Offset { get; init; }
    public int? Skipped { get; init; }
    public int? Accepted { get; init; }
    public int? Duplicates { get; init; }
    public SnapshotThread[]? Items { get; init; }

    internal bool HasSnapshotCounts(long expected)
    {
        if (expected <= 0 || Accepted is not int accepted || Duplicates is not int duplicates ||
            Skipped is not int skipped || accepted < 0 || duplicates < 0 || skipped < 0) return false;
        long confirmed = (long)accepted + duplicates;
        return Ok ? Code == "ok" && skipped == 0 && confirmed == expected :
            Code != "ok" && confirmed + skipped <= expected;
    }

    internal static Reply Failure(string code) => new() { Ok = false, Code = code };
}

internal static class Protocol
{
    // History is advisory. Ignore unknown values from newer helpers and never display raw strings.
    internal static string? SyncIssue(string? code) => code switch
    {
        "unsupported" or "partial" or "invalid_project" or "codex_unavailable" or "server_update"
            or "offline" or "parent_required" or "snapshot_required" or "no_sync_scope"
            or "invalid_window" => code,
        _ => null
    };

    internal const int MaxBytes = 1024 * 1024;
    private static readonly JsonSerializerOptions Options = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
        AllowDuplicateProperties = false,
        MaxDepth = 8
    };

    internal static byte[] Encode(Command command) => JsonSerializer.SerializeToUtf8Bytes(command, Options);

    internal static Reply Decode(ReadOnlySpan<byte> bytes, int exitCode)
    {
        try
        {
            if (bytes.Length > MaxBytes) return Reply.Failure("protocol");
            Reply? reply = JsonSerializer.Deserialize<Reply>(bytes, Options);
            if (reply == null || string.IsNullOrWhiteSpace(reply.Code) || reply.Code.Length > 64 ||
                reply.Ok != (reply.Code == "ok") || reply.LastSync is < 0 or >= 32503680000 ||
                reply.Pending < 0 || reply.Scopes?.Length > 100 ||
                reply.Idle == true && (!reply.Ok || reply.Paired != true || reply.Scopes != null) ||
                reply.ConfirmedUnits < 0 || reply.ConfirmedBatches < 0 ||
                reply.InProgress == true && reply.Paired == false ||
                reply.InProgress != true && (reply.ConfirmedUnits > 0 || reply.ConfirmedBatches > 0) ||
                reply.Total < 0 || reply.Offset < 0 || reply.Accepted < 0 ||
                reply.Duplicates < 0 || reply.Skipped < 0 ||
                reply.Items?.Length > SnapshotSelection.PageSize ||
                reply.Items?.Any(item => item == null || !item.IsValid) == true ||
                reply.Scopes?.Any(item => item == null || !item.IsValid) == true ||
                (reply.Scopes is { } scopes && scopes.DistinctBy(item => item.Id).Count() != scopes.Length))
                return Reply.Failure("protocol");
            return exitCode != 0 && reply.Ok ? Reply.Failure("process") : reply;
        }
        catch (JsonException)
        {
            return Reply.Failure(exitCode != 0 ? "process" : "protocol");
        }
    }

    // Only canonical origins are eligible for pairing and the default browser.
    internal static string? Origin(string? text)
    {
        if (text is not { Length: > 0 and <= 2048 } ||
            text.Any(c => c is < '!' or > '~' or '\\' or '@' or '%' or '?' or '#' or '"') ||
            !Uri.TryCreate(text, UriKind.Absolute, out Uri? uri) ||
            uri.Scheme is not ("https" or "http") || uri.HostNameType is UriHostNameType.Unknown ||
            uri.Port <= 0 || uri.UserInfo.Length != 0 || uri.AbsolutePath != "/")
            return null;

        string address = text.EndsWith('/') ? text[..^1] : text;
        string authority = uri.GetLeftPart(UriPartial.Authority);
        bool same = string.Equals(address, authority, StringComparison.OrdinalIgnoreCase);
        if (!same && !(uri.IsDefaultPort &&
                string.Equals(address, $"{authority}:{uri.Port}", StringComparison.OrdinalIgnoreCase)))
            return null;
        if (uri.Scheme == "http" && uri.Host is not ("localhost" or "127.0.0.1" or "[::1]"))
            return null;
        return authority;
    }
}
