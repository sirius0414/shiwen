import {
  Archive,
  CalendarCheck,
  Database,
  Download,
  Files,
  FlaskConical,
  LogOut,
  Monitor,
  Palette,
  Play,
  Pause,
  RefreshCw,
  RotateCcw,
  SlidersHorizontal,
  Workflow,
} from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { api, download, segment, useAction, useData } from "./api";
import { CategoryField, type Categories } from "./Category";
import { Devices, Sources } from "./Access";
import { AccountSecurity } from "./AccountSecurity";
import { useWorkspace } from "./context";
import { dayOf, midnight, shift, useLocale } from "./i18n";
import { ModelPanel } from "./ModelPanel";
import { Distillation } from "./Distillation";
import { PracticeChecks } from "./Shared";
import { backupIssues } from "./strings/settings";
import type { Admin, ExclusionReceipt, Settings } from "./models";
import { ExclusionList, ReceiptConfirmation } from "./Exclusions";
import { Alert, Dialog, Empty, Result } from "./ui";

const sections = [
  ["sources", Files],
  ["devices", Monitor],
  ["schedule", CalendarCheck],
  ["models", SlidersHorizontal],
  ["jobs", Workflow],
  ["manage", Database],
  ["distillation", FlaskConical],
  ["appearance", Palette],
] as const;
type Section = (typeof sections)[number][0];

