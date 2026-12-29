import { ArrowRight, BookOpen, ChevronLeft, ChevronRight, Clock3, PenLine, TimerReset } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, segment, useAction, useData } from "./api";
import { useWorkspace } from "./context";
import { midnight, shift, useLocale, type Key } from "./i18n";
import {
  isReadyForReview,
  type Grade,
  type Memory,
  type MemoryItem,
  type ReportGroup,
  type Review,
  type Timeline,
} from "./models";
import { EventChart, eventLabel, includesEvent, type Observation } from "./EventChart";
import { Insights, Metric } from "./Insights";
import { PracticeChecks } from "./Shared";
import { EquivalentWording, GradeChoices, ReviewAction } from "./Practice";
import { Alert, Dialog, Empty, Result, Text } from "./ui";

function Curve({ timeline }: { timeline: Timeline }) {
  const { t, n, pct, fmt } = useLocale();
  const { curve, probability, graded_days } = timeline;
  const [limit, more] = useState(15);
  const first = curve.at(0),
    last = curve.at(-1);
  if (probability == null || graded_days < 3 || !first || !last || first.at >= last.at)
    return (
      <div className="curve-placeholder">
        <h3>{t("recallCurve")}</h3>
        <div className="row">
          <span className="dots" aria-hidden="true">
            {[0, 1, 2].map((i) => (
              <i className={i < graded_days ? "hit" : ""} key={i} />
            ))}
          </span>
          {t("ratedDays")} · {n(graded_days)}
        </div>
        <p>{t("insufficient")}</p>
      </div>
    );
  const start = first.at,
    end = last.at;
  const points = curve.map((p) => ({
    x: ((p.at - start) / Math.max(1, end - start)) * 400,
    y: (1 - p.probability) * 126,
  }));
  const path = points
    .map(
      (p, index) =>
        (p.y < (points[index - 1]?.y ?? Infinity) ? "M" : "L") + p.x.toFixed(2) + " " + p.y.toFixed(2),
    )
    .join(" ");
  return (
    <figure className="curve">
      <figcaption>
        <h3>{t("recallCurve")}</h3>
        <strong>{pct(probability)}</strong>
      </figcaption>
      <div className="chart" aria-hidden="true">
        <div className="axis-y">
          {[1, 0.5, 0].map((value) => (
            <span key={value}>{pct(value)}</span>
          ))}
        </div>
        <svg width="100%" height="126" viewBox="0 0 400 126" preserveAspectRatio="none">
          {[0, 63, 126].map((y) => (
            <line key={y} x1="0" x2="400" y1={y} y2={y} stroke="var(--edge)" strokeDasharray="3 4" />
          ))}
          <path
            d={path}
            fill="none"
            stroke="var(--accent)"
            vectorEffect="non-scaling-stroke"
            strokeWidth="2.5"
            strokeLinecap="round"
          />
        </svg>
        <div className="axis-x">
          <span>{fmt(start, "short")}</span>
          <span>{fmt(end, "short")}</span>
        </div>
      </div>
      <p className="subtext">{t("estimatedOnly")}</p>
      <details>
        <summary>{t("viewValues")}</summary>
        <dl className="counts">
          {curve.slice(0, limit).map((point, index) => (
            <div key={index}>
              <dt>{fmt(point.at, "exact")}</dt>
              <dd>{pct(point.probability)}</dd>
            </div>
          ))}
        </dl>
        {limit < curve.length && (
          <button type="button" className="text" onClick={() => more((v) => v + 30)}>
            {t("more")}
          </button>
        )}
      </details>
    </figure>
  );
}
function EditGrade({ review, close }: { review: Review; close: () => void }) {
  const { t, fmt } = useLocale();
  const { refresh } = useWorkspace();
  const [choice, set] = useState<Grade>();
  const { busy, error, run } = useAction();
  const latest = error?.code === "grade_conflict" ? (error.current as Review) : undefined;
  const selected = latest ?? review;
  const locked = error && !latest;
  function confirm() {
    void run(
      () =>
        api<Review>("/review/" + segment(review.id), {
          action: choice,
          version: selected.version,
          confirm: true,
        }),
      () => {
        close();
        refresh("saved");
      },
    );
  }
  return (
    <Dialog title={t("correctGrade")} close={close} large>
      <h3 dir="auto">{selected.prompt}</h3>
      <p className="subtext">{fmt(selected.answered_at, "exact")}</p>
      {selected.grade && (
        <p>
          {t("savedGrade")} · {t(selected.grade)}
        </p>
      )}
      <GradeChoices select={set} busy={busy} />
      <Alert error={error} />
      {choice && choice !== selected.grade && (
        <p>
          {t("proposedGrade")} · {t(choice)}
        </p>
      )}
      {choice === "independent" && selected.hint_at && <p className="notice warn">{t("hint_used")}</p>}
      <div className="buttons end">
        <button className="secondary" type="button" onClick={close}>
          {t("cancel")}
        </button>
        <button
          className="primary"
          disabled={!choice || busy || choice === selected.grade || !!locked}
          type="button"
          onClick={confirm}
        >
          {t("correctLabel")}
        </button>
      </div>
    </Dialog>
  );
}
function ReviewSnapshot({ review }: { review: Review }) {
  const { t, fmt, recordTime, pct } = useLocale();
  const { go } = useWorkspace();
  const [edit, show] = useState(false);
  return (
    <section className="review-snapshot">
      {review.stale && <small className="red">{t("olderVersion")}</small>}
      <p dir="auto">
        <b>{review.prompt}</b>
      </p>
      {review.grade && (
        <p>
          {t(review.grade)} · {fmt(review.answered_at, "exact")}
        </p>
      )}
      {review.changes && review.changes.length > 1 && (
        <details>
          <summary>{t("gradeHistory")}</summary>
          {review.changes.map((change) => (
            <p className="subtext" key={change.version}>
              {fmt(change.at, "exact")} · {change.via === "web" ? t("webApp") : t("codex")} ·{" "}
              {t(change.grade)}
            </p>
          ))}
        </details>
      )}
      {review.predicted != null && (
        <p>
          {t("previously")} · {pct(review.predicted)}
        </p>
      )}
      {review.hint && review.hint_at != null && (
        <details>
          <summary>{t("viewedHints")}</summary>
          <small>
            {t("firstClue")} · {fmt(review.hint_at, "exact")}
          </small>
          <Text>{review.hint}</Text>
          {review.hint2 && review.hint2_at != null && (
            <>
              <small>
                {t("hint2")} · {fmt(review.hint2_at, "exact")}
              </small>
              <Text>{review.hint2}</Text>
            </>
          )}
        </details>
      )}
      {review.answer && (
        <details>
          <summary>{t("showPreviousAnswers")}</summary>
          <Text>{review.answer}</Text>
          <EquivalentWording review={review} />
          {review.conditions !== review.answer && <Text>{review.conditions}</Text>}
          {review.exceptions !== review.answer && <Text>{review.exceptions}</Text>}
        </details>
      )}
      <details className="trace-meta">
        <summary>
          {t(review.source)} · {recordTime(review.source_at, review.source_precision, "day")}
        </summary>
        <small>
          {t("promptId")} · <code>{review.id}</code>
        </small>
        <small>
          {t("sourceVersion")} · <code>{review.version_id}</code>
        </small>
        <small>
          {t("origins")} ·{" "}
          <code>
            {review.thread_id} / {review.message_id}
          </code>
        </small>
      </details>
      <div className="buttons">
        <button
          className="text"
          type="button"
          onClick={() =>
            go({ page: "knowledge", id: review.knowledge_id, version: review.version_id, fromReview: true })
          }
        >
          {t("contextLink")}
          <ArrowRight aria-hidden="true" size={16} />
        </button>
        {review.grade && !review.stale && (
          <button type="button" className="text" aria-haspopup="dialog" onClick={() => show(true)}>
            <PenLine aria-hidden="true" size={15} />
            {t("correctGrade")}
          </button>
        )}
      </div>
      {edit && <EditGrade review={review} close={() => show(false)} />}
    </section>
  );
}
function LearningTrail({ id, summary }: { id: string; summary?: MemoryItem }) {
  const { epoch, go, route } = useWorkspace();
  const { t, n, fmt, recordTime, category } = useLocale();
  const timeline = useData<Timeline>("/review/" + segment(id), undefined, epoch);
  const [limit, more] = useState(12);
  const [recent, extend] = useState(0);
  const [selected, choose] = useState<Observation>();
  const filtered = useRef<HTMLHeadingElement>(null);
  const select = (window?: Observation) => {
    choose(window);
    more(12);
    extend(0);
    requestAnimationFrame(() => {
      filtered.current?.focus({ preventScroll: true });
      filtered.current?.scrollIntoView({ block: "center" });
    });
  };
  const heading = useRef<HTMLHeadingElement>(null);
  const active = useRef<HTMLElement>(null);
  const ready = !!timeline.data;
  useEffect(() => {
    if (ready && route.id === id) {
      const frame = requestAnimationFrame(() => {
        const focus = active.current ?? heading.current;
        focus?.focus({ preventScroll: true });
        focus?.scrollIntoView({ block: active.current ? "center" : "nearest" });
      });
      return () => cancelAnimationFrame(frame);
    }
  }, [id, ready, route.id, route.status]);
  return (
    <Result resource={timeline}>
      {(value) => {
        const entries = new Map(value.reviews.map((item) => [item.id, item]));
        const sorted = value.events.slice().sort((a, b) => a.at - b.at);
        const events = (
          selected ? sorted.filter((event) => includesEvent(selected, event)) : sorted.slice()
        ).reverse();
        const chosen = selected
          ? 0
          : route.status
            ? events.findIndex((event) => event.review_id === route.status)
            : -1;
        const origin = Math.max(0, chosen - 3);
        const start = Math.max(0, origin - recent);
        const end = origin + limit;
        return (
          <article className="article study-report">
            <header>
              <h2 dir="auto" ref={heading} tabIndex={-1}>
                {summary?.question || value.reviews.at(-1)?.prompt || t("timeline")}
              </h2>
              {summary && (
                <small>
                  {category(summary.domain)} · {t("timesAsked")} {n(summary.ask_count)} · {t("lastContact")}{" "}
                  {recordTime(summary.last_at, summary.last_precision, "day")}
                </small>
              )}
              {summary?.due != null && (
                <small>
                  {t("upcoming")} · {fmt(summary.due, "day")}
                </small>
              )}
            </header>
            <div className="buttons">
              {summary?.eligible && <ReviewAction id={id} version={summary.version_id} />}
              <button className="text" type="button" onClick={() => go({ page: "knowledge", id })}>
                {t("contextLink")}
                <ArrowRight aria-hidden="true" size={16} />
              </button>
            </div>
            <Curve timeline={value} />
            <EventChart events={sorted} selected={selected} choose={select} />
            <section>
              <h3 tabIndex={-1} ref={filtered}>
                {t("timeline")}
                {selected && " · " + t("eventCount", { number: events.length })}
              </h3>
              {selected && (
                <div className="between wrap">
                  <small>
                    {fmt(selected.start * 86400, "day")}
                    {selected.stop > selected.start + 1 && " – " + fmt((selected.stop - 1) * 86400, "day")}
                  </small>
                  <button className="text" type="button" onClick={() => select()}>
                    {t("showAllEvents")}
                  </button>
                </div>
              )}
              {!events.length && <p className="muted">{t("empty")}</p>}
              {start > 0 && (
                <button type="button" className="text" onClick={() => extend((n) => n + 20)}>
                  {t("newerEvents")}
                </button>
              )}
              <ol className="events">
                {events.slice(start, end).map((event, index) => {
                  const focused = index + start === chosen;
                  const review = event.review_id && entries.get(event.review_id);
                  const title = t(eventLabel(event.kind).title);
                  return (
                    <li key={[event.kind, event.at, index + start].join("-")}>
                      {review ? (
                        <details open={focused || undefined}>
                          <summary ref={focused ? active : undefined}>
                            {title} · {recordTime(event.at, event.precision)} ·{" "}
                            {t(("kind_" + review.kind) as Key)}
                          </summary>
                          <ReviewSnapshot review={review} />
                        </details>
                      ) : event.message_id ? (
                        <button
                          type="button"
                          className="text"
                          onClick={() => go({ page: "questions", id: event.message_id ?? undefined })}
                        >
                          {title} · {recordTime(event.at, event.precision)}
                          <ArrowRight aria-hidden="true" size={15} />
                        </button>
                      ) : (
                        <span>
                          {title} · {recordTime(event.at, event.precision)}
                        </span>
                      )}
                    </li>
                  );
                })}
              </ol>
              {end < events.length && (
                <button type="button" className="text" onClick={() => more((n) => n + 20)}>
                  {t("more")}
                </button>
              )}
            </section>
          </article>
        );
      }}
    </Result>
  );
}
function GroupList({ groups }: { groups: ReportGroup[] }) {
  const { go } = useWorkspace();
  const { t, n } = useLocale();
  const [limit, more] = useState(12);
  return (
    <>
      {groups.slice(0, limit).map((group) => (
        <button
          key={group.version_id + group.kind}
          className="list-link"
          type="button"
          onClick={() => go({ page: "review", id: group.knowledge_id, status: group.review_ids.at(-1) })}
        >
          <span>{group.question || group.knowledge_id}</span>
          <small>
            {t(("kind_" + group.kind) as Key)} · {n(group.review_ids.length)}
            {group.improved
              ? " · " + t("improved")
              : group.repeated
                ? " · " + t("repeatedRecall")
                : group.needs_help
                  ? " · " + t("stillNeedHelp")
                  : ""}
          </small>
        </button>
      ))}
      {limit < groups.length && (
        <button type="button" className="text" onClick={() => more((v) => v + 20)}>
          {t("more")}
        </button>
      )}
    </>
  );
}
function EmptyPeriod({ data }: { data: Memory }) {
  const { go, today, route } = useWorkspace();
  const { t } = useLocale();
  const reviews = today.data?.reviews ?? [];
  const pending = reviews.filter(isReadyForReview);
  const checks = today.data?.practice_checks ?? 0;
  const deferred = reviews.filter((item) => !item.grade && !item.stale && item.deferred);
  const target = pending[0] ?? deferred[0];
  const entry =
    data.items.find((item) => item.eligible && item.knowledge_id === route.id) ??
    data.items.find((item) => item.eligible);
  return (
    <div className="empty-period">
      <div>
        {target && (
          <strong>
            {pending.length
              ? t(pending.length === 1 ? "waitingTodayOne" : "waitingToday", { n: pending.length })
              : t("laterToday", { n: deferred.length })}
          </strong>
        )}
        <p className="subtext">{t(data.report.retired_attempts ? "periodPreviousOnly" : "periodNoGrades")}</p>
        {!target && !entry && checks > 0 && <PracticeChecks pending={checks} brief />}
        {!target && entry && (
          <strong className="clamp" dir="auto">
            {entry.question}
          </strong>
        )}
      </div>
      {target ? (
        <button type="button" className="primary" onClick={() => go({ page: "today", id: target.id })}>
          {t(pending.length ? "reviewContinue" : "reviewReopen")}
          <ArrowRight aria-hidden="true" size={16} />
        </button>
      ) : entry ? (
        <ReviewAction
          id={entry.knowledge_id}
          version={entry.version_id}
          key={entry.knowledge_id}
          label={t("firstPractice")}
        />
      ) : (
        <button type="button" className="text" onClick={() => go({ page: "knowledge" })}>
          {t("checkForPractice")}
          <ArrowRight aria-hidden="true" size={16} />
        </button>
      )}
    </div>
  );
}
function Report({ data }: { data: Memory }) {
  const { t, n, pct, fmt, category } = useLocale();
  const report = data.report;
  const dates = { start: report.start, stop: report.stop };
  return (
    <section className="period panel">
      <h2>{t("recentReport")}</h2>
      <small>
        {fmt(report.start, "day")} – {fmt(report.stop - 1, "day")} · {t("beijing")}
      </small>
      {report.attempts > 0 ? (
        <>
          <dl className="period-stats">
            {(
              [
                ["practiced", "practiced", report.practiced],
                ["repeated", "repeatedRecall", report.repeated],
                ["improved", "improved", report.improved],
                ["unverified", "unverified", report.unverified],
                ["needs_help", "stillNeedHelp", report.needs_help],
              ] as const
            ).map(([metric, label, value]) => (
              <div key={label}>
                <dt>{t(label)}</dt>
                <dd>
                  <Metric
                    {...dates}
                    metric={metric}
                    label={t(label)}
                    count={value}
                    className="text metric-link"
                  >
                    {n(value)}
                  </Metric>
                </dd>
              </div>
            ))}
          </dl>
          <div className="row wrap subtext">
            <Metric
              {...dates}
              metric="practice_days"
              label={t("ratedDays")}
              count={report.days}
              className="text metric-link"
            />
            <Metric
              {...dates}
              metric="attempts"
              label={t("answeredCount")}
              count={report.attempts}
              className="text metric-link"
            />
            <Metric
              {...dates}
              metric="unanswered"
              label={t("unanswered")}
              count={report.unanswered}
              className="text metric-link"
            />
          </div>
          <small>{t("shownPeriod")}</small>
        </>
      ) : (
        <>
          <EmptyPeriod data={data} />
          {report.unanswered > 0 && (
            <div className="subtext">
              <Metric
                {...dates}
                metric="unanswered"
                label={t("unanswered")}
                count={report.unanswered}
                className="text metric-link"
              />
            </div>
          )}
        </>
      )}
      {report.groups.length > 0 && (
        <details>
          <summary>{t("inspectReport")}</summary>
          <GroupList groups={report.groups} />
        </details>
      )}
      {!!report.retired?.length && (
        <details>
          <summary>
            {t("retiredReviews")} · {n(report.retired_attempts)}
          </summary>
          <small>{t("retiredHelp")}</small>
          <Metric
            {...dates}
            metric="retired_attempts"
            label={t("retiredReviews")}
            count={report.retired_attempts}
            className="text metric-link"
          />
          <GroupList groups={report.retired} />
        </details>
      )}
      {!!report.outcomes?.length && (
        <details>
          <summary>{t("observed")}</summary>
          <small>{t("observedHelp")}</small>
          {report.outcomes.map((item, index) => (
            <section className="domain-stat" key={index}>
              <div className="between wrap">
                <h3>
                  {t(("kind_" + item.kind) as Key)} · {t(item.hinted ? "withHint" : "noHint")} ·{" "}
                  {t(item.same_day ? "sameDay" : "firstToday")}
                </h3>
                <Metric
                  {...dates}
                  metric="attempts"
                  sample={{ kind: item.kind, hinted: item.hinted, same_day: item.same_day }}
                  label={t("sampleCount")}
                  count={item.samples}
                  className="text metric-link"
                />
              </div>
              <p className="subtext">
                {t("independent")} {n(item.independent)} / {n(item.samples)} · {pct(item.observed)}
              </p>
              <p className="subtext record-info">
                <span>
                  {t("assisted")} {n(item.assisted)}
                </span>
                <span>
                  {t("miss")} {n(item.miss)}
                </span>
              </p>
            </section>
          ))}
        </details>
      )}
      {!!report.calibration?.length && (
        <details>
          <summary>{t("outcomes")}</summary>
          <small>{t("predictionHelp")}</small>
          {report.calibration.map((item, index) => (
            <section key={index} className="domain-stat">
              <div className="between wrap">
                <h3>
                  {t(("kind_" + item.kind) as Key)} · {t(item.hinted ? "withHint" : "noHint")} ·{" "}
                  {t(item.same_day ? "sameDay" : "firstToday")} · {pct(item.lower)}–{pct(item.upper)}
                </h3>
                <Metric
                  {...dates}
                  metric="attempts"
                  sample={{
                    kind: item.kind,
                    hinted: item.hinted,
                    same_day: item.same_day,
                    model: item.model,
                    bucket: Math.round(item.lower * 10),
                  }}
                  label={t("sampleCount")}
                  count={item.samples}
                  className="text metric-link"
                />
              </div>
              <p className="subtext record-info">
                <span>
                  {t("forecast")} {pct(item.expected)}
                </span>
                <span>
                  {t("independent")} {pct(item.observed)}
                </span>
                <span>
                  {n(item.independent)} / {n(item.samples)} · {item.model}
                </span>
              </p>
            </section>
          ))}
        </details>
      )}
      <Insights start={report.start} stop={report.stop} />
      {data.domains.length > 0 && (
        <details>
          <summary>{t("domainView")}</summary>
          {data.domains.map((domain) => (
            <section className="domain-stat" key={domain.domain}>
              <h3>
                <Metric
                  {...dates}
                  metric="total"
                  domain={domain.domain}
                  label={category(domain.domain) || t("unclassified")}
                  count={domain.total}
                  className="text metric-link"
                />
              </h3>
              <div className="row wrap">
                {(
                  [
                    ["untested", "untested", domain.untested],
                    ["due", "dueToday", domain.due],
                    ["misses", "missed", domain.misses],
                    ["completed", "complete", domain.completed],
                    ["estimated", "estimated", domain.estimated],
                    ["unknown", "unknownEstimate", domain.unknown],
                  ] as const
                ).map(([metric, key, value]) => (
                  <Metric
                    key={metric}
                    {...dates}
                    metric={metric}
                    domain={domain.domain}
                    label={t(key)}
                    count={value}
                    className="text metric-link"
                  />
                ))}
              </div>
            </section>
          ))}
        </details>
      )}
    </section>
  );
}
export function MemoryPage() {
  const { go, route, today, epoch } = useWorkspace();
  const { t, n, fmt, pct } = useLocale();
  const [repeated, setRepeated] = useState(false);
  const [offset, setOffset] = useState(0);
  const [period, choose] = useState("week");
  const [range, setRange] = useState<{ start: number; stop: number }>();
  const todayDay = today.data?.day;
  const monthStart = todayDay ? midnight(shift(todayDay, -29)) : null;
  const options = new URLSearchParams({
    limit: "30",
    offset: String(offset),
    repeated_only: String(repeated),
  });
  if (period === "month" && monthStart) options.set("start", String(monthStart));
  if (period === "custom" && range) {
    options.set("start", String(range.start));
    options.set("stop", String(range.stop));
  }
  const summary = useData<Memory>("/review?" + options.toString(), undefined, epoch);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    setRange({
      start: midnight(String(fields.get("start"))),
      stop: midnight(shift(String(fields.get("end")), 1)),
    });
  }
  return (
    <div className="memory">
      <div className="segments">
        {(
          [
            ["week", "week"],
            ["month", "month"],
            ["custom", "customPeriod"],
          ] as const
        ).map(([id, title]) => (
          <button type="button" key={id} aria-pressed={period === id} onClick={() => choose(id)}>
            {t(title)}
          </button>
        ))}
      </div>
      {period === "custom" && todayDay && (
        <form className="filter-head" onSubmit={submit}>
          <label>
            {t("periodStart")}
            <input name="start" type="date" max={todayDay} defaultValue={shift(todayDay, -6)} required />
          </label>
          <label>
            {t("periodEnd")}
            <input name="end" type="date" max={todayDay} defaultValue={todayDay} required />
          </label>
          <button className="secondary" type="submit">
            {t("applyFilters")}
          </button>
        </form>
      )}
      <Result resource={summary}>
        {(data) => {
          const id = route.id ?? data.items[0]?.knowledge_id;
          const item = data.items.find((row) => row.knowledge_id === id);
          return (
            <>
              <Report data={data} />
              <div className="browse">
                <section className="result-list">
                  <h2 className="section-label row">
                    <TimerReset aria-hidden="true" size={18} />
                    {t("chooseMemory")}
                  </h2>
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={repeated}
                      onChange={(e) => {
                        setRepeated(e.target.checked);
                        setOffset(0);
                        go({ page: "review" });
                      }}
                    />
                    {t("repeatedOnly")}
                  </label>
                  {data.items.length ? (
                    <select
                      className="memory-picker"
                      aria-label={t("chooseMemory")}
                      value={item?.knowledge_id ?? ""}
                      onChange={(event) => go({ page: "review", id: event.currentTarget.value })}
                    >
                      {!item && <option value="">{t("chooseOne")}</option>}
                      {data.items.map((row) => (
                        <option key={row.knowledge_id} value={row.knowledge_id}>
                          {row.question}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <Empty icon={<BookOpen aria-hidden="true" size={30} />} title={t("noMemory")}>
                      <p>{t("noMemoryHelp")}</p>
                      <button type="button" className="text" onClick={() => go({ page: "knowledge" })}>
                        {t("knowledge")}
                      </button>
                    </Empty>
                  )}
                  <div className="memory-rows">
                    {data.items.map((row) => (
                      <button
                        key={row.knowledge_id}
                        className="question-link"
                        type="button"
                        aria-current={id === row.knowledge_id ? "true" : undefined}
                        onClick={() => go({ page: "review", id: row.knowledge_id })}
                      >
                        <div className="note-copy">
                          <span className="clamp" dir="auto">
                            {row.question}
                          </span>
                          <small>
                            {row.due ? fmt(row.due, "day") : t("untested")}
                            {row.graded_days >= 3 &&
                              row.probability != null &&
                              " · " + t("forecast") + " " + pct(row.probability)}
                          </small>
                        </div>
                        <Clock3 aria-hidden="true" size={15} />
                      </button>
                    ))}
                  </div>
                  {(offset > 0 || data.next_offset != null) && (
                    <div className="row pager">
                      <button
                        type="button"
                        className="icon"
                        aria-label={t("previous")}
                        disabled={!offset}
                        onClick={() => {
                          setOffset(Math.max(0, offset - 30));
                          go({ page: "review" });
                        }}
                      >
                        <ChevronLeft aria-hidden="true" size={17} />
                      </button>
                      <span>{n(Math.floor(offset / 30) + 1)}</span>
                      <button
                        type="button"
                        className="icon"
                        aria-label={t("next")}
                        disabled={data.next_offset == null}
                        onClick={() => {
                          setOffset(data.next_offset ?? offset);
                          go({ page: "review" });
                        }}
                      >
                        <ChevronRight aria-hidden="true" size={17} />
                      </button>
                    </div>
                  )}
                </section>
                {id && <LearningTrail id={id} key={id + "-" + (route.status ?? "")} summary={item} />}
              </div>
            </>
          );
        }}
      </Result>
    </div>
  );
}
