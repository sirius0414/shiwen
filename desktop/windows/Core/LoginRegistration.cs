namespace Shiwen.Tray;

internal interface ILoginEntry
{
    string? Get();
    void Set(string command);
    void Remove();
}

// Ownership is checked both before a change and after Windows accepts it.
internal sealed class LoginRegistration(ILoginEntry entry, string executable)
{
    private string Command => $"\"{executable}\" --at-login";

    internal LoginState Read()
    {
        if (string.IsNullOrWhiteSpace(executable) || executable.Contains('"') ||
            string.Equals(Path.GetFileName(executable), "dotnet.exe", StringComparison.OrdinalIgnoreCase) ||
            executable.StartsWith(@"\\", StringComparison.Ordinal) || Command.Length > 260)
            return LoginState.Unavailable;
        try
        {
            string? present = entry.Get();
            if (present is null) return LoginState.Off;
            return string.Equals(present, Command, StringComparison.OrdinalIgnoreCase)
                ? LoginState.Registered
                : LoginState.Conflict;
        }
        catch (Exception error) when (Denied(error))
        {
            return LoginState.Unavailable;
        }
    }

    internal bool Apply(bool allowed)
    {
        LoginState existing = Read();
        if (existing is LoginState.Conflict or LoginState.Unavailable) return false;
        if (allowed == (existing == LoginState.Registered)) return true;
        try
        {
            if (allowed) entry.Set(Command);
            else entry.Remove();
            return Read() == (allowed ? LoginState.Registered : LoginState.Off);
        }
        catch (Exception error) when (Denied(error))
        {
            return false;
        }
    }

    internal static bool Denied(Exception error) => error is IOException or UnauthorizedAccessException or
        System.Security.SecurityException or InvalidOperationException;
}
