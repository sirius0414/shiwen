using System.Windows.Forms.Automation;

namespace Shiwen.Tray;

internal sealed partial class SettingsForm : Form
{
    private readonly SyncCoordinator _sync;
    private readonly Copy _copy;
    private readonly LoginRegistration _login;
    private readonly Func<Command, Task> _run;
    private readonly List<Label> _labels = [];
    private readonly ComboBox _language = Choices();
    private readonly ComboBox _sources = Choices();
    private readonly TextBox _address = new() { Dock = DockStyle.Fill, MaxLength = 2048 };
    private readonly TextBox _code = new() { Dock = DockStyle.Fill, UseSystemPasswordChar = true, MaxLength = 512 };
    private readonly Button _pair = Button();
    private readonly Button _retryLocal = Button();
    private readonly Button _retryStop = Button();
    private readonly Button _open = Button();
    private readonly Button _syncNow = Button();
    private readonly Button _refresh = Button();
    private readonly Button _pause = Button();
    private readonly Button _bind = Button();
    private readonly Button _snapshot = Button();
    private readonly Button _unpair = Button();
    private readonly Button _selectCodex = Button();
    private readonly Button _resetCodex = Button();
    private readonly Button _hide = Button();
    private readonly Button _quit = Button();
    private readonly CheckBox _background = Toggle();
    private readonly CheckBox _startup = Toggle();
    private readonly TableLayoutPanel _connection = Stack();
    private readonly TableLayoutPanel _projects = Stack();
    private readonly Label _activity, _details, _error, _serverLabel, _codeLabel;
    private readonly Label _sourceLabel, _projectNote, _loginNote, _languageLabel, _trayNote;
    private readonly Label _codexNote;
    private readonly Font _titleFont;
    private readonly Font _sectionFont;
    private IReadOnlyList<ScopeInfo>? _lastScopes;
    private bool _lastSourcesLoaded;
    private bool _closing;
    private CodexSelection _selection = WindowsPreferences.LoadCodex();
    internal bool ChoosingExecutable { get; private set; }
    internal bool SnapshotActive { get; private set; }
    internal event Action? SnapshotModeChanged;

    internal SettingsForm(SyncCoordinator sync, Copy copy, LoginRegistration login,
        Func<Command, Task> run, Action<Language> setLanguage, Action quit, Icon icon)
    {
        _sync = sync;
        _copy = copy;
        _login = login;
        _run = run;
        Icon = icon;
        AutoScaleMode = AutoScaleMode.Dpi;
        AutoScaleDimensions = new SizeF(96, 96);
        MinimumSize = new Size(380, 340);
        ClientSize = new Size(576, 654);
        StartPosition = FormStartPosition.CenterScreen;
        _titleFont = new Font(Font.FontFamily, 16, FontStyle.Bold);
        _sectionFont = new Font(Font, FontStyle.Bold);

        var outer = new Panel { Dock = DockStyle.Fill, AutoScroll = true, Padding = new Padding(22, 16, 22, 20) };
        var stack = Stack();
        stack.Dock = DockStyle.Top;
        outer.Controls.Add(stack);
        Controls.Add(outer);

        _activity = Label(_titleFont);
        _activity.LiveSetting = AutomationLiveSetting.Polite;
        _details = Label();
        _details.LiveSetting = AutomationLiveSetting.Polite;
        _error = Label(_sectionFont);
        _error.LiveSetting = AutomationLiveSetting.Polite;
        _serverLabel = Label(_sectionFont);
        _codeLabel = Label();
        _sourceLabel = Label(_sectionFont);
        _projectNote = Label();
        _codexNote = Label();
        _loginNote = Label();
        _languageLabel = Label(_sectionFont);
        _trayNote = Label();

        Add(stack, _activity, _details, _error, _retryStop);
        Add(_connection, _serverLabel, _address, _codeLabel, _code, Row(_pair, _retryLocal));
        Add(_projects, Row(_open, _refresh), Row(_syncNow, _pause), _sourceLabel, _sources, _projectNote);
        AddAccessControls();
        Add(_projects, Row(_bind, _snapshot, _unpair), _background);
        Add(stack, _connection, _projects, _codexNote, Row(_selectCodex, _resetCodex),
            _startup, _loginNote, _languageLabel, _language, _trayNote,
            Row(_hide, _quit));
        _language.Items.AddRange(["System / 跟随系统", "简体中文", "English"]);
        _language.SelectedIndex = (int)_copy.Language;
        _language.SelectionChangeCommitted += (_, _) => setLanguage((Language)_language.SelectedIndex);
        _pair.Click += async (_, _) => await PairAsync();
        _retryLocal.Click += async (_, _) => await _run(Command.Status());
        _retryStop.Click += async (_, _) =>
        {
            if (_sync.PendingStop != SyncStop.None) await _run(Command.RetryStop(_sync.PendingStop));
        };
        _open.Click += async (_, _) => await _run(Command.Open());
        _syncNow.Click += async (_, _) => await _run(Command.Sync());
        _pause.Click += async (_, _) => await _run(Command.Pause(!_sync.CollectionBlocked));
        _refresh.Click += async (_, _) => await _run(Command.Refresh());
        _sources.SelectedIndexChanged += (_, _) => ShowSource();
        _bind.Click += async (_, _) => await BindAsync();
        _snapshot.Click += (_, _) => ChooseSnapshot();
        _unpair.Click += async (_, _) => await UnpairAsync();
        _selectCodex.Click += async (_, _) => await SelectCodexAsync();
        _resetCodex.Click += (_, _) => ResetCodex();
        _background.Click += async (_, _) => await _run(Command.AllowBackground(!_sync.Background));
        _startup.Click += (_, _) =>
        {
            if (!_login.Apply(!_startup.Checked)) _sync.Report("login");
            ShowLogin();
        };
        _hide.Click += (_, _) => Close();
        _quit.Click += (_, _) => quit();
        outer.ClientSizeChanged += (_, _) =>
        {
            int width = Math.Max(140, outer.ClientSize.Width - outer.Padding.Horizontal - Scale(22));
            foreach (var label in _labels) label.MaximumSize = new Size(width, 0);
            _background.MaximumSize = _startup.MaximumSize = new Size(width, 0);
            _reviewAccess.MaximumSize = _lookupAccess.MaximumSize = new Size(width, 0);
        };
        Shown += (_, _) =>
        {
            Rectangle area = Screen.FromControl(this).WorkingArea;
            if (Height > area.Height) Height = Math.Max(MinimumSize.Height, area.Height - Scale(24));
            if (Top < area.Top || Bottom > area.Bottom) Top = area.Top;
        };
        Localize();
    }

