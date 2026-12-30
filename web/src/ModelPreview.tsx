import { SlidersHorizontal } from "lucide-react";
import { useState } from "react";
import { api, segment, useAction, useData } from "./api";
import { useWorkspace } from "./context";
import { useLocale } from "./i18n";
import { ModelRow } from "./ModelPanel";
import type { Locale, Models } from "./models";
import { Alert, Dialog, Pager, Result, Text } from "./ui";

type Operation = "generate" | "embed";
type Props = { id: string; close: () => void };
type Excerpt = { ref: string; text: string; role?: string; repetitions?: number };
type Preview = {
  preview_id: string;
  page: number;
  pages: number;
  verify: string | null;
  verify_limit: number;
  renewal: boolean;
  supplement: { missing: number; retained: number } | null;
  payload: { locale?: Locale; parts?: Excerpt[]; sources?: Excerpt[]; texts?: string[] };
};

type Route = Models["routes"][number];

function Recipient({ route, review = false }: { route: Route; review?: boolean }) {
  const { t } = useLocale();
  const name = route.display_name || route.model;
  const title = [route.connection?.label ?? route.id, route.profile, name === route.id ? null : name]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="model-row">
      <details open={route.paid || !!route.connection}>
        <summary>
          {t(review ? "previewReview" : "previewRecipient")} · {title} · {t(`route_${route.kind}`)}
        </summary>
        <ModelRow route={route} />
      </details>
      {route.kind === "plan" && (
        <small>
          {t("previewPlan")}{" "}
          <a href="https://chatgpt.com/settings/usage" rel="noopener noreferrer" target="_blank">
            {t("planUsage")}
          </a>
        </small>
      )}
    </div>
  );
}

function Inputs({ payload }: Pick<Preview, "payload">) {
  const { t, label } = useLocale();
  function excerpt(item: Excerpt) {
    return (
      <div key={item.ref}>
        <small>
          {item.ref}
          {item.role ? " · " + label(item.role) : ""}
          {item.repetitions != null &&
            Number.isSafeInteger(item.repetitions) &&
            item.repetitions >= 4 &&
            " · " + t("previewRepetitions", { count: item.repetitions })}
        </small>
        <Text>{item.text}</Text>
      </div>
    );
  }
  return (
    <>
      {(["parts", "sources"] as const).map((field) => {
        const items = payload[field];
        return items?.length ? (
          <section key={field}>
            <h3>{t(field === "parts" ? "previewParts" : "previewSources")}</h3>
            {items.slice(0, 2).map(excerpt)}
            {items.length > 2 && (
              <details>
                <summary>{t("previewExpand", { count: items.length - 2 })}</summary>
                {items.slice(2).map(excerpt)}
              </details>
            )}
          </section>
        ) : null;
      })}
      {payload.texts && (
        <section>
          <h3>{t("previewTexts")}</h3>
          {payload.texts.map((text, index) => (
            <Text key={index}>{text}</Text>
          ))}
        </section>
      )}
      <details>
        <summary>{t("previewFields")}</summary>
        <pre>{JSON.stringify(payload, null, 2)}</pre>
      </details>
    </>
  );
}

type ReviewProps = Props & {
  operation: Operation;
  models: Models;
  reload: () => void;
};

