using System.Security.Cryptography;
using Microsoft.Win32;

namespace Shiwen.Tray;

internal sealed class WindowsPreferences : ILoginEntry
{
    private const string Run = @"Software\Microsoft\Windows\CurrentVersion\Run";
    private const string Preferences = @"Software\Shiwen\Tray";
    private const string ValueName = "ShiwenTray";
    private const string Selection = "CodexSelection";
    private static readonly byte[] Entropy = "Shiwen.Tray.Codex.v1"u8.ToArray();

    public string? Get()
    {
        using var key = Registry.CurrentUser.OpenSubKey(Run, writable: false);
        object? value = key?.GetValue(ValueName, null, RegistryValueOptions.DoNotExpandEnvironmentNames);
        return value == null ? null : value as string ?? string.Empty;
    }

    public void Set(string command)
    {
        using var key = Registry.CurrentUser.CreateSubKey(Run, writable: true);
        key.SetValue(ValueName, command, RegistryValueKind.String);
    }

    public void Remove()
    {
        using var key = Registry.CurrentUser.OpenSubKey(Run, writable: true);
        key?.DeleteValue(ValueName, throwOnMissingValue: false);
    }

    internal static CodexSelection LoadCodex()
    {
        try
        {
            using var key = Registry.CurrentUser.OpenSubKey(Preferences, writable: false);
            if (key == null || !key.GetValueNames().Contains(Selection, StringComparer.OrdinalIgnoreCase))
                return CodexSelection.Default;
            if (key.GetValue(Selection, null, RegistryValueOptions.DoNotExpandEnvironmentNames)
                is not byte[] { Length: > 0 and <= 16384 } encrypted)
                return CodexSelection.Invalid;
            byte[] bytes = ProtectedData.Unprotect(encrypted, Entropy, DataProtectionScope.CurrentUser);
            try { return CodexSelection.Decode(bytes); }
            finally { CryptographicOperations.ZeroMemory(bytes); }
        }
        catch (Exception error) when (LoginRegistration.Denied(error) ||
            error is CryptographicException or NotSupportedException or ArgumentException)
        {
            return CodexSelection.Invalid;
        }
    }

    internal static bool SaveCodex(CodexSelection selection)
    {
        if (selection == CodexSelection.Invalid) return false;
        try
        {
            using var key = Registry.CurrentUser.CreateSubKey(Preferences, writable: true);
            if (selection == CodexSelection.Default) key.DeleteValue(Selection, throwOnMissingValue: false);
            else
            {
                byte[] bytes = selection.Encode();
                try
                {
                    byte[] encrypted = ProtectedData.Protect(bytes, Entropy, DataProtectionScope.CurrentUser);
                    key.SetValue(Selection, encrypted, RegistryValueKind.Binary);
                }
                finally { CryptographicOperations.ZeroMemory(bytes); }
            }
            CodexSelection check = LoadCodex();
            return check.FileName == selection.FileName && check.Digest == selection.Digest;
        }
        catch (Exception error) when (LoginRegistration.Denied(error) ||
            error is CryptographicException or NotSupportedException or ArgumentException)
        {
            return false;
        }
    }

    internal static Language LoadLanguage()
    {
        try
        {
            using var key = Registry.CurrentUser.OpenSubKey(Preferences, writable: false);
            return key?.GetValue("Language", null, RegistryValueOptions.DoNotExpandEnvironmentNames) switch
            {
                "zh-CN" => Language.Chinese,
                "en" => Language.English,
                _ => Language.System
            };
        }
        catch (Exception error) when (LoginRegistration.Denied(error))
        {
            return Language.System;
        }
    }

    internal static bool SaveLanguage(Language value)
    {
        try
        {
            using var key = Registry.CurrentUser.CreateSubKey(Preferences, writable: true);
            string code = value switch { Language.Chinese => "zh-CN", Language.English => "en", _ => "system" };
            key.SetValue("Language", code, RegistryValueKind.String);
            return true;
        }
        catch (Exception error) when (LoginRegistration.Denied(error))
        {
            return false;
        }
    }
}
