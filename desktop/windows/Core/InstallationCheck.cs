using System.ComponentModel;
using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;

namespace Shiwen.Tray;

internal static class InstallationCheck
{
    private const string Manifest = "SHA256SUMS";

    internal static async Task<bool> RunAsync(string folder, Func<Process, IDisposable> attach)
    {
        try
        {
            if (!VerifyManifest(folder)) return false;
            string program = Path.Combine(folder, "collector", "shiwen-client.exe");
            return await ProbeAsync(program, attach).ConfigureAwait(false);
        }
        catch (Exception error) when (LoginRegistration.Denied(error) ||
            error is ArgumentException or CryptographicException or Win32Exception or NotSupportedException)
        {
            return false;
        }
    }

    private static IEnumerable<FileInfo> Files(DirectoryInfo root)
    {
        foreach (FileSystemInfo entry in root.EnumerateFileSystemInfos())
        {
            if (entry.Attributes.HasFlag(FileAttributes.ReparsePoint)) throw new IOException();
            if (entry is DirectoryInfo directory)
            {
                foreach (FileInfo file in Files(directory)) yield return file;
            }
            else yield return (FileInfo)entry;
        }
    }

    internal static bool VerifyManifest(string folder)
    {
        var root = new DirectoryInfo(folder);
        if (!root.Exists || root.Attributes.HasFlag(FileAttributes.ReparsePoint)) return false;
        var index = new FileInfo(Path.Combine(root.FullName, Manifest));
        if (!index.Exists || index.Attributes.HasFlag(FileAttributes.ReparsePoint) ||
            index.Length is < 67 or > 4_194_304) return false;
        var hashes = new Dictionary<string, string>(StringComparer.Ordinal);
        foreach (var line in File.ReadLines(index.FullName, new UTF8Encoding(false, true)))
        {
            if (line.Length < 67 || line[64] != ' ' || line[65] != ' ' ||
                !hashes.TryAdd(line[66..], line[..64])) return false;
        }
        if (!hashes.ContainsKey("Shiwen.Tray.exe") ||
            !hashes.ContainsKey("collector/shiwen-client.exe")) return false;

        // Walk the installed tree, never follow a file path supplied by the manifest.
        foreach (var file in Files(root))
        {
            string path = Path.GetRelativePath(root.FullName, file.FullName).Replace('\\', '/');
            if (path == Manifest) continue;
            if (!hashes.Remove(path, out string? expected)) return false;
            using var stream = file.OpenRead();
            if (Convert.ToHexStringLower(SHA256.HashData(stream)) != expected) return false;
        }
        return hashes.Count == 0;
    }

    internal static async Task<bool> ProbeAsync(string program, Func<Process, IDisposable> attach)
    {
        var scratch = Directory.CreateTempSubdirectory("shiwen-check-");
        try
        {
            var collector = new CollectorProcess(program, attach, testHome: scratch.FullName);
            var response = await collector.SendAsync(Command.Status(), CancellationToken.None)
                .ConfigureAwait(false);
            return response is { Ok: true, Paired: false, Pending: 0, Background: false }
                && !Directory.Exists(Path.Combine(scratch.FullName, "empty"));
        }
        finally
        {
            scratch.Delete(recursive: true);
        }
    }

    internal static void IsolateEnvironment(ProcessStartInfo info, string testHome)
    {
        foreach (string key in info.Environment.Keys.ToArray())
        {
            if (key.ToUpperInvariant() is not ("SYSTEMROOT" or "WINDIR" or "SYSTEMDRIVE" or "COMSPEC" or
                "DOTNET_ROOT" or "PATHEXT" or "LANG")) info.Environment.Remove(key);
        }
        foreach (string name in new[] { "HOME", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP", "TMPDIR" })
            info.Environment[name] = testHome;
        info.Environment["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring";
    }

    internal static void Isolate(ProcessStartInfo info, string testHome)
    {
        IsolateEnvironment(info, testHome);
        info.WorkingDirectory = testHome;
        info.ArgumentList.Add("--state");
        info.ArgumentList.Add(Path.Combine(testHome, "empty"));
    }
}
