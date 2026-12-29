using System.Globalization;

namespace Shiwen.Tray;

internal sealed class SnapshotThread
{
    public required string Id { get; init; }
    public required string Title { get; init; }
    public required string Excerpt { get; init; }
    public required int Count { get; init; }
    public required long? FirstAt { get; init; }
    public required long? LastAt { get; init; }
    public required int Undated { get; init; }
    public required int Redacted { get; init; }
    public required bool Partial { get; init; }
    public required bool Archived { get; init; }

    internal bool IsValid =>
        Id is { Length: 32 } && Id.All(char.IsAsciiHexDigitLower) &&
        Title is { Length: <= 160 } && Excerpt is { Length: <= 480 } &&
        Count > 0 && Undated >= 0 && Undated <= Count && Redacted >= 0 && Redacted <= Count &&
        FirstAt is not (< 0 or >= 32503680000) && LastAt is not (< 0 or >= 32503680000) &&
        !(FirstAt > LastAt);

    private static string Clean(string value) => new(value.Select(c =>
        char.IsControl(c) || char.GetUnicodeCategory(c) == UnicodeCategory.Format ? ' ' : c).ToArray());

    internal string DisplayTitle(Copy copy) =>
        string.IsNullOrWhiteSpace(Title) ? copy.T("Untitled", "无标题") : Clean(Title);

    internal string Summary(Copy copy)
    {
        string Format(long? timestamp) => timestamp is long seconds
            ? DateTimeOffset.FromUnixTimeSeconds(seconds).ToLocalTime()
                .ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture)
            : copy.T("Unknown", "未知");
        string counts = copy.T($"{Count} messages · {Undated} undated · {Redacted} redacted",
            $"{Count} 条消息 · {Undated} 条无日期 · {Redacted} 条已脱敏");
        if (Partial) counts += copy.T(" · Incomplete", " · 不完整");
        if (Archived) counts += copy.T(" · Archived", " · 已归档");
        return string.Join(Environment.NewLine, DisplayTitle(copy), counts,
            $"{Format(FirstAt)} – {Format(LastAt)}", Clean(Excerpt));
    }
}

// One confirmed file, one private session. Retain only opaque selectors and counts across pages.
internal sealed class SnapshotSelection : IDisposable
{
    internal const int PageSize = 20;
    internal const int Limit = 100;
    private const long JsonLimit = 128L * 1024 * 1024;
    private const long ZipLimit = 2L * 1024 * 1024 * 1024;
    private readonly Dictionary<string, int> _selected = new(StringComparer.Ordinal);
    private readonly string _scope;
    private string? _file;
    private string? _confirmation;
    private long _revision;

    // The picker checks metadata only. The collector verifies the selected file,
    // limits decompressed conversation data and handles consent on every request.
    internal static long FileLimit(string file) => Path.GetExtension(file).ToLowerInvariant() switch
    {
        ".json" => JsonLimit,
        ".zip" => ZipLimit,
        _ => 0
    };

    internal static string? FileIssue(string file, long length)
    {
        long limit = FileLimit(file);
        if (limit == 0 || length <= 0) return "invalid_snapshot";
        return length > limit ? "snapshot_size" : null;
    }

    internal SnapshotSelection(ScopeInfo scope, string file)
    {
        if (!scope.CanImport || !Path.IsPathFullyQualified(file) || FileLimit(file) == 0)
            throw new ArgumentException();
        _scope = scope.Id;
        _file = file;
    }

    internal SnapshotThread[] Items { get; private set; } = [];
    internal int Offset { get; private set; }
    internal int Total { get; private set; }
    internal int Skipped { get; private set; }
    internal int Count => _selected.Count;
    internal long Messages => _selected.Values.Sum(n => (long)n);
    internal bool HasNext => (long)Offset + PageSize < Total;

    internal Command Preview(int offset)
    {
        if (_file == null || offset < 0 || offset % PageSize != 0 ||
            (_confirmation == null ? offset != 0 :
                offset >= Total || Math.Abs((long)offset - Offset) != PageSize))
            throw new InvalidOperationException();
        return Command.Preview(_scope, _file, offset, _confirmation);
    }

    internal bool AcceptPage(Reply page, int offset)
    {
        if (_file == null || !page.Ok || page.Offset != offset || offset < 0 ||
            page.Confirmation is not { Length: 64 } token || !token.All(char.IsAsciiHexDigitLower) ||
            page.Revision is not long revision || revision < 1 ||
            page.Total is not int total || total < 0 || (offset != 0 && offset >= total) ||
            page.Skipped is not int skipped || skipped < 0 || page.Items is not { } items ||
            items.Length != Math.Min(PageSize, total - offset) ||
            items.Any(item => item == null || !item.IsValid) ||
            items.Select(item => item.Id).Distinct(StringComparer.Ordinal).Count() != items.Length ||
            (_confirmation == null ? offset != 0 :
                token != _confirmation || revision != _revision || total != Total || skipped != Skipped) ||
            items.Any(item => _selected.TryGetValue(item.Id, out int count) && count != item.Count))
        {
            Dispose();
            return false;
        }
        _confirmation = token;
        _revision = revision;
        Offset = offset;
        Total = total;
        Skipped = skipped;
        Items = items;
        return true;
    }

    internal bool Selected(int index) => _selected.ContainsKey(Items[index].Id);

    internal bool Toggle(int index, bool enable)
    {
        if (_file == null || (uint)index >= (uint)Items.Length) return false;
        var item = Items[index];
        if (enable && Count >= Limit && !_selected.ContainsKey(item.Id)) return false;
        if (enable) _selected[item.Id] = item.Count;
        else _selected.Remove(item.Id);
        return true;
    }

    internal Command ConfirmUpload()
    {
        if (_confirmation == null || _file == null || Count is < 1 or > Limit)
            throw new InvalidOperationException();
        var command = Command.Upload(_scope, _file, _confirmation, _revision, _selected.Keys.ToArray(), Messages);
        Dispose();
        return command;
    }

    public void Dispose()
    {
        _file = null;
        _confirmation = null;
        _selected.Clear();
        Items = [];
    }
}
