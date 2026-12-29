import { type ReactNode, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useData } from "./api";
import { useWorkspace } from "./context";
import { type Key, useLocale } from "./i18n";
import type { Grade, Kind } from "./models";
import { Dialog, Pager, Result } from "./ui";

type Selection = {
  metric:
    | "messages"
    | "requests"
    | "context"
    | "questions"
    | "introduced"
    | "revisited"
    | "conflicts"
    | "received"
    | "backfilled"
    | "verified"
    | "days"
    | "practice_days"
    | "practiced"
    | "repeated"
    | "improved"
    | "unverified"
    | "needs_help"
    | "difficulties"
    | "attempts"
    | "retired_attempts"
    | "unanswered"
    | "total"
    | "untested"
    | "due"
    | "misses"
    | "completed"
    | "estimated"
    | "unknown";
  start: number;
  stop: number;
  domain?: string;
  topic_id?: string;
  knowledge_id?: string;
  sample?: { kind: Kind; hinted: boolean; same_day: boolean; model?: string; bucket?: number };
};
type Props = Selection & {
  label: string;
  count: number;
  topicLabel?: string;
  children?: ReactNode;
  className?: string;
};
type Entry = {
  question: string;
  at: number | null;
  precision?: "turn" | "message" | null;
  knowledge_id?: string;
  version_id?: string;
  message_id?: string;
  review_id?: string;
  received_at?: number;
  first_at?: number | null;
  first_precision?: "turn" | "message" | null;
  created_at?: number;
  due?: number | null;
  kind?: Kind;
  grade?: Grade | null;
  hinted?: boolean;
  gap_days?: number | null;
  attempts?: number;
  declared?: boolean;
  feedback_id?: string;
  formats?: Kind[];
  same_day?: boolean;
  predicted?: number | null;
  model?: string;
};
type DateEntry = { date: string; start: number; stop: number; attempts: number; questions: number };
const metricNotes: Partial<Record<Selection["metric"], Key>> = {
  days: "insightDaysHelp",
  difficulties: "insightDifficultyHelp",
  practice_days: "insightRatedDaysHelp",
  unanswered: "insightUngradedHelp",
  received: "insightArrivalsHelp",
  backfilled: "insightArrivalsHelp",
};

function Activity({ entry, close }: { entry: DateEntry; close: () => void }) {
  const { fmt, t, n } = useLocale();
  const [showQuestions, setQuestions] = useState(false);
  const [showAttempts, setAttempts] = useState(false);
  const { start, stop } = entry;
  return (
    <section className="domain-stat">
      <h3>{fmt(entry.date, "day")}</h3>
      {!!entry.questions && (
        <details onToggle={(event) => setQuestions(event.currentTarget.open)}>
          <summary>
            {t("separateQuestions")} · {n(entry.questions)}
          </summary>
          {showQuestions && (
            <DetailPage
              selection={{ metric: "questions", start, stop }}
              count={entry.questions}
              close={close}
            />
          )}
        </details>
      )}
      {!!entry.attempts && (
        <details onToggle={(event) => setAttempts(event.currentTarget.open)}>
          <summary>
            {t("answeredCount")} · {n(entry.attempts)}
          </summary>
          {showAttempts && (
            <DetailPage
              selection={{ metric: "attempts", start, stop }}
              count={entry.attempts}
              close={close}
            />
          )}
        </details>
      )}
    </section>
  );
}

function Detail({ entry, selection, close }: { entry: Entry; selection: Selection; close: () => void }) {
  const { t, n, fmt, pct, recordTime } = useLocale();
  const { go } = useWorkspace();
  const [expanded, setExpanded] = useState(false);
  const { start, stop, metric } = selection;
  const { message_id, knowledge_id, version_id, review_id } = entry;
  const marked = metric === "difficulties" && entry.declared && !!entry.feedback_id;
  const open = () => {
    close();
    if (knowledge_id && review_id) go({ page: "review", id: knowledge_id, status: review_id });
    else if (knowledge_id) go({ page: "knowledge", id: knowledge_id, version: version_id });
    else if (message_id) go({ page: "questions", id: message_id });
  };
  return (
    <section className="domain-stat">
      <button type="button" className="list-link" onClick={open}>
        <span dir="auto">{entry.question || t("insightHidden")}</span>
        <small>
          {marked ? (
            t("insightMarkedAt") + " · " + fmt(entry.at, "exact")
          ) : (
            <>
              {(selection.domain != null || metric === "conflicts") && t("lastAsked") + " · "}
              {recordTime(entry.at, entry.precision, "exact")}
            </>
          )}
        </small>
      </button>
      {!!entry.formats?.length && (
        <p className="subtext">{entry.formats.map((kind) => t(("kind_" + kind) as Key)).join(" · ")}</p>
      )}
      {entry.declared && (
        <small>
          {marked ? t("insightMarked", { choice: t("decide_not_understood") }) : t("insightDeclared")}
        </small>
      )}
      {entry.kind && (
        <p className="subtext">
          {t(("kind_" + entry.kind) as Key)} · {t(entry.grade ?? "unanswered")} ·{" "}
          {t(entry.hinted ? "withHint" : "noHint")}
          {entry.same_day != null && " · " + t(entry.same_day ? "sameDay" : "firstToday")}
          {entry.gap_days != null && " · " + t("insightGapDays", { days: entry.gap_days })}
        </p>
      )}
      {entry.predicted != null && (
        <small>
          {t("forecast")} · {pct(entry.predicted)} · {entry.model}
        </small>
      )}
      {metric === "retired_attempts" && <small>{t("retiredHelp")}</small>}
      {entry.first_at != null && (
        <small>
          {t("insightFirst")} · {recordTime(entry.first_at, entry.first_precision, "exact")}
        </small>
      )}
      {entry.created_at != null && (
        <small>
          {t("insightCreated")} · {fmt(entry.created_at, "exact")}
        </small>
      )}
      {entry.received_at != null && (
        <small>
          {t("insightReceived")} · {fmt(entry.received_at, "exact")}
        </small>
      )}
      {entry.due != null && (
        <small>
          {t("insightDue")} · {fmt(entry.due, "day")}
        </small>
      )}
      {knowledge_id && message_id && (
        <button
          type="button"
          className="text"
          onClick={() => {
            close();
            go({ page: "questions", id: message_id });
          }}
        >
          {t("insightQuestions")}
        </button>
      )}
      {knowledge_id && !!entry.attempts && (
        <details onToggle={(event) => setExpanded(event.currentTarget.open)}>
          <summary>
            {t("insightExercises")} · {n(entry.attempts)}
          </summary>
          {expanded && (
            <DetailPage
              selection={{ metric: "attempts", knowledge_id, start, stop }}
              count={entry.attempts}
              close={close}
            />
          )}
        </details>
      )}
    </section>
  );
}

