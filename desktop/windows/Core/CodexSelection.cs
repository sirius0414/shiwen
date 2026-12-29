using System.Globalization;
using System.Security.Cryptography;
using System.Text;

namespace Shiwen.Tray;

// An unreadable choice must not silently re-enable PATH lookup.
internal sealed class CodexSelection
{
    private const string Binary = "SHIWEN_CODEX_BIN";
    private const string Hash = "SHIWEN_CODEX_SHA256";
    private static readonly UTF8Encoding Utf8 = new(false, true);

    internal static readonly CodexSelection Default = new(null, null);
    internal static readonly CodexSelection Invalid = new(null, "");
    internal string? FileName { get; }
    internal string? Digest { get; }

    private CodexSelection(string? fileName, string? digest)
    {
        FileName = fileName;
        Digest = digest;
    }

    internal static bool Eligible(string path)
    {
        if (path.Length is < 4 or > 2048 || !char.IsAsciiLetter(path[0]) || path[1] != ':' || path[2] != '\\')
            return false;
        string[] parts = path[3..].Split('\\');
        return parts[^1].Equals("codex.exe", StringComparison.OrdinalIgnoreCase)
            && parts.All(part => part.Length > 0 && !part.EndsWith(' ') && !part.EndsWith('.')
                && !part.Any(c => c is ':' or '/' or '?' or '*' or '<' or '>' or '"' or '|' ||
                    char.IsControl(c) || char.GetUnicodeCategory(c) == UnicodeCategory.Format));
    }

    internal static async Task<CodexSelection> FromFileAsync(string path)
    {
        if (!Eligible(path) || !LocalFiles.Allowed(path)) return Invalid;
        using FileStream stream = new(path, FileMode.Open, FileAccess.Read, FileShare.Read, 65536,
            FileOptions.Asynchronous | FileOptions.SequentialScan);
        if (stream.Length is <= 0 or > 1_073_741_824) return Invalid;
        byte[] hash = await SHA256.HashDataAsync(stream).ConfigureAwait(false);
        return new CodexSelection(path, Convert.ToHexStringLower(hash));
    }

    internal static CodexSelection Decode(byte[] bytes)
    {
        if (bytes.Length is < 66 or > 8192 || bytes[64] != '\n') return Invalid;
        try
        {
            string digest = Utf8.GetString(bytes, 0, 64);
            string path = Utf8.GetString(bytes, 65, bytes.Length - 65);
            return digest.Length == 64 && digest.All(char.IsAsciiHexDigitLower) && Eligible(path)
                ? new CodexSelection(path, digest)
                : Invalid;
        }
        catch (DecoderFallbackException)
        {
            return Invalid;
        }
    }

    internal byte[] Encode()
    {
        if (FileName == null || Digest == null) throw new InvalidOperationException();
        return Utf8.GetBytes($"{Digest}\n{FileName}");
    }

    internal bool Apply(IDictionary<string, string?> environment)
    {
        environment.Remove(Binary);
        environment.Remove(Hash);
        if (this == Invalid) return false;
        if (this != Default)
        {
            environment[Binary] = FileName;
            environment[Hash] = Digest;
        }
        return true;
    }
}
