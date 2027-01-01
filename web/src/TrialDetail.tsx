import { useState, type FormEvent } from "react";
import { api, useAction, useData } from "./api";
import { useLocale } from "./i18n";
import {
  endpoint,
  ratings,
  type Batch,
  type Decision,
  type Detail,
  type Group,
  type Usage,
  type Report,
} from "./trialState";
import { Alert, Dialog, Result } from "./ui";

function UsageLine({ usage, before = false }: { usage: Usage; before?: boolean }) {
  const { t } = useLocale();
  return (
    <small>
      {t(before ? "trialBefore" : "trialNow")} ·{" "}
      {t("trialGroupUsage", {
        calls: usage.calls,
        input: usage.input_tokens,
        output: usage.output_tokens,
        total: usage.input_tokens + usage.output_tokens,
      })}
      {!!usage.uncertain && <> · {t("trialUnknownCount", { count: usage.uncertain })}</>}
    </small>
  );
}

function Diagnostics({ report }: { report: Report }) {
  const { t, label } = useLocale();
  const notes = report.diagnostics;
  if (!notes?.length) return null;
  return (
    <details className="trial-fold" open={notes.some((entry) => entry.outcome === "held")}>
      <summary>{t("trialDiagnostics", { count: notes.length })}</summary>
      {notes.map((entry, index) => (
        <div className="trial-entry stack tight" key={index}>
          <b>
            {t(`trialStep_${entry.stage}`)} · {t(`trialAction_${entry.outcome}`)}
          </b>
          <p>{label(entry.cause)}</p>
          <small>
            <bdi>{[entry.packet, ...(entry.units ?? []), entry.field].filter(Boolean).join(" · ")}</bdi>
          </small>
        </div>
      ))}
    </details>
  );
}

function DecisionView({ item, detail }: { item: Decision; detail: Detail }) {
  const { t, label } = useLocale();
  const excerpt = (cite: { ref: string; start: number; end: number }) => {
    const part = detail.parts.find((p) => p.ref === cite.ref);
    if (!part) return "";
    return Array.from(part.text)
      .slice(cite.start - part.start, cite.end - part.start)
      .join("");
  };
  return (
    <section className="trial-card stack tight">
      <div className="row wrap">
        <span className="chip">
          {item.form ? t(`trialForm_${item.form}`) : t(`trialRoute_${item.status}`)}
        </span>
        {item.combined && item.combined > 1 && <small>{t("trialCombined", { count: item.combined })}</small>}
        {item.via !== "read" && <small>{t(item.via === "copy" ? "trialDirect" : "trialSynth")}</small>}
        {!!item.matches?.length && <small>{t("trialSame")}</small>}
      </div>
      <h4>{item.title || item.focus || item.reason}</h4>
      {item.question && item.question !== item.title && <p>{item.question}</p>}
      {item.claims?.map((claim, index) => (
        <div className="stack tight" key={index}>
          <small>
            {t(`trialClaim_${claim.kind}`)} · {t(`trialBasis_${claim.basis}`)}
          </small>
          <p className="trial-line">{claim.text}</p>
          {claim.evidence.map((cite, i) => (
            <blockquote className="trial-line" key={i}>
              <bdi>{cite.ref}</bdi> · {excerpt(cite)}
            </blockquote>
          ))}
        </div>
      ))}
      {item.checks?.map((check) => (
        <small key={check.id}>
          {check.id} · {t(`trialCheck_${check.result}`)} · <bdi>{check.refs.join(" · ")}</bdi>
        </small>
      ))}
      <small>
        {item.reason} · <bdi>{item.refs.join(" · ")}</bdi>
      </small>
      {item.need
        .filter((missing) => missing !== item.reason)
        .map((missing, index) => (
          <p key={index}>{missing}</p>
        ))}
      {item.issue && <small className="notice warn">{label(item.issue)}</small>}
    </section>
  );
}

