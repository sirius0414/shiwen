namespace Shiwen.Tray;

// The owner invokes operations on the UI thread. Child processes run one at a time.
internal sealed class SyncCoordinator(ICollector collector, ISyncStops? stops = null) : IDisposable
{
    private readonly SemaphoreSlim _gate = new(1, 1);
    private readonly CancellationTokenSource _lifetime = new();
    private CancellationTokenSource? _current;
    private bool _background;
    private long _stopGeneration;
    private bool _stopped;
    private bool _loaded;
    private int _backoff;

    internal event Action? Changed;
    internal bool Paired { get; private set; }
    internal bool Paused { get; private set; }
    internal SyncStop PendingStop { get; private set; } = stops?.Pending ?? SyncStop.None;
    internal bool StopSaveFailed { get; private set; }
    internal bool Background => _background && !PendingStop.HasFlag(SyncStop.Background);
    internal bool? Connected { get; private set; }
    internal long? LastSync { get; private set; }
    internal int Pending { get; private set; }
    internal bool InProgress { get; private set; }
    internal long ConfirmedUnits { get; private set; }
    internal long ConfirmedBatches { get; private set; }
    internal string? Issue { get; private set; }
    internal string? LastSyncIssue { get; private set; }
    internal bool SnapshotIssue { get; private set; }
    internal bool SourcesLoaded { get; private set; }
    internal string? LastStopped { get; private set; }
    internal string? Active { get; private set; }
    internal int NextCheck { get; private set; } = 300;
    internal IReadOnlyList<ScopeInfo> Scopes { get; private set; } = [];
    internal bool Busy => Active != null;
    internal bool CollectionBlocked => PendingStop.HasFlag(SyncStop.Pause) || Paused;
    internal bool CanSync => _loaded && Paired && !CollectionBlocked && !_stopped;
    internal bool CanTick => CanSync && Background;

    internal void ClearIssue() => Report(null);

    internal void CancelSnapshot()
    {
        if (Active is "preview" or "snapshot") _current?.Cancel();
    }

    internal void Report(string? issue)
    {
        Issue = issue;
        SnapshotIssue = false;
        Changed?.Invoke();
    }

    private void SaveStops(SyncStop value)
    {
        if (value == PendingStop && !StopSaveFailed) return;
        // Apply restrictions immediately. Never relax them until the change is durable.
        PendingStop |= value;
        try
        {
            stops?.Save(value);
            PendingStop = value;
            StopSaveFailed = false;
        }
        catch (Exception error) when (LoginRegistration.Denied(error))
        {
            StopSaveFailed = true;
        }
    }

    internal async Task<Reply> RunAsync(Command request)
    {
        if (_stopped) return Reply.Failure("cancelled");
        if (request.StopsCollection)
        {
            // A failed request to revoke a local permission must stay fail-closed.
            ++_stopGeneration;
            SaveStops(PendingStop | request.Controls);
            if (Active is "tick" or "sync" or "preview" or "snapshot") _current?.Cancel();
            Changed?.Invoke();
        }
        else if (request.Action == "stop" && Active is "tick" or "sync") _current?.Cancel();

        long generation = _stopGeneration;
        try
        {
            await _gate.WaitAsync(_lifetime.Token);
        }
        catch (OperationCanceledException)
        {
            return Reply.Failure("cancelled");
        }

        try
        {
            if (_stopped) return Reply.Failure("cancelled");
            if ((request.Collects || request.IsSnapshot) && !CanSync)
                return Reply.Failure(Paired ? "paused" : "unpaired");
            if (request.IsSnapshot && !Scopes.Any(s => s.Id == request.ScopeId && s.CanImport))
                return Reply.Failure("scope_denied");
            if (request.Action == "tick" && !CanTick) return Reply.Failure("background_denied");
            using var current = CancellationTokenSource.CreateLinkedTokenSource(_lifetime.Token);
            _current = current;
            Reply result = await SendAsync(request, generation, current.Token);
            if (result.Ok && request.Action == "pair" && Paired)
                result = await SendAsync(Command.Refresh(), generation, current.Token);
            return result;
        }
        catch (OperationCanceledException)
        {
            return Reply.Failure("cancelled");
        }
        finally
        {
            _current = null;
            Active = null;
            _gate.Release();
            if (!_stopped) Changed?.Invoke();
        }
    }

