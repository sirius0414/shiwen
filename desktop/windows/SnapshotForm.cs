namespace Shiwen.Tray;

internal sealed partial class SettingsForm
{
    private void ChooseSnapshot()
    {
        if (SnapshotActive || ChoosingExecutable || _sync.Busy || !_sync.CanSync ||
            SelectedScope() is not { CanImport: true } selected) return;

        SnapshotActive = true;
        SnapshotModeChanged?.Invoke();
        try
        {
            using var picker = new OpenFileDialog
            {
                Title = _copy.T("Choose one personal ChatGPT export", "选择一份个人 ChatGPT 导出文件"),
                Filter = "JSON / ZIP (*.json, *.zip)|*.json;*.zip|JSON (*.json)|*.json|ZIP (*.zip)|*.zip",
                AddExtension = false,
                RestoreDirectory = true,
                AddToRecent = false,
                Multiselect = false,
                CheckFileExists = true,
                DereferenceLinks = false
            };
            if (picker.ShowDialog(this) != DialogResult.OK) return;
            string file = picker.FileName;
            if (SnapshotSelection.FileLimit(file) == 0 || !LocalFiles.Allowed(file))
            {
                _sync.Report("invalid_snapshot");
                return;
            }
            if (SnapshotSelection.FileIssue(file, new FileInfo(file).Length) is string issue)
            {
                _sync.Report(issue);
                return;
            }
            string notice = _copy.T(
                "Confirm this export contains only your own personal conversations. Do not use organizational, mixed or other people's data. Shiwen checks access online and redacts the preview on this PC. The preview sends no file content or path.",
                "请确认导出文件仅含你本人的个人对话。请勿使用组织、混合或他人的资料。拾问会联网核验权限，在本机生成脱敏预览。预览时不上传文件内容或路径。");
            if (Path.GetExtension(file).Equals(".zip", StringComparison.OrdinalIgnoreCase))
                notice += "\n\n" + _copy.T(
                    "Only conversations.json or its numbered parts are read from the ZIP, up to 128 MiB in total after decompression.",
                    "仅从 ZIP 中读取 conversations.json 或对应的编号分片，解压后合计不得超过 128 MiB。");
            string prompt = _copy.T("Preview the current branches?", "预览当前分支？");
            if (!Confirm($"{selected.Label}\n\n{notice}\n\n{prompt}") || !_sync.CanSync) return;
            using var selection = new SnapshotSelection(selected, file);
            using var preview = new SnapshotForm(_sync, _copy, selected.Label, selection);
            preview.ShowDialog(this);
        }
        catch (Exception error) when (LoginRegistration.Denied(error) ||
            error is ArgumentException or NotSupportedException or System.ComponentModel.Win32Exception)
        {
            if (!IsDisposed) _sync.Report("invalid_snapshot");
        }
        finally
        {
            SnapshotActive = false;
            if (!IsDisposed) SnapshotModeChanged?.Invoke();
        }
    }
}

internal sealed class SnapshotForm : Form
{
    private readonly SyncCoordinator _sync;
    private readonly Copy _copy;
    private readonly SnapshotSelection _selection;
    private readonly string _source;
    private readonly Label _notice = TextLabel();
    private readonly Label _status = TextLabel();
    private readonly Label _summary = TextLabel();
    private readonly CheckedListBox _list = new()
    {
        Dock = DockStyle.Fill,
        IntegralHeight = false,
        HorizontalScrollbar = true,
        CheckOnClick = false
    };
    private readonly TextBox _details = new()
    {
        Dock = DockStyle.Fill,
        ReadOnly = true,
        Multiline = true,
        ScrollBars = ScrollBars.Vertical
    };
    private readonly Button _back = ActionButton();
    private readonly Button _next = ActionButton();
    private readonly Button _send = ActionButton();
    private readonly Button _close = ActionButton();
    private bool _busy;
    private bool _finished;
    private bool _rendering;

