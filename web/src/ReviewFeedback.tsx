import { ArrowUpRight, MessageSquareText } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useAction, useData } from "./api";
import { useWorkspace } from "./context";
import { prepareFeedback, requestFeedback, type Advice, type CheckedPreview } from "./feedback";
import { noResend, generator } from "./generation";
import { useLocale } from "./i18n";
import type { Models, Review } from "./models";
import { Alert, Dialog, Loading, Text } from "./ui";
import { RecipientInfo, recipientName } from "./RecipientInfo";

type Inputs = { item: Review; text: string; apply: (item: Review) => void; unavailable: () => void };

export function CorrectAnswer({ item }: { item: Review }) {
  const { t } = useLocale();
  const { go } = useWorkspace();
  return (
    <button
      type="button"
      className="text feedback-correct"
      onClick={() =>
        go({ page: "knowledge", id: item.knowledge_id, version: item.version_id, fromReview: true })
      }
    >
      {t("feedbackCorrect")} <ArrowUpRight size={16} aria-hidden="true" />
    </button>
  );
}

function Disclosure({ value }: { value: CheckedPreview }) {
  const { t, n } = useLocale();
  const { route, payload } = value.preview;
  return (
    <>
      <RecipientInfo route={route} language={payload.locale} />
      <div className="stack tight">
        <span className="eyebrow">{t(`kind_${payload.kind}`)}</span>
        <h4 dir="auto">{payload.question}</h4>
      </div>
      <div className="feedback-columns">
        <div className="stack">
          {payload.answer.map((x) => (
            <div key={x.id}>
              <small>
                {t("feedbackAnswer")} · {n(x.id)}
              </small>
              <Text>{x.text}</Text>
            </div>
          ))}
        </div>
        <div className="stack">
          {payload.evidence.map((x) => (
            <div key={x.id}>
              <small>
                {t(`feedback_${x.type}`)} · {n(x.id)}
              </small>
              <Text>{x.text}</Text>
            </div>
          ))}
        </div>
      </div>
      <details>
        <summary>{t("feedbackFields")}</summary>
        <pre dir="ltr">{JSON.stringify(payload, null, 2)}</pre>
      </details>
      <p className="subtext">
        {t("feedbackPrivacy")} {t(route.kind === "local" ? "compareLocal" : "compareRemote")}
      </p>
    </>
  );
}

function AdvicePanel({ item, advice, dismiss }: { item: Review; advice: Advice; dismiss: () => void }) {
  const { t, n } = useLocale();
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus({ preventScroll: true });
    heading.current?.scrollIntoView({ block: "start" });
  }, []);
  return (
    <section className="feedback-report stack">
      <div className="stack tight">
        <h3 ref={heading} tabIndex={-1}>
          {t("feedbackTitle")}
        </h3>
        <small>
          {t(item.verified ? "verifiedAnswer" : "earlierAnswer")} · {t("feedbackReady")}
        </small>
      </div>
      {advice.findings.map(({ evidence, answer, judgment }) => (
        <div key={evidence.id} className="feedback-finding stack tight">
          <h4>{t(`feedback_${judgment}`)}</h4>
          {judgment === "uncertain" && <small>{t("feedbackWhy")}</small>}
          <div className="feedback-columns">
            {answer && (
              <div>
                <small>
                  {t("feedbackAnswer")} · {n(answer.id)}
                </small>
                <Text>{answer.text}</Text>
              </div>
            )}
            <div>
              <small>
                {t(`feedback_${evidence.type}`)} · {n(evidence.id)}
              </small>
              <Text>{evidence.text}</Text>
            </div>
          </div>
        </div>
      ))}
      {advice.follow_up && (
        <div className="stack tight">
          <h4>{t("feedbackFollow")}</h4>
          <Text>{advice.follow_up}</Text>
        </div>
      )}
      <div className="buttons">
        <CorrectAnswer item={item} />
        <button type="button" className="quiet" onClick={dismiss}>
          {t("feedbackRetire")}
        </button>
      </div>
    </section>
  );
}

type Receipt = { advice?: Advice; interrupted?: boolean };

