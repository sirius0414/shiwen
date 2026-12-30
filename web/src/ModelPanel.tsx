import { ArrowUpRight, ExternalLink, SlidersHorizontal } from "lucide-react";
import { useId, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { api, useAction, useData } from "./api";
import { useWorkspace } from "./context";
import { useLocale } from "./i18n";
import type { ModelConfig, Models, Operation } from "./models";
import { EntryLabel } from "./SearchLabels";
import { repeatedRows } from "./searchRows";
import { useSemanticSearch, type Area } from "./useSemanticSearch";
import { SearchCue } from "./Shared";
import { CatalogBuilder } from "./CatalogBuilder";
import { ApiConnections, protocolName } from "./ApiConnections";
import { Alert, Empty, Result } from "./ui";

const operations: Operation[] = ["generate", "verify", "embed"];
const unit = 1_000_000;
type ModelRoute = Models["routes"][number];

function destination(route: ModelRoute) {
  const name = route.display_name || route.model;
  return route.kind === "plan" && route.profile ? route.profile + " · " + name : name;
}
export function ModelRow({ route }: { route: ModelRoute }) {
  const { t, locale } = useLocale();
  const money = new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 6,
  });
  return (
    <div className="model-row">
      <div className="between wrap">
        <b>
          {route.connection?.label ?? route.id} ·{" "}
          {route.connection ? protocolName(route.connection) : t(`route_${route.kind}`)}
        </b>
        <span className={"chip" + (!route.ready ? " warn" : "")}>
          {t(route.ready ? "routeReady" : "routeNotReady")}
        </span>
      </div>
      <code>{destination(route)}</code>
      {route.connection && <small>{route.connection.base_url}</small>}
      {route.connection?.unpriced && <small>{t("feedbackUnmetered")}</small>}
      <small>{route.operations.map((op) => t(`operation_${op}`)).join(" · ")}</small>
      {route.paid && route.input_micros !== null && (
        <small>
          {t("priceInput")} {money.format(route.input_micros / unit)}
          {route.output_micros !== null &&
            " · " + t("priceOutput") + " " + money.format(route.output_micros / unit)}
          {" " + t("perMillion")}
        </small>
      )}
    </div>
  );
}

function ModelUsage({ data }: { data: Models }) {
  const { t, n, fmt, locale, label } = useLocale();
  const { usage, config } = data;
  const money = new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 6,
  });
  return (
    <section className="setting-row">
      <div className="between wrap">
        <h3>{t("todayUsage")}</h3>
        <small>
          {fmt(usage.day, "day")} · {t("beijing")}
        </small>
      </div>
      <dl className="usage">
        <div>
          <dt>{t("calls")}</dt>
          <dd>
            {n(usage.calls)} / {n(config.daily_calls)}
          </dd>
        </div>
        <div>
          <dt>{t("modelTokens")}</dt>
          <dd>
            {n(usage.input_tokens)} / {n(usage.output_tokens)}
          </dd>
        </div>
        <div>
          <dt>{t("cost")}</dt>
          <dd>
            {usage.unpriced && usage.unpriced === usage.calls
              ? t("connectionUnpriced")
              : money.format(usage.cost_micros / unit)}
          </dd>
        </div>
      </dl>
      {!!usage.uncertain && (
        <small>
          {t("unknownUsage")} · {n(usage.uncertain)}
        </small>
      )}
      {!!usage.unpriced && usage.unpriced !== usage.calls && (
        <small>{t("connectionSkippedCosts", { count: usage.unpriced })}</small>
      )}
      <details className="usage-details">
        <summary>{t("usageDetails")}</summary>
        <div className="stack tight">
          <small>
            {t("lastResult")} · {data.last_code ? label(data.last_code, data.last_code) : t("noUsage")}
          </small>
          {usage.attempts_last_minute != null && (
            <>
              <small>
                {t("recentAttempts")} · {n(usage.attempts_last_minute)} / {n(config.calls_per_minute)}
              </small>
              <small>{t("attemptsHelp")}</small>
            </>
          )}
        </div>
      </details>
    </section>
  );
}