    private int Scale(int units) => LogicalToDeviceUnits(units);

    private static TableLayoutPanel Stack()
    {
        var result = new TableLayoutPanel
        {
            AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink,
            ColumnCount = 1,
            GrowStyle = TableLayoutPanelGrowStyle.AddRows,
            Dock = DockStyle.Fill,
            Margin = Padding.Empty,
            Padding = Padding.Empty
        };
        result.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        return result;
    }

    private static void Add(TableLayoutPanel column, params Control[] controls)
    {
        foreach (var control in controls)
        {
            int row = column.RowCount++;
            column.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            control.TabIndex = row;
            column.Controls.Add(control, 0, row);
        }
    }

    private static FlowLayoutPanel Row(params Control[] controls)
    {
        var row = new FlowLayoutPanel
        {
            AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink,
            Margin = new Padding(0, 3, 0, 4),
            Dock = DockStyle.Fill,
            WrapContents = true
        };
        row.Controls.AddRange(controls);
        return row;
    }

    private static Button Button() => new()
    {
        AutoSize = true,
        AutoSizeMode = AutoSizeMode.GrowAndShrink,
        Padding = new Padding(8, 4, 8, 4),
        UseVisualStyleBackColor = true
    };

    private static ComboBox Choices() => new()
    {
        DropDownStyle = ComboBoxStyle.DropDownList,
        Dock = DockStyle.Fill,
        MaxDropDownItems = 8
    };

    private static CheckBox Toggle() => new()
    {
        AutoCheck = false,
        AutoSize = true,
        UseVisualStyleBackColor = true,
        Margin = new Padding(3, 12, 3, 3)
    };

    private Label Label(Font? customFont = null)
    {
        var label = new Label
        {
            AutoSize = true,
            UseMnemonic = false,
            Margin = new Padding(3, customFont == null ? 3 : 11, 3, 5),
            Font = customFont ?? Font
        };
        _labels.Add(label);
        return label;
    }

    internal void Reveal()
    {
        ShowLogin();
        _selection = WindowsPreferences.LoadCodex();
        ShowCodex();
        if (!Visible) Show();
        if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
        Activate();
        if (!_sync.Paired) _address.Focus();
    }

