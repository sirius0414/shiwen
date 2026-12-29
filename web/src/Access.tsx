import { CalendarPlus, KeyRound, Monitor, Pause, Play, Plus, Settings2, ShieldOff } from "lucide-react";
import { useState, type FormEvent } from "react";
import { api, segment, useAction } from "./api";
import { useWorkspace } from "./context";
import { deviceState } from "./deviceState";
import { dayOf, midnight, useLocale } from "./i18n";
import { canRecheck, noHistoryReader } from "./models";
import type { Admin, Device, Pairing, Scope, Source } from "./models";
import { SourceCoverage } from "./Shared";
import { FirstSteps } from "./Onboarding";
import { Alert, Dialog } from "./ui";

const kinds: Source[] = ["codex", "side", "chat", "work", "snapshot"];
const permissions = {
  sync: "syncPermission",
  lookup: "lookupPermission",
  review: "reviewPermission",
} as const;
function ScopeEditor({
  scope: initial,
  startKind,
  close,
}: {
  scope?: Scope;
  startKind?: Source;
  close: () => void;
}) {
  const { t } = useLocale();
  const { refresh, today } = useWorkspace();
  const { run, error, busy } = useAction();
  const [scope] = useState(initial);
  const outdated = error?.code === "grant_changed";
  const dismiss = () => {
    close();
    if (outdated) refresh();
  };
  const [kind, choose] = useState<Source>(scope?.kind ?? startKind ?? "codex");
  const [retention, keep] = useState(scope?.retention ?? "summary");
  const [firstAt, start] = useState(scope ? dayOf(scope.first_at) : undefined);
  const [model, permit] = useState(scope?.allow_model ?? false);
  const [lookup, allow] = useState(scope?.lookup ?? false);
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (outdated) return;
    const fields = new FormData(event.currentTarget);
    const chosenDay = String(fields.get("first_at"));
    const first_at = scope && chosenDay === dayOf(scope.first_at) ? scope.first_at : midnight(chosenDay);
    const shared = {
      label: fields.get("label"),
      first_at,
      lookup: fields.has("lookup"),
      allow_model: fields.has("allow_model"),
    };
    const path = scope ? "/scopes/" + segment(scope.id) : "/scopes";
    const modified = { ...shared, enabled: fields.has("enabled") };
    const changes = scope
      ? {
          expected_revision: scope.revision,
          ...Object.fromEntries(
            Object.entries(modified).filter(([key, value]) => scope[key as keyof Scope] !== value),
          ),
        }
      : {
          ...shared,
          kind,
          personal: fields.has("personal"),
          retention,
          account: fields.get("account"),
          workspace: fields.get("workspace"),
          project: fields.get("project"),
        };
    void run(
      () => api<Scope>(path, changes, scope ? "PATCH" : "POST"),
      () => {
        close();
        refresh("saved");
      },
    );
  }
  return (
    <Dialog title={t(scope ? "editSource" : "addSource")} close={dismiss} large>
      <form className="stack" onSubmit={save}>
        <p className="subtext">{t("localPermission")}</p>
        <div className="two">
          <label>
            {t("sourceLabel")}
            <input name="label" defaultValue={scope?.label} maxLength={80} autoComplete="off" required />
          </label>
          <label>
            {t("source")}
            <select value={kind} disabled={!!scope} onChange={(e) => choose(e.target.value as Source)}>
              {kinds.map((source) => (
                <option key={source} value={source}>
                  {t(source)}
                </option>
              ))}
            </select>
          </label>
        </div>
        {(kind === "codex" || kind === "side") && (
          <p className="subtext">{t(kind === "codex" ? "archiveAccess" : "sideAccess")}</p>
        )}
        {noHistoryReader(kind) && <p className="notice warn">{t("chatLimit")}</p>}
        {kind === "snapshot" && (
          <p className="notice">
            {t("snapshotChoose")} {t("snapshotHelp")}
          </p>
        )}
        {!scope ? (
          <fieldset className="stack">
            <legend>{t("scopeName")}</legend>
            <p className="subtext">{t("aliasHelp")}</p>
            {(["account", "workspace", "project"] as const).map((name) => (
              <label key={name}>
                {t(name)}
                <input name={name} maxLength={80} required autoComplete="off" />
              </label>
            ))}
            <label className="check">
              <input type="checkbox" name="personal" required />
              {t("personal")}
            </label>
          </fieldset>
        ) : (
          <label className="check">
            <input type="checkbox" name="enabled" defaultChecked={scope.enabled} />
            {t("sourceEnabled")}
          </label>
        )}
        <div className="two">
          <label>
            {t("firstAt")}
            <input
              type="date"
              name="first_at"
              required
              max={today.data?.day}
              value={firstAt ?? today.data?.yesterday ?? ""}
              onChange={(e) => start(e.currentTarget.value)}
            />
          </label>
          <label>
            {t("retain")}
            <select
              value={retention}
              disabled={!!scope}
              onChange={(e) => keep(e.target.value as Scope["retention"])}
            >
              <option value="summary">{t("retainSummary")}</option>
              <option value="body">{t("retainBody")}</option>
            </select>
          </label>
        </div>
        {retention === "summary" && <small>{t("summaryHelp")}</small>}
        <div>
          <label className="check">
            <input
              name="lookup"
              type="checkbox"
              checked={lookup}
              onChange={(e) => allow(e.currentTarget.checked)}
            />
            {t("allowLookup")}
          </label>
          <small>{t("lookupHelp")}</small>
          <label className="check">
            <input
              name="allow_model"
              type="checkbox"
              checked={model}
              onChange={(e) => permit(e.currentTarget.checked)}
            />
            {t("allowModel")}
          </label>
          <small>{t("permissionHelp")}</small>
        </div>
        <div className="permission-preview">
          <h3>{t("scopePreview")}</h3>
          <p>
            {t(kind)} · {firstAt ?? today.data?.yesterday} ·{" "}
            {t(retention === "summary" ? "retainSummary" : "retainBody")}
          </p>
          <p className="record-info">
            <span>
              {t("lookupShort")} · {t(lookup ? "enabled" : "disabled")}
            </span>
            <span>
              {t("modelConsent")} · {t(model ? "enabled" : "disabled")}
            </span>
          </p>
          <small>{t(noHistoryReader(kind) ? "historyScope" : "previewScopeHint")}</small>
        </div>
        <Alert error={error} />
        <div className="buttons end">
          <button className="secondary" type="button" onClick={dismiss}>
            {t(outdated ? "close" : "cancel")}
          </button>
          <button className="primary" disabled={busy || outdated}>
            {t("save")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
function SourceRow({ scope }: { scope: Scope }) {
  const { t, fmt } = useLocale();
  const { today, refresh } = useWorkspace();
  const [editing, edit] = useState(false);
  const [backfill, open] = useState(false);
  const { busy, run, error, clear } = useAction();
  const url = "/scopes/" + segment(scope.id);
  const first = dayOf(scope.first_at);
  const history = noHistoryReader(scope.kind);
  const last = today.data?.day;
  const initial = today.data && today.data.yesterday >= first ? today.data.yesterday : first;
  return (
    <article className="setting-row">
      <div className="between wrap">
        <h3 dir="auto">{scope.label}</h3>
        <span className={"chip" + (!scope.enabled || scope.paused || history ? " warn" : "")}>
          {t(scope.kind)} ·{" "}
          {t(
            !scope.enabled
              ? "disabled"
              : scope.paused
                ? "pausedQuestion"
                : history
                  ? "historyAccess"
                  : "enabled",
          )}
        </span>
      </div>
      <p className="subtext">
        {scope.account} / {scope.workspace} / {scope.project}
      </p>
      {scope.enabled && history && <small>{t("noReader")}</small>}
      <small className="record-info">
        <span>
          {t("lookupShort")} · {t(scope.lookup ? "enabled" : "disabled")}
        </span>
        <span>
          {t("modelConsent")} · {t(scope.allow_model ? "enabled" : "disabled")}
        </span>
      </small>
      <small>
        {t("sourceId")} · <code>{scope.id}</code>
      </small>
      <small>
        {t("firstAt")} · {fmt(scope.first_at, "day")} ·{" "}
        {t(scope.retention === "body" ? "retainBody" : "retainSummary")}
      </small>
      <div className="buttons">
        <button type="button" className="text" aria-haspopup="dialog" onClick={() => edit(true)}>
          <Settings2 aria-hidden="true" size={16} />
          {t("editSource")}
        </button>
        {scope.enabled && (
          <>
            <button
              type="button"
              className="quiet"
              disabled={busy}
              onClick={() =>
                void run(
                  () => api(url, { paused: !scope.paused, expected_revision: scope.revision }, "PATCH"),
                  () => refresh("saved"),
                )
              }
            >
              {scope.paused ? <Play aria-hidden="true" size={15} /> : <Pause aria-hidden="true" size={15} />}
              {t(
                history
                  ? scope.paused
                    ? "resumeIntake"
                    : "pauseIntake"
                  : scope.paused
                    ? "resumeSync"
                    : "pauseSync",
              )}
            </button>
            {canRecheck(scope.kind) && (
              <button
                type="button"
                className="quiet"
                aria-haspopup="dialog"
                onClick={() => {
                  clear();
                  open(true);
                }}
              >
                <CalendarPlus aria-hidden="true" size={16} />
                {t("backfillDay")}
              </button>
            )}
          </>
        )}
      </div>
      {!backfill && <Alert error={error} />}
      {editing && <ScopeEditor scope={scope} close={() => edit(false)} />}
      {backfill && (
        <Dialog
          title={t("backfillDay")}
          close={() => {
            open(false);
            clear();
          }}
        >
          <h3>{scope.label}</h3>
          <p className="subtext">{t("backfillHelp")}</p>
          <form
            className="stack"
            onSubmit={(event) => {
              event.preventDefault();
              const day = new FormData(event.currentTarget).get("day");
              void run(
                () => api(url + "/backfill", { day }),
                () => {
                  open(false);
                  refresh("recheckRequested");
                },
              );
            }}
          >
            <label>
              {t("dayFilter")} · {t("beijing")}
              <input type="date" name="day" defaultValue={initial} min={first} max={last} required />
            </label>
            <Alert error={error} />
            <button className="primary" disabled={busy}>
              {t("requestBackfill")}
            </button>
          </form>
        </Dialog>
      )}
    </article>
  );
}
export function Sources({ data }: { data: Admin }) {
  const { t } = useLocale();
  const { session } = useWorkspace();
  const [editing, open] = useState<Source>();
  return (
    <section className="stack">
      {!session.demo && <FirstSteps data={data} create={open} />}
      <div className="between wrap">
        <h2>{t("sources")}</h2>
        <button type="button" className="primary" aria-haspopup="dialog" onClick={() => open("codex")}>
          <Plus aria-hidden="true" size={16} />
          {t("addSource")}
        </button>
      </div>
      <p className="subtext">{t("localPermission")}</p>
      <p className="notice warn">{t("chatLimit")}</p>
      {data.scopes.map((scope) => (
        <SourceRow key={scope.id} scope={scope} />
      ))}
      <h3>{t("statusByDevice")}</h3>
      <SourceCoverage coverage={data.coverage} serverTime={data.server_time} />
      {data.coverage.some(
        (row) => canRecheck(row.kind) && (row.schedule === "incremental" || row.schedule === "daily"),
      ) && <small>{t("scanHelp")}</small>}
      {editing && <ScopeEditor startKind={editing} close={() => open(undefined)} />}
    </section>
  );
}
const deviceLabels = {
  paired: "devicePaired",
  pending: "devicePending",
  expired: "deviceExpired",
  revoked: "revoked",
  unpaired: "deviceUnpaired",
} as const;

function DeviceForm({ data, close }: { data: Admin; close: () => void }) {
  const { scopes, devices } = data;
  const { t, fmt } = useLocale();
  const { refresh } = useWorkspace();
  const { run, error, busy } = useAction();
  const [invalid, set] = useState(false);
  const [selected, choose] = useState<string[]>([]);
  const offered = scopes.filter((s) => s.enabled);
  const noUploads = !offered.some(
    (s) => !noHistoryReader(s.kind) && (!selected.length || selected.includes(s.id)),
  );
  const hasUnavailable = offered.some((s) => noHistoryReader(s.kind));
  const [pairing, receive] = useState<Pairing>();
  const invited = pairing && devices.find((item) => item.id === pairing.device_id);
  const state = invited && deviceState(invited);
  const consumed = state === "paired" || state === "expired" || state === "revoked";
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const body = {
      label: fields.get("label"),
      scope_ids: fields.getAll("scope"),
      permissions: fields.getAll("permission"),
    };
    if (
      !body.scope_ids.length ||
      !body.permissions.length ||
      (body.permissions.includes("sync") &&
        !offered.some((s) => body.scope_ids.includes(s.id) && !noHistoryReader(s.kind)))
    ) {
      set(true);
      return;
    }
    set(false);
    void run(
      () => api<Pairing>("/devices", body),
      (value) => {
        receive(value);
        refresh();
      },
    );
  }
  return (
    <Dialog title={t(pairing && !consumed ? "pairCode" : "addDevice")} close={close}>
      {pairing ? (
        <div className="stack">
          {consumed ? (
            <p role="status">
              {t(deviceLabels[state])}
              {state === "expired" && " · " + t("pairAgain")}
            </p>
          ) : (
            <>
              <p>{t("pairHelp")}</p>
              <code className="code pair-code" dir="ltr">
                {pairing.code}
              </code>
              <small>
                {t("expires")} · {fmt(pairing.expires_at, "exact")} · {t("beijing")}
              </small>
            </>
          )}
          <button type="button" className="secondary" onClick={close}>
            {t("close")}
          </button>
        </div>
      ) : (
        <form className="stack" onSubmit={submit}>
          <label>
            {t("deviceLabel")}
            <input name="label" maxLength={80} required autoComplete="off" />
          </label>
          <fieldset>
            <legend>{t("deviceScopes")}</legend>
            {offered.map((scope) => (
              <label key={scope.id} className="check">
                <input
                  type="checkbox"
                  name="scope"
                  value={scope.id}
                  onChange={(event) =>
                    choose(
                      event.target.checked
                        ? [...selected, scope.id]
                        : selected.filter((id) => id !== scope.id),
                    )
                  }
                />
                {scope.label} · {t(scope.kind)}
                {noHistoryReader(scope.kind) && " · " + t("noReader")}
              </label>
            ))}
          </fieldset>
          <fieldset>
            <legend>{t("devicePermissions")}</legend>
            {Object.entries(permissions).map(([permission, label]) => (
              <label key={permission} className="check">
                <input
                  key={permission === "sync" && noUploads ? "blocked" : permission}
                  name="permission"
                  type="checkbox"
                  value={permission}
                  disabled={permission === "sync" && noUploads}
                />
                {t(label)}
              </label>
            ))}
          </fieldset>
          {hasUnavailable && <small role="status">{t(noUploads ? "historyPairing" : "historyRole")}</small>}
          <small>{t("deviceLookupHelp")}</small>
          <small>{t("localPermission")}</small>
          {invalid && <Alert>{t("selectPermissions")}</Alert>}
          <Alert error={error} />
          <div className="buttons end">
            <button type="button" className="secondary" onClick={close}>
              {t("cancel")}
            </button>
            <button className="primary" disabled={busy}>
              <KeyRound aria-hidden="true" size={16} />
              {t("pairCode")}
            </button>
          </div>
        </form>
      )}
    </Dialog>
  );
}
function DeviceRow({ device, scopes }: { device: Device; scopes: Scope[] }) {
  const { t, fmt } = useLocale();
  const state = deviceState(device);
  const invitation = state === "pending" || state === "expired" || state === "unpaired";
  const revoke = t(invitation ? "revokeInvite" : "revokeDevice");
  const { refresh } = useWorkspace();
  const [dialog, open] = useState(false);
  const { run, busy, error } = useAction();
  return (
    <article className="setting-row">
      <div className="between wrap">
        <h3 className="row">
          <Monitor aria-hidden="true" size={18} />
          {device.label}
        </h3>
        <span className={"chip" + (state === "paired" ? "" : " warn")}>{t(deviceLabels[state])}</span>
      </div>
      {invitation && device.expires_at != null && (
        <small>
          {t(state === "expired" ? "expiredAt" : "expires")} · {fmt(device.expires_at, "exact")} ·{" "}
          {t("beijing")}
        </small>
      )}
      {state === "expired" && <p>{t("pairAgain")}</p>}
      {!invitation && device.last_seen != null && (
        <small>
          {t("lastSeen")} · {fmt(device.last_seen, "exact")} · {t("beijing")}
        </small>
      )}
      {state === "paired" && device.last_seen == null && <small>{t("neverSeen")}</small>}
      <p className="subtext">
        {scopes
          .filter((s) => device.scope_ids.includes(s.id))
          .map((s) => s.label)
          .join(" · ")}
      </p>
      <p className="subtext">
        {device.permissions
          .map((p) => t(permissions[p as keyof typeof permissions] ?? "unknown"))
          .join(" · ")}
      </p>
      {state !== "revoked" && (
        <button type="button" className="text red" aria-haspopup="dialog" onClick={() => open(true)}>
          <ShieldOff aria-hidden="true" size={16} />
          {revoke}
        </button>
      )}
      {dialog && state !== "revoked" && (
        <Dialog title={revoke} close={() => open(false)}>
          <h3>{device.label}</h3>
          <p>{t(invitation ? "revokeInviteHelp" : "revokeHelp")}</p>
          <Alert error={error} />
          <div className="buttons end">
            <button type="button" className="secondary" data-initial onClick={() => open(false)}>
              {t("cancel")}
            </button>
            <button
              type="button"
              className="danger"
              disabled={busy}
              onClick={() =>
                void run(
                  () => api("/devices/" + segment(device.id), undefined, "DELETE"),
                  () => {
                    open(false);
                    refresh("saved");
                  },
                )
              }
            >
              {revoke}
            </button>
          </div>
        </Dialog>
      )}
    </article>
  );
}
export function Devices({ data }: { data: Admin }) {
  const { t } = useLocale();
  const { session, go } = useWorkspace();
  const [adding, open] = useState(false);
  const eligible = data.scopes.filter((scope) => scope.enabled);
  return (
    <section className="stack">
      <div className="between wrap">
        <h2>{t("devices")}</h2>
        <button
          type="button"
          className="primary"
          disabled={session.demo || !eligible.length}
          aria-haspopup="dialog"
          onClick={() => open(true)}
        >
          <Plus aria-hidden="true" size={16} />
          {t("addDevice")}
        </button>
      </div>
      <p className="subtext">{t("localPermission")}</p>
      {session.demo && <p className="notice">{t("noPairingDemo")}</p>}
      <p role="status">
        {t("pairedCount", { count: data.devices.filter((item) => deviceState(item) === "paired").length })}
      </p>
      {eligible.some((s) => noHistoryReader(s.kind)) && <p className="notice">{t("historyRole")}</p>}
      {!session.demo && !data.devices.length && (
        <p className="muted">
          {t(
            !eligible.length
              ? "noDevices"
              : eligible.some((s) => canRecheck(s.kind))
                ? "deviceGuide"
                : eligible.some((s) => s.kind === "snapshot")
                  ? "snapshotStep"
                  : "historyGuide",
          )}
        </p>
      )}
      {data.devices.map((item) => (
        <DeviceRow key={item.id} device={item} scopes={data.scopes} />
      ))}
      {!session.demo && data.scopes.length > 0 && (
        <div className="buttons">
          <button type="button" className="text" onClick={() => go({ page: "settings", status: "schedule" })}>
            {t("chooseSchedule")}
          </button>
          <button type="button" className="text" onClick={() => go({ page: "settings", status: "models" })}>
            {t("chooseModels")}
          </button>
        </div>
      )}
      {adding && <DeviceForm data={data} close={() => open(false)} />}
    </section>
  );
}