function Review({ id, close, operation, models, reload }: ReviewProps) {
  const { t } = useLocale();
  const { refresh } = useWorkspace();
  const { busy, error, run, clear } = useAction();
  const [page, show] = useState<{ page: number; preview_id?: string }>({ page: 1 });
  const spec = { operation, expected_revision: models.revision };
  const url = "/questions/" + segment(id);
  const preview = useData<Preview>(url + "/preview", { ...spec, ...page });
  const reset = () => {
    clear();
    show({ page: 1 });
    reload();
    preview.refresh();
  };
  if (preview.error) return <Alert error={preview.error} retry={reset} />;
  return (
    <Result resource={preview}>
      {(item) => {
        const reviewer = models.routes.find((r) => r.id === item.verify);
        const local = models.routes.find((r) => r.id === models.config[operation])?.kind === "local";
        const ready = !busy && !preview.loading && !error && (!item.verify || reviewer?.ready);
        return (
          <>
            <div>
              {item.renewal ? (
                <p className="notice warn" role="status">
                  {t("previewRenewal")}
                </p>
              ) : item.supplement ? (
                <p className="notice warn" role="status">
                  {t("previewSupplement", item.supplement)}
                </p>
              ) : (
                <p>{t(operation === "generate" ? "previewGenerate" : "previewEmbed")}</p>
              )}
              <small>
                {item.payload.locale && (
                  <>{t(item.payload.locale === "zh-CN" ? "previewLanguageZh" : "previewLanguageEn")} · </>
                )}
                {t("previewCount", { count: item.pages })}
              </small>
            </div>
            <div className="between wrap">
              <b role="status">{t("previewPage", { page: item.page, pages: item.pages })}</b>
              <Pager
                offset={item.page - 1}
                limit={1}
                total={item.pages}
                change={(offset) => {
                  if (!busy) show({ page: offset + 1, preview_id: item.preview_id });
                }}
              />
            </div>
            <Inputs payload={item.payload} key={item.preview_id + item.page} />
            {reviewer && (
              <div>
                <p>{t("previewCheck", { count: item.verify_limit })}</p>
                <Recipient route={reviewer} review />
              </div>
            )}
            <p className={local ? "notice" : "notice warn"}>{t(local ? "previewLocal" : "previewRemote")}</p>
            <Alert error={error} retry={reset} />
            <div className="buttons end">
              <button type="button" className="secondary" onClick={close}>
                {t("cancel")}
              </button>
              <button
                type="button"
                className="primary"
                disabled={!ready}
                onClick={() =>
                  void run(
                    () => api(url + "/process", { ...spec, preview_id: item.preview_id }),
                    () => {
                      close();
                      refresh("queued");
                    },
                  )
                }
              >
                {item.renewal
                  ? t("previewRenewSubmit", { count: item.pages })
                  : item.supplement
                    ? t("previewSupplementSubmit", { count: item.supplement.missing })
                    : t("previewSubmit", { count: item.pages })}
              </button>
            </div>
          </>
        );
      }}
    </Result>
  );
}

export function ModelPreview({ id, close }: Props) {
  const { t } = useLocale();
  const { session, go } = useWorkspace();
  const [chosen, choose] = useState<Operation>();
  const data = useData<Models>("/models");
  return (
    <Dialog title={t("previewTitle")} close={close} large>
      <Result resource={data}>
        {(value) => {
          if (session.demo) return <p className="notice">{t("modelDemo")}</p>;
          const operation = chosen ?? (value.config.generate || !value.config.embed ? "generate" : "embed");
          const route = value.routes.find((r) => r.id === value.config[operation]);
          return (
            <>
              <label>
                {t("modelDestination")}
                <select
                  data-initial=""
                  value={operation}
                  onChange={(e) => choose(e.target.value === "embed" ? "embed" : "generate")}
                >
                  <option value="generate">{t("operation_generate")}</option>
                  <option value="embed">{t("operation_embed")}</option>
                </select>
              </label>
              {route ? <Recipient route={route} /> : <p className="notice">{t("routeMissing")}</p>}
              {(!route?.ready || !value.config.daily_calls) && (
                <>
                  {route && <p className="notice">{t(route.ready ? "disabled_model" : "routeNotReady")}</p>}
                  <button
                    type="button"
                    className="text"
                    onClick={() => {
                      close();
                      go({ page: "settings", status: "models" });
                    }}
                  >
                    <SlidersHorizontal size={16} />
                    {t("models")}
                  </button>
                </>
              )}
              {route?.ready && value.config.daily_calls > 0 && (
                <Review
                  key={id + operation + value.revision}
                  models={value}
                  id={id}
                  operation={operation}
                  close={close}
                  reload={data.refresh}
                />
              )}
            </>
          );
        }}
      </Result>
    </Dialog>
  );
}
