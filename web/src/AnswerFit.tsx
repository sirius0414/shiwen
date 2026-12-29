import { MessageSquareText } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, ApiError, requestInference, segment, useAction } from "./api";
import { noResend, validateRecipient, type Recipient } from "./generation";
import { useLocale } from "./i18n";
import type { AnswerCheck, KnowledgeDetail, Locale } from "./models";
import { RecipientInfo, recipientName } from "./RecipientInfo";
import { Alert, Dialog, Loading, Text } from "./ui";

const fields = ["question", "reply", "conditions", "exceptions"] as const;
type Preview = {
  preview_id: string;
  route: Recipient;
  payload: { question: string; reply: string; conditions?: string; exceptions?: string };
};
type Consent = { locale: Locale; preview?: Preview; accepted: boolean };

function validatePreview(value: Preview, item: KnowledgeDetail) {
  const { payload, preview_id, route } = value;
  validateRecipient(route);
  if (
    typeof preview_id !== "string" ||
    !/^[a-f0-9]{64}$/.test(preview_id) ||
    !payload ||
    typeof payload !== "object" ||
    !Object.keys(payload).every((field) => fields.some((name) => name === field)) ||
    !fields.every((name) => {
      const expected = item[name === "reply" ? "answer" : name];
      return expected ? payload[name] === expected : payload[name] === undefined;
    }) ||
    !payload.question ||
    !payload.reply
  )
    throw new ApiError("invalid_response");
  return value;
}

function validResult(value: AnswerCheck) {
  return (
    typeof value.judgment === "string" &&
    ["yes", "no", "uncertain"].includes(value.judgment) &&
    Number.isSafeInteger(value.checked_at) &&
    value.checked_at > 0 &&
    Number.isFinite(new Date(value.checked_at * 1000).getTime())
  );
}

function Inputs({ value }: { value: Preview }) {
  const { t, locale } = useLocale();
  const { route, payload } = value;
  return (
    <>
      <p>{t("fitPurpose")}</p>
      <RecipientInfo route={route} language={locale} />
      <small>{t("fitPreview")}</small>
      {fields.map(
        (name) =>
          payload[name] && (
            <div className="stack tight" key={name}>
              <h4>{t(name === "reply" ? "fitReply" : name)}</h4>
              <Text>{payload[name]}</Text>
            </div>
          ),
      )}
      <details>
        <summary>{t("feedbackFields")}</summary>
        <pre dir="ltr">{JSON.stringify(payload, null, 2)}</pre>
      </details>
      <small>{t(route.kind === "local" ? "compareLocal" : "compareRemote")}</small>
    </>
  );
}

type Props = { item: KnowledgeDetail; refresh: () => void; invalidate: () => void };