function Consent({ item, text, apply, close, unavailable }: Inputs & { close: (receipt?: Receipt) => void }) {
  const { t, locale } = useLocale();
  const { go, refresh } = useWorkspace();
  const models = useData<Models>("/models");
  const route = models.data && generator(models.data);
  const [value, review] = useState<CheckedPreview>();
  const [accepted, accept] = useState(false);
  const { error: failure, run, busy } = useAction();
  const error = failure ?? models.error;
  const failed = !!error;
  const expired =
    error && ["review_stale", "review_unavailable", "review_deferred", "stale_version"].includes(error.code);
  const spent = error && noResend(error, !!value);
  const anchor = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (!value && !failed) return;
    anchor.current?.focus({ preventScroll: true });
    anchor.current?.scrollIntoView({ block: "nearest" });
  }, [failed, value]);
  function finish() {
    if (expired) {
      unavailable();
      close();
      return;
    }
    if (busy) refresh();
    close(spent || (busy && value) ? { interrupted: true } : undefined);
  }
  function preview() {
    if (!route || !models.data) return;
    const revision = models.data.revision;
    void run(
      () => prepareFeedback(item, text, locale, revision, route),
      (data) => {
        apply(data.preview.review);
        review(data);
      },
    );
  }
  function confirm() {
    if (!value || !accepted || error || busy) return;
    void run(
      () => requestFeedback(value),
      (result) => {
        apply(result.review);
        close({ advice: result.advice });
      },
    );
  }
  return (
    <Dialog title={t("feedbackOpen")} large={!!value && !failed} close={finish}>
      <div className="feedback-check stack">
        {models.loading ? (
          <Loading />
        ) : (
          <>
            <h3 ref={anchor} tabIndex={-1}>
              {t(
                failed || !route ? "feedbackUnavailableTitle" : value ? "feedbackPayload" : "feedbackChoose",
              )}
            </h3>
            {error ? (
              <>
                <Alert error={error}>
                  {error.code === "protected"
                    ? t("feedbackProtected")
                    : error.code === "too_large"
                      ? t("feedbackLimit")
                      : expired
                        ? t("feedbackAccess")
                        : null}
                </Alert>
                {!expired && <p>{t(spent ? "feedbackCheckUsage" : "feedbackManual")}</p>}
              </>
            ) : !route ? (
              <p>{t("feedbackUnavailable")}</p>
            ) : value ? (
              <>
                <small>{t("feedbackHintRecorded")}</small>
                <Disclosure value={value} />
              </>
            ) : (
              <>
                <p>{t("feedbackBefore")}</p>
                <small>{t("feedbackTemporary")}</small>
              </>
            )}
            {value && !failed && (
              <label className="check">
                <input
                  type="checkbox"
                  checked={accepted}
                  disabled={busy}
                  onChange={(event) => accept(event.currentTarget.checked)}
                />
                <span>{t("feedbackAllow", { recipient: recipientName(value.preview.route) })}</span>
              </label>
            )}
            {value && busy && (
              <div role="status" className="notice">
                {t("feedbackSending")}
              </div>
            )}
          </>
        )}
        <div className="buttons end">
          {(failed || (!route && !models.loading)) && !expired && (
            <button type="button" className="text" onClick={() => go({ page: "settings", status: "models" })}>
              {t("feedbackUsage")}
            </button>
          )}
          <button type="button" className="secondary" data-initial onClick={finish}>
            {t(expired ? "closeRefresh" : "feedbackSkip")}
          </button>
          {route && !failed && !models.loading && (
            <button
              type="button"
              className="primary"
              key={value ? "send" : "preview"}
              disabled={busy || (!!value && !accepted)}
              onClick={value ? confirm : preview}
            >
              {t(
                busy
                  ? "pending"
                  : !value
                    ? "feedbackShow"
                    : value.preview.route.kind === "local"
                      ? "feedbackLocal"
                      : "feedbackSend",
              )}
            </button>
          )}
        </div>
      </div>
    </Dialog>
  );
}

export function ReviewFeedback(props: Inputs & { disabled: boolean }) {
  const { t } = useLocale();
  const [open, show] = useState(false);
  const [outcome, save] = useState<Receipt>();
  const status = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    show(false);
    save((old) => (old?.advice ? {} : old));
  }, [props.text]);
  useEffect(() => {
    if (outcome?.interrupted) status.current?.focus();
  }, [outcome]);
  if (!props.text.trim()) return null;
  if (outcome?.advice)
    return (
      <AdvicePanel
        item={props.item}
        advice={outcome.advice}
        dismiss={() => {
          save({});
          requestAnimationFrame(() => status.current?.focus());
        }}
      />
    );
  if (outcome)
    return (
      <p ref={status} role="status" tabIndex={-1} className="subtext feedback-receipt">
        {t(outcome.interrupted ? "feedbackCheckUsage" : "feedbackSent")}
      </p>
    );
  return (
    <>
      <button
        className="text feedback-trigger"
        type="button"
        aria-haspopup="dialog"
        disabled={props.disabled}
        onClick={() => show(true)}
      >
        <MessageSquareText size={16} aria-hidden="true" />
        {t("feedbackOpen")}
      </button>
      {open && (
        <Consent
          {...props}
          close={(result) => {
            show(false);
            if (result) save(result);
          }}
        />
      )}
    </>
  );
}
