namespace Shiwen.Tray;

internal sealed class TickSchedule
{
    private DateTimeOffset _next;

    internal int? After(Command request, Reply reply, SyncCoordinator sync, bool wasAllowed, DateTimeOffset now)
    {
        if (!sync.CanTick || sync.Busy || reply.Code == "cancelled") return null;
        if (request.Collects || reply.Code is "timeout" or "offline")
            _next = now.AddSeconds(sync.NextCheck);
        else if (!wasAllowed || request.Action == "status")
            _next = now;
        return Remaining(now);
    }

    internal int Remaining(DateTimeOffset now) =>
        (int)Math.Clamp((_next - now).TotalMilliseconds, 100, 1_800_000);
}
