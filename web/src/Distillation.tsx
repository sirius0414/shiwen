import { CheckCircle2, ChevronRight, FlaskConical, Pause, Play, RefreshCw, ShieldCheck } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, cause, requestInference, useAction, useData, type ApiError } from "./api";
import { useWorkspace } from "./context";
import {
  amounts,
  buckets,
  endpoint,
  groupStatus,
  pendingWindow,
  ratings,
  type Batch,
  type Group,
  type Home,
  type Recipient,
} from "./trialState";
import { useLocale } from "./i18n";
import type { Models } from "./models";
import { TrialDetail } from "./TrialDetail";
import { TrialReconnect } from "./TrialReconnect";
import { TrialShelf } from "./TrialShelf";
import { Alert, Dialog, Result } from "./ui";
import "./styles/distillation.css";

const money = (micros: number, locale: string) =>
  new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
    currencyDisplay: "code",
    maximumFractionDigits: 6,
  }).format(micros / 1e6);

function ScreeningReasons({ result }: { result: unknown }) {
  const { label, n, t } = useLocale();
  if (!result || typeof result !== "object") return null;
  return (["skipped", "held"] as const).map((kind) => {
    const counts = (result as Record<string, unknown>)[kind];
    if (!counts || typeof counts !== "object") return null;
    const entries = Object.entries(counts).filter(
      ([key, count]) => key !== "context_only" && Number.isSafeInteger(count) && count > 0,
    );
    if (!entries.length) return null;
    return (
      <details className="trial-fold" key={kind}>
        <summary>{t(kind === "skipped" ? "trialSkipped" : "trialWithheld")}</summary>
        {entries.map(([key, count]) => (
          <small key={key}>
            {label(key)} · {n(count)}
          </small>
        ))}
      </details>
    );
  });
}

function Picker({
  sources,
  models,
  save,
}: {
  sources: Home["sources"];
  models: Models;
  save: (b: Batch) => void;
}) {
  const { t, locale } = useLocale();
  const { go } = useWorkspace();
  const { busy, run, error } = useAction();
  const [mode, choose] = useState<Batch["mode"]>("sample");
  if (!sources.length)
    return (
      <div className="stack">
        <p className="notice">{t("trialNoSource")}</p>
        <div className="buttons">
          <button type="button" className="quiet" onClick={() => go({ page: "settings", status: "sources" })}>
            {t("sources")}
          </button>
        </div>
      </div>
    );
  function preview(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    void run(
      () =>
        requestInference<Batch>(endpoint + "/preview", {
          scopes: fields.getAll("scope"),
          material: "stored",
          mode,
          count: mode === "all" ? 40 : Number(fields.get("count")),
          include_restored: fields.has("restored"),
          language: locale,
          expected_revision: models.revision,
        }),
      save,
    );
  }
  return (
    <form className="stack" onSubmit={preview}>
      <fieldset className="stack">
        <legend>{t("sources")}</legend>
        <p className="subtext">{t("trialSourceHint")}</p>
        {sources.map((s) => (
          <label key={s.id} className="check">
            <input name="scope" type="checkbox" value={s.id} defaultChecked />
            <span>
              {s.label} · {t(s.kind)}
            </span>
          </label>
        ))}
      </fieldset>
      <div className="buttons">
        <div className="segments" role="group" aria-label={t("trialSelection")}>
          {(["sample", "all"] as const).map((value) => (
            <button
              key={value}
              type="button"
              aria-pressed={mode === value}
              disabled={busy}
              onClick={() => choose(value)}
            >
              {t(value === "sample" ? "trialSampling" : "trialAll")}
            </button>
          ))}
        </div>
      </div>
      {mode === "sample" && (
        <label>
          {t("trialSize")}
          <input type="number" name="count" defaultValue={40} min={1} max={40} required />
        </label>
      )}
      <small>{t(mode === "all" ? "trialHowAll" : "trialHow")}</small>
      <p className="notice">{t("trialStoredHint")}</p>
      <label className="check">
        <input type="checkbox" name="restored" />
        {t("trialRestore")}
      </label>
      <Alert error={error} />
      {error?.code === "trial_empty" && <ScreeningReasons result={error.current} />}
      <div className="between wrap">
        <small>{t("trialLocal")}</small>
        <button type="submit" className="primary" disabled={busy}>
          <FlaskConical aria-hidden="true" size={17} />
          {t(busy ? "loading" : mode === "all" ? "trialPreviewAll" : "trialPreview")}
        </button>
      </div>
    </form>
  );
}

