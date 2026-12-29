import { ArrowRight, ChevronRight, CornerDownRight, Ellipsis, Lightbulb, RotateCcw } from "lucide-react";
import { useState } from "react";
import { api, segment, useAction } from "./api";
import { useWorkspace } from "./context";
import { midnight, shift, useLocale, words, type Key } from "./i18n";
import { noHistoryReader } from "./models";
import type { Coverage, Gap, Match, PendingCheck, SearchMatch } from "./models";
import type { QuestionRow } from "./searchRows";
import { EntryLabel } from "./SearchLabels";
import { Alert, Dialog } from "./ui";
import { RepeatAid } from "./RepeatAid";
import { PossibleMeanings } from "./PossibleMeaning";
import { Separation } from "./Separation";

export function PracticeChecks({ pending, brief = false }: { pending: number; brief?: boolean }) {
  const { t, n } = useLocale();
  return (
    <p role="status" className={brief ? "subtext" : "notice"}>
      <span>
        <strong>
          {t("practiceChecks")} · {n(pending)}
        </strong>
        <br />
        {t("practiceChecksHelp")}
      </span>
    </p>
  );
}

function PendingChecks({ checks, paused }: { checks: PendingCheck[]; paused: boolean }) {
  const { t, count, fmt } = useLocale();
  function dates(items: PendingCheck[]) {
    return (
      <ul role="list">
        {items.map((item) => {
          const midnightEnd = item.stop === midnight(shift(item.day, 1));
          return (
            <li key={item.start}>
              <time dateTime={item.day}>{fmt(item.day, "day")}</time>
              {" · "}
              {item.start === midnight(item.day) && midnightEnd
                ? t("fullDate")
                : t("withinDate", {
                    from: fmt(item.start, "clock"),
                    to: midnightEnd ? "24:00:00" : fmt(item.stop, "clock"),
                  })}
              <small>
                {t("requestedCheck")} · {fmt(item.requested_at, "exact")}
              </small>
            </li>
          );
        })}
      </ul>
    );
  }
  return (
    <div className="pending-checks">
      <div className="between wrap">
        <strong>
          {t("pendingChecks")} · {count(checks.length, " 个日期", "date")}
        </strong>
        <small>{t("beijing")}</small>
      </div>
      <p>{t(paused ? "checksPaused" : "checksAwaiting")}</p>
      {dates(checks.slice(0, 2))}
      {checks.length > 2 && (
        <details>
          <summary>{t("otherChecks", { n: checks.length - 2 })}</summary>
          {dates(checks.slice(2))}
        </details>
      )}
    </div>
  );
}

export function SourceCoverage({
  coverage,
  compact = false,
  serverTime,
}: {
  coverage: Coverage[];
  compact?: boolean;
  serverTime?: number;
}) {
  const { t, fmt, label } = useLocale();
  return (
    <div className="coverage">
      {coverage.length ? (
        coverage.map((source, index) => {
          const history = noHistoryReader(source.kind);
          const inactive = ["paused", "disabled", "denied"].includes(source.status);
          return (
            <article key={[source.scope_id, source.device_id, index].join("-")}>
              <div className="between wrap">
                <strong>{source.label || t(source.kind)}</strong>
                <span className={"chip " + (source.complete && !history ? "" : "warn")}>
                  {history && !inactive
                    ? t("noReader")
                    : label(source.status, source.complete ? t("inspected") : t("partial"))}
                </span>
              </div>
              <small>
                {t(source.kind)}
                {source.device_label && " · " + source.device_label}
              </small>
              {!history && !!source.gaps?.length && (
                <details>
                  <summary>{t("missingRanges", { n: source.gaps.length })}</summary>
                  {source.gaps.map((period) => (
                    <small key={period.start}>
                      {fmt(period.start, "exact")} – {fmt(period.stop, "exact")} · {t("beijing")}
                    </small>
                  ))}
                </details>
              )}
              {!compact && (
                <>
                  <small>
                    {source.last_success
                      ? t("lastSync") + " · " + fmt(source.last_success, "exact")
                      : t("noSync")}
                  </small>
                  {source.last_seen && (
                    <small>
                      {t("lastSeen")} · {fmt(source.last_seen, "exact")}
                    </small>
                  )}
                  {source.start && source.stop && (
                    <small>
                      {fmt(source.start, "exact")} – {fmt(source.stop, "exact")} · {t("beijing")}
                    </small>
                  )}
                  {!history && source.reason && <small>{label(source.reason, source.reason)}</small>}
                  {history && inactive && <small>{t("noReader")}</small>}
                  {history && !!source.backfills?.length && <small>{t("historyPending")}</small>}
                  {!history && !!source.backfills?.length && (
                    <PendingChecks
                      checks={source.backfills}
                      paused={source.schedule === "paused" || source.status === "paused"}
                    />
                  )}
                  {!history &&
                    source.schedule &&
                    !(
                      (source.schedule === "paused" ||
                        source.schedule === "incremental" ||
                        source.schedule === "daily") &&
                      source.backfills?.length
                    ) && (
                      <small>
                        {source.schedule === "manual"
                          ? t("manualScan")
                          : source.schedule === "paused" || source.schedule === "disabled"
                            ? label(source.schedule)
                            : source.due_at == null
                              ? t("noScan")
                              : source.due_at <= (serverTime ?? Date.now() / 1000)
                                ? t("waitingScan")
                                : t("expectedScan") + " · " + fmt(source.due_at, "exact")}
                      </small>
                    )}
                </>
              )}
            </article>
          );
        })
      ) : (
        <p className="muted">{t("notConnected")}</p>
      )}
    </div>
  );
}

