import { ArrowRight, Clock3 } from "lucide-react";
import { useLayoutEffect, useRef, useState } from "react";
import { api, segment, useAction, useData } from "./api";
import { useWorkspace } from "./context";
import { type Key, useLocale } from "./i18n";
import { Metric } from "./Metric";
import type { Gap, Grade, Kind } from "./models";
import { ReviewAction } from "./Practice";
import { SuggestedGap } from "./Shared";
import { Alert, Dialog, Result } from "./ui";
export { Metric };

type Waiting = {
  knowledge_id: string;
  version_id: string;
  question: string;
  domain: string;
  scene: string;
  due: number | null;
  reason: string;
  delay: "skipped" | "budget";
};
type Plan = {
  budget: number;
  rotation_days: number;
  spent: number;
  pending: number;
  focus_active: boolean;
  deferred: Waiting[];
  next_offset: number | null;
};
type Example = {
  knowledge_id: string;
  version_id: string;
  question: string;
  domain: string;
  last_at: number;
  last_precision?: "message" | "turn" | null;
  verified: boolean;
  eligible: boolean;
  question_ids: string[];
  review_ids: string[];
};
type Counts = {
  questions: number;
  introduced: number;
  revisited: number;
  verified: number;
  practiced: number;
  attempts: number;
};
type Assessment = {
  review_id: string;
  at: number;
  kind: Kind;
  grade: Grade;
  hinted: boolean;
};
type Period = Counts & {
  start: number;
  stop: number;
  days: number;
  practice_days: number;
  backfilled: number;
  coverage?: {
    whole_days: number;
    covered_days: number | null;
    pairs: number;
    last_seen: number | null;
    ranges: { first: string; last: string; covered: boolean }[];
  };
  longest_interval: number;
  retest: { knowledge_id: string; question: string; assessments: Assessment[] } | null;
  warnings: string[];
  topics: (Counts & { id: string; title: string; domains: string[]; examples?: Example[] })[];
};
type Finding = Example & {
  reason: "help" | "declared" | "check";
  feedback_id?: string;
  kind: Kind | null;
  days: number;
  assessments?: Assessment[];
  links: {
    knowledge_id: string;
    version_id: string;
    question: string;
    required: boolean;
    reason: string;
    boundary: string;
    eligible: boolean;
    confirmed: boolean;
    attempts: number;
    assessments: Assessment[];
  }[];
};
type History = {
  period: Period;
  previous: Period | null;
  open_question: Gap | null;
  months: Period[];
  difficulties: Finding[];
  difficulty_count: number;
  next: Finding | null;
};