    private async Task<Reply> SendAsync(Command request, long generation, CancellationToken token)
    {
        Active = request.Action;
        Changed?.Invoke();
        Reply reply = await collector.SendAsync(request, token);
        token.ThrowIfCancellationRequested();
        if (reply.Idle == true && request.Action != "tick") reply = Reply.Failure("protocol");
        if (request.Action == "snapshot" && reply.Ok && !reply.HasSnapshotCounts(request.ExpectedMessages))
            reply = Reply.Failure("protocol");
        LastStopped = reply.Ok && request.Action == "stop" && request.ScopeId == null ? request.Permission : null;
        if (reply.Paired is bool paired) Paired = paired;
        bool hasStatus = reply.Paired.HasValue && reply.Paused.HasValue && reply.Background.HasValue;
        if (reply.Ok && hasStatus) _loaded = true;
        // Local process errors have no state snapshot. Keep progress until a fresh
        // status arrives, or clear it immediately if the device loses access.
        if (hasStatus || !Paired || reply.Code == "unauthorized")
        {
            InProgress = Paired && reply.Code != "unauthorized" && reply.InProgress == true;
            ConfirmedUnits = InProgress ? reply.ConfirmedUnits ?? 0 : 0;
            ConfirmedBatches = InProgress ? reply.ConfirmedBatches ?? 0 : 0;
        }
        if (Paired)
        {
            Paused = reply.Paused ?? Paused;
            _background = reply.Background ?? _background;
            Connected = reply.Connected ?? Connected;
            if (reply.Idle != true && (!request.Collects || !InProgress || LastSync == null))
                LastSync = reply.LastSync ?? LastSync;
            Pending = reply.Pending ?? Pending;
            if (reply.Ok && reply.Scopes is { } scopes)
            {
                Scopes = scopes;
                SourcesLoaded = true;
            }
            if (reply.Ok && request.Action == "stop")
            {
                Scopes = Scopes.Select(scope =>
                    request.ScopeId != null && scope.Id != request.ScopeId ? scope :
                    request.Permission == "review" ? scope with { AllowReview = false } :
                    scope with { AllowLookup = false }).ToArray();
            }
            if (reply.Code is "unauthorized" or "grant_changed" or "scope_denied" or "no_sync_scope")
            {
                Scopes = [];
                SourcesLoaded = reply.Code == "no_sync_scope";
            }
        }
        else
        {
            _loaded = false;
            Paused = _background = false;
            Connected = null;
            LastSync = null;
            Pending = 0;
            Scopes = [];
            SourcesLoaded = false;
        }
        if (reply.Ok && request.Action is "configure" or "unpair" or "pair")
        {
            bool confirmed = (request.Paused == null || request.Paused == reply.Paused)
                && (request.Background == null || request.Background == reply.Background)
                && (request.Action != "unpair" || reply.Paired == false)
                && (request.Action != "pair" || reply.Paired == true);
            if (!confirmed)
            {
                SaveStops(PendingStop | request.Controls);
                reply = Reply.Failure("protocol");
            }
            else if (generation == _stopGeneration)
                SaveStops(PendingStop & ~request.Controls);
        }
        // A successful plan check without any transfer cannot resolve an earlier sync error.
        if (!Paired || request.Action == "pair" && reply.Ok || reply.Code == "unauthorized")
            LastSyncIssue = null;
        else if (request.Action == "status" && reply.Ok && reply.Paired == true)
            LastSyncIssue = Protocol.SyncIssue(reply.LastSyncIssue);
        else if (request.Collects && reply.Idle != true)
        {
            if (reply.Ok) LastSyncIssue = null;
            else if (Protocol.SyncIssue(reply.Code) is string issue) LastSyncIssue = issue;
        }
        if (reply.Idle != true && (!reply.Ok || request.Action != "open"))
        {
            Issue = reply.Ok ? null : reply.Code;
            SnapshotIssue = !reply.Ok && request.IsSnapshot;
        }

        if (request.Collects || request.Action is "refresh" or "status")
        {
            _backoff = reply.Code is "offline" or "timeout" or "process" or "collector_missing"
                ? Math.Min(1800, Math.Max(600, _backoff * 2))
                : 0;
            NextCheck = Math.Max(_backoff, Math.Clamp(reply.NextCheck ?? 300, 30, 1800));
        }
        return reply;
    }

    public void Dispose()
    {
        if (_stopped) return;
        _stopped = true;
        _lifetime.Cancel();
        _lifetime.Dispose();
    }
}