function cueKey(code: string): Key {
  const key = "match_" + code.trim();
  return Object.hasOwn(words, key) ? (key as Key) : "match_unknown";
}
export function SearchCue({ match }: { match?: SearchMatch }) {
  const { t } = useLocale();
  if (!match) return null;
  const relation = match.relation === "same" ? t("sameWording") : t(cueKey(match.relation));
  const keys = Array.from(new Set([relation, ...match.differences.map((key) => t(cueKey(key)))]));
  return (
    <small className="search-cue">
      {t("searchCue")} · {keys.join(" · ")}
    </small>
  );
}

export function QuestionLink({
  question,
  selected,
  onChoose,
  position,
}: {
  question: QuestionRow;
  position?: number;
  selected?: boolean;
  onChoose?: () => void;
}) {
  const { t, recordTime, label, category } = useLocale();
  const { go } = useWorkspace();
  return (
    <button
      type="button"
      className="question-link"
      aria-current={selected ? "true" : undefined}
      onClick={onChoose ?? (() => go({ page: "questions", id: question.id }))}
    >
      <div className="note-copy">
        <div dir="auto" className="clamp">
          {question.text}
        </div>
        <EntryLabel
          entry={question}
          position={position}
          detail={[
            recordTime(question.sent_at, question.precision, "timestamp", question.day),
            question.domain && category(question.domain, question.manual_domain),
            question.kind !== "question" && label(question.kind),
            !question.complete && label("incomplete"),
            question.pending_update && t("sourceUpdating"),
          ]
            .filter(Boolean)
            .join(" · ")}
        />
        <SearchCue match={question.search_match} />
      </div>
      <ChevronRight aria-hidden="true" size={17} />
    </button>
  );
}
export function SuggestedGap({ gap }: { gap: Gap }) {
  const { t } = useLocale();
  const { go, refresh } = useWorkspace();
  const { run, busy, error } = useAction();
  const [options, open] = useState(false);
  function decide(decision: string) {
    void run(
      () => api("/gaps/" + segment(gap.id), { decision }),
      () => refresh("saved"),
    );
  }
  return (
    <article className="gap-note">
      <div className="between">
        <div className="row eyebrow">
          <Lightbulb aria-hidden="true" size={18} />
          {t("newIdeas")}
        </div>
        <button
          type="button"
          className="icon"
          aria-expanded={options}
          aria-label={t("reminderOptions")}
          onClick={() => open(!options)}
        >
          <Ellipsis aria-hidden="true" size={18} />
        </button>
      </div>
      {options && (
        <div className="buttons tight">
          {(["later", "known", "dismiss"] as const).map((choice) => (
            <button
              key={choice}
              disabled={busy}
              type="button"
              className="text"
              onClick={() => decide(choice)}
            >
              {t(choice)}
            </button>
          ))}
        </div>
      )}
      <Alert error={error} />
      <h3 dir="auto">{gap.title}</h3>
      <p dir="auto">{gap.reason}</p>
      <button className="text" type="button" onClick={() => go({ page: "knowledge", id: gap.knowledge_id })}>
        {t("contextLink")}
        <ArrowRight aria-hidden="true" size={16} />
      </button>
      <PossibleMeanings gap={gap} key={gap.id} />
    </article>
  );
}

