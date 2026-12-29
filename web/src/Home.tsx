import { ArrowRight, Check, ChevronRight, Clock3, Library, PauseCircle, ShieldAlert } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { BookArt } from "./Brand";
import { useWorkspace } from "./context";
import { midnight, useLocale } from "./i18n";
import { canRecheck, noHistoryReader, isReadyForReview, type Review, type Today } from "./models";
import { Metric, StudyPlan } from "./Insights";
import { Practice } from "./Practice";
import { PracticeChecks, QuestionLink, Repeat, SourceCoverage, SuggestedGap } from "./Shared";
import { Loading } from "./ui";

function ReadingDesk({
  data,
  selected,
  select,
}: {
  data: Today;
  selected?: string;
  select: (id: string) => void;
}) {
  const { t, n, fmt, category } = useLocale();
  const { go, session, refresh, route } = useWorkspace();
  const [received, store] = useState<Record<string, Review>>({});
  const focus = useRef<HTMLDivElement>(null);
  const list = data.reviews.map((item) => {
    const local = received[item.id];
    if (!local || local.version_id !== item.version_id || item.stale || item.version > local.version)
      return item;
    if (item.version < local.version) return local;
    return {
      ...item,
      hint: item.hint ?? (item.hint_at ? local.hint : null),
      hint2: item.hint2 ?? (item.hint2_at ? local.hint2 : null),
      answer: item.answer ?? (item.revealed_at || item.grade ? local.answer : null),
      conditions: item.conditions ?? (item.revealed_at || item.grade ? local.conditions : null),
      exceptions: item.exceptions ?? (item.revealed_at || item.grade ? local.exceptions : null),
    };
  });
  useEffect(() => {
    if (!route.id) return;
    const frame = requestAnimationFrame(() => {
      focus.current?.focus({ preventScroll: true });
      focus.current?.scrollIntoView({ block: "start" });
    });
    return () => cancelAnimationFrame(frame);
  }, [route.id]);
  const available = list.filter(isReadyForReview);
  const current = list.find((item) => item.id === selected) ?? available[0];
  const next = available.find((item) => item.id !== current?.id);
  const noSource = !data.coverage.length && !data.highlights.length && !list.length;
  const complete = list.length > 0 && list.every((item) => item.grade);
  const checks = data.practice_checks ?? 0;
  const history = data.coverage.some(
    (item) => noHistoryReader(item.kind) && !["paused", "denied", "disabled"].includes(item.status),
  );
  const recheck = data.coverage.some((item) => canRecheck(item.kind) && item.status === "grant_unverified");
  const missing = data.coverage.some(
    (item) => canRecheck(item.kind) && item.status !== "grant_unverified" && !item.complete,
  );
  const snapshots = data.coverage.some((item) => item.kind === "snapshot");
  const stats = data.stats;
  const choose = (id: string) => {
    select(id);
    focus.current?.focus({ preventScroll: true });
    focus.current?.scrollIntoView({ block: "nearest" });
  };
  function update(item: Review) {
    select(item.id);
    store((previous) => ({ ...previous, [item.id]: item }));
    refresh();
  }
  return (
    <div className="today-grid">
      <div className="desk" ref={focus} tabIndex={-1}>
        {current ? (
          <Practice
            item={current}
            key={current.id}
            position={list.indexOf(current) + 1}
            total={list.length}
            change={update}
            next={next ? () => choose(next.id) : undefined}
          />
        ) : (
          <article className="cover">
            <BookArt />
            <div className="stack">
              <span className="row eyebrow">
                <Library aria-hidden="true" size={18} />
                {t("dailyReview")}
              </span>
              <h2>{t(noSource ? "noSource" : complete ? "doneToday" : "noDue")}</h2>
              {!noSource && !complete && checks > 0 ? (
                <PracticeChecks pending={checks} brief />
              ) : (
                <p className="muted">{t(noSource ? "noSourceHint" : complete ? "doneHelp" : "noDueHint")}</p>
              )}
              <div className="buttons">
                <button
                  className="primary"
                  type="button"
                  onClick={() =>
                    go(
                      noSource ? { page: "settings" } : complete ? { page: "review" } : { page: "knowledge" },
                    )
                  }
                >
                  {t(noSource ? "firstSteps" : complete ? "showHistory" : "knowledge")}
                  <ArrowRight aria-hidden="true" size={17} />
                </button>
                {noSource && session.has_demo && !session.demo && (
                  <a className="text" href="/demo/">
                    {t("tryDemo")}
                  </a>
                )}
              </div>
            </div>
          </article>
        )}
      </div>
      <aside className="agenda">
        {!!list.length && (
          <section className="queue">
            <div className="between">
              <h2>{t("queue")}</h2>
              <span className="queue-score">
                {n(list.filter((item) => item.grade).length)} / {n(list.length)} · {t("complete")}
              </span>
            </div>
            <ol>
              {list.map((item, index) => (
                <li key={item.id}>
                  <button
                    type="button"
                    onClick={() => choose(item.id)}
                    className="agenda-item"
                    aria-current={item.id === current?.id ? "step" : undefined}
                  >
                    <span className={"step-icon" + (item.grade ? " done" : "")}>
                      {item.grade ? (
                        <Check aria-hidden="true" size={16} />
                      ) : item.stale ? (
                        <PauseCircle aria-hidden="true" size={17} />
                      ) : item.deferred ? (
                        <Clock3 aria-hidden="true" size={16} />
                      ) : (
                        n(index + 1)
                      )}
                    </span>
                    <span className="note-copy">
                      <span className="clamp" dir="auto">
                        {item.prompt}
                      </span>
                      <small>
                        {category(item.domain) || t("unclassified")} ·{" "}
                        {t(
                          item.grade ?? (item.stale ? "pausedQuestion" : item.deferred ? "delayed" : "todo"),
                        )}
                      </small>
                    </span>
                  </button>
                </li>
              ))}
            </ol>
          </section>
        )}
        {stats.conflicts > 0 && (
          <button
            className="conflicts"
            type="button"
            onClick={() => go({ page: "knowledge", status: "conflict" })}
          >
            <ShieldAlert aria-hidden="true" size={18} />
            {t("conflictsSummary")} · {n(stats.conflicts)}
            <ChevronRight aria-hidden="true" size={17} />
          </button>
        )}
        {data.gaps.slice(0, 1).map((gap) => (
          <SuggestedGap key={gap.id} gap={gap} />
        ))}
        <section className="coverage-note">
          <div className="between">
            <h2>{t("checkSources")}</h2>
            <button
              type="button"
              className="text"
              aria-label={t("details") + " · " + t("seeSettings")}
              onClick={() => go({ page: "settings" })}
            >
              {t("details")}
              <ChevronRight aria-hidden="true" size={14} />
            </button>
          </div>
          <SourceCoverage coverage={data.coverage.slice(0, 4)} compact />
          {!!data.pending && (
            <p className="subtext">
              {t("pendingTasks")} · {n(data.pending)}
            </p>
          )}
        </section>
        {!noSource && <StudyPlan />}
      </aside>
      <section className="yesterday">
        <div className="between">
          <h2>{t("yesterdayTitle")}</h2>
          <button
            type="button"
            className="text"
            onClick={() => go({ page: "questions", day: data.yesterday })}
          >
            {t("seeAll")}
            <ArrowRight aria-hidden="true" size={16} />
          </button>
        </div>
        <div className="daily-summary">
          <span>{fmt(data.yesterday, "short")}</span>
          {(
            [
              ["messages", "allMessages", stats.messages, true],
              ["questions", "separateQuestions", stats.questions, true],
              ["requests", "requestCount", stats.requests, false],
              ["context", "contextCount", stats.context, false],
              ["revisited", "revisitCount", stats.repeated, false],
              ["introduced", "addedKnowledge", stats.knowledge, true],
              ["received", "backfilled", stats.backfilled, false],
            ] as const
          ).map(([metric, label, count, always]) =>
            always || count > 0 ? (
              <Metric
                key={metric}
                metric={metric}
                label={t(label)}
                count={count}
                start={midnight(data.yesterday)}
                stop={midnight(data.day)}
                className="text metric-link"
              />
            ) : null,
          )}
        </div>
        {history && <p className="subtext missing">{t("historyInBrief")}</p>}
        {recheck && <p className="subtext missing">{t("grantRecheck")}</p>}
        {(missing || snapshots) && (
          <p className="subtext missing">{t(missing ? "waitForData" : "snapshotHelp")}</p>
        )}
        {data.highlights.length ? (
          data.highlights.map((item) => <QuestionLink key={item.id} question={item} />)
        ) : (
          <p className="muted">{t("yesterdayEmpty")}</p>
        )}
        {data.matches.length > 0 && (
          <section className="again">
            <h2>{t("repeatedQuestions")}</h2>
            {data.matches.map((match) => (
              <Repeat key={match.id} match={match} />
            ))}
          </section>
        )}
      </section>
    </div>
  );
}

export function Home() {
  const { today, route } = useWorkspace();
  // A failed refresh temporarily unmounts the desk. Retain only the cursor,
  // and only while that exercise is visible in the same daily list.
  const [cursor, move] = useState<{ id: string; day: string; origin?: string }>();
  const data = today.data;
  useEffect(() => {
    if (
      cursor &&
      (today.error?.status === 403 ||
        today.error?.status === 404 ||
        (data && (cursor.day !== data.day || !data.reviews.some((r) => r.id === cursor.id))))
    )
      move(undefined);
  }, [cursor, data, today.error]);
  if (today.error) return null;
  if (!data) return <Loading />;
  const selected =
    cursor && cursor.day === data.day && cursor.origin === route.id
      ? cursor.id
      : data.reviews.find((item) => item.id === route.id && !item.grade && !item.stale)?.id;
  return (
    <ReadingDesk
      key={data.day}
      data={data}
      selected={selected}
      select={(id) => move({ id, day: data.day, origin: route.id })}
    />
  );
}
