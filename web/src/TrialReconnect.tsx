import { KeyRound } from "lucide-react";
import { useId, useState, type FormEvent } from "react";
import { api, useAction } from "./api";
import { useWorkspace } from "./context";
import { useLocale } from "./i18n";
import type { Models } from "./models";
import type { Recipient } from "./trialState";
import { Alert, Dialog } from "./ui";
import "./styles/distillation.css";

export function TrialReconnect({
  models,
  route,
  reload,
}: {
  models: Models;
  route: Recipient;
  reload: () => void;
}) {
  const { t, locale } = useLocale();
  const { refresh } = useWorkspace();
  const [open, show] = useState(false);
  const { run, error, busy, clear } = useAction();
  const help = useId();
  const { config, trial_reconnect: offer } = models;
  const link = route.connection;
  if (!offer || !link || route.id !== config.generate || route.ready) return null;
  const close = () => {
    if (!busy) {
      show(false);
      clear();
    }
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const consent = form.has("consent");
    void run(
      () =>
        api("/models/connections/reconnect", {
          expected_revision: models.revision,
          id: route.id,
          version: link.version,
          preview_id: offer.preview_id,
          api_key: String(form.get("api_key")).trim(),
          authorize_sources: consent,
          allow_charges: consent,
        }),
      () => {
        show(false);
        reload();
        refresh("saved");
      },
    );
  };
  return (
    <>
      <button type="button" className="primary" aria-haspopup="dialog" onClick={() => show(true)}>
        <KeyRound size={17} aria-hidden="true" />
        {t("trialReconnect")}
      </button>
      {open && (
        <Dialog title={t("trialReconnect")} close={close}>
          <form className="stack trial-reconnect" onSubmit={submit} autoComplete="off" onChange={clear}>
            <p>{t("trialRecoverHint", { count: offer.groups })}</p>
            <section className="trial-card stack tight">
              <bdi>
                {link.label} · {route.model}
              </bdi>
              <small>
                {link.protocol === "responses" ? "Responses API" : "Chat Completions"} · {link.base_url}
              </small>
              <small>
                {t("trialRecoverLimits", { daily: config.daily_calls, minute: config.calls_per_minute })}{" "}
                {link.unpriced
                  ? t("connectionUnpriced")
                  : t("trialRecoverPrice", {
                      amount: new Intl.NumberFormat(locale, {
                        style: "currency",
                        currency: "USD",
                        maximumFractionDigits: 6,
                      }).format(config.daily_cost_micros / 1e6),
                    })}
              </small>
            </section>
            <div className="stack tight">
              <label>
                {t("connectionKey")}
                <input
                  type="password"
                  name="api_key"
                  required
                  data-initial
                  maxLength={8192}
                  autoComplete="off"
                  spellCheck={false}
                  disabled={busy}
                  placeholder={t("connectionKeyHint")}
                  aria-describedby={help}
                />
              </label>
              <small id={help}>{t("connectionSession")}</small>
            </div>
            <div className="stack tight">
              <strong>{t("trialRecoverScope")}</strong>
              <div className="trial-sources">
                {offer.sources.map((name, i) => (
                  <bdi key={i}>{name}</bdi>
                ))}
              </div>
              {!!offer.other_sources && (
                <small>{t("trialOtherSources", { count: offer.other_sources })}</small>
              )}
              <label className="check">
                <input type="checkbox" name="consent" required disabled={busy} />
                {t("trialRecoverConsent")}
              </label>
            </div>
            <Alert
              error={error}
              retry={
                error && ["stale_config", "stale_preview", "stale_version"].includes(error.code)
                  ? reload
                  : undefined
              }
            />
            <div className="buttons end">
              <button type="button" className="quiet" disabled={busy} onClick={close}>
                {t("cancel")}
              </button>
              <button type="submit" className="primary" disabled={busy}>
                {t("trialRecoverSave")}
              </button>
            </div>
          </form>
        </Dialog>
      )}
    </>
  );
}