    internal void Localize()
    {
        string T(string a, string b) => _copy.T(a, b);
        AccessibleName = Text = _copy.Title;
        _address.AccessibleName = _serverLabel.Text = T("Server address", "服务端地址");
        _address.PlaceholderText = T("HTTPS or local loopback", "HTTPS 或本机回环地址");
        _code.AccessibleName = _codeLabel.Text = T("One-time pairing code", "一次性配对码");
        _pair.Text = T("&Pair this PC", "配对本机(&P)");
        _retryLocal.Text = T("&Reload local status", "重新检查本机状态(&R)");
        _language.AccessibleName = _languageLabel.Text = T("Language · 语言", "语言 · Language");
        _sources.AccessibleName = _sourceLabel.Text = T("Sources on this PC", "本机来源");
        _open.Text = _copy.Open;
        _refresh.Text = _copy.Refresh;
        _bind.Text = T("Choose &folder…", "选择项目目录(&F)…");
        _snapshot.Text = T("Preview &JSON or ZIP…", "预览 JSON 或 ZIP(&J)…");
        _unpair.Text = T("&Disconnect…", "解除配对(&D)…");
        _selectCodex.Text = T("Choose codex.e&xe…", "选择 codex.exe(&X)…");
        _resetCodex.Text = T("&Use PATH…", "改用 PATH(&U)…");
        LocalizeAccess();
        _background.Text = T("Allow &background sync while Shiwen is running",
            "允许拾问运行时在后台同步(&B)");
        _startup.Text = T("Launch at Windows sign-&in", "登录 Windows 时启动(&I)");
        _hide.Text = T("Close settings", "关闭设置");
        _quit.Text = T("&Quit Shiwen", "退出拾问(&Q)");
        _hide.AccessibleDescription = T("Leave Shiwen running in the system tray.", "保留系统托盘中的拾问。");
        _quit.AccessibleDescription = T("Stop collection on this PC.", "停止本机采集。");
        _trayNote.Text = T("Closing settings leaves Shiwen in the tray. Quitting stops sync on this PC.",
            "关闭设置后，拾问保留在系统托盘。退出拾问会停止本机同步。");
        _lastScopes = null;
        ShowLogin();
        Render();
    }

    private void ShowLogin()
    {
        LoginState registration = _login.Read();
        _startup.Checked = registration == LoginState.Registered;
        _startup.Enabled = registration is LoginState.Off or LoginState.Registered;
        _loginNote.Text = _copy.Login(registration);
    }

    internal void Render()
    {
        SuspendLayout();
        _activity.Text = _copy.Activity(_sync);
        _details.Text = _copy.Details(_sync);
        _syncNow.Text = _copy.Sync(_sync);
        _error.Text = _copy.Warning(_sync);
        _retryStop.Text = _copy.RetryStop;
        _retryStop.Visible = _sync.Paired && _sync.PendingStop != SyncStop.None && !_sync.Busy;
        if (!_sync.Busy && _copy.StopNotice(_sync) is { Length: > 0 } notice)
            _error.Text = _error.Text.Length == 0 ? notice : notice + Environment.NewLine + _error.Text;
        _error.Visible = _error.Text.Length != 0;
        _projects.Visible = _sync.Paired;
        _connection.Visible = !_sync.Paired;
        if (_sync.Paired) { _address.Clear(); _code.Clear(); }
        _pair.Enabled = _address.Enabled = _code.Enabled = _retryLocal.Enabled = !_sync.Busy;
        _open.Enabled = _refresh.Enabled = _unpair.Enabled = !_sync.Busy;
        _syncNow.Enabled = _sync.CanSync && !_sync.Busy && !ChoosingExecutable;
        _pause.Text = _copy.Toggle(_sync.CollectionBlocked);
        _pause.Enabled = !_sync.Busy || (!_sync.CollectionBlocked && _sync.Active is "tick" or "sync");
        _background.Checked = _sync.Background;
        _background.Enabled = !_sync.Busy || (_sync.Background && _sync.Active == "tick");
        _sources.Enabled = !_sync.Busy && _sync.Scopes.Count != 0;
        AcceptButton = _sync.Paired ? null : _pair;
        if (!ReferenceEquals(_lastScopes, _sync.Scopes) || _lastSourcesLoaded != _sync.SourcesLoaded)
        {
            string? selected = SelectedScope()?.Id;
            _lastScopes = _sync.Scopes;
            _lastSourcesLoaded = _sync.SourcesLoaded;
            _sources.BeginUpdate();
            _sources.Items.Clear();
            int index = -1;
            foreach (ScopeInfo scope in _sync.Scopes)
            {
                int next = _sources.Items.Add(_copy.Source(scope));
                if (scope.Id == selected || (index < 0 && scope.CanBind)) index = next;
            }
            if (_sources.Items.Count == 0)
                _sources.Items.Add(_sync.SourcesLoaded
                    ? _copy.T("No enabled sources for this PC", "此设备暂无已启用的来源")
                    : _copy.T("Check the connection to load sources", "请检查连接以加载来源"));
            _sources.SelectedIndex = Math.Max(index, 0);
            _sources.EndUpdate();
        }
        ShowSource();
        ShowCodex();
        ResumeLayout(performLayout: true);
    }