export function StudyPlan() {
  const { t, n, fmt, category } = useLocale();
  const { epoch, go } = useWorkspace();
  const [expanded, setExpanded] = useState(false);
  const [page, setPage] = useState({ epoch, offset: 0 });
  const list = useRef<HTMLOListElement>(null);
  const moved = useRef(false);
  const offset = page.epoch === epoch ? page.offset : 0;
  const choose = (next: number) => {
    moved.current = true;
    setPage({ epoch, offset: next });
  };
  const data = useData<Plan>(
    expanded ? (offset ? "/review/plan?offset=" + offset : "/review/plan") : null,
    undefined,
    epoch,
  );
  useLayoutEffect(() => {
    if (!moved.current || !data.data) return;
    moved.current = false;
    list.current?.querySelector("button")?.focus();
  }, [data.data]);
  return (
    <section className="queue">
      <details onToggle={(event) => setExpanded(event.currentTarget.open)}>
        <summary>{t("insightPlan")}</summary>
        {expanded && (
          <Result resource={data}>
            {(plan) => (
              <>
                <p>{t("insightSlots", { budget: plan.budget, spent: plan.spent, pending: plan.pending })}</p>
                <p className="subtext">{t("insightBudget")}</p>
                {!!plan.rotation_days && (
                  <p className="subtext">{t("insightRotation", { days: plan.rotation_days })}</p>
                )}
                {plan.focus_active && <small>{t("insightFocus")}</small>}
                <ol ref={list} start={offset + 1}>
                  {plan.deferred.map((item) => (
                    <li key={item.version_id}>
                      <button
                        className="agenda-item"
                        type="button"
                        onClick={() =>
                          go({ page: "knowledge", id: item.knowledge_id, version: item.version_id })
                        }
                      >
                        <span className="step-icon">
                          <Clock3 size={15} aria-hidden="true" />
                        </span>
                        <span className="note-copy">
                          <span className="clamp" dir="auto">
                            {item.question || t("insightHidden")}
                          </span>
                          <small>
                            {t(item.delay === "skipped" ? "insightSkipped" : "insightWaiting")} ·{" "}
                            {t(("why_" + item.reason) as Key)}
                          </small>
                          <small>
                            {[
                              category(item.domain),
                              item.domain === item.scene ? "" : category(item.scene),
                              item.due == null ? "" : fmt(item.due, "day"),
                            ]
                              .filter(Boolean)
                              .join(" · ")}
                          </small>
                        </span>
                      </button>
                    </li>
                  ))}
                </ol>
                {!plan.deferred.length && <p className="subtext">{t("insightNoQueue")}</p>}
                {(offset > 0 || plan.next_offset != null) && (
                  <div className="between wrap">
                    <button
                      type="button"
                      className="text"
                      disabled={!offset}
                      onClick={() => choose(Math.max(offset - 12, 0))}
                    >
                      {t("previous")}
                    </button>
                    <small aria-live="polite">{n(Math.floor(offset / 12) + 1)}</small>
                    <button
                      type="button"
                      className="text"
                      disabled={plan.next_offset == null}
                      onClick={() => choose(plan.next_offset ?? offset)}
                    >
                      {t("next")}
                    </button>
                  </div>
                )}
                <button
                  type="button"
                  className="text"
                  onClick={() => go({ page: "settings", status: "schedule" })}
                >
                  {t("insightSettings")}
                  <ArrowRight size={15} />
                </button>
              </>
            )}
          </Result>
        )}
      </details>
    </section>
  );
}

function Totals({
  period,
  topic,
  compact = false,
}: {
  period: Period;
  topic?: Counts & { id: string; title: string };
  compact?: boolean;
}) {
  const { t } = useLocale();
  const selection = {
    start: period.start,
    stop: period.stop,
    topic_id: topic?.id,
    topicLabel: topic ? topic.title || t("unclassified") : undefined,
  };
  const value = topic ?? period;
  return (
    <div className="row wrap">
      <Metric {...selection} metric="questions" label={t("separateQuestions")} count={value.questions} />
      <Metric {...selection} metric="introduced" label={t("addedKnowledge")} count={value.introduced} />
      {!!value.revisited && (
        <Metric {...selection} metric="revisited" label={t("revisitCount")} count={value.revisited} />
      )}
      {!compact && (
        <>
          <Metric {...selection} metric="verified" label={t("insightVerified")} count={value.verified} />
          <Metric {...selection} metric="practiced" label={t("practiced")} count={value.practiced} />
        </>
      )}
      <Metric {...selection} metric="attempts" label={t("answeredCount")} count={value.attempts} />
      {!topic && <Metric {...selection} metric="days" label={t("insightDays")} count={period.days} />}
      {!topic && !!period.backfilled && (
        <Metric {...selection} metric="backfilled" label={t("insightBackfilled")} count={period.backfilled} />
      )}
    </div>
  );
}

function Warnings({ period }: { period: Period }) {
  const { t, n, fmt } = useLocale();
  const [visible, show] = useState(8);
  const capture = period.coverage;
  return (
    <>
      {!!period.warnings.length && (
        <small>
          {t("insightWarn")} · {period.warnings.map((code) => t(("insight_" + code) as Key)).join(" · ")}
        </small>
      )}
      {capture &&
        (capture.whole_days ? (
          <details>
            <summary>
              {t("insightCapture")} ·{" "}
              {capture.covered_days == null
                ? t("insightUnclear")
                : n(capture.covered_days) + " / " + n(capture.whole_days)}
            </summary>
            <p className="subtext">
              {t("insightWindow", { days: capture.whole_days, pairs: capture.pairs })}
            </p>
            <small>
              {t("insightContact")} · {fmt(capture.last_seen, "exact")}
            </small>
            {capture.ranges.slice(0, visible).map((range) => (
              <div className="between wrap" key={range.first}>
                <span>
                  {fmt(range.first, "day")}
                  {range.last !== range.first && " – " + fmt(range.last, "day")}
                </span>
                <small>{t(range.covered ? "insightCovered" : "insightUnconfirmed")}</small>
              </div>
            ))}
            {visible < capture.ranges.length && (
              <button type="button" className="text" onClick={() => show((v) => v + 8)}>
                {t("more")}
              </button>
            )}
          </details>
        ) : (
          <small>{t("insightNoFullDay")}</small>
        ))}
    </>
  );
}