function ModelForm({ data, reload }: { data: Models; reload: () => void }) {
  const { t } = useLocale();
  const { refresh } = useWorkspace();
  const { busy, run, error } = useAction();
  const { routes, config } = data;
  const catalog = routes.filter((r) => !r.connection);
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fields = new FormData(e.currentTarget);
    const route = (op: Operation) => String(fields.get(op) ?? "") || null;
    const changes: ModelConfig = {
      generate: route("generate"),
      verify: route("verify"),
      embed: route("embed"),
      allow_plan: fields.has("allow_plan"),
      allow_paid: fields.has("allow_paid"),
      background: fields.has("background"),
      daily_cost_micros: Math.round(Number(fields.get("cost")) * unit),
      daily_calls: Number(fields.get("daily_calls")),
      calls_per_minute: Number(fields.get("calls_per_minute")),
      on_limit: fields.get("on_limit") === "rules" ? "rules" : "pause",
    };
    void run(
      () => api<Models>("/models", { ...changes, expected_revision: data.revision }, "PUT"),
      () => {
        reload();
        refresh("saved");
      },
    );
  }
  return (
    <>
      <p className="notice warn">{t("scopeRestriction")}</p>
      {catalog.length > 0 && (
        <section className="stack">
          <h3>{t("catalog")}</h3>
          <small>{t("readiness")}</small>
          {catalog.map((route) => (
            <ModelRow key={route.id} route={route} />
          ))}
        </section>
      )}
      <form onSubmit={submit} className="stack">
        <fieldset className="stack">
          <legend>{t("modelDestination")}</legend>
          {operations.map((op) => (
            <label key={op}>
              {t(`operation_${op}`)}
              <select name={op} defaultValue={config[op] ?? ""}>
                <option value="">{t(op === "embed" ? "offSearch" : "offRules")}</option>
                {routes
                  .filter((route) => route.operations.includes(op))
                  .map((route) => (
                    <option key={route.id} value={route.id}>
                      {route.connection?.label ?? route.id} ·{" "}
                      {route.connection ? protocolName(route.connection) : t(`route_${route.kind}`)} ·{" "}
                      {destination(route)}
                    </option>
                  ))}
              </select>
            </label>
          ))}
        </fieldset>
        <fieldset>
          <legend>{t("modelConsent")}</legend>
          <label className="check">
            <input name="background" type="checkbox" defaultChecked={config.background} />
            {t("modelBackground")}
          </label>
          <label className="check">
            <input name="allow_paid" type="checkbox" defaultChecked={config.allow_paid} />
            {t("paidConsent")}
          </label>
          <label className="check">
            <input name="allow_plan" type="checkbox" defaultChecked={config.allow_plan} />
            {t("planConsent")}
          </label>
          <a
            href="https://chatgpt.com/settings/usage"
            className="text"
            target="_blank"
            rel="noopener noreferrer"
          >
            {t("planUsage")}
            <ExternalLink aria-hidden="true" size={14} />
          </a>
        </fieldset>
        <div className="two">
          <label>
            {t("dailyCalls")}
            <input
              type="number"
              min={0}
              max={100000}
              name="daily_calls"
              defaultValue={config.daily_calls}
              required
            />
          </label>
          <label>
            {t("rpm")}
            <input
              type="number"
              min={1}
              max={600}
              name="calls_per_minute"
              defaultValue={config.calls_per_minute}
              required
            />
          </label>
          <label>
            {t("costLimit")}
            <input
              type="number"
              min={0}
              max={100000}
              step={0.000001}
              name="cost"
              defaultValue={config.daily_cost_micros / unit}
              required
            />
          </label>
          <label>
            {t("overBudget")}
            <select name="on_limit" defaultValue={config.on_limit}>
              <option value="pause">{t("pauseModel")}</option>
              <option value="rules">{t("rulesMode")}</option>
            </select>
          </label>
        </div>
        <small>{t("disableCalls")}</small>
        <p className="notice warn">{t("routeWarning")}</p>
        <Alert error={error} retry={error?.code === "stale_config" ? reload : undefined} />
        <div className="buttons end">
          <button className="primary" type="submit" disabled={busy}>
            {t(busy ? "saving" : "save")}
          </button>
        </div>
      </form>
    </>
  );
}