    private void ShowCodex()
    {
        _selectCodex.Enabled = !_sync.Busy && !ChoosingExecutable;
        _resetCodex.Enabled = _selectCodex.Enabled && _selection != CodexSelection.Default;
        _codexNote.Text = ChoosingExecutable
            ? _copy.T("Checking the selected file…", "正在检查所选文件…")
            : _selection == CodexSelection.Invalid
            ? _copy.T("Cannot read your Codex choice. Select it again to sync.", "无法读取已选的 Codex 程序，请重新选择后再同步。")
            : _selection == CodexSelection.Default
            ? _copy.T("Codex CLI · Using PATH. Choose the official program if Windows cannot find it.",
                "Codex 命令行程序 · 当前通过 PATH 查找。若找不到，可选择官方程序。")
            : _copy.T("Codex CLI · Using your selection. Choose it again after updates.",
                "Codex 命令行程序 · 使用本机已确认的文件，更新后请重新选择。");
    }

    private void SaveCodex(CodexSelection selection)
    {
        if (!WindowsPreferences.SaveCodex(selection)) _sync.Report("codex_selection");
        else if (_sync.Issue is "codex_selection" or "codex_unavailable") _sync.ClearIssue();
        _selection = WindowsPreferences.LoadCodex();
    }

    private void ResetCodex()
    {
        if (ChoosingExecutable || _sync.Busy) return;
        ChoosingExecutable = true;
        try
        {
            if (Confirm(_copy.T("Forget the selected file and use Codex from PATH for future syncs?",
                    "清除本机的文件选择，并在后续同步时使用 PATH 中的 Codex？")))
                SaveCodex(CodexSelection.Default);
        }
        finally
        {
            ChoosingExecutable = false;
            if (!IsDisposed) Render();
        }
    }

    private async Task SelectCodexAsync()
    {
        if (ChoosingExecutable || _sync.Busy) return;
        ChoosingExecutable = true;
        Render();
        try
        {
            using var picker = new OpenFileDialog
            {
                Title = _copy.T("Choose the official Codex executable", "选择官方 Codex 程序"),
                Filter = "Codex CLI (codex.exe)|codex.exe",
                RestoreDirectory = true,
                AddToRecent = false,
                CheckFileExists = true,
                DereferenceLinks = false
            };
            if (picker.ShowDialog(this) != DialogResult.OK) return;
            CodexSelection choice = await CodexSelection.FromFileAsync(picker.FileName);
            if (IsDisposed || !Visible) return;
            if (choice == CodexSelection.Invalid) { _sync.Report("codex_selection"); return; }
            string question = _copy.T(
                "Only choose the official CLI from a trusted installation. Allow this PC to run this file for authorized syncs? Shiwen saves the path and file fingerprint for your Windows account.",
                "请只选择可信来源安装的官方程序。允许本机在已授权的同步中运行这个文件吗？拾问将为当前 Windows 账号保存路径和文件指纹。");
            if (Confirm($"{question}\n\n{choice.FileName}\n\nSHA-256\n{choice.Digest}")) SaveCodex(choice);
        }
        catch (Exception error) when (LoginRegistration.Denied(error) ||
            error is ArgumentException or NotSupportedException or System.Security.Cryptography.CryptographicException)
        {
            if (!IsDisposed) _sync.Report("codex_selection");
        }
        finally
        {
            ChoosingExecutable = false;
            if (!IsDisposed) Render();
        }
    }

    private ScopeInfo? SelectedScope() => _lastScopes != null && _sources.SelectedIndex >= 0 &&
        _sources.SelectedIndex < _lastScopes.Count ? _lastScopes[_sources.SelectedIndex] : null;

