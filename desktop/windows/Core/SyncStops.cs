namespace Shiwen.Tray;

[Flags]
internal enum SyncStop { None = 0, Pause = 1, Background = 2, Both = Pause | Background }

internal interface ISyncStops
{
    SyncStop Pending { get; }
    void Save(SyncStop value);
}

// The tray owns this directory independently of the collector's encrypted device store.
// A file with no content records a stop request until that specific change is confirmed.
internal sealed class SyncStops : ISyncStops, IDisposable
{
    private readonly FileStream _lease;
    private readonly string _pause;
    private readonly string _background;

    internal SyncStops(string localData)
    {
        if (!Path.IsPathFullyQualified(localData) || localData.StartsWith(@"\\", StringComparison.Ordinal))
            throw new IOException();
        CheckDirectory(localData);
        string folder = Child(Child(localData, "Shiwen"), "Tray");
        string gate = Path.Combine(folder, "instance.lock");
        _pause = Path.Combine(folder, "pause.pending");
        _background = Path.Combine(folder, "background.pending");
        CheckMarker(gate);
        // Also serializes launches in different sign-in sessions for the same user.
        _lease = new FileStream(gate, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        try
        {
            Pending = (CheckMarker(_pause) ? SyncStop.Pause : SyncStop.None) |
                (CheckMarker(_background) ? SyncStop.Background : SyncStop.None);
        }
        catch
        {
            _lease.Dispose();
            throw;
        }
    }

    public SyncStop Pending { get; private set; }

    private static void CheckDirectory(string path)
    {
        FileAttributes attributes = File.GetAttributes(path);
        if ((attributes & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != FileAttributes.Directory)
            throw new IOException();
    }

    private static string Child(string parent, string name)
    {
        string path = Path.Combine(parent, name);
        Directory.CreateDirectory(path);
        CheckDirectory(path);
        return path;
    }

    private static bool CheckMarker(string path)
    {
        try
        {
            if ((File.GetAttributes(path) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != 0 ||
                new FileInfo(path).Length != 0) throw new IOException();
            return true;
        }
        catch (FileNotFoundException) { return false; }
    }

    private static void Mark(string path, bool requested)
    {
        if (CheckMarker(path) == requested) return;
        if (!requested)
        {
            File.Delete(path);
            return;
        }
        using var marker = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None, 1,
            FileOptions.WriteThrough);
        marker.Flush(flushToDisk: true);
    }

    public void Save(SyncStop value)
    {
        if (!_lease.CanWrite) throw new IOException();
        Mark(_pause, value.HasFlag(SyncStop.Pause));
        Mark(_background, value.HasFlag(SyncStop.Background));
        Pending = value;
    }

    public void Dispose() => _lease.Dispose();
}
