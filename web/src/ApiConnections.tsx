import { CheckCircle2, PenLine, PlugZap, Plus } from "lucide-react";
import { useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api, requestInference, useAction, type ApiError } from "./api";
import { useWorkspace } from "./context";
import { useLocale, type Key } from "./i18n";
import { reasoningEfforts, type Models, type ReasoningEffort } from "./models";
import { TrialReconnect } from "./TrialReconnect";
import { Alert, Dialog } from "./ui";

const path = "/models/connections";
type Route = Models["routes"][number];
type Connection = NonNullable<Route["connection"]>;
type Linked = Route & { connection: Connection };
type Panel = { data: Models; reload: () => void };
type EditorTarget = { route?: Linked; focusEffort?: boolean };
type Editor = Panel & EditorTarget & { close: () => void };
type Receipt = {
  numbers: [number, number];
  answer: number;
  model: string;
  model_match?: "exact" | "version" | "unprefixed" | "unreported";
  usage: {
    metered: number;
    input_tokens: number | null;
    output_tokens: number | null;
    cost_micros: number | null;
    elapsed_ms: number;
  };
};

function identity(data: Models, route?: Linked) {
  return { expected_revision: data.revision, id: route?.id, version: route?.connection.version };
}

export function protocolName(connection: Connection) {
  return connection.protocol === "responses" ? "Responses API" : "Chat Completions";
}

const messages = new Map<string, Key>([
  ["credential", "connectionAuthError"],
  ["invalid_output", "connection_response"],
  ["unsupported", "connectionUnsupported"],
  ["incomplete", "connectionIncomplete"],
  ["timeout", "connectionTimeout"],
  ["offline", "connectionOffline"],
  ["rate_limit", "connectionRate"],
]);

function Failure({ error, reload }: { error?: ApiError; reload: () => void }) {
  const { t } = useLocale();
  const message = error && messages.get(error.code);
  return (
    <Alert error={error} retry={error?.code === "stale_config" ? reload : undefined}>
      {message ? t(message) : undefined}
    </Alert>
  );
}