function ModelSettings({ data, reload }: { data: Models; reload: () => void }) {
  const { t } = useLocale();
  const { session } = useWorkspace();
  const selected = data.routes.find((route) => route.id === data.config.generate);
  if (session.demo)
    return (
      <>
        <p>{t("modelDemo")}</p>
        <ModelUsage data={data} />
      </>
    );
  return (
    <>
      {!session.temporary && <ApiConnections data={data} reload={reload} />}
      {selected && !selected.connection && !!data.config.daily_calls && (
        <section className="stack tight">
          <h3>{t("connectionActive")}</h3>
          <ModelRow route={selected} />
        </section>
      )}
      <ModelUsage data={data} />
      <details className="model-advanced">
        <summary>{t("modelAdvanced")}</summary>
        <div className="stack">
          <ModelForm key={data.revision} data={data} reload={reload} />
          <CatalogBuilder />
        </div>
      </details>
    </>
  );
}

export function ModelPanel() {
  const { t } = useLocale();
  const data = useData<Models>("/models");
  return (
    <section className="stack">
      <h2>{t("models")}</h2>
      <p className="subtext">{t("modelOverview")}</p>
      <Result resource={data}>{(value) => <ModelSettings data={value} reload={data.refresh} />}</Result>
    </section>
  );
}

function RouteInfo({ route }: { route?: ModelRoute }) {
  const { t } = useLocale();
  const { go, session } = useWorkspace();
  if (session.demo) return <p className="notice">{t("modelDemo")}</p>;
  return (
    <>
      {route ? <ModelRow route={route} /> : <p className="notice">{t("routeMissing")}</p>}
      <button type="button" className="text" onClick={() => go({ page: "settings", status: "models" })}>
        <SlidersHorizontal aria-hidden="true" size={16} />
        {t("models")}
        <ArrowUpRight aria-hidden="true" size={16} />
      </button>
    </>
  );
}