function Assessments({ id, entries }: { id: string; entries: Assessment[] }) {
  const { t, fmt } = useLocale();
  const { go } = useWorkspace();
  return (
    <>
      {entries.map((entry) => (
        <button
          key={entry.review_id}
          type="button"
          className="list-link"
          onClick={() => go({ page: "review", id, status: entry.review_id })}
        >
          <span>{fmt(entry.at, "exact")}</span>
          <small>
            {t(("kind_" + entry.kind) as Key)} · {t(entry.grade)}
            {entry.hinted && " · " + t("withHint")}
          </small>
        </button>
      ))}
    </>
  );
}

function Evidence({
  item,
  assessments,
  marked,
}: {
  item: Example;
  assessments?: Assessment[];
  marked?: boolean;
}) {
  const { t, fmt, recordTime, category } = useLocale();
  const { go } = useWorkspace();
  const latest = item.question_ids.at(-1);
  return (
    <section className="domain-stat">
      <button
        type="button"
        className="list-link"
        onClick={() => go({ page: "knowledge", id: item.knowledge_id, version: item.version_id })}
      >
        <span dir="auto">{item.question}</span>
        <small>
          {marked
            ? t("insightMarkedAt") + " · " + fmt(item.last_at, "timestamp")
            : recordTime(item.last_at, item.last_precision, "short")}
        </small>
      </button>
      <div className="row wrap">
        {item.domain && <small>{category(item.domain)}</small>}
        {item.verified && <small>{t("status_confirmed")}</small>}
        {latest && (
          <button type="button" className="text" onClick={() => go({ page: "questions", id: latest })}>
            {t("insightQuestions")}
          </button>
        )}
        {!assessments?.length && item.review_ids.length > 0 && (
          <button
            type="button"
            className="text"
            onClick={() => go({ page: "review", id: item.knowledge_id, status: item.review_ids.at(-1) })}
          >
            {t("insightExercises")}
          </button>
        )}
      </div>
      {!!assessments?.length && (
        <details>
          <summary>{t("insightRecentGrades")}</summary>
          <Assessments id={item.knowledge_id} entries={assessments} />
        </details>
      )}
    </section>
  );
}