function Comparison({ batch }: { batch: Batch }) {
  const { t } = useLocale();
  if (!batch.previous_usage || batch.groups.some((g) => !g.previous_totals)) return null;
  const totals = (prior: boolean) => {
    const counts = batch.groups.map((g) => (prior ? g.previous_totals : g.totals)?.draft ?? 0);
    const usage = prior ? batch.previous_usage! : batch.usage;
    return t("trialCompareLine", {
      groups: counts.filter(Boolean).length,
      draft: counts.reduce((a, b) => a + b, 0),
      tokens: usage.input_tokens + usage.output_tokens,
    });
  };
  return (
    <div className="trial-comparison stack tight">
      <b>{t("trialRepeatReady", { count: batch.groups.length })}</b>
      <p>
        {t("trialBefore")} · {totals(true)}
      </p>
      {batch.state !== "preview" && (
        <p>
          {t("trialNow")} · {totals(false)}
        </p>
      )}
    </div>
  );
}

function Stats({ batch, route }: { batch: Batch; route: Recipient }) {
  const { t, locale, n, label } = useLocale();
  const total = amounts(batch);
  const usage = batch.usage;
  return (
    <>
      <section className="glass trial-summary stack tight">
        <div className="between wrap">
          <h3>
            {batch.mode === "all"
              ? t("trialSelected", { actual: total.size, available: batch.available })
              : t("trialSample", { actual: total.size, requested: batch.requested })}
          </h3>
          <b>
            {t(
              (
                {
                  preview: "trialReady",
                  active: "trialProcessing",
                  complete: "trialFinished",
                  paused: "trialPaused",
                } as const
              )[batch.state],
            )}
          </b>
        </div>
        <p>
          {batch.material === "stored"
            ? t(total.background ? "trialStoredCoverage" : "trialInitialCount", {
                count: total.intact,
                background: total.background,
              })
            : t("trialCoverage", {
                count: total.intact + total.excerpts,
                intact: total.intact,
                excerpt: total.excerpts,
              })}
        </p>
        <dl className="trial-buckets">
          {buckets.map((bucket) => (
            <div key={bucket}>
              <dt>{t(`trialCategory_${bucket}`)}</dt>
              <dd>{n(batch.groups.filter((g) => g.bucket === bucket).length)}</dd>
            </div>
          ))}
        </dl>
        {batch.mode === "sample" && total.size < batch.requested && <small>{t("trialIncomplete")}</small>}
        <Comparison batch={batch} />
        {batch.state !== "preview" && (
          <div role="status" className="stack tight">
            <progress
              aria-label={t("distillation")}
              max={Math.max(1, total.size)}
              value={total.done + total.skipped}
            />
            <b>
              {t("trialProgress", { done: total.done, total: total.size })} ·{" "}
              {!!total.skipped && <>{t("trialSkippedCount", { count: total.skipped })} · </>}
              {t("trialChecked", { count: total.graded })}
            </b>
            <small>
              {t("trialCalls", { read: usage.reading, extra: usage.supplements, write: usage.synthesis })}
            </small>
            <small>
              {t("trialUsage", {
                input: usage.input_tokens,
                output: usage.output_tokens,
                cost: route.connection?.unpriced ? t("connectionUnpriced") : money(usage.cost_micros, locale),
              })}
            </small>
            {!batch.busy && !!usage.uncertain && (
              <small>{t("trialUnknownCount", { count: usage.uncertain })}</small>
            )}
            <small>
              {t("trialOutcome", {
                draft: total.draft,
                copy: total.copy,
                project: total.project,
                record: total.record,
                need: total.need,
                conflict: total.conflict,
              })}
            </small>
            {!!total.reference && <small>{t("trialReferenceCount", { count: total.reference })}</small>}
            {!!total.graded && (
              <small>
                {ratings
                  .map(
                    (r) => t(`trialRate_${r}`) + " " + n(batch.groups.filter((g) => g.review === r).length),
                  )
                  .join(" · ")}
              </small>
            )}
          </div>
        )}
      </section>
      {batch.reason &&
        batch.reason !== "rate_limit" &&
        !(batch.reason === "unknown_usage" && batch.blocked_group) && (
          <p role="status" className={batch.reason === "next_window" ? "notice" : "notice warn"}>
            {label(batch.reason)}
          </p>
        )}
      {!!batch.retry_after && <small role="status">{t("trialWait", { seconds: batch.retry_after })}</small>}
      <ScreeningReasons result={batch} />
    </>
  );
}