export function TrialDetail({
  group,
  batch,
  close,
  save,
  approvals,
  toggle,
  disabled,
}: {
  group: Group;
  batch: Batch;
  close: () => void;
  save: (value: Batch) => void;
  approvals: ReadonlySet<string>;
  toggle: (key: string) => void;
  disabled: boolean;
}) {
  const { t, label, n } = useLocale();
  const body = { batch: batch.id, group: group.id };
  const page = useData<Detail>(endpoint + "/group", body);
  const [review, setReview] = useState<string>(group.review);
  const { busy, error, run } = useAction();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void run(
      () => api<Batch>(endpoint + "/review", { ...body, review }),
      (value) => {
        save(value);
        close();
      },
    );
  }
  return (
    <Dialog large title={t("trialGroup", { index: group.position })} close={close}>
      <small>
        {group.label} · {t(`trialCategory_${group.bucket}`)} ·{" "}
        {t("trialCount", { count: group.messages, pages: group.pages })}
      </small>
      <Result resource={page}>
        {(detail) => (
          <>
            {detail.previous && (
              <>
                <UsageLine usage={detail.previous.usage} before />
                <details className="trial-fold">
                  <summary>
                    {t("trialBefore")} · {t("trialRoute_draft")}{" "}
                    {n(detail.previous.report.items.filter((item) => item.status === "draft").length)}
                  </summary>
                  {detail.previous.review && <small>{t(`trialRate_${detail.previous.review}`)}</small>}
                  {!!detail.previous.report.issues.length && (
                    <small>
                      {Array.from(new Set(detail.previous.report.issues))
                        .map((issue) => label(issue))
                        .join(" · ")}
                    </small>
                  )}
                  {detail.previous.report.items.map((item, i) => (
                    <DecisionView
                      key={i}
                      item={item}
                      detail={{ ...detail, parts: detail.previous?.parts ?? detail.parts }}
                    />
                  ))}
                </details>
              </>
            )}
            {detail.usage && <UsageLine usage={detail.usage} />}
            {detail.decisions.some((reason) => reason !== "intact") && (
              <details className="trial-fold">
                <summary>
                  {t(batch.material === "stored" ? "trialStoredIncluded" : "trialIncluded", {
                    included: group.intact + group.excerpts,
                    turns: group.turns,
                    excerpt: group.excerpts,
                    background: group.context_only,
                  })}
                </summary>
                {detail.decisions.map(
                  (reason, i) =>
                    reason !== "intact" && (
                      <small key={i}>
                        {t("trialTurn", { turn: i + 1 })} ·{" "}
                        {reason === "excerpt" ? t("trialExcerpt") : label(reason)}
                      </small>
                    ),
                )}
              </details>
            )}
            <details className="trial-fold" open={!detail.report}>
              <summary>{t(batch.material === "stored" ? "trialAsSaved" : "trialRaw")}</summary>
              {detail.parts.map((p, i) => {
                const last = detail.parts[i + 1]?.turn !== p.turn;
                const grant = detail.approvals[p.turn];
                return (
                  <div key={p.ref} className="trial-entry stack tight">
                    <small>
                      {t("trialTurn", { turn: p.turn })} · {t(p.role === "user" ? "trialAsk" : "trialReply")}{" "}
                      · <bdi>{p.ref}</bdi>
                      {p.omitted && <> · {t("trialExcerpt")}</>}
                      {p.follows && <> · {t("trialFollows")}</>}
                      {p.context_only && <> · {t("context_only")}</>}
                    </small>
                    <p className="trial-line" dir="auto">
                      {p.text}
                    </p>
                    {last && grant && group.state === "queued" && group.window === batch.window.index && (
                      <label className="check">
                        <input
                          type="checkbox"
                          checked={approvals.has(grant)}
                          disabled={disabled}
                          onChange={() => toggle(grant)}
                        />
                        {t("trialTurnConsent", { turn: p.turn })}
                      </label>
                    )}
                  </div>
                );
              })}
            </details>
            <details className="trial-fold">
              <summary>{t("trialPackets")}</summary>
              {detail.pages.map((p) => (
                <div className="trial-entry" key={p.packet}>
                  <strong>
                    {p.packet} · ≤ {n(p.upper)} Token
                  </strong>
                  <small>{p.core.join(" · ")}</small>
                  {p.background.map((aside) => (
                    <blockquote className="trial-line" key={aside.ref}>
                      {aside.ref} · {aside.text}
                    </blockquote>
                  ))}
                </div>
              ))}
            </details>
            <details className="trial-fold">
              <summary>
                {t("trialPrior")} · {n(detail.old.length)}
              </summary>
              {!detail.old.length && <small>{t("trialNoPrior")}</small>}
              {detail.old.map((old) => (
                <div key={old.knowledge_id} className="trial-entry stack tight">
                  <small>
                    {label(old.status)} · {t(`pref_${old.preference}`)}
                    {!!old.manual && " · " + label("manual")}
                    {!!old.pinned && " · " + t("trialPinned")}
                    {" · "}
                    {t(old.eligible ? "trialInStudy" : "trialNoStudy")}
                  </small>
                  <h4>{old.question}</h4>
                  <p className="trial-line">{old.answer}</p>
                  {old.conditions && <small>{old.conditions}</small>}
                  {old.exceptions && <small>{old.exceptions}</small>}
                </div>
              ))}
            </details>
            {!!group.totals.unconfirmed && <p className="notice warn">{t("trialSkipDetail")}</p>}
            {!group.totals.unconfirmed && detail.report && (
              <>
                <h3>{t("trialNew")}</h3>
                {detail.report.issues.length > 0 && (
                  <p className="notice warn">
                    {t("trialIssue")}{" "}
                    {Array.from(new Set(detail.report.issues))
                      .map((issue) => label(issue))
                      .join(" · ")}
                  </p>
                )}
                <Diagnostics report={detail.report} />
                {detail.report.items.map((item, i) => (
                  <DecisionView key={i} item={item} detail={detail} />
                ))}
                {!!detail.report.changes.length && (
                  <div className="stack tight">
                    <h4>{t("trialChange")}</h4>
                    {detail.report.changes.map((e, i) => (
                      <p key={i}>
                        e{i + 1} · {e.effect || t("trialVerify")} ·{" "}
                        <bdi>{[...e.source, ...e.target].join(" · ")}</bdi>
                      </p>
                    ))}
                  </div>
                )}
                <form className="stack" onSubmit={submit}>
                  <label>
                    {t("trialEvaluation")}
                    <select
                      value={review}
                      disabled={busy || disabled}
                      onChange={(e) => setReview(e.target.value)}
                    >
                      <option value="">{t("trialRateNone")}</option>
                      {ratings.map((r) => (
                        <option key={r} value={r}>
                          {t(`trialRate_${r}`)}
                        </option>
                      ))}
                    </select>
                  </label>
                  <small>{t("trial_only")}</small>
                  <Alert error={error} />
                  <div className="buttons end">
                    <button type="submit" className="primary" disabled={busy || disabled}>
                      {t("trialSave")}
                    </button>
                  </div>
                </form>
              </>
            )}
          </>
        )}
      </Result>
    </Dialog>
  );
}