const decisions = [
  "forgot",
  "confirm",
  "scenario",
  "deeper",
  "wrong",
  "mute",
  "not_understood",
  "application",
  "obsolete",
  "procedure",
  "prerequisite",
];
export function Repeat({ match }: { match: Match }) {
  const { t, recordTime } = useLocale();
  const { go, refresh, route } = useWorkspace();
  const [opened, open] = useState(false);
  const [preview, split] = useState(false);
  const close = () => {
    open(false);
    split(false);
  };
  const { run, busy, error } = useAction();
  const reasonLabel = (code: string) => t(cueKey(code));
  const cues = Array.from(
    new Set(
      match.reason
        .split(/[,，.]/)
        .filter(Boolean)
        .map(reasonLabel),
    ),
  );
  const corrected = match.decision === "wrong" || match.decision === "scenario";
  const decide = (decision: string | null) =>
    void run(
      () => api("/matches/" + segment(match.id), { decision }),
      () => {
        refresh(decision === "wrong" ? "wrongSaved" : "saved");
        if (route.page !== "questions" || (decision !== "wrong" && decision !== "scenario")) close();
      },
    );
  return (
    <>
      <button type="button" className="question-link" aria-haspopup="dialog" onClick={() => open(true)}>
        <CornerDownRight aria-hidden="true" size={17} />
        <div className="note-copy">
          <div dir="auto" className="clamp">
            {match.question}
          </div>
          <small>
            {recordTime(match.previous_at, match.previous_precision, "short")} →{" "}
            {recordTime(match.sent_at, match.precision, "short")}
            {match.decision &&
              decisions.includes(match.decision) &&
              " · " + t(("decide_" + match.decision) as Key)}
          </small>
        </div>
        <ChevronRight aria-hidden="true" size={16} />
      </button>
      {!opened && <RepeatAid match={match} />}
      {opened && (
        <Dialog
          key={String(preview)}
          large
          title={t(preview ? "splitPreview" : "compareQuestions")}
          close={close}
        >
          {preview ? (
            <Separation match={match} back={() => split(false)} />
          ) : (
            <>
              <div className="two">
                {[
                  {
                    id: match.previous_id,
                    title: t("previousQuestion"),
                    at: match.previous_at,
                    precision: match.previous_precision,
                    text: match.previous_question,
                    source: match.previous_source,
                  },
                  {
                    id: match.current_id,
                    title: t("currentQuestion"),
                    at: match.sent_at,
                    precision: match.precision,
                    text: match.question,
                    source: match.source,
                  },
                ].map((q) => (
                  <button
                    type="button"
                    key={q.id}
                    className="comparison-link"
                    onClick={() => go({ page: "questions", id: q.id })}
                  >
                    <small>
                      {q.title} · {t(q.source)} · {recordTime(q.at, q.precision)}
                    </small>
                    <span dir="auto">{q.text}</span>
                  </button>
                ))}
              </div>
              {match.decision === "wrong" ? (
                <p className="notice">{t("wrongMatch")}</p>
              ) : (
                <div>
                  <p>
                    {t("relationHeading")} · {reasonLabel(match.relation)}
                  </p>
                  {!!cues.length && (
                    <p className="subtext">
                      {t("reasonHeading")} · {cues.join(" · ")}
                    </p>
                  )}
                  <p className="subtext">{t("similarityCaution")}</p>
                </div>
              )}
              <RepeatAid match={match} />
              {(corrected || match.separated) && (
                <div className="buttons">
                  <button className="secondary" type="button" disabled={busy} onClick={() => split(true)}>
                    {t(match.separated ? "splitHistory" : "splitPreview")}
                  </button>
                </div>
              )}
              <h3>{t("decision")}</h3>
              <p className="subtext">{t("decisionHelp")}</p>
              <div className="buttons">
                {decisions.map((d) => (
                  <button
                    key={d}
                    type="button"
                    disabled={busy}
                    className="secondary"
                    aria-pressed={match.decision === d}
                    onClick={() => decide(d)}
                  >
                    {t(("decide_" + d) as Key)}
                  </button>
                ))}
                {match.decision && (
                  <button type="button" disabled={busy} className="text" onClick={() => decide(null)}>
                    <RotateCcw aria-hidden="true" size={16} />
                    {t("undo")}
                  </button>
                )}
              </div>
              <Alert error={error} />
            </>
          )}
        </Dialog>
      )}
    </>
  );
}