function FindingCard({ value, primary = false }: { value: Finding; primary?: boolean }) {
  const { t } = useLocale();
  const { refresh, go } = useWorkspace();
  const { busy, run, error, clear } = useAction();
  const [confirming, confirm] = useState(false);
  const [ignored, ignore] = useState(false);
  if (ignored) return null;
  const check = primary
    ? value.links.find((link) => link.required && link.confirmed && link.eligible && !link.attempts)
    : undefined;
  const marked = value.reason === "declared" && !!value.feedback_id;
  const explanation =
    value.reason === "help"
      ? "insightHelp"
      : value.reason === "declared"
        ? "insightDeclared"
        : "insightCheck";
  return (
    <section className="domain-stat">
      {primary && <h3>{t("insightReview")}</h3>}
      <Evidence item={value} assessments={value.assessments} marked={marked} />
      <p>
        {value.kind && <strong>{t(("kind_" + value.kind) as Key)} · </strong>}
        {marked
          ? t("insightMarked", { choice: t("decide_not_understood") })
          : t(explanation, { days: value.days })}
      </p>
      {value.links.length > 0 && (
        <details>
          <summary>{t("insightNeighbors")}</summary>
          {value.links.map((link) => (
            <section className="domain-stat" key={link.version_id}>
              <button
                type="button"
                className="list-link"
                onClick={() => go({ page: "knowledge", id: link.knowledge_id, version: link.version_id })}
              >
                <span>
                  {t(
                    !link.confirmed ? "insightPossible" : link.required ? "insightBase" : "insightDependent",
                  )}{" "}
                  · <bdi>{link.question}</bdi>
                </span>
                <small>{t("contextLink")}</small>
              </button>
              {link.reason && <p dir="auto">{link.reason}</p>}
              {link.boundary && (
                <p>
                  {t("conditions")} · <bdi>{link.boundary}</bdi>
                </p>
              )}
              {link.attempts > 0 ? (
                <details>
                  <summary>{t("insightNeighborGrades", { count: link.attempts })}</summary>
                  <Assessments id={link.knowledge_id} entries={link.assessments} />
                </details>
              ) : (
                <p>{t("insightNeighborUntested")}</p>
              )}
              {link === check && (
                <ReviewAction
                  id={link.knowledge_id}
                  version={link.version_id}
                  label={t("insightNeighborCheck")}
                />
              )}
            </section>
          ))}
        </details>
      )}
      {primary && (
        <div className="buttons">
          {value.eligible && (
            <ReviewAction
              id={value.knowledge_id}
              version={value.version_id}
              initialKind={value.kind ?? "recall"}
            />
          )}
          <button
            type="button"
            className="text"
            onClick={() => go({ page: "knowledge", id: value.knowledge_id, version: value.version_id })}
          >
            {t("contextLink")}
          </button>
          {value.eligible && (
            <button type="button" className="text" onClick={() => confirm(true)}>
              {t("pref_reference")}
            </button>
          )}
          <button type="button" className="text" onClick={() => ignore(true)}>
            {t("insightDismiss")}
          </button>
        </div>
      )}
      {confirming && (
        <Dialog
          title={t("pref_reference")}
          close={() => {
            confirm(false);
            clear();
          }}
        >
          <p>{t("insightReference")}</p>
          <Alert error={error} />
          <div className="buttons end">
            <button
              type="button"
              className="secondary"
              data-initial
              onClick={() => {
                confirm(false);
                clear();
              }}
            >
              {t("cancel")}
            </button>
            <button
              type="button"
              className="primary"
              disabled={busy}
              onClick={() =>
                void run(
                  () =>
                    api(
                      "/knowledge/" + segment(value.knowledge_id),
                      { version_id: value.version_id, preference: "reference" },
                      "PATCH",
                    ),
                  () => {
                    confirm(false);
                    refresh();
                  },
                )
              }
            >
              {t("pref_reference")}
            </button>
          </div>
        </Dialog>
      )}
    </section>
  );
}

function Pace({ history }: { history: History }) {
  const { t, fmt } = useLocale();
  return (
    <details>
      <summary>{t("insightComparePeriod")}</summary>
      <p className="subtext">{t("insightTimingHelp")}</p>
      {[history.previous, history.period].map(
        (period) =>
          period && (
            <section key={period.start} className="domain-stat">
              <h3>
                {fmt(period.start, "day")} – {fmt(period.stop - 1, "day")}
              </h3>
              <div className="row wrap">
                <Metric
                  start={period.start}
                  stop={period.stop}
                  metric="practice_days"
                  label={t("ratedDays")}
                  count={period.practice_days}
                />
                <Metric
                  start={period.start}
                  stop={period.stop}
                  metric="attempts"
                  label={t("answeredCount")}
                  count={period.attempts}
                />
              </div>
              {period.retest && (
                <details>
                  <summary>{t("insightLongest", { days: period.longest_interval })}</summary>
                  <p dir="auto">{period.retest.question}</p>
                  <Assessments id={period.retest.knowledge_id} entries={period.retest.assessments} />
                </details>
              )}
              <Warnings period={period} />
            </section>
          ),
      )}
    </details>
  );
}

