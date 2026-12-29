import { useId, useMemo, useState, type FormEvent } from "react";
import { api, segment, useAction } from "./api";
import { useWorkspace } from "./context";
import { type EntryEdit, useEntryCheck } from "./EntryEditor";
import { useLocale } from "./i18n";
import type { KnowledgeDetail } from "./models";
import { Alert, Dialog, Text } from "./ui";

function masked(value: string) {
  return (
    typeof value !== "string" ||
    /[\[<【]\s*(?:redacted|masked|removed|hidden|已隐藏|已移除|已删除|已脱敏)\s*[\]>】]/iu.test(
      value.normalize("NFKC"),
    )
  );
}

export function needsSetup(item: KnowledgeDetail) {
  return (
    !item.pending_update &&
    !item.eligible &&
    (item.answer_caution === "missing_setup" || item.answer_caution === "hidden_setup")
  );
}

// Bind the full question to one visible user quote on this version. A matching
// title, a nearby message or two redacted locators cannot establish identity.
function sourceText(item: KnowledgeDetail) {
  const version = item.versions.find((v) => v.id === item.version_id);
  if (!version || version.historical || version.evidence.some((q) => !q.complete)) return;
  const quotes = version.evidence.filter((q) => q.role === "user" && q.usage === "question");
  const quote = quotes[0];
  if (
    !quote ||
    quotes.length !== 1 ||
    !quote.thread_id ||
    !quote.message_id ||
    !Number.isSafeInteger(quote.revision) ||
    !Number.isSafeInteger(quote.start) ||
    !Number.isSafeInteger(quote.end) ||
    quote.start < 0 ||
    quote.end <= quote.start ||
    [quote.thread_id, quote.message_id, quote.branch, item.answer].some(masked)
  )
    return;
  const matches = item.questions.filter(
    (q) =>
      q.scope_id === item.scope_id &&
      q.source === quote.source &&
      q.thread_id === quote.thread_id &&
      q.message_id === quote.message_id &&
      q.branch === quote.branch &&
      q.revision === quote.revision &&
      q.knowledge_ids?.includes(item.id) &&
      q.kind === "question" &&
      q.complete &&
      !q.pending_update,
  );
  const source = matches.length === 1 ? matches[0] : undefined;
  if (!source || masked(source.text)) return;
  const points = Array.from(source.text);
  if (quote.end <= points.length && points.slice(quote.start, quote.end).join("") === quote.text)
    return source.text;
}

export function RepairQuestion(props: EntryEdit<KnowledgeDetail> & { saved: () => void }) {
  const { item, current, close, saved } = props;
  const { t } = useLocale();
  const help = useId();
  const { refresh } = useWorkspace();
  const [draft, write] = useState<string>();
  const action = useAction();
  const { blocked, notice } = useEntryCheck(
    props,
    (next) =>
      next.scope_id !== item.scope_id ||
      next.version_id !== item.version_id ||
      next.status !== item.status ||
      next.answer_caution !== item.answer_caution ||
      !needsSetup(next),
    action,
  );
  // Opening the dialog triggers a fresh read. Never reveal a cached prompt while awaiting it.
  const latest = current.data;
  const waiting = latest === item || current.loading;
  const expired = action.error?.code === "stale_evidence";
  const source = useMemo(
    () => (!blocked && !expired && latest && latest !== item ? sourceText(latest) : undefined),
    [blocked, expired, latest, item],
  );
  const question = (draft ?? item.question).trim();
  const unsafe =
    !!question &&
    (masked(question) || (item.answer_caution === "hidden_setup" && question === source?.trim()));
  const disabled =
    !source || waiting || action.busy || !question || question === item.question.trim() || unsafe;
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled) return;
    void action.run(
      () => api("/knowledge/" + segment(item.id), { version_id: item.version_id, question }, "PATCH"),
      () => {
        saved();
        close();
        refresh("saved");
      },
    );
  }
  return (
    <Dialog title={t("repairQuestion")} close={close} large>
      <form className="stack" onSubmit={submit}>
        {!waiting && source && latest && (
          <div className="stack tight">
            <h3>{t("repairSource")}</h3>
            <blockquote>
              <Text>{source}</Text>
            </blockquote>
            <h3>{t("answer")}</h3>
            <Text>{latest.answer}</Text>
          </div>
        )}
        {(source || draft !== undefined) && (
          <>
            <label>
              {t("question")}
              <textarea
                required
                rows={4}
                dir="auto"
                maxLength={4000}
                aria-describedby={help}
                value={draft ?? item.question}
                readOnly={!source || action.busy}
                onChange={(event) => write(event.currentTarget.value)}
              />
            </label>
            <small id={help}>{t("repairHelp", { practice: t("practice") })}</small>
            {unsafe && <Alert>{t("repairOmitAnswer")}</Alert>}
          </>
        )}
        {waiting && !blocked ? (
          <small role="status">{t("loading")}</small>
        ) : expired || (!blocked && !source) ? (
          <Alert>{t("repairUnavailable")}</Alert>
        ) : (
          notice
        )}
        <div className="buttons end">
          <button className="secondary" type="button" onClick={close}>
            {t("cancel")}
          </button>
          <button className="primary" type="submit" disabled={disabled}>
            {t("repairSave")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
