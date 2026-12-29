using System.ComponentModel;
using System.Diagnostics;
using System.Security;
using System.Security.Cryptography;
using System.Text;

namespace Shiwen.Tray;

internal interface ICollector
{
    Task<Reply> SendAsync(Command command, CancellationToken cancellation);
}

// The executable is supplied by the application bundle, never by server responses or a shell.
internal sealed class CollectorProcess(string executable, Func<Process, IDisposable> attach,
    Func<CodexSelection>? readSelection = null, string? testHome = null) : ICollector
{
    private static readonly byte[] Newline = [(byte)'\n'];

    internal static TimeSpan Deadline(Command command) =>
        command.Collects ? TimeSpan.FromMinutes(30) :
        command.IsSnapshot ? TimeSpan.FromMinutes(12) : TimeSpan.FromSeconds(90);

    public async Task<Reply> SendAsync(Command command, CancellationToken cancellation)
    {
        cancellation.ThrowIfCancellationRequested();
        if (!Path.IsPathFullyQualified(executable) || !File.Exists(executable))
            return Reply.Failure("collector_missing");
        using var deadline = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
        deadline.CancelAfter(Deadline(command));
        try
        {
            return await ExchangeAsync(command, deadline.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (!cancellation.IsCancellationRequested)
        {
            return Reply.Failure("timeout");
        }
        catch (InvalidDataException)
        {
            return Reply.Failure("protocol");
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or
            Win32Exception or InvalidOperationException or SecurityException or NotSupportedException)
        {
            cancellation.ThrowIfCancellationRequested();
            return Reply.Failure("process");
        }
    }

    private async Task<Reply> ExchangeAsync(Command command, CancellationToken cancellation)
    {
        if ((File.GetAttributes(executable) & FileAttributes.ReparsePoint) != 0)
            return Reply.Failure("collector_missing");

        var info = new ProcessStartInfo
        {
            FileName = executable,
            WorkingDirectory = Path.GetDirectoryName(executable)!,
            UseShellExecute = false,
            RedirectStandardInput = true,
            StandardInputEncoding = new UTF8Encoding(encoderShouldEmitUTF8Identifier: false),
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            CreateNoWindow = true
        };
        if (testHome != null)
        {
            if (command.Action != "status") return Reply.Failure("invalid_request");
            InstallationCheck.Isolate(info, testHome);
        }
        info.ArgumentList.Add("desktop");
        info.Environment.Remove("PYTHONHOME");
        info.Environment.Remove("PYTHONPATH");
        CodexSelection choice = command.UsesCodex && readSelection != null
            ? readSelection()
            : CodexSelection.Default;
        if (!choice.Apply(info.Environment)) return Reply.Failure("codex_selection");
        using var process = new Process { StartInfo = info };
        if (!process.Start()) return Reply.Failure("process");
        try
        {
            // Do not send even one command byte until the process belongs to the job.
            using IDisposable group = attach(process);
            using var stop = cancellation.Register(() =>
            {
                group.Dispose();
                Terminate(process);
            });
            var discard = DrainAsync(process.StandardError.BaseStream, cancellation);
            byte[] bytes = Protocol.Encode(command);
            try
            {
                if (bytes.Length + 1 > Protocol.MaxBytes) return Reply.Failure("invalid_request");
                var input = process.StandardInput.BaseStream;
                await input.WriteAsync(bytes, cancellation).ConfigureAwait(false);
                await input.WriteAsync(Newline, cancellation).ConfigureAwait(false);
                await input.FlushAsync(cancellation).ConfigureAwait(false);
                process.StandardInput.Close();
            }
            finally
            {
                CryptographicOperations.ZeroMemory(bytes);
            }

            byte[] output = new byte[Protocol.MaxBytes + 1];
            try
            {
                int size = 0;
                while (true)
                {
                    int n = await process.StandardOutput.BaseStream.ReadAsync(output.AsMemory(size), cancellation)
                        .ConfigureAwait(false);
                    if (n == 0) break;
                    size += n;
                    if (size > Protocol.MaxBytes) throw new InvalidDataException();
                }
                await process.WaitForExitAsync(cancellation).ConfigureAwait(false);
                await discard.ConfigureAwait(false);
                cancellation.ThrowIfCancellationRequested();
                return Protocol.Decode(output.AsSpan(0, size), process.ExitCode);
            }
            finally
            {
                CryptographicOperations.ZeroMemory(output);
            }
        }
        finally
        {
            Terminate(process);
        }
    }

    private static async Task DrainAsync(Stream errors, CancellationToken cancellation)
    {
        try
        {
            await errors.CopyToAsync(Stream.Null, cancellation).ConfigureAwait(false);
        }
        catch (Exception error) when (error is IOException or OperationCanceledException or ObjectDisposedException)
        {
            // No raw collector output enters application messages or logs.
        }
    }

    private static void Terminate(Process process)
    {
        try
        {
            if (!process.HasExited) process.Kill(entireProcessTree: true);
        }
        catch (Exception error) when (error is InvalidOperationException or Win32Exception or
            AggregateException or NotSupportedException)
        {
            // Closing the owning Windows job is the primary shutdown path.
        }
    }
}