function Comparisons({ months }: { months: Period[] }) {
  const { t, fmt } = useLocale();
  return (
    <details>
      <summary>{t("insightMonths")}</summary>
      <p className="subtext">{t("insightMonthsHelp")}</p>
      {months.map((month, index) => {
        const prior = months[index - 1];
        const comparable = prior && !prior.warnings.length && !month.warnings.length;
        const earlier = new Map(prior?.topics.map((topic) => [topic.id, topic.questions]));
        const present = new Set(month.topics.map((topic) => topic.id));
        const quiet = comparable
          ? prior.topics
              .filter((topic) => !present.has(topic.id) && topic.questions > 0)
              .map((topic) => ({ ...topic, questions: 0, introduced: 0, revisited: 0, attempts: 0 }))
          : [];
        return (
          <section className="domain-stat" key={month.start}>
            <h3>
              {fmt(month.start, "day")} – {fmt(month.stop - 1, "day")}
            </h3>
            <Totals period={month} />
            <Warnings period={month} />
            {comparable && <small>{t("insightCompare")}</small>}
            <dl className="counts">
              {[...month.topics, ...quiet].map((topic) => {
                const before = earlier.get(topic.id) ?? 0;
                const trend =
                  !before && topic.questions
                    ? "insightTrendNew"
                    : before > topic.questions
                      ? "insightTrendLess"
                      : before < topic.questions
                        ? "insightTrendMore"
                        : "insightTrendSame";
                return (
                  <div key={topic.id}>
                    <dt>{topic.title || t("unclassified")}</dt>
                    <dd>
                      <Totals period={month} topic={topic} compact />
                      {comparable && (before > 0 || topic.questions > 0) ? t(trend) : ""}
                    </dd>
                  </div>
                );
              })}
            </dl>
          </section>
        );
      })}
    </details>
  );
}

export function Insights({ start, stop }: { start: number; stop: number }) {
  const { t, locale, category } = useLocale();
  const { epoch } = useWorkspace();
  const [expanded, setExpanded] = useState(false);
  const [filter, setFilter] = useState("");
  const query = new URLSearchParams({ start: String(start), stop: String(stop), locale });
  const data = useData<History>(expanded ? "/review/insights?" + query : null, undefined, epoch);
  return (
    <details onToggle={(event) => setExpanded(event.currentTarget.open)}>
      <summary>{t("insightHeading")}</summary>
      {expanded && (
        <Result resource={data}>
          {(history) => {
            const next = history.next;
            const search = filter.trim().toLocaleLowerCase(locale);
            const topics = history.period.topics.filter(
              (topic) =>
                !search ||
                [topic.title, ...topic.domains.map((domain) => category(domain))].some((text) =>
                  text.toLocaleLowerCase(locale).includes(search),
                ),
            );
            const other = history.difficulties.filter(
              (item) => item.knowledge_id !== next?.knowledge_id || item.kind !== next?.kind,
            );
            return (
              <div className="stack">
                <section>
                  <h3>{t("insightSubjects")}</h3>
                  <Totals period={history.period} />
                  <Warnings period={history.period} />
                  <p className="subtext">
                    {t(history.period.topics.length ? "insightSamples" : "insightNone")}
                  </p>
                  {(history.period.topics.length > 3 || filter) && (
                    <label>
                      {t("insightFind")}
                      <input
                        type="search"
                        value={filter}
                        onChange={(event) => setFilter(event.target.value)}
                      />
                    </label>
                  )}
                  {history.period.topics.length > 0 && !topics.length && (
                    <p role="status">{t("insightNoResults")}</p>
                  )}
                  {topics.map((topic) => (
                    <details key={topic.id}>
                      <summary>{topic.title || t("unclassified")}</summary>
                      <Totals period={history.period} topic={topic} />
                      {topic.examples?.map((example) => (
                        <Evidence item={example} key={example.knowledge_id} />
                      ))}
                    </details>
                  ))}
                </section>
                {next ? (
                  <FindingCard value={next} primary key={next.version_id + start + stop} />
                ) : !other.length ? (
                  <p className="subtext">{t("insightNoHelp")}</p>
                ) : null}
                {other.length > 0 && (
                  <details>
                    <summary>{t("insightEvidence")}</summary>
                    {other.map((item) => (
                      <FindingCard value={item} key={item.version_id + item.kind} />
                    ))}
                  </details>
                )}
                {!!history.difficulty_count && (
                  <div className="row">
                    <Metric
                      start={history.period.start}
                      stop={history.period.stop}
                      metric="difficulties"
                      label={t("insightAllDifficulties")}
                      count={history.difficulty_count}
                    />
                  </div>
                )}
                {history.open_question && (
                  <details>
                    <summary>{t("insightOpen")}</summary>
                    <p className="subtext">{t("insightOpenHelp")}</p>
                    <SuggestedGap gap={history.open_question} />
                  </details>
                )}
                <Pace history={history} />
                <Comparisons months={history.months} />
              </div>
            );
          }}
        </Result>
      )}
    </details>
  );
}