export function AnswerFit({ item, refresh, invalidate }: Props) {
  const { t, locale, fmt } = useLocale();
  const path = "/knowledge/" + segment(item.id) + "/answer-check";
  const [consent, setConsent] = useState<Consent>();
  const [received, save] = useState<AnswerCheck>();
  const [submitted, mark] = useState(false);
  const receipt = item.answer_check ?? received;
  const blocked = item.answer_check_blocked;
  const { run, error, busy } = useAction();
  const dialog = !blocked && !receipt && consent?.locale === locale ? consent : undefined;
  const preview = dialog?.preview;
  const locked = error && (noResend(error, submitted) || (submitted && error.code === "invalid_proposal"));
  const lost = error && ["stale_version", "not_found", "scope_denied"].includes(error.code);
  const outdated = error && ["stale_preview", "stale_config", "stale_evidence"].includes(error.code);
  const heading = useRef<HTMLHeadingElement>(null);
  const status = useRef<HTMLDivElement>(null);
  const recheck = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const rememberTrigger = useCallback((button: HTMLButtonElement | null) => {
    if (
      !button &&
      (document.activeElement === trigger.current ||
        heading.current?.closest("dialog")?.contains(document.activeElement))
    ) {
      returnFocus.current = true;
    }
    trigger.current = button;
  }, []);
  // A read-only refresh can replace its own button. Transfer focus only
  // if it was still on that button when the new result arrived.
  const rememberRecheck = useCallback((button: HTMLButtonElement | null) => {
    if (!button && recheck.current === document.activeElement) returnFocus.current = true;
    recheck.current = button;
  }, []);
  useEffect(() => {
    if (consent && !dialog) setConsent(undefined);
  }, [consent, dialog]);
  useEffect(() => {
    if (lost) invalidate();
  }, [lost, invalidate]);
  useEffect(() => {
    const target = status.current ?? recheck.current ?? trigger.current;
    if (returnFocus.current && target) {
      target.focus();
      returnFocus.current = false;
    }
  }, [error, preview, receipt, submitted, !!dialog, blocked]);
  // Complete the focus change before the new controls can receive a keydown.
  // Moving focus between Space down and up can discard a checkbox activation.
  useLayoutEffect(() => {
    if (error || (preview && !submitted)) heading.current?.focus();
  }, [error, preview, submitted]);
  function start() {
    if (busy || consent || locked || receipt || blocked || item.answer_checkable !== true) return;
    mark(false);
    setConsent({ locale, accepted: false });
    void run(
      async () => {
        const value = await api<Preview>(path + "/preview", { version_id: item.version_id, locale });
        return validatePreview(value, item);
      },
      (value) => setConsent((open) => (open?.locale === locale ? { ...open, preview: value } : undefined)),
    );
  }
  function send() {
    if (!preview || !dialog.accepted || busy || error || submitted || blocked || receipt) return;
    mark(true);
    void run(
      async () => {
        const value = await requestInference<AnswerCheck>(path, {
          version_id: item.version_id,
          locale,
          preview_id: preview.preview_id,
          confirm: true,
        });
        if (!validResult(value)) throw new ApiError("invalid_response");
        return value;
      },
      (value) => {
        returnFocus.current = heading.current?.closest("dialog")?.open ?? false;
        setConsent(undefined);
        save(value);
        refresh();
      },
    );
  }
  function close() {
    returnFocus.current = !!locked;
    setConsent(undefined);
    if (locked || outdated || error?.code === "authorization") refresh();
  }
  if (receipt) {
    if (!validResult(receipt)) return null;
    return (
      <div ref={status} role="status" tabIndex={-1} className="notice">
        <div className="stack tight">
          <strong>
            {t("fitOpinion")} · {fmt(receipt.checked_at, "exact")} · {t("beijing")}
          </strong>
          <span>{t(`fit_${receipt.judgment}`)}</span>
          <small>{t("fitLimit")}</small>
        </div>
      </div>
    );
  }
  if (lost) return null;
  if (blocked || (locked && !dialog)) {
    const reason = blocked === "unknown_usage" ? "fitUsageUnknown" : "fitRecorded";
    return (
      <div className="stack tight">
        <div role="status" className="stack tight">
          {blocked ? (
            <>
              <p>{t(submitted && busy ? "fitWaiting" : reason)}</p>
              <small>{t("fitReadOnly")}</small>
            </>
          ) : (
            <p className="subtext">{t("fitInterrupted")}</p>
          )}
        </div>
        <div className="buttons">
          <button
            ref={rememberRecheck}
            type="button"
            className="text"
            onClick={(event) => {
              event.currentTarget.focus({ preventScroll: true });
              refresh();
            }}
          >
            {t("fitRefresh")}
          </button>
        </div>
      </div>
    );
  }
  return (
    <>
      <div className="buttons">
        <button
          type="button"
          ref={rememberTrigger}
          className="secondary"
          aria-haspopup="dialog"
          disabled={busy && !dialog}
          onClick={start}
        >
          <MessageSquareText aria-hidden="true" size={16} />
          {t("answerFit")}
        </button>
        {submitted && busy && !dialog && <small role="status">{t("fitSending")}</small>}
      </div>
      {dialog && (
        <Dialog title={t("answerFit")} large close={close}>
          <div className="feedback-check stack">
            <h3 ref={heading} tabIndex={-1}>
              {t("fitReview")}
            </h3>
            {error ? (
              <Alert error={error}>{outdated ? t("fitExpired") : locked ? t("fitInterrupted") : null}</Alert>
            ) : preview ? (
              <>
                <Inputs value={preview} />
                <label className="check">
                  <input
                    type="checkbox"
                    disabled={busy}
                    checked={dialog.accepted}
                    onChange={(event) => setConsent({ ...dialog, accepted: event.currentTarget.checked })}
                  />
                  <span>{t("fitAllow", { recipient: recipientName(preview.route) })}</span>
                </label>
                {busy && (
                  <p role="status" className="notice">
                    {t("fitSending")}
                  </p>
                )}
              </>
            ) : (
              <Loading />
            )}
            <div className="buttons end">
              <button type="button" className="secondary" data-initial onClick={close}>
                {t(locked ? "fitRefresh" : error || submitted ? "close" : "cancel")}
              </button>
              {preview && !error && (
                <button type="button" className="primary" disabled={!dialog.accepted || busy} onClick={send}>
                  {t(busy ? "pending" : "fitSend")}
                </button>
              )}
            </div>
          </div>
        </Dialog>
      )}
    </>
  );
}
