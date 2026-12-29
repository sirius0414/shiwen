namespace Shiwen.Tray;

internal sealed partial class SettingsForm
{
    private readonly TableLayoutPanel _access = Stack();
    private readonly Button _manageAccess = Button();
    private readonly Button _stopReview = Button();
    private readonly Button _stopLookup = Button();
    private readonly CheckBox _reviewAccess = Toggle();
    private readonly CheckBox _lookupAccess = Toggle();
    private Label _accessNote = null!;
    private Label _accessHelp = null!;
    private ScopeInfo? _permissionScope;
    private bool _expanded;

    private string ReviewNotice => _copy.T(
        "Enable review reminders in this personal Codex project. After you set up and trust the local hook, a due reminder can appear on your first regular question. Shiwen never starts a session.",
        "允许在此个人 Codex 项目中提醒复习。配置并信任本机钩子后，到达提醒时间时，你首次发起普通提问才可能看到提醒。拾问不会主动开启会话。");

    private string LookupNotice => _copy.T(
        "Allow Codex to query your library in this personal project. Disabling lookup or revoking this PC stops future queries. Content already sent to Codex cannot be recalled.",
        "允许此个人项目中的 Codex 查询知识库。关闭查库或撤销本机权限可阻止后续查询，已发送给 Codex 的内容无法收回。");

    private void AddAccessControls()
    {
        _accessNote = Label();
        _accessHelp = Label();
        Add(_access, _accessNote, _reviewAccess, _lookupAccess, _accessHelp, Row(_stopReview, _stopLookup));
        _access.Visible = false;
        Add(_projects, Row(_manageAccess), _access);
        _manageAccess.Click += (_, _) =>
        {
            _expanded = !_expanded;
            _access.Visible = _expanded;
            LocalizeAccess();
        };
        _reviewAccess.Click += async (_, _) => await ToggleAccessAsync(Access.Review);
        _lookupAccess.Click += async (_, _) => await ToggleAccessAsync(Access.Lookup);
        _stopReview.Click += async (_, _) => await StopAllAsync(Access.Review);
        _stopLookup.Click += async (_, _) => await StopAllAsync(Access.Lookup);
    }

    private void LocalizeAccess()
    {
        _manageAccess.Text = _expanded
            ? _copy.T("Hide Cod&ex permissions", "收起 Codex 项目权限(&E)")
            : _copy.T("Cod&ex project permissions…", "Codex 项目权限(&E)…");
        _reviewAccess.Text = _copy.T("Review reminders in this pro&ject", "在此项目中提醒复习(&J)");
        _lookupAccess.Text = _copy.T("Library &lookup in this project", "允许此项目查库(&L)");
        _stopReview.Text = _copy.T("Stop all reminders on this PC…", "关闭本机全部复习提醒…");
        _stopLookup.Text = _copy.T("Stop all lookup on this PC…", "关闭本机全部查库…");
        _accessHelp.LiveSetting = System.Windows.Forms.Automation.AutomationLiveSetting.Polite;
        _reviewAccess.AccessibleDescription = ReviewNotice;
        _lookupAccess.AccessibleDescription = LookupNotice;
        ShowAccess(SelectedScope());
    }

    private void ShowAccess(ScopeInfo? scope)
    {
        if (!ReferenceEquals(scope, _permissionScope))
        {
            _permissionScope = scope;
            _reviewAccess.Checked = scope?.AllowReview == true;
            _lookupAccess.Checked = scope?.AllowLookup == true;
        }
        bool codex = scope?.Kind == "codex";
        _reviewAccess.Visible = _lookupAccess.Visible = codex;
        _reviewAccess.Enabled = CanToggle(scope, Access.Review);
        _lookupAccess.Enabled = CanToggle(scope, Access.Lookup);
        _stopReview.Enabled = _stopLookup.Enabled = !_sync.Busy || _sync.Active is "sync" or "tick";
        _accessHelp.Text = _sync.LastStopped switch
        {
            "review" => _copy.T("Codex reminders are off for all projects on this PC.", "已关闭本机所有项目的 Codex 复习提醒。"),
            "lookup" => _copy.T("Codex lookup is off for all projects on this PC.", "已关闭本机所有项目的 Codex 查库。"),
            _ => _copy.T("Enabling requires server access. Both controls below work offline.",
                "开启权限需服务端授权。下方两个选项均支持离线关闭。")
        };
        _accessNote.Text = !codex
            ? _copy.T("Check the connection and select a personal Codex source to manage a project.",
                "请检查连接并选择个人 Codex 来源，以管理项目权限。")
            : scope!.Bound
            ? _copy.T("These permissions are local to the selected project.",
                "以下权限仅适用于所选的本机项目。")
            : _copy.T("Optional. Selected permissions take effect once you confirm the folder.",
                "以下权限均可选。勾选后，需再确认项目目录才会生效。");
    }

    private bool CanToggle(ScopeInfo? scope, Access access) =>
        scope?.Kind == "codex" && !_sync.Busy && !ChoosingExecutable &&
        (scope.CanAllow(access) || scope.Allowed(access));

    private async Task ToggleAccessAsync(Access access)
    {
        if (SelectedScope() is not { } scope || !CanToggle(scope, access)) return;
        if (!scope.Bound && !scope.Allowed(access))
        {
            var control = access == Access.Review ? _reviewAccess : _lookupAccess;
            control.Checked = !control.Checked;
            return;
        }
        if (scope.Allowed(access))
        {
            await _run(Command.Stop(access, scope.Id));
            return;
        }
        string notice = access == Access.Review ? ReviewNotice : LookupNotice;
        if (Confirm($"{notice}\n\n{scope.Label}"))
            await _run(Command.Authorize(scope, access));
    }

    private async Task StopAllAsync(Access access)
    {
        string text = access == Access.Review
            ? _copy.T("Stop Codex review reminders for every project on this PC?",
                "关闭本机所有项目的 Codex 复习提醒？")
            : _copy.T("Stop Codex lookup for every project on this PC? Previously shared content cannot be recalled.",
                "关闭本机所有项目的 Codex 查库？已发送的内容无法收回。");
        if (Confirm(text)) await _run(Command.Stop(access));
    }
}