export function SemanticSearch({ input, set }: { input: string; set: (value: string) => void }) {
  const { t, category } = useLocale();
  const { go, epoch } = useWorkspace();
  const field = useRef<HTMLInputElement>(null);
  const confirm = useRef<HTMLButtonElement>(null);
  const composing = useRef(false);
  const description = useId();
  const keyHint = useId();
  const committing = (event: KeyboardEvent) =>
    composing.current || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229;
  const [area, choose] = useState<Area>("knowledge");
  const { state, clear, search, verify } = useSemanticSearch(epoch);
  const busy = state.phase === "sending" || state.phase === "checking";
  const error = state.phase === "failed" ? state.error : undefined;
  const results = state.phase === "ready" ? state.results : undefined;
  const positions = repeatedRows(results?.items);
  const resultPanel = useRef<HTMLElement>(null);
  const reveal = useRef(false);
  useLayoutEffect(() => {
    if (!results || !reveal.current) return;
    reveal.current = false;
    const trigger = confirm.current;
    if (!trigger || document.activeElement !== trigger) return;
    const dialog = trigger.closest("dialog");
    const target = resultPanel.current?.querySelector("button") ?? resultPanel.current;
    if (!dialog || !target) return;
    // Keep the focused confirmation visible even in a short keyboard viewport.
    const frame = dialog.getBoundingClientRect();
    const overflow = target.getBoundingClientRect().bottom - frame.bottom + 14;
    const room = trigger.getBoundingClientRect().top - frame.top - 12;
    if (overflow > 0 && room > 0) dialog.scrollTop += Math.min(overflow, room);
  }, [results]);
  const data = useData<Models>("/models", undefined, epoch);
  return (
    <Result resource={data}>
      {(value) => {
        const route = value.routes.find((r) => r.id === value.config.embed);
        return (
          <>
            <form className="stack" onSubmit={(event) => event.preventDefault()}>
              <label>
                {t("query")}
                <input
                  type="search"
                  ref={field}
                  aria-describedby={keyHint}
                  onCompositionStart={() => {
                    composing.current = true;
                  }}
                  onCompositionEnd={() => {
                    composing.current = false;
                  }}
                  onKeyDown={(event) => {
                    if (event.key !== "Enter" || committing(event)) return;
                    event.preventDefault();
                    if (!event.repeat && !busy) confirm.current?.focus();
                  }}
                  autoComplete="off"
                  maxLength={512}
                  value={input}
                  onChange={(e) => {
                    set(e.target.value);
                    clear();
                  }}
                  required
                />
              </label>
              <span className="sr-only" id={keyHint}>
                {t("semanticKeyboard")}
              </span>
              <label>
                {t("searchArea")}
                <select
                  value={area}
                  onChange={(e) => {
                    choose(e.target.value === "questions" ? "questions" : "knowledge");
                    clear();
                  }}
                >
                  <option value="knowledge">{t("knowledge")}</option>
                  <option value="questions">{t("questions")}</option>
                </select>
              </label>
              <RouteInfo route={route} />
              <details>
                <summary>{t("semanticPrivacy")}</summary>
                <p>{t("semanticKeyboard")}</p>
                <p>{t("semanticDisclosure")}</p>
              </details>
              {state.phase === "checking" && <small role="status">{t("semanticWaiting")}</small>}
              {state.phase === "hidden" && (
                <p className="notice warn" role="status">
                  {t("semanticBlocked")}
                </p>
              )}
              {state.phase === "cancelled" && <p role="status">{t("semanticCancelled")}</p>}
              {state.phase === "offline" && (
                <div className="stack tight">
                  <p role="status">{t("semanticOffline")}</p>
                  <button type="button" className="text" onClick={() => void verify()}>
                    {t("semanticRetry")}
                  </button>
                </div>
              )}
              <Alert
                error={error}
                retry={
                  error && (error.code === "stale_config" || error.code === "stale")
                    ? () => {
                        clear();
                        data.refresh();
                      }
                    : undefined
                }
              />
              {route && (
                <p id={description} className={"notice" + (route.kind === "local" ? "" : " warn")}>
                  {t(
                    route.kind === "local"
                      ? "semanticLocal"
                      : route.kind === "plan"
                        ? "semanticPlan"
                        : route.paid
                          ? "semanticPaid"
                          : "semanticHelp",
                    {
                      recipient:
                        route.id === destination(route) ? route.id : route.id + " · " + destination(route),
                    },
                  )}
                </p>
              )}
              <div className="buttons end">
                {busy && (
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => {
                      clear("cancelled");
                      field.current?.focus();
                    }}
                  >
                    {t("semanticCancel")}
                  </button>
                )}
                <button
                  ref={confirm}
                  type="button"
                  className="primary"
                  aria-describedby={route ? description : undefined}
                  disabled={!input.trim() || !route?.ready}
                  aria-disabled={busy || data.loading || undefined}
                  onKeyDown={(event) => {
                    if ((event.key === "Enter" || event.key === " ") && (event.repeat || committing(event)))
                      event.preventDefault();
                  }}
                  onClick={() => {
                    if (busy || data.loading || !input.trim() || !route?.ready) return;
                    confirm.current?.focus({ preventScroll: true });
                    reveal.current = true;
                    void search(area, input.trim(), value.revision);
                  }}
                >
                  {t(busy ? "pending" : "searchNow")}
                </button>
              </div>
            </form>
            {results && (
              <section className="found" ref={resultPanel}>
                <p role="status" className="notice">
                  {t(results.semantic === "active" ? "semanticOn" : "keywordFallback")}
                </p>
                <h3>{t("returnedMatches", { n: results.items.length })}</h3>
                {results.limited && <small>{t("partialMatches")}</small>}
                {!results.items.length && (
                  <Empty title={t("noResults")}>
                    <p>{t("noResultsHint")}</p>
                  </Empty>
                )}
                {results.items.map((item) => (
                  <button
                    type="button"
                    key={item.id}
                    className="list-link"
                    onClick={() => go({ page: area, id: item.id })}
                  >
                    <span className="search-result">
                      <span className="clamp" dir="auto">
                        {"question" in item ? item.question : item.text}
                      </span>
                      <EntryLabel entry={item} position={positions.get(item.id)} match />
                      {item.pending_update && <small>{t("sourceUpdating")}</small>}
                      <SearchCue match={item.search_match} />
                    </span>
                    <small>{category(item.domain, "manual_domain" in item && item.manual_domain)}</small>
                  </button>
                ))}
              </section>
            )}
          </>
        );
      }}
    </Result>
  );
}
