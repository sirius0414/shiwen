using System.ComponentModel;
using System.Diagnostics;
using System.Security;

namespace Shiwen.Tray;

internal static class Program
{
    [STAThread]
    private static void Main(string[] args)
    {
        if (args is ["--check-installation"])
        {
            bool valid = InstallationCheck.RunAsync(AppContext.BaseDirectory, WindowsJob.Attach)
                .GetAwaiter().GetResult();
            Environment.ExitCode = valid ? 0 : 1;
            return;
        }
        if (args.Length != 0 && args is not ["--at-login"])
        {
            Environment.ExitCode = 2;
            return;
        }
        ApplicationConfiguration.Initialize();
        Application.SetColorMode(SystemColorMode.System);
        Application.SetUnhandledExceptionMode(UnhandledExceptionMode.ThrowException);
        bool atLogin = args is ["--at-login"];
        try
        {
            var options = new NamedWaitHandleOptions { CurrentUserOnly = true, CurrentSessionOnly = true };
            using var reveal = new EventWaitHandle(false, EventResetMode.AutoReset, "Shiwen.Tray.Reveal",
                options, out bool first);
            if (!first)
            {
                if (!atLogin) reveal.Set();
                return;
            }
            using var stops = new SyncStops(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData));
            string collector = Path.Combine(AppContext.BaseDirectory, "collector", "shiwen-client.exe");
            var sync = new SyncCoordinator(new CollectorProcess(collector, WindowsJob.Attach,
                WindowsPreferences.LoadCodex), stops);
            var login = new LoginRegistration(new WindowsPreferences(), Environment.ProcessPath ?? "");
            using var context = new TrayContext(sync, login, reveal, atLogin);
            Application.Run(context);
        }
        catch (Exception error) when (error is Win32Exception or SecurityException or UnauthorizedAccessException
            or IOException or InvalidOperationException or WaitHandleCannotBeOpenedException)
        {
            var copy = new Copy(WindowsPreferences.LoadLanguage());
            MessageBox.Show(copy.T("This instance of Shiwen stopped. Close any other Shiwen tray session and check the installation and local folder permissions.",
                    "本次拾问已停止。请退出其他登录会话中的拾问托盘，检查安装和本机文件夹权限。"), copy.App,
                MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}

internal sealed class TrayContext : ApplicationContext
{
    private readonly SyncCoordinator _sync;
    private readonly Copy _copy = new(WindowsPreferences.LoadLanguage());
    private readonly SettingsForm _form;
    private readonly ContextMenuStrip _menu = new();
    private readonly NotifyIcon _tray = new();
    private readonly System.Windows.Forms.Timer _timer = new();
    private readonly Icon _ready = Appearance.TrayIcon(Indicator.Ready);
    private readonly Icon _paused = Appearance.TrayIcon(Indicator.Paused);
    private readonly Icon _attention = Appearance.TrayIcon(Indicator.Attention);
    private readonly ToolStripMenuItem _status = new();
    private readonly ToolStripMenuItem _open = new();
    private readonly ToolStripMenuItem _syncNow = new();
    private readonly ToolStripMenuItem _pause = new();
    private readonly ToolStripMenuItem _settings = new();
    private readonly ToolStripMenuItem _quit = new();
    private readonly RegisteredWaitHandle _onReveal;
    private readonly TickSchedule _schedule = new();
    private bool _exiting;

    internal TrayContext(SyncCoordinator sync, LoginRegistration login, WaitHandle reveal, bool atLogin)
    {
        _sync = sync;
        _form = new SettingsForm(sync, _copy, login, ExecuteAsync, SelectLanguage, ExitThread, _ready);
        _ = _form.Handle;
        _onReveal = ThreadPool.RegisterWaitForSingleObject(reveal, (_, _) =>
        {
            try
            {
                _form.BeginInvoke(() => { if (!_exiting) _form.Reveal(); });
            }
            catch (InvalidOperationException) { /* The window already closed. */ }
        }, null, Timeout.Infinite, false);

        _menu.Items.AddRange(new ToolStripItem[]
        {
            _status, new ToolStripSeparator(), _open, _syncNow, _pause,
            new ToolStripSeparator(), _settings, _quit
        });
        _status.Click += (_, _) => _form.Reveal();
        _settings.Click += (_, _) => _form.Reveal();
        _quit.Click += (_, _) => ExitThread();
        _open.Click += async (_, _) => await ExecuteAsync(Command.Open());
        _syncNow.Click += async (_, _) => await ExecuteAsync(Command.Sync());
        _pause.Click += async (_, _) => await ExecuteAsync(Command.Pause(!_sync.CollectionBlocked));
        _tray.ContextMenuStrip = _menu;
        _tray.MouseClick += (_, e) => { if (e.Button == MouseButtons.Left) _form.Reveal(); };
        _sync.Changed += UpdateView;
        _form.SnapshotModeChanged += SnapshotModeChanged;
        _timer.Tick += async (_, _) =>
        {
            if (_form.ChoosingExecutable || _form.SnapshotActive) return;
            _timer.Stop();
            if (!_sync.Busy && _sync.CanTick) await ExecuteAsync(Command.Tick());
        };
        UpdateView();
        _tray.Visible = true;
        if (!atLogin) _form.Reveal();
        Application.Idle += Start;
    }

    private async void Start(object? sender, EventArgs args)
    {
        Application.Idle -= Start;
        await ExecuteAsync(Command.Status());
    }

    private void SelectLanguage(Language language)
    {
        _copy.Language = language;
        if (!WindowsPreferences.SaveLanguage(language)) _sync.Report("language");
        _form.Localize();
        UpdateView();
    }

    private void SnapshotModeChanged()
    {
        if (_exiting) return;
        if (_form.SnapshotActive) _timer.Stop();
        else if (_sync.CanTick && !_sync.Busy)
        {
            _timer.Interval = _schedule.Remaining(DateTimeOffset.UtcNow);
            _timer.Start();
        }
        UpdateView();
    }

    private void UpdateView()
    {
        if (_exiting) return;
        _status.Text = _copy.Activity(_sync);
        _open.Text = _copy.Open;
        _syncNow.Text = _copy.Sync(_sync);
        _pause.Text = _copy.Toggle(_sync.CollectionBlocked);
        _settings.Text = _copy.T("Local se&ttings…", "本机设置(&T)…");
        _quit.Text = _copy.T("&Quit Shiwen", "退出拾问(&Q)");
        _open.Enabled = _sync.Paired && !_sync.Busy && !_form.SnapshotActive;
        _syncNow.Enabled = _sync.CanSync && !_sync.Busy && !_form.SnapshotActive;
        _pause.Enabled = _sync.Paired && (!_sync.Busy ||
            (!_sync.CollectionBlocked && _sync.Active is "tick" or "sync" or "preview" or "snapshot"));
        _tray.Text = $"{_copy.App} · {_status.Text}";
        _tray.Icon = _sync.Issue != null || _sync.LastSyncIssue != null || _sync.PendingStop != SyncStop.None
            ? _attention : _sync.CollectionBlocked ? _paused : _ready;
        _form.Render();
    }

    private async Task ExecuteAsync(Command request)
    {
        if (_exiting || (_form.ChoosingExecutable && request.UsesCodex) ||
            (_form.SnapshotActive && request.Action != "configure")) return;
        _timer.Stop();
        bool couldTick = _sync.CanTick;
        Reply reply = await _sync.RunAsync(request);
        if (_exiting || reply.Code == "cancelled") return;
        if (request.StopsCollection && _sync.PendingStop != SyncStop.None && !_form.SnapshotActive)
            _form.Reveal();
        if (request.Action == "open" && reply.Ok) OpenBrowser(reply.Server);
        if (_schedule.After(request, reply, _sync, couldTick, DateTimeOffset.UtcNow) is not int delay) return;
        _timer.Interval = delay;
        _timer.Start();
    }

    private void OpenBrowser(string? value)
    {
        if (Protocol.Origin(value) is not string origin)
        {
            _sync.Report("invalid_server");
            return;
        }
        try
        {
            using var browser = Process.Start(new ProcessStartInfo(origin) { UseShellExecute = true });
        }
        catch (Exception error) when (error is InvalidOperationException or Win32Exception or SecurityException)
        {
            _sync.Report("browser");
        }
    }

    protected override void ExitThreadCore()
    {
        Stop();
        base.ExitThreadCore();
    }

    private void Stop()
    {
        if (_exiting) return;
        _exiting = true;
        _onReveal.Unregister(null);
        Application.Idle -= Start;
        _timer.Stop();
        _sync.Changed -= UpdateView;
        _form.SnapshotModeChanged -= SnapshotModeChanged;
        _sync.Dispose();
        _tray.Visible = false;
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            Stop();
            _timer.Dispose();
            _tray.Dispose();
            _menu.Dispose();
            _form.Dispose();
            _ready.Dispose();
            _paused.Dispose();
            _attention.Dispose();
        }
        base.Dispose(disposing);
    }
}