    internal SnapshotForm(SyncCoordinator sync, Copy copy, string source, SnapshotSelection selection)
    {
        _sync = sync;
        _copy = copy;
        _selection = selection;
        _source = source;
        AutoScaleMode = AutoScaleMode.Dpi;
        AutoScaleDimensions = new SizeF(96, 96);
        MinimumSize = new Size(416, 480);
        ClientSize = new Size(690, 624);
        StartPosition = FormStartPosition.CenterParent;
        ShowInTaskbar = false;
        MinimizeBox = false;
        AccessibleName = Text = copy.T("Shiwen · Local preview", "拾问 · 本机预览");
        _notice.Text = copy.T(
            $"Source · {source}. Examine each redacted preview. Press Space to select up to 100 conversations. Only the current branches will be sent. This preview lasts up to 30 minutes.",
            $"来源 · {source}。请核对脱敏预览，按空格键勾选最多 100 个会话。仅发送当前分支，预览有效期最长 30 分钟。");
        _status.LiveSetting = System.Windows.Forms.Automation.AutomationLiveSetting.Polite;
        _summary.LiveSetting = System.Windows.Forms.Automation.AutomationLiveSetting.Polite;
        _list.AccessibleName = copy.T("Conversations · Space to select", "会话 · 按空格键勾选");
        _details.AccessibleName = copy.T("Redacted preview on this PC", "本机脱敏预览");
        _back.Text = copy.T("&Previous page", "上一页(&P)");
        _next.Text = copy.T("&Next page", "下一页(&N)");
        _send.Text = copy.T("&Upload selection…", "上传所选会话(&U)…");

        var panel = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 1,
            RowCount = 6,
            Padding = new Padding(16),
            AutoScroll = true
        };
        panel.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        var buttons = new FlowLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, WrapContents = true };
        buttons.Controls.AddRange([_back, _next, _send, _close]);
        Control[] controls = [_notice, _status, _list, _details, _summary, buttons];
        for (int index = 0; index < controls.Length; ++index)
        {
            panel.RowStyles.Add(index switch
            {
                2 => new RowStyle(SizeType.Percent, 62),
                3 => new RowStyle(SizeType.Percent, 38),
                _ => new RowStyle(SizeType.AutoSize)
            });
            panel.Controls.Add(controls[index], 0, index);
            controls[index].TabIndex = index;
        }
        panel.ClientSizeChanged += (_, _) =>
        {
            int width = Math.Max(160, panel.ClientSize.Width - panel.Padding.Horizontal - LogicalToDeviceUnits(18));
            _notice.MaximumSize = _status.MaximumSize = _summary.MaximumSize = new Size(width, 0);
        };
        Controls.Add(panel);
        _list.ItemCheck += Toggle;
        _list.SelectedIndexChanged += (_, _) => ShowDetails();
        _close.Click += (_, _) => Close();
        _send.Click += async (_, _) => await SendAsync();
        _back.Click += async (_, _) => await PageAsync(_selection.Offset - SnapshotSelection.PageSize);
        _next.Click += async (_, _) => await PageAsync(_selection.Offset + SnapshotSelection.PageSize);
        Shown += async (_, _) => await PageAsync(0);
        _sync.Changed += CheckAccess;
    }

    private static Button ActionButton() => new()
    {
        AutoSize = true,
        UseVisualStyleBackColor = true,
        Padding = new Padding(6, 3, 6, 3)
    };

    private static Label TextLabel() => new()
    {
        AutoSize = true,
        UseMnemonic = false,
        Margin = new Padding(3, 4, 3, 6)
    };

    private void CheckAccess()
    {
        if (!_busy && !_finished && !_sync.CanSync && !IsDisposed)
            Finish(_copy.Error("paused"));
    }

    private void ShowDetails()
    {
        if (_rendering || _finished) return;
        int row = _list.SelectedIndex;
        _details.Text = row >= 0 && row < _selection.Items.Length ? _selection.Items[row].Summary(_copy) : "";
    }

    private void Toggle(object? sender, ItemCheckEventArgs e)
    {
        if (_rendering) return;
        if (_busy || _finished || !_selection.Toggle(e.Index, e.NewValue == CheckState.Checked))
        {
            e.NewValue = e.CurrentValue;
            _status.Text = _copy.Error("snapshot_selection");
            return;
        }
        UpdateControls();
    }

    private void UpdateControls()
    {
        bool ready = !_busy && !_finished;
        _list.Enabled = ready;
        _send.Enabled = ready && _selection.Count > 0 && _sync.CanSync;
        _back.Enabled = ready && _selection.Offset > 0;
        _next.Enabled = ready && _selection.HasNext;
        _close.Text = _busy ? _copy.T("&Cancel", "取消(&C)") : _copy.T("&Close", "关闭(&C)");
        if (_finished || _busy) return;
        int page = _selection.Offset / SnapshotSelection.PageSize + 1;
        long pages = Math.Max(1, (_selection.Total + 19L) / SnapshotSelection.PageSize);
        _status.Text = _copy.T(
            $"Page {page} of {pages} · {_selection.Total} available · {_selection.Skipped} skipped",
            $"第 {page} 页，共 {pages} 页 · 可选 {_selection.Total} 个 · 跳过 {_selection.Skipped} 个");
        if (_selection.Skipped > 0 || _selection.Items.Any(item => item.Partial))
            _status.Text += Environment.NewLine + _copy.SnapshotTime;
        _summary.Text = _copy.T(
            $"Selected across pages · {_selection.Count} conversations, {_selection.Messages} messages",
            $"跨页已选 · {_selection.Count} 个会话，{_selection.Messages} 条消息");
    }

    private void ClearPreview()
    {
        _rendering = true;
        _list.Items.Clear();
        _details.Clear();
        _summary.Text = string.Empty;
        _rendering = false;
    }

    private void Finish(string text)
    {
        _busy = false;
        _finished = true;
        _selection.Dispose();
        ClearPreview();
        _notice.Text = _source;
        _status.Text = text;
        _list.Visible = _details.Visible = _back.Visible = _next.Visible = _send.Visible = false;
        UpdateControls();
        _close.Focus();
    }

    private async Task PageAsync(int offset)
    {
        if (_busy || _finished) return;
        _busy = true;
        ClearPreview();
        _status.Text = _copy.T("Checking access and preparing the local preview…", "正在核验权限并生成本机预览…");
        UpdateControls();
        Reply page = await _sync.RunAsync(_selection.Preview(offset));
        if (IsDisposed || Disposing) return;
        if (!page.Ok)
        {
            Finish(page.Code == "cancelled"
                ? _copy.T("Preview cancelled. No messages were sent.", "预览已取消，未上传消息。")
                : _copy.SnapshotError(page.Code, _sync));
            return;
        }
        if (!_selection.AcceptPage(page, offset)) { Finish(_copy.Error("protocol")); return; }
        if (_selection.Total == 0)
        {
            var empty = _copy.T($"No eligible current branches. Skipped {_selection.Skipped} records.",
                $"没有符合条件的当前分支，已跳过 {_selection.Skipped} 项。");
            Finish(_selection.Skipped > 0 ? empty + Environment.NewLine + _copy.SnapshotTime : empty);
            return;
        }
        _busy = false;
        _rendering = true;
        _list.BeginUpdate();
        for (int i = 0; i < _selection.Items.Length; ++i)
        {
            var item = _selection.Items[i];
            _list.Items.Add($"{offset + i + 1}. {item.DisplayTitle(_copy)}", _selection.Selected(i));
        }
        _list.EndUpdate();
        _rendering = false;
        _list.SelectedIndex = 0;
        ShowDetails();
        UpdateControls();
        _list.Focus();
    }

    private async Task SendAsync()
    {
        if (_busy || _finished || !_sync.CanSync || _selection.Count == 0) return;
        string prompt = _copy.T(
            $"Send only the current branches of {_selection.Count} personal conversations ({_selection.Messages} messages) to this source? Shiwen will not reread this file automatically.",
            $"确认仅向此来源上传所选 {_selection.Count} 个个人会话的当前分支（{_selection.Messages} 条消息）？拾问不会自动重新读取此文件。");
        if (MessageBox.Show(this, $"{_source}\n\n{prompt}", Text, MessageBoxButtons.YesNo,
                MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes ||
            _finished || !_sync.CanSync) return;

        _busy = true;
        ClearPreview();
        _status.Text = _copy.T("Sending selected conversations…", "正在上传选定的会话…");
        UpdateControls();
        var request = _selection.ConfirmUpload();
        Reply result = await _sync.RunAsync(request);
        if (IsDisposed || Disposing) return;
        Finish(_copy.SnapshotReceipt(result, request.ExpectedMessages, _sync));
    }

    protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
    {
        if (keyData == Keys.Escape) { Close(); return true; }
        return base.ProcessCmdKey(ref msg, keyData);
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        if (e.CloseReason == CloseReason.UserClosing && _busy)
        {
            _sync.CancelSnapshot();
            e.Cancel = true;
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
        if (disposing)
        {
            _sync.Changed -= CheckAccess;
            _selection.Dispose();
        }
        base.Dispose(disposing);
    }
}