    private void ShowSource()
    {
        ScopeInfo? current = SelectedScope();
        _snapshot.Visible = current?.Kind == "snapshot";
        _snapshot.Enabled = _sync.CanSync && !_sync.Busy && !ChoosingExecutable && !SnapshotActive &&
            current?.CanImport == true;
        _bind.Visible = current?.Kind != "snapshot";
        _access.Visible = _expanded;
        _bind.Enabled = !_sync.Busy && !ChoosingExecutable && current?.CanBind == true;
        ShowAccess(current);
        _projectNote.Text = current?.Kind switch
        {
            "snapshot" => _copy.T(
                "Choose one personal ChatGPT export. JSON up to 128 MiB or ZIP up to 2 GiB. Shiwen checks access online and previews current branches locally. Files are never read on a schedule.",
                "选择一份个人 ChatGPT 导出文件，JSON 最大 128 MiB，ZIP 最大 2 GiB。拾问会联网核验授权，在本机预览当前分支，不会定时读取文件。"),
            "codex" => _copy.T(
                "Choose a personal project. Background sync and lookup each need permission. Turning off lookup or revoking this PC stops future searches. Content already sent to Codex cannot be recalled.",
                "仅选择个人项目。后台同步和查库需要分别授权。关闭查库或撤销本机权限可阻止后续查询，已发送给 Codex 的内容无法收回。"),
            null => _copy.T("Manage access and sync times in the web app.", "请在网页中管理来源授权与同步时间。"),
            _ => _copy.T("Folder linking is available for Codex only. Check coverage on the web.",
                "仅 Codex 支持目录绑定，其他来源请在网页中查看收录范围。")
        };
    }

    private async Task PairAsync()
    {
        string? origin = Protocol.Origin(_address.Text.Trim());
        if (origin == null) { _sync.Report("invalid_server"); _address.Focus(); return; }
        string code = _code.Text.Trim();
        _code.Clear();
        if (code.Length == 0) { _sync.Report("invalid_pairing"); _code.Focus(); return; }
        await _run(Command.Pair(origin, code));
    }

    private async Task BindAsync()
    {
        if (SelectedScope() is not { CanBind: true } selected || ChoosingExecutable || _sync.Busy) return;
        bool? review = !selected.Bound && _reviewAccess.Checked && selected.CanReview ? true : null;
        bool? lookup = !selected.Bound && _lookupAccess.Checked && selected.CanLookup ? true : null;
        using var picker = new FolderBrowserDialog
        {
            Description = _copy.T("Choose a personal Codex project folder", "选择个人 Codex 项目目录"),
            UseDescriptionForTitle = true,
            ShowNewFolderButton = false,
            AddToRecent = false
        };
        if (picker.ShowDialog(this) != DialogResult.OK) return;
        string question = _copy.T(
            "Confirm that this folder belongs to your personal Codex project and may be read for sync.",
            "请确认所选目录属于你的个人 Codex 项目，并允许拾问在同步时读取。");
        if (review == true) question += "\n\n" + ReviewNotice;
        if (lookup == true) question += "\n\n" + LookupNotice;
        if (selected.Bound && (selected.AllowReview || selected.AllowLookup))
            question += "\n\n" + _copy.T("Existing permissions for this source will be kept.",
                "此来源已开启的本机授权将保留。");
        if (Confirm($"{question}\n\n{selected.Label}\n{picker.SelectedPath}"))
            await _run(Command.Bind(selected, picker.SelectedPath, review, lookup));
    }

    private async Task UnpairAsync()
    {
        string question = _copy.T(
            $"Disconnect this PC? This clears its folder links and {_sync.Pending} pending items. Revoke the device separately on the web.",
            $"解除本机配对？这会清除本机目录绑定和 {_sync.Pending} 个待补传项目。请另行在网页中撤销设备权限。");
        if (Confirm(question)) await _run(Command.Unpair());
    }

    private bool Confirm(string question) => MessageBox.Show(this, question, _copy.App,
        MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) == DialogResult.Yes;

    protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
    {
        if (keyData == Keys.Escape) { Close(); return true; }
        if (_sync.Paired)
        {
            switch (keyData)
            {
                case Keys.Control | Keys.R: _refresh.PerformClick(); return true;
                case Keys.Control | Keys.S: _syncNow.PerformClick(); return true;
                case Keys.Control | Keys.O: _open.PerformClick(); return true;
            }
        }
        return base.ProcessCmdKey(ref msg, keyData);
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        if (!_closing && e.CloseReason == CloseReason.UserClosing)
        {
            _code.Clear();
            e.Cancel = true;
            Hide();
        }
        base.OnFormClosing(e);
    }

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        Appearance.Apply(this);
    }

    protected override void Dispose(bool disposing)
    {
        _closing = true;
        if (disposing)
        {
            _titleFont.Dispose();
            _sectionFont.Dispose();
        }
        base.Dispose(disposing);
    }
}