export function Preferences() {
  const { t } = useLocale();
  const { session, epoch, logout, route, go } = useWorkspace();
  const section = sections.find(([name]) => name === route.status)?.[0] ?? "sources";
  const choose = (value: Section) => go({ page: "settings", status: value });
  const data = useData<Admin>("/settings", undefined, epoch);
  const { data: snapshot, refresh } = data;
  useEffect(() => {
    if (!snapshot) return;
    // Ask the server to recheck the earliest deadline. A device can pair before it expires.
    let next = Infinity;
    for (const device of snapshot.devices) {
      if (device.state === "pending" && device.expires_at != null && device.expires_at > snapshot.server_time)
        next = Math.min(next, device.expires_at - snapshot.server_time);
    }
    if (!Number.isFinite(next)) return;
    const timer = window.setTimeout(refresh, next * 1000);
    return () => window.clearTimeout(timer);
  }, [snapshot, refresh]);
  return (
    <>
      <div className="between wrap settings-heading">
        <span className="subtext">{t("serverLocation")}</span>
        {!session.demo && (
          <button type="button" className="text" onClick={logout}>
            <LogOut aria-hidden="true" size={16} />
            {t("logout")}
          </button>
        )}
      </div>
      {!session.demo && data.data && <AccountSecurity count={data.data.browser_sessions} />}
      <div className="settings">
        <nav aria-label={t("globalSettings")}>
          {sections.map(([name, Icon]) => (
            <button
              key={name}
              type="button"
              aria-current={section === name ? "page" : undefined}
              onClick={() => choose(name)}
            >
              <Icon aria-hidden="true" size={17} />
              {t(name)}
            </button>
          ))}
        </nav>
        <label className="section-picker">
          {t("globalSettings")}
          <select value={section} onChange={(e) => choose(e.target.value as Section)}>
            {sections.map(([name]) => (
              <option key={name} value={name}>
                {t(name)}
              </option>
            ))}
          </select>
        </label>
        <div className="panel options">
          {section === "appearance" ? (
            <Appearance />
          ) : section === "models" ? (
            <ModelPanel />
          ) : section === "distillation" ? (
            <Distillation />
          ) : (
            <Result resource={data}>
              {(admin) => (
                <>
                  {section === "sources" ? (
                    <Sources data={admin} />
                  ) : section === "devices" ? (
                    <Devices data={admin} />
                  ) : section === "schedule" ? (
                    <Schedule config={admin.config} delivery={admin.delivery} />
                  ) : section === "jobs" ? (
                    <Jobs data={admin} />
                  ) : (
                    <Manage data={admin} />
                  )}
                </>
              )}
            </Result>
          )}
        </div>
      </div>
    </>
  );
}
function Appearance() {
  const { t, preferences, update } = useLocale();
  return (
    <section className="stack">
      <h2>{t("appearance")}</h2>
      <div className="two">
        <label>
          {t("language")}
          <select
            value={preferences.locale}
            onChange={(e) => update({ locale: e.target.value === "en" ? "en" : "zh-CN" })}
          >
            <option lang="zh-CN" value="zh-CN">
              简体中文
            </option>
            <option lang="en" value="en">
              English
            </option>
          </select>
        </label>
        <label>
          {t("theme")}
          <select
            value={preferences.theme}
            onChange={(e) => update({ theme: e.target.value as typeof preferences.theme })}
          >
            {(["system", "light", "dark"] as const).map((key) => (
              <option key={key} value={key}>
                {t(key)}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div>
        {(["solid", "still"] as const).map((key) => (
          <label key={key} className="check">
            <input
              type="checkbox"
              checked={preferences[key]}
              onChange={(e) => update({ [key]: e.target.checked })}
            />
            {t(key)}
          </label>
        ))}
      </div>
      <p className="subtext">{t("savedHere")}</p>
    </section>
  );
}

function Schedule({ config, delivery }: { config: Settings; delivery: Admin["delivery"] }) {
  const { t, fmt } = useLocale();
  const { refresh } = useWorkspace();
  const { run, error, busy } = useAction();
  const [base, setBase] = useState(config);
  const categories = useData<Categories>("/categories");
  const [mode, setMode] = useState(base.mode);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const start = String(fields.get("focus_start") ?? "");
    const end = String(fields.get("focus_end") ?? "");
    const changes = {
      focus_scene: String(fields.get("focus_scene") ?? "").trim(),
      focus_start: start ? midnight(start) : null,
      focus_stop: end ? midnight(shift(end, 1)) : null,
      locale: fields.get("locale"),
      mode,
      interval_minutes: Number(fields.get("interval_minutes")),
      daily_time: fields.get("daily_time"),
      background: fields.has("background"),
      reminders: fields.has("reminders"),
      remind_time: fields.get("remind_time"),
      limit: Number(fields.get("limit")),
      minutes: Number(fields.get("minutes")),
      focus: String(fields.get("focus")).trim(),
      confirmed_only: fields.has("confirmed_only"),
    };
    // Never overwrite unrelated changes made from another device.
    const partial = Object.fromEntries(
      Object.entries(changes).filter(([key, value]) => base[key as keyof Settings] !== value),
    );
    void run(
      () => api<Settings>("/settings", partial, "PATCH"),
      (value) => {
        setBase(value);
        setMode(value.mode);
        refresh("saved");
      },
    );
  }
  return (
    <section className="stack">
      <div className="between wrap">
        <h2>{t("schedule")}</h2>
        <button
          type="button"
          className="secondary"
          disabled={busy}
          onClick={() =>
            void run(
              () => api("/settings", { paused: !config.paused }, "PATCH"),
              () => refresh("saved"),
            )
          }
        >
          {config.paused ? <Play aria-hidden="true" size={16} /> : <Pause aria-hidden="true" size={16} />}
          {t(config.paused ? "resumeAll" : "pauseAll")}
        </button>
      </div>
      <small>{t("beijing")}</small>
      <form className="stack" key={JSON.stringify(base)} onSubmit={submit}>
        <fieldset className="stack">
          <legend>{t("generalSchedule")}</legend>
          <div className="two">
            <label>
              {t("scheduleMode")}
              <select value={mode} onChange={(e) => setMode(e.target.value as Settings["mode"])}>
                <option value="incremental">{t("incremental")}</option>
                <option value="daily">{t("daily")}</option>
              </select>
            </label>
            <label hidden={mode !== "incremental"}>
              {t("interval")}
              <input
                name="interval_minutes"
                type="number"
                min={1}
                max={1440}
                defaultValue={base.interval_minutes}
                required
              />
            </label>
            <label hidden={mode !== "daily"}>
              {t("dailyTime")}
              <input name="daily_time" type="time" defaultValue={base.daily_time} required />
            </label>
          </div>
          <div>
            <label className="check">
              <input type="checkbox" name="background" defaultChecked={base.background} />
              {t("background")}
            </label>
            <small>{t("backgroundHelp")}</small>
          </div>
        </fieldset>
        <fieldset className="stack">
          <legend>{t("reviewSchedule")}</legend>
          <div className="two">
            <label>
              {t("limit")}
              <input name="limit" type="number" min={0} max={50} defaultValue={base.limit} required />
            </label>
            <label>
              {t("minutes")}
              <input name="minutes" type="number" min={0} max={180} defaultValue={base.minutes} required />
            </label>
            <label>
              {t("remindTime")}
              <input name="remind_time" type="time" defaultValue={base.remind_time} required />
            </label>
          </div>
          <div>
            <label className="check">
              <input type="checkbox" name="confirmed_only" defaultChecked={base.confirmed_only} />
              {t("confirmedOnly")}
            </label>
            <label className="check">
              <input type="checkbox" name="reminders" defaultChecked={base.reminders} />
              {t("reminders")}
            </label>
            <small>{t("reminderHelp")}</small>
          </div>
          <div className="setting-row">
            <h3>{t("deliveryTitle")}</h3>
            {delivery ? (
              <>
                <p className="subtext">
                  {t("deliveryClaimed")} · {fmt(delivery.claimed_at, "exact")}
                </p>
                <p className="subtext">
                  {delivery.delivered_at == null
                    ? t("deliveryPending")
                    : t("deliveryConfirmed") + " · " + fmt(delivery.delivered_at, "exact")}
                </p>
              </>
            ) : (
              <p className="subtext">{t("deliveryNone")}</p>
            )}
          </div>
        </fieldset>
        <fieldset className="stack">
          <legend>{t("focusTitle")}</legend>
          <div className="two">
            <CategoryField
              kind="domain"
              name="focus"
              choices={categories.data?.domains}
              initial={base.focus}
              allowCustom
            />
            <CategoryField
              kind="scene"
              name="focus_scene"
              choices={categories.data?.scenes}
              initial={base.focus_scene}
              allowCustom
            />
            <label>
              {t("periodStart")}
              <input
                name="focus_start"
                type="date"
                defaultValue={base.focus_start == null ? "" : dayOf(base.focus_start)}
              />
            </label>
            <label>
              {t("periodEnd")}
              <input
                name="focus_end"
                type="date"
                defaultValue={base.focus_stop == null ? "" : dayOf(base.focus_stop - 1)}
              />
            </label>
          </div>
          <small>{t("focusHelp")}</small>
        </fieldset>
        <label>
          {t("outputLocale")}
          <select name="locale" defaultValue={base.locale}>
            <option lang="zh-CN" value="zh-CN">
              简体中文
            </option>
            <option lang="en" value="en">
              English
            </option>
          </select>
          <small>{t("outputHelp")}</small>
        </label>
        <Alert error={error} />
        <div className="buttons end">
          <button type="submit" className="primary" disabled={busy}>
            {t(busy ? "saving" : "save")}
          </button>
        </div>
      </form>
    </section>
  );
}

function Jobs({ data }: { data: Admin }) {
  const checks = data.practice_checks ?? 0;
  const { t, label, fmt, n } = useLocale();
  const { refresh, go } = useWorkspace();
  const { run, error, busy } = useAction();
  const change = (id: string, action: "retry" | "cancel") =>
    void run(
      () => api("/jobs/" + segment(id), { action }),
      () => refresh(action === "retry" ? "queued" : "saved"),
    );
  return (
    <section className="stack">
      <div className="between wrap">
        <h2>{t("jobs")}</h2>
        <button type="button" className="text" onClick={() => refresh()}>
          <RefreshCw aria-hidden="true" size={16} />
          {t("refresh")}
        </button>
      </div>
      <p className="subtext">{t("jobsHelp")}</p>
      {checks > 0 && <PracticeChecks pending={checks} />}
      <Alert error={error} />
      {!data.jobs.length && !checks && <Empty title={t("empty")} />}
      {data.jobs.map((job) => (
        <article className="setting-row" key={job.id}>
          <div className="between wrap">
            <h3>
              {label(job.kind)} ·{" "}
              {data.scopes.find((scope) => scope.id === job.scope_id)?.label ?? t("unknown")}
            </h3>
            <span className={"chip" + (["failed", "blocked"].includes(job.state) ? " warn" : "")}>
              {label(job.state)}
            </span>
          </div>
          <p className="subtext">
            {fmt(job.updated_at, "exact")} · {t("attempts")} {n(job.attempts)}
          </p>
          {job.context && (
            <details>
              <summary>
                {t("contextCheck")} · {label("context_" + job.context.outcome)}
              </summary>
              {job.context.triggers.length > 0 && (
                <p className="subtext">
                  {t("contextWhy")} ·{" "}
                  {job.context.triggers.map((trigger) => label("context_" + trigger)).join(" · ")}
                </p>
              )}
              <small>{t("contextSize", { turns: job.context.turns, bytes: job.context.total_bytes })}</small>
              <small>{t("contextLocal")}</small>
            </details>
          )}
          {job.reason && (
            <small>
              {label(job.reason)} · <code>{job.reason}</code>
            </small>
          )}
          {job.kind !== "rules" &&
            job.kind !== "index" &&
            ["stale_config", "grant_changed"].includes(job.reason) && <small>{t("newPreview")}</small>}
          {job.state === "retry_wait" && (
            <small>
              {t("nextAttempt")} · {fmt(job.next_at, "exact")}
            </small>
          )}
          <div className="buttons">
            {job.question_id && (
              <button
                type="button"
                className="text"
                onClick={() => go({ page: "questions", id: job.question_id ?? undefined })}
              >
                {t("openPrimary")}
              </button>
            )}
            {job.can_retry === true && (
              <button type="button" className="text" disabled={busy} onClick={() => change(job.id, "retry")}>
                <RotateCcw aria-hidden="true" size={16} />
                {t("retry")}
              </button>
            )}
            {["queued", "running", "retry_wait", "blocked"].includes(job.state) && (
              <button
                type="button"
                className="text red"
                disabled={busy}
                onClick={() => change(job.id, "cancel")}
              >
                {t("jobCancel")}
              </button>
            )}
          </div>
        </article>
      ))}
    </section>
  );
}

type Confirmation = { kind: "index" | "knowledge" } | { kind: "unexclude"; item: ExclusionReceipt };
function backupIssue(error: unknown) {
  return typeof error === "string" && Object.hasOwn(backupIssues, error)
    ? (error as keyof typeof backupIssues)
    : "backupUnclear";
}
const backupStates = new Set(["unconfigured", "paused", "running", "error", "ready", "ok"]);
function Manage({ data }: { data: Admin }) {
  const { t, n, fmt, label } = useLocale();
  const { refresh, session } = useWorkspace();
  const { run, error, busy, clear } = useAction();
  const [confirm, open] = useState<Confirmation>();
  const { backup } = data;
  const close = () => {
    open(undefined);
    clear();
  };
  const ask = (target: Confirmation) => {
    clear();
    open(target);
  };
  const act = (choice: Confirmation) =>
    void run(
      () =>
        choice.kind === "unexclude"
          ? api("/exclusions/" + segment(choice.item.id), undefined, "DELETE")
          : api("/rebuild", { kind: choice.kind }),
      () => {
        close();
        refresh(choice.kind === "unexclude" ? "saved" : "queued");
      },
    );
  return (
    <section className="stack">
      <h2>{t("manage")}</h2>
      {!confirm && <Alert error={error} />}
      <section className="setting-row">
        <h3>{t("download")}</h3>
        <p className="subtext">{t("downloadHelp")}</p>
        <div className="buttons">
          {(["json", "markdown"] as const).map((format) => (
            <button
              key={format}
              className="secondary"
              type="button"
              disabled={busy}
              onClick={() => void run(() => download(format))}
            >
              <Download aria-hidden="true" size={16} />
              {t(format === "json" ? "exportJson" : "exportMarkdown")}
            </button>
          ))}
        </div>
      </section>
      <section className="setting-row">
        <div className="between wrap">
          <h3 className="row">
            <Archive aria-hidden="true" size={16} />
            {t("backup")}
          </h3>
          <span className={backup.status === "error" ? "chip warn" : "chip"}>
            {backup.error === "backup_cleanup" && backup.status === "error"
              ? t("cleanupPending")
              : backupStates.has(backup.status)
                ? label(backup.status)
                : t(backup.enabled ? "enabled" : "disabled")}
          </span>
        </div>
        <p className="subtext">{t("backupHelp")}</p>
        <details className="backup-help">
          <summary>{t("backupCommands")}</summary>
          <div className="stack tight">
            <p className="subtext">{t("readOnlyExamples")}</p>
            <b>macOS / Linux · {t("portablePackage")}</b>
            <code className="code">./shiwen backup --help</code>
            <b>Windows · {t("portablePackage")}</b>
            <code className="code">.\shiwen.exe backup --help</code>
            <b>Python</b>
            <code className="code">python -m shiwen.backup --help</code>
          </div>
        </details>
        {backup.configured && (
          <p className="subtext record-info">
            <span>
              {t("intervalDays")} · {n(backup.interval_days)}
            </span>
            <span>
              {t("backupCopies")} · {n(backup.keep)}
            </span>
          </p>
        )}
        {backup.last_attempt && (
          <small>
            {t("lastAttempt")} · {fmt(backup.last_attempt, "exact")}
          </small>
        )}
        {backup.next_due && (
          <small>
            {t("nextBackup")} · {fmt(backup.next_due, "exact")}
          </small>
        )}
        {(backup.status === "error" || (backup.error != null && backup.error !== "")) && (
          <Alert>{t(backupIssue(backup.error))}</Alert>
        )}
        {backup.last_at && (
          <small>
            {t("lastBackup")} · {fmt(backup.last_at, "exact")}
          </small>
        )}
        <p className="notice warn">{t("restoreHelp")}</p>
        {session.demo ? (
          <small>{t("backup_demo")}</small>
        ) : (
          <label className="check">
            <input
              type="checkbox"
              checked={backup.enabled}
              disabled={busy || !backup.configured}
              onChange={(e) => {
                const enabled = e.target.checked;
                void run(
                  () => api("/backup", { enabled }),
                  () => refresh("saved"),
                );
              }}
            />
            {t("backup")}
          </label>
        )}
      </section>
      <ExclusionList data={data} release={(item) => ask({ kind: "unexclude", item })} />
      <section className="setting-row">
        <h3>{t("rebuild")}</h3>
        <p className="subtext">{t("rebuildHelp")}</p>
        <p className="subtext">{t("indexHelp")}</p>
        <div className="buttons">
          <button
            type="button"
            className="secondary"
            aria-haspopup="dialog"
            onClick={() => ask({ kind: "index" })}
          >
            {t("rebuildIndex")}
          </button>
          <button
            type="button"
            className="secondary"
            aria-haspopup="dialog"
            onClick={() => ask({ kind: "knowledge" })}
          >
            {t("rebuildKnowledge")}
          </button>
        </div>
      </section>
      {confirm && (
        <Dialog
          title={t(
            confirm.kind === "index"
              ? "rebuildIndex"
              : confirm.kind === "knowledge"
                ? "rebuildKnowledge"
                : "unexclude",
          )}
          close={close}
        >
          {confirm.kind === "unexclude" && <ReceiptConfirmation item={confirm.item} />}
          <p>
            {t(
              confirm.kind === "unexclude"
                ? "unexcludeHelp"
                : confirm.kind === "index"
                  ? "indexHelp"
                  : "rebuildHelp",
            )}
          </p>
          <Alert error={error} />
          <div className="buttons end">
            <button type="button" className="secondary" data-initial onClick={close}>
              {t("cancel")}
            </button>
            <button type="button" className="primary" disabled={busy} onClick={() => act(confirm)}>
              {t("confirm")}
            </button>
          </div>
        </Dialog>
      )}
    </section>
  );
}