function ConnectionEditor({ data, route, focusEffort, reload, close }: Editor) {
  const { t } = useLocale();
  const { refresh } = useWorkspace();
  const old = route?.connection;
  const { config } = data;
  const selected = !!route && config.generate === route.id;
  const reviewer = !!route && config.verify === route.id;
  const [active, activate] = useState(selected || !config.generate);
  const [protocol, chooseProtocol] = useState<Connection["protocol"]>(old?.protocol ?? "responses");
  const [format, chooseFormat] = useState<Connection["format"]>(old?.format ?? "json_schema");
  const [url, changeUrl] = useState(old?.base_url ?? "");
  const [remember, persist] = useState(old?.remember ?? false);
  const [model, chooseModel] = useState(route?.model ?? "");
  const [effort, setEffort] = useState<ReasoningEffort | "">(old?.reasoning_effort ?? "");
  const [priced, price] = useState(!!route?.paid || !!config.daily_cost_micros);
  const [options, show] = useState<string[]>([]);
  const [entered, mark] = useState(false);
  const key = useRef<HTMLInputElement>(null);
  const modelId = useId();
  const storageHelp = useId();
  const effortHelp = useId();
  const initial = focusEffort ? "effort" : route && !route.ready ? "key" : "label";
  const load = useAction();
  const save = useAction();
  const busy = load.busy || save.busy;
  const canReuse =
    route?.ready && old?.base_url === url.trim() && old?.protocol === protocol && old.remember === remember;
  function payload() {
    return {
      ...identity(data, route),
      base_url: url.trim(),
      protocol,
      api_key: key.current?.value.trim() || undefined,
    };
  }
  function clearKey() {
    if (key.current) key.current.value = "";
    mark(false);
    load.clear();
    show([]);
  }
  function list() {
    show([]);
    void load.run(
      () => requestInference<{ models: string[] }>(path + "/models", payload()),
      (data) => show(data.models),
    );
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const micros = (field: string) => Math.round(Number(form.get(field)) * 1e6);
    load.clear();
    void save.run(
      () =>
        api(path, {
          ...payload(),
          label: String(form.get("label")).trim(),
          model: model.trim(),
          reasoning_effort: effort || null,
          format,
          remember,
          activate: active,
          allow_charges: form.has("charges"),
          daily_calls: Number(form.get("requests")),
          input_micros: micros("input"),
          output_micros: micros("output"),
          daily_cost_micros: micros("budget"),
        }),
      () => {
        clearKey();
        close();
        reload();
        refresh("saved");
      },
    );
  }
  function reset() {
    close();
    reload();
  }
  return (
    <Dialog title={t(route ? "connectionEdit" : "connectionAdd")} close={() => !save.busy && close()} large>
      <p className="subtext">{t("connectionIntro")}</p>
      <form className="stack connection-editor" onSubmit={submit} autoComplete="off" onChange={save.clear}>
        <fieldset className="stack" disabled={busy} aria-label={t("connectionsTitle")}>
          <div className="two">
            <label>
              {t("connectionName")}
              <input
                name="label"
                required
                maxLength={80}
                defaultValue={old?.label ?? ""}
                placeholder={t("connectionNameHint")}
                data-initial={initial === "label" ? "" : undefined}
              />
            </label>
            <label>
              {t("connectionProtocol")}
              <select
                name="protocol"
                value={protocol}
                onChange={(event) => {
                  const value = event.target.value as Connection["protocol"];
                  clearKey();
                  chooseProtocol(value);
                  if (value === "chat" && effort === "max") setEffort("");
                  chooseFormat(value === "chat" ? "json_object" : "json_schema");
                }}
              >
                <option value="responses">Responses API</option>
                <option value="chat">Chat Completions</option>
              </select>
            </label>
          </div>
          <div className="stack tight">
            <label>
              {t("connectionUrl")}
              <input
                type="url"
                name="base_url"
                value={url}
                required
                maxLength={512}
                spellCheck={false}
                autoCapitalize="none"
                placeholder="https://api.example.invalid/v1"
                onChange={(event) => {
                  clearKey();
                  changeUrl(event.target.value);
                }}
              />
            </label>
            <small>{t("connectionPath")}</small>
          </div>
          <div className="stack tight">
            <label>
              {t("connectionKey")}
              <input
                type="password"
                ref={key}
                name="api_key"
                autoComplete="off"
                maxLength={8192}
                spellCheck={false}
                autoCapitalize="none"
                required={!canReuse}
                data-initial={initial === "key" ? "" : undefined}
                aria-describedby={storageHelp}
                placeholder={t(canReuse ? "connectionKeep" : "connectionKeyHint")}
                onChange={(event) => {
                  mark(!!event.target.value.trim());
                  show([]);
                  load.clear();
                }}
              />
            </label>
            {(data.can_remember !== false || old?.remember) && (
              <label className="check">
                <input
                  type="checkbox"
                  checked={remember}
                  onChange={(event) => persist(event.target.checked)}
                />
                {t("connectionRemember")}
              </label>
            )}
            <small id={storageHelp}>{t(remember ? "connectionVault" : "connectionSession")}</small>
          </div>
          <div className="stack tight">
            <div className="between wrap">
              <label htmlFor={modelId}>{t("connectionModel")}</label>
              <button
                type="button"
                className="text"
                onClick={list}
                disabled={!url.trim() || (!canReuse && !entered)}
              >
                {t(load.busy ? "loading" : "connectionFetch")}
              </button>
            </div>
            <input
              id={modelId}
              required
              name="model"
              value={model}
              placeholder={t("connectionModelHint")}
              spellCheck={false}
              autoCapitalize="none"
              maxLength={160}
              onChange={(event) => chooseModel(event.target.value)}
            />
            {!!options.length && (
              <select
                aria-label={t("connectionOptions", { count: options.length })}
                value={options.includes(model) ? model : ""}
                onChange={(event) => chooseModel(event.target.value)}
              >
                <option disabled value="">
                  {t("connectionOptions", { count: options.length })}
                </option>
                {options.map((name) => (
                  <option value={name} key={name}>
                    {name}
                  </option>
                ))}
              </select>
            )}
            <small>{t("connectionListHelp")}</small>
            <Failure error={load.error} reload={reset} />
          </div>
          <div className="stack tight">
            <label>
              {t("connectionEffort")}
              <select
                name="reasoning_effort"
                data-initial={initial === "effort" ? "" : undefined}
                aria-describedby={effortHelp}
                value={effort}
                onChange={(event) => setEffort(event.target.value as ReasoningEffort | "")}
              >
                <option value="">{t("effortDefault")}</option>
                {reasoningEfforts
                  .filter((level) => protocol === "responses" || level !== "max")
                  .map((level) => (
                    <option value={level} key={level}>
                      {t(`effort_${level}`)}
                    </option>
                  ))}
              </select>
            </label>
            <small id={effortHelp}>{t("effortHelp")}</small>
          </div>
          <details className="connection-pricing" open={!!config.daily_cost_micros}>
            <summary>{t("connectionMore")}</summary>
            <div className="stack tight">
              <label>
                {t("connectionFormat")}
                <select
                  name="format"
                  value={format}
                  onChange={(event) => chooseFormat(event.target.value as Connection["format"])}
                >
                  <option value="json_schema">JSON Schema</option>
                  <option value="json_object">JSON Object</option>
                </select>
              </label>
              <label className="check">
                <input
                  type="checkbox"
                  checked={priced}
                  disabled={!!config.daily_cost_micros && (active || reviewer)}
                  onChange={(event) => price(event.target.checked)}
                />
                {t("connectionRates")}
              </label>
              {priced && (
                <div className="two">
                  {(["input", "output"] as const).map((side) => (
                    <label key={side}>
                      {t(side === "input" ? "priceInput" : "priceOutput")}
                      <input
                        type="number"
                        name={side}
                        min={0.000001}
                        max={10000}
                        step={0.000001}
                        defaultValue={
                          (route?.[side === "input" ? "input_micros" : "output_micros"] || 0) / 1e6 ||
                          undefined
                        }
                        required
                      />
                    </label>
                  ))}
                </div>
              )}
            </div>
          </details>
          <label className="check">
            <input
              type="checkbox"
              disabled={selected}
              checked={active}
              onChange={(event) => {
                activate(event.target.checked);
                if (event.target.checked && config.daily_cost_micros) price(true);
              }}
            />
            {t("connectionDefault")}
          </label>
          {(active || reviewer) && (
            <div className="stack tight">
              <div className="two">
                <label>
                  {t("dailyCalls")}
                  <input
                    name="requests"
                    type="number"
                    min={1}
                    max={100000}
                    defaultValue={config.daily_calls || 100}
                    required
                  />
                </label>
                {priced && (
                  <label>
                    {t("costLimit")}
                    <input
                      name="budget"
                      type="number"
                      min={0.000001}
                      max={100000}
                      step={0.000001}
                      defaultValue={config.daily_cost_micros / 1e6 || undefined}
                      required
                    />
                  </label>
                )}
              </div>
              {!priced && <small>{t("connectionNoRates")}</small>}
              {Boolean(config.background || config.generate || config.verify || config.embed) && (
                <small>{t("connectionChange")}</small>
              )}
              <label className="check">
                <input name="charges" type="checkbox" required />
                {t("connectionConsent")}
              </label>
            </div>
          )}
        </fieldset>
        <Failure error={save.error} reload={reset} />
        <div className="buttons end">
          <button className="quiet" type="button" disabled={save.busy} onClick={close}>
            {t("cancel")}
          </button>
          <button className="primary" type="submit" disabled={busy}>
            {t(save.busy ? "saving" : "connectionSave")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

function ConnectionActions({
  data,
  route,
  reload,
  children,
}: Panel & { route: Linked; children: ReactNode }) {
  const { t, locale } = useLocale();
  const [result, show] = useState<Receipt>();
  const { run, busy, error } = useAction();
  const hint = useId();
  const canTest = route.ready && route.id === data.config.generate && data.config.daily_calls > 0;
  function test() {
    show(undefined);
    void run(async () => {
      const request_id = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
        byte.toString(16).padStart(2, "0"),
      ).join("");
      try {
        return await requestInference<Receipt>(path + "/test", { ...identity(data, route), request_id });
      } finally {
        reload();
      }
    }, show);
  }
  return (
    <div className="stack tight">
      {canTest && <small id={hint}>{t("connectionProbe")}</small>}
      <div className="buttons">
        {canTest && (
          <button type="button" className="primary" aria-describedby={hint} disabled={busy} onClick={test}>
            <PlugZap size={17} aria-hidden="true" />
            {t(busy ? "connectionTesting" : "connectionTest")}
          </button>
        )}
        {children}
      </div>
      <Failure error={error} reload={reload} />
      {result && (
        <div className="notice" role="status">
          <CheckCircle2 aria-hidden="true" size={19} />
          <div className="stack tight">
            <b>
              {t("connectionVerified")} · {result.model}
            </b>
            <span>
              {result.numbers.join(" + ")} = {result.answer} ·{" "}
              {t("connectionReceipt", { ms: result.usage.elapsed_ms })}
            </span>
            {result.model_match === "unprefixed" && <small>{t("connectionPrefix")}</small>}
            {result.model_match === "unreported" && <small>{t("connectionUnreported")}</small>}
            <small>
              {result.usage.metered
                ? t("trialUsage", {
                    input: result.usage.input_tokens!,
                    output: result.usage.output_tokens!,
                    cost:
                      result.usage.cost_micros === null
                        ? t("connectionUnpriced")
                        : new Intl.NumberFormat(locale, {
                            style: "currency",
                            currency: "USD",
                            maximumFractionDigits: 6,
                          }).format(result.usage.cost_micros / 1e6),
                  })
                : t("connectionNoUsage")}
            </small>
          </div>
        </div>
      )}
    </div>
  );
}

export function ApiConnections({ data, reload }: Panel) {
  const { t } = useLocale();
  const { refresh } = useWorkspace();
  const [edit, editing] = useState<EditorTarget>();
  const [remove, removing] = useState<Linked>();
  const { busy, error, run, clear } = useAction();
  const connected = data.routes.filter((route): route is Linked => !!route.connection);
  function confirm(route: Linked) {
    void run(
      () => api(path + "/remove", identity(data, route)),
      () => {
        removing(undefined);
        reload();
        refresh("saved");
      },
    );
  }
  return (
    <section className="stack connections">
      <div className="between wrap">
        <h3>{t("connectionsTitle")}</h3>
        <button
          type="button"
          className={connected.length ? "text" : "primary"}
          aria-haspopup="dialog"
          onClick={() => editing({})}
        >
          <Plus size={17} aria-hidden="true" />
          {t("connectionAdd")}
        </button>
      </div>
      {!data.routes.length && <small>{t("noRoutes")}</small>}
      {connected.map((route) => {
        const link = route.connection;
        const active = route.id === data.config.generate && !!data.config.daily_calls;
        const recovering = active && !route.ready && !!data.trial_reconnect;
        return (
          <section className="model-row glass" key={route.id} aria-label={link.label}>
            <div className="between wrap">
              <b>{link.label}</b>
              <span className={"chip" + (!route.ready ? " warn" : "")}>
                {t(!route.ready ? "connectionMissing" : active ? "connectionActive" : "routeReady")}
              </span>
            </div>
            <div className="between wrap">
              <code>{route.model}</code>
              {recovering ? (
                <small>
                  {t("connectionEffort")} ·{" "}
                  {link.reasoning_effort ? t(`effort_${link.reasoning_effort}`) : t("effortDefault")}
                </small>
              ) : (
                <button
                  type="button"
                  className="text connection-effort"
                  aria-haspopup="dialog"
                  onClick={() => editing({ route, focusEffort: true })}
                >
                  <span>
                    {t("connectionEffort")} ·{" "}
                    {link.reasoning_effort ? t(`effort_${link.reasoning_effort}`) : t("effortDefault")}
                  </span>
                  <PenLine size={15} aria-hidden="true" />
                </button>
              )}
            </div>
            <small>
              {protocolName(link)} · {link.base_url} ·{" "}
              {t(link.remember ? "connectionSaved" : "connectionTemporary")}
            </small>
            <ConnectionActions
              key={link.version + data.revision + route.ready}
              data={data}
              route={route}
              reload={reload}
            >
              {recovering ? (
                <TrialReconnect models={data} route={route} reload={reload} />
              ) : (
                <button
                  type="button"
                  className={route.ready ? "text" : "primary"}
                  aria-haspopup="dialog"
                  onClick={() => editing({ route })}
                >
                  {t(route.ready ? "edit" : "connectionReenter")}
                </button>
              )}
              <button
                type="button"
                className="text red"
                aria-haspopup="dialog"
                onClick={() => {
                  clear();
                  removing(route);
                }}
              >
                {t("connectionRemove")}
              </button>
            </ConnectionActions>
          </section>
        );
      })}
      {edit && <ConnectionEditor {...edit} data={data} reload={reload} close={() => editing(undefined)} />}
      {remove && (
        <Dialog title={t("connectionRemove")} close={() => !busy && removing(undefined)}>
          <p>{t("connectionRemoveHint", { name: remove.connection.label })}</p>
          <Failure
            error={error}
            reload={() => {
              removing(undefined);
              reload();
            }}
          />
          <div className="buttons end">
            <button
              className="quiet"
              type="button"
              data-initial
              disabled={busy}
              onClick={() => removing(undefined)}
            >
              {t("cancel")}
            </button>
            <button className="danger" type="button" disabled={busy} onClick={() => confirm(remove)}>
              {t("connectionRemove")}
            </button>
          </div>
        </Dialog>
      )}
    </section>
  );
}