function TimeoutNotice({ retry }: { retry: NonNullable<Batch["timeout_retry"]> }) {
  const { t, locale } = useLocale();
  const when = new Intl.DateTimeFormat(locale, {
    dateStyle: "short",
    timeStyle: "medium",
    timeZone: "Asia/Shanghai",
    hourCycle: "h23",
  }).format(retry.started_at * 1000);
  return (
    <div className="stack tight">
      <strong>
        {t("trialTimeoutWhen", {
          index: retry.position,
          stage: t(`trialStep_${retry.stage}`),
          when,
          seconds: new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(
            retry.elapsed_ms / 1000,
          ),
        })}
      </strong>
      <p>{t("trialTimeoutHelp")}</p>
    </div>
  );
}

function RunDialog({
  batch,
  models,
  route,
  close,
  submit,
  busy,
  error,
}: {
  batch: Batch;
  models: Models;
  route: Recipient;
  close: () => void;
  submit: (calls: number, cost: number, confirmation?: string) => void;
  busy: boolean;
  error?: ApiError;
}) {
  const { t, locale } = useLocale();
  const pending = pendingWindow(batch);
  const total = amounts({ ...batch, groups: pending });
  const preview = batch.state === "preview";
  const retry = batch.timeout_retry;
  const defaults = batch.max_calls || Math.min(models.config.daily_calls, Math.max(total.pages * 3, 3));
  const cost = batch.max_cost || Math.min(models.config.daily_cost_micros, Math.max(1, total.cost * 3));
  return (
    <Dialog title={t(retry ? "trialRetryReview" : preview ? "trialRun" : "trialContinue")} close={close}>
      <form
        className="stack"
        onSubmit={(event) => {
          event.preventDefault();
          const fields = new FormData(event.currentTarget);
          if (retry && !fields.has("failed")) return;
          submit(
            Number(fields.get("calls")),
            Math.round(Number(fields.get("cost") || 0) * 1e6),
            retry?.confirmation,
          );
        }}
      >
        <section className="trial-card stack tight">
          <small>
            {t("trialRoute")} · {t(`route_${route.kind}`)}
          </small>
          <bdi>
            {Array.from(
              new Set(
                [
                  route.connection?.label ?? route.id,
                  route.connection?.base_url ?? route.profile,
                  route.display_name || route.model,
                ].filter(Boolean),
              ),
            ).join(" · ")}
          </bdi>
          <b>
            {batch.mode === "all" || batch.window.total > 1
              ? t("trialThisWindow", {
                  index: batch.window.index,
                  total: batch.window.total,
                  count: total.size,
                })
              : preview
                ? t("trialSample", { actual: total.size, requested: batch.requested })
                : t("trialResumeCount", { count: total.size })}
          </b>
          <small>{Array.from(new Set(pending.map((g) => g.label))).join(" · ")}</small>
          {batch.material === "stored" && (
            <>
              <p>
                {t(total.background ? "trialStoredCoverage" : "trialInitialCount", {
                  count: total.intact,
                  background: total.background,
                })}
                {!!total.restored && <> · {t("trialRestoredCount", { count: total.restored })}</>}
              </p>
              <small>{t("trialStoredSend")}</small>
            </>
          )}
          <small>
            {t(route.connection?.unpriced ? "trialUnpricedInput" : "trialInput", {
              pages: total.pages,
              bound: total.bound,
              cost: money(total.cost, locale),
            })}
          </small>
        </section>
        <label>
          {t("trialCallLimit")}
          <input
            name="calls"
            type="number"
            readOnly={!!retry}
            required
            defaultValue={defaults > batch.usage.calls ? defaults : undefined}
            min={batch.usage.calls + 1}
            max={100000}
          />
        </label>
        {route.paid && (
          <label>
            {t("trialCostLimit")}
            <input
              name="cost"
              type="number"
              readOnly={!!retry}
              required
              defaultValue={cost > batch.usage.cost_micros ? cost / 1e6 : undefined}
              min={(batch.usage.cost_micros + 1) / 1e6}
              max={100000}
              step={0.000001}
            />
          </label>
        )}
        {batch.usage.calls > 0 && (
          <small>
            {t("trialSpent", {
              calls: batch.usage.calls,
              cost: route.connection?.unpriced
                ? t("connectionUnpriced")
                : money(batch.usage.cost_micros, locale),
            })}
          </small>
        )}
        {!!batch.usage.uncertain && <small>{t("trialUnknownCount", { count: batch.usage.uncertain })}</small>}
        {retry && (
          <section className="trial-card stack tight">
            <TimeoutNotice retry={retry} />
            <label className="check">
              <input type="checkbox" name="failed" required />
              {t("trialRetryConsent")}
            </label>
          </section>
        )}
        {batch.material !== "stored" && <small>{t("trialScope")}</small>}
        <label className="check">
          <input type="checkbox" required />
          {t(batch.material === "stored" ? "trialStoredConsent" : "trialConsent")}
        </label>
        <Alert error={error} />
        <div className="buttons end">
          <button className="quiet" type="button" disabled={busy} onClick={close}>
            {t("cancel")}
          </button>
          <button className="primary" type="submit" disabled={busy}>
            {t(retry ? "trialRetryStart" : preview ? "trialStart" : "trialResumeCount", {
              count: total.size,
            })}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

function Trial({
  initial,
  route,
  models,
  refresh,
  reload,
}: {
  initial: Batch;
  route: Recipient;
  models: Models;
  refresh: () => void;
  reload: () => void;
}) {
  const { t, locale, n } = useLocale();
  const [batch, set] = useState(initial);
  const [runner, runAs] = useState("");
  const [stopping, stop] = useState(false);
  const [flight, working] = useState(false);
  const [failure, fail] = useState<ApiError>();
  const [open, show] = useState<"confirm" | "remove" | "skip" | "repeat" | Group>();
  const [checks, approve] = useState<ReadonlyMap<string, string>>(() => new Map());
  const [view, browse] = useState<number>();
  const shown = view ?? batch.window.index;
  const current = shown === batch.window.index;
  const { run, busy, error, clear } = useAction();
  const last = useRef(batch.id);
  const total = amounts(batch);
  const blocked = batch.groups.find((g) => g.id === batch.blocked_group && g.state === "queued");
  const remaining = (g: Group) =>
    g.state === "queued" && batch.material !== "stored"
      ? Math.max(0, g.protected - Array.from(checks.values()).filter((id) => id === g.id).length)
      : 0;
  const pending = pendingWindow(batch);
  const outstanding = pending.reduce((sum, g) => sum + remaining(g), 0);
  const ready = outstanding === 0;
  const settle = (value: Batch) => {
    set(value);
    if (value.window.index !== batch.window.index) browse(undefined);
    if (value.state !== "active") {
      runAs("");
      stop(false);
      approve(new Map());
    }
  };
  const pause = () => {
    runAs("");
    stop(true);
    void run(
      () => api<Batch>(endpoint + "/pause", { batch: batch.id }),
      (value) => {
        set(value);
        stop(false);
        approve(new Map());
      },
    );
  };
  useEffect(() => {
    last.current = batch.id;
    return () => {
      last.current = "";
    };
  }, [batch.id]);
  useEffect(() => {
    if (!runner || batch.state !== "active" || stopping) return;
    let live = true;
    const timer = window.setTimeout(
      () => {
        if (!live) return;
        working(true);
        void requestInference<Batch>(endpoint + "/next", {
          batch: batch.id,
          cursor: batch.cursor,
          run: runner,
        })
          .then((result) => {
            if (live) settle(result);
            else if (last.current === batch.id) refresh();
          })
          .catch((e) => {
            if (live) {
              fail(cause(e));
              runAs("");
            }
          })
          .finally(() => {
            if (last.current === batch.id) working(false);
          });
      },
      (batch.retry_after ?? 0) * 1000,
    );
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [batch.id, batch.cursor, batch.state, batch.retry_after, runner, stopping]);
  function confirm(calls: number, cost: number, confirmation?: string) {
    void run(
      () =>
        api<{ batch: Batch; run: string }>(endpoint + "/start", {
          batch: batch.id,
          preview_id: batch.preview_id,
          material: batch.material,
          restored_turns: batch.material === "stored" ? amounts({ ...batch, groups: pending }).restored : 0,
          approvals: Array.from(checks)
            .filter(([, group]) => pending.some((g) => g.id === group))
            .map(([key]) => key),
          max_calls: calls,
          max_cost_micros: cost,
          ...(confirmation ? { confirmed_timeout: confirmation } : {}),
        }),
      (started) => {
        show(undefined);
        fail(undefined);
        set(started.batch);
        runAs(started.run);
      },
    );
  }
  function remove(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const forget = new FormData(event.currentTarget).has("forget");
    void run(() => api(endpoint + "/discard", { batch: batch.id, forget }), refresh);
  }
  function repeat() {
    void run(
      () => requestInference<Batch>(endpoint + "/repeat", { batch: batch.id, preview_id: batch.preview_id }),
      (value) => {
        show(undefined);
        fail(undefined);
        settle(value);
      },
    );
  }
  function skip() {
    if (!blocked) return;
    void run(
      () =>
        api<Batch>(endpoint + "/skip", {
          batch: batch.id,
          group: blocked.id,
          preview_id: batch.preview_id,
        }),
      (value) => {
        show(undefined);
        fail(undefined);
        settle(value);
      },
    );
  }
  const close = () => {
    if (!busy) {
      show(undefined);
      clear();
    }
  };
  const active = !!runner || flight || batch.busy || stopping;
  return (
    <>
      {batch.organized && batch.state === "complete" && (
        <TrialShelf key={batch.id + "-" + shown} batch={batch} window={shown} inspect={show} />
      )}
      <Stats batch={batch} route={route} />
      {batch.state === "preview" && (
        <small>
          {t(route.connection?.unpriced ? "trialUnpricedInput" : "trialInput", {
            pages: total.pages,
            bound: total.bound,
            cost: money(total.cost, locale),
          })}
        </small>
      )}
      {!open && <Alert error={error || failure} />}
      {batch.window.total > 1 && !!pending.length && (
        <strong role="status">
          {t("trialThisWindow", {
            index: batch.window.index,
            total: batch.window.total,
            count: pending.length,
          })}
        </strong>
      )}
      {active && <small>{t("trialStopHint")}</small>}
      {(!route.ready || (blocked && !active)) && (
        <div className="trial-card stack tight">
          {blocked && (
            <>
              <h3>{t("trialBlocked", { index: blocked.position })}</h3>
              {batch.timeout_retry ? (
                <TimeoutNotice retry={batch.timeout_retry} />
              ) : (
                <p>{t("trialBlockedHelp")}</p>
              )}
            </>
          )}
          {!route.ready && (
            <>
              <small>{t("trialKeyLost")}</small>
              <div className="buttons">
                <TrialReconnect models={models} route={route} reload={reload} />
              </div>
            </>
          )}
          {route.ready && blocked && batch.state === "paused" && (
            <div className="buttons">
              {batch.timeout_retry && current && (
                <button
                  type="button"
                  className="primary"
                  aria-haspopup="dialog"
                  disabled={busy || active || !ready}
                  onClick={() => show("confirm")}
                >
                  {t("trialRetryReview")}
                </button>
              )}
              <button
                type="button"
                className={batch.timeout_retry ? "quiet" : "primary"}
                aria-haspopup="dialog"
                disabled={busy || active}
                onClick={() => show("skip")}
              >
                {t("trialSkipGroup", { index: blocked.position })}
              </button>
            </div>
          )}
        </div>
      )}
      {route.ready && (!blocked || batch.timeout_retry) && !active && !ready && (
        <p role="status" className="notice">
          <ShieldCheck size={18} aria-hidden="true" />
          {t("trialProtected", { count: outstanding })}
        </p>
      )}
      <div className="buttons">
        {route.ready && (runner || batch.state === "active") && (
          <button type="button" disabled={busy || stopping} onClick={pause} className="quiet">
            <Pause size={17} aria-hidden="true" />
            {t("trialPause")}
          </button>
        )}
        {route.ready && !runner && batch.state !== "active" && !!pending.length && !blocked && current && (
          <button
            type="button"
            className="primary"
            disabled={!ready || busy || active}
            aria-haspopup="dialog"
            onClick={() => show("confirm")}
          >
            <Play size={17} aria-hidden="true" />
            {t(batch.state === "preview" ? "trialRun" : "trialContinue")}
          </button>
        )}
        {route.ready && batch.repeatable && (
          <button
            type="button"
            className="primary"
            aria-haspopup="dialog"
            disabled={busy || active}
            onClick={() => show("repeat")}
          >
            <RefreshCw size={17} aria-hidden="true" />
            {t("trialRepeat")}
          </button>
        )}
        {!runner && (
          <button type="button" className="text" disabled={busy || flight} onClick={refresh}>
            <RefreshCw size={16} aria-hidden="true" />
            {t("trialRefresh")}
          </button>
        )}
      </div>
      {batch.window.total > 1 && (
        <div className="between wrap">
          <label>
            {t("trialBrowse")}
            <select value={shown} onChange={(e) => browse(Number(e.currentTarget.value))}>
              {Array.from({ length: batch.window.total }, (_, i) => (
                <option key={i} value={i + 1}>
                  {t("trialWindow", { index: i + 1, total: batch.window.total })}
                </option>
              ))}
            </select>
          </label>
          {!current && !!pending.length && (
            <button type="button" className="quiet" onClick={() => browse(undefined)}>
              {t("trialReturn")}
            </button>
          )}
        </div>
      )}
      <ol className="trial-list">
        {batch.groups
          .filter((g) => g.window === shown)
          .map((g) => (
            <li key={g.id} value={g.position}>
              <button
                type="button"
                className="trial-item"
                onClick={() => show(g)}
                disabled={g.state === "stale"}
              >
                <span className="trial-no">{n(g.position)}</span>
                <span className="trial-meta">
                  <b>{t(`trialCategory_${g.bucket}`)}</b>
                  <small>
                    {g.label} · {t("trialCount", { count: g.messages, pages: g.pages })}
                  </small>
                  {g.previous_totals &&
                    (g.state === "done" || g.state === "held") &&
                    !g.totals.unconfirmed && (
                      <small>
                        {t("trialCompareDrafts", {
                          previous: g.previous_totals.draft ?? 0,
                          current: g.totals.draft ?? 0,
                        })}
                      </small>
                    )}
                  {(g.excerpts > 0 || g.turns > g.intact) && (
                    <small>
                      {t(batch.material === "stored" ? "trialStoredIncluded" : "trialIncluded", {
                        included: g.intact + g.excerpts,
                        turns: g.turns,
                        excerpt: g.excerpts,
                        background: g.context_only,
                      })}
                    </small>
                  )}
                  {batch.material !== "stored" &&
                    current &&
                    route.ready &&
                    g.protected > 0 &&
                    g.state === "queued" &&
                    !active && (
                      <small>
                        {remaining(g) ? t("trialProtected", { count: remaining(g) }) : t("trialApproved")}
                      </small>
                    )}
                </span>
                <span className="trial-label">
                  {g.review && <CheckCircle2 size={16} aria-hidden="true" />}
                  {t(groupStatus(g, batch))}
                </span>
                <ChevronRight size={16} aria-hidden="true" />
              </button>
            </li>
          ))}
      </ol>
      <small>{t("trialRetention")}</small>
      {!active && batch.state !== "active" && (
        <div className="buttons end">
          <button type="button" className="text" onClick={() => show("remove")}>
            {t("trialDiscard")}
          </button>
        </div>
      )}
      {open === "confirm" && <RunDialog {...{ batch, route, models, busy, error, close }} submit={confirm} />}
      {open === "repeat" && (
        <Dialog title={t("trialRepeat")} close={close}>
          <div className="stack">
            <p>{t("trialRepeatWhat", { count: batch.groups.length })}</p>
            <p>{t("trialRepeatLocal")}</p>
            <Alert error={error} />
            <div className="buttons end">
              <button type="button" className="quiet" data-initial disabled={busy} onClick={close}>
                {t("cancel")}
              </button>
              <button type="button" className="primary" disabled={busy} onClick={repeat}>
                {t("trialRepeatPrepare")}
              </button>
            </div>
          </div>
        </Dialog>
      )}
      {open === "skip" && blocked && (
        <Dialog title={t("trialSkipGroup", { index: blocked.position })} close={close}>
          <div className="stack">
            <p>{t("trialSkipHelp")}</p>
            <Alert error={error} />
            <div className="buttons end">
              <button type="button" data-initial className="quiet" disabled={busy} onClick={close}>
                {t("cancel")}
              </button>
              <button type="button" className="primary" disabled={busy} onClick={skip}>
                {t("trialSkipConfirm")}
              </button>
            </div>
          </div>
        </Dialog>
      )}
      {open === "remove" && (
        <Dialog title={t("trialDiscard")} close={close}>
          <form className="stack" onSubmit={remove}>
            <p>{t("trialDiscardHelp")}</p>
            <label className="check">
              <input type="checkbox" defaultChecked name="forget" />
              {t("trialForget")}
            </label>
            <Alert error={error} />
            <div className="buttons end">
              <button type="button" className="quiet" disabled={busy} onClick={close}>
                {t("cancel")}
              </button>
              <button type="submit" disabled={busy} className="primary">
                {t("trialDiscard")}
              </button>
            </div>
          </form>
        </Dialog>
      )}
      {typeof open === "object" && (
        <TrialDetail
          batch={batch}
          group={open}
          close={close}
          disabled={active || !route.ready}
          save={set}
          approvals={new Set(checks.keys())}
          toggle={(key) =>
            approve((previous) => {
              const next = new Map(previous);
              if (next.has(key)) next.delete(key);
              else next.set(key, open.id);
              return next;
            })
          }
        />
      )}
    </>
  );
}

function Extract({ models, route, reload }: { models: Models; route: Recipient; reload: () => void }) {
  const state = useData<Home>(endpoint);
  const [batch, set] = useState<Batch>();
  const refresh = () => {
    set(undefined);
    state.invalidate();
  };
  return (
    <Result resource={state}>
      {(data) => {
        const current = batch || data.batch;
        return current ? (
          <Trial
            key={current.id}
            initial={current}
            route={route}
            models={models}
            refresh={refresh}
            reload={reload}
          />
        ) : (
          <Picker models={models} sources={data.sources} save={set} />
        );
      }}
    </Result>
  );
}

export function Distillation() {
  const { t } = useLocale();
  const { go, session, epoch } = useWorkspace();
  const service = useData<Models>(session.demo ? null : "/models", undefined, epoch);
  return (
    <section className="stack trial">
      <h2>{t("distillation")}</h2>
      <p className="subtext">{t("trialIntro")}</p>
      {session.demo ? (
        <p className="notice">{t("modelDemo")}</p>
      ) : (
        <Result resource={service}>
          {(models) => {
            const route = models.routes.find(
              (r) =>
                r.id === models.config.generate &&
                (r.ready || !!models.trial_reconnect) &&
                r.operations.includes("generate"),
            );
            return !route || !models.config.daily_calls ? (
              <div className="stack">
                <p className="notice">{t("trialSetup")}</p>
                <div className="buttons">
                  <button
                    className="quiet"
                    type="button"
                    onClick={() => go({ page: "settings", status: "models" })}
                  >
                    {t("models")}
                  </button>
                </div>
              </div>
            ) : (
              <Extract key={models.revision} models={models} route={route} reload={service.invalidate} />
            );
          }}
        </Result>
      )}
    </section>
  );
}