function DetailPage({ selection, count, close }: { selection: Selection; count: number; close: () => void }) {
  const { t } = useLocale();
  const { epoch } = useWorkspace();
  const [offset, change] = useState(0);
  const content = useRef<HTMLDivElement>(null);
  const moved = useRef(false);
  const limit = 12;
  const data = useData<{ total: number; items: (Entry | DateEntry)[] }>(
    "/review/details",
    { ...selection, offset, limit },
    epoch,
  );
  useLayoutEffect(() => {
    if (!moved.current || !data.data) return;
    moved.current = false;
    const first = content.current?.querySelector<HTMLElement>(
      ".domain-stat .list-link, .domain-stat summary",
    );
    (first ?? content.current?.querySelector<HTMLElement>(".pager button:not(:disabled)"))?.focus();
  }, [data.data]);
  return (
    <Result resource={data}>
      {(page) => (
        <div ref={content}>
          {page.total !== count && <p role="status">{t("insightChanged", { count: page.total })}</p>}
          <Pager
            limit={limit}
            total={page.total}
            offset={offset}
            change={(value) => {
              moved.current = true;
              change(value);
            }}
          />
          {page.items.map((entry) =>
            "date" in entry ? (
              <Activity key={entry.date} entry={entry} close={close} />
            ) : (
              <Detail
                key={entry.review_id || entry.knowledge_id || entry.message_id}
                entry={entry}
                selection={selection}
                close={close}
              />
            ),
          )}
        </div>
      )}
    </Result>
  );
}

/** Request source rows only after the reader chooses a number. */
export function Metric({ label, count, children, className = "text", topicLabel, ...selection }: Props) {
  const { n, t, fmt, category } = useLocale();
  const { epoch } = useWorkspace();
  const [open, setOpen] = useState(false);
  const close = () => setOpen(false);
  const title = label + " · " + n(count);
  const first = fmt(selection.start, "day");
  const last = fmt(selection.stop - 1, "day");
  const note = metricNotes[selection.metric];
  const value = children ?? (
    <>
      {label} <b>{n(count)}</b>
    </>
  );
  if (!count) return <span>{value}</span>;
  return (
    <>
      <button
        type="button"
        className={className}
        title={title}
        aria-label={title}
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
      >
        {value}
      </button>
      {open &&
        createPortal(
          <Dialog title={title} close={close}>
            {selection.domain != null && <h3>{category(selection.domain) || t("unclassified")}</h3>}
            {topicLabel && <h3>{topicLabel}</h3>}
            {selection.sample && (
              <h3>
                {t(("kind_" + selection.sample.kind) as Key)} ·{" "}
                {t(selection.sample.hinted ? "withHint" : "noHint")} ·{" "}
                {t(selection.sample.same_day ? "sameDay" : "firstToday")}
              </h3>
            )}
            <small>
              {selection.metric === "conflicts"
                ? t("insightPending")
                : (first === last ? first : first + " – " + last) + " · " + t("beijing")}
            </small>
            {selection.domain != null && !["misses", "completed"].includes(selection.metric) && (
              <p className="subtext">{t("insightCurrentDomain")}</p>
            )}
            {note && <p className="subtext">{t(note)}</p>}
            {[
              "practiced",
              "repeated",
              "improved",
              "unverified",
              "needs_help",
              "attempts",
              "retired_attempts",
            ].includes(selection.metric) && <p className="subtext">{t("insightComparable")}</p>}
            {selection.metric === "improved" && <p className="subtext">{t("insightImproved")}</p>}
            <DetailPage
              key={JSON.stringify([selection, epoch])}
              selection={selection}
              count={count}
              close={close}
            />
          </Dialog>,
          document.body,
        )}
    </>
  );
}
