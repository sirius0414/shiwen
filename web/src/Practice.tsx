import {
  ArrowRight,
  ArrowUpRight,
  Check,
  ChevronDown,
  Clock3,
  Eye,
  Feather,
  Lightbulb,
  PenLine,
  RefreshCw,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, segment, useAction } from "./api";
import { PageArt } from "./Brand";
import { CorrectAnswer, ReviewFeedback } from "./ReviewFeedback";
import { useWorkspace } from "./context";
import { useLocale, type Key } from "./i18n";
import type { Action, Grade, Kind, Review } from "./models";
import { Alert, Dialog, Text } from "./ui";

const kinds: Kind[] = ["recall", "explain", "compare", "apply", "counterexample", "transfer"];
const grades: Grade[] = ["independent", "assisted", "miss"];
const gradeIcons = { independent: Check, assisted: Lightbulb, miss: RefreshCw };
const reasons = [
  "prerequisite",
  "forgot",
  "due",
  "important",
  "repeated",
  "assisted",
  "miss",
  "new",
  "focus",
  "manual",
];
type Reflection = {
  state: "literal" | "partial" | "uncertain" | "duration" | "equivalent";
  matched: string[];
  equivalent?: string[];
  check: string[];
  follow_up: string;
  review: Review;
};
export function ReviewAction({
  id,
  version,
  initialKind = "recall",
  label,
}: {
  id: string;
  version?: string;
  initialKind?: Kind;
  label?: string;
}) {
  const { t } = useLocale();
  const { refresh, route } = useWorkspace();
  const [opened, open] = useState<PracticeTarget>();
  useEffect(() => open(undefined), [route]);
  function close() {
    open(undefined);
    refresh();
  }
  return (
    <>
      <button
        className="primary"
        type="button"
        aria-haspopup="dialog"
        onClick={() => open({ id, version, initialKind })}
      >
        {label ?? t("practice")}
        <ArrowRight aria-hidden="true" size={16} />
      </button>
      {opened && (
        <Dialog title={t("practice")} large close={close}>
          <PracticeSession {...opened} close={close} />
        </Dialog>
      )}
    </>
  );
}

type PracticeTarget = { id: string; version?: string; initialKind: Kind };

function PracticeSession({ id, version, initialKind, close }: PracticeTarget & { close: () => void }) {
  const { t } = useLocale();
  const [current, set] = useState<Review>();
  const [format, choose] = useState<Kind>(initialKind);
  const { run, busy, error } = useAction();
  const outdated =
    error && ["stale_version", "review_unavailable", "review_stale", "review_deferred"].includes(error.code);
  return current ? (
    <Practice item={current} key={current.id} change={set} />
  ) : (
    <div className="stack">
      <label>
        {t("chooseKind")}
        <select
          value={format}
          disabled={busy || outdated}
          onChange={(event) => choose(event.target.value as Kind)}
        >
          {kinds.map((kind) => (
            <option value={kind} key={kind}>
              {t(("kind_" + kind) as Key)}
            </option>
          ))}
        </select>
      </label>
      <Alert error={error} />
      <button
        type="button"
        className="primary"
        disabled={busy}
        onClick={
          outdated
            ? close
            : () =>
                void run(
                  () =>
                    api<Review>("/review/practice", {
                      knowledge_id: id,
                      version_id: version,
                      kind: format,
                    }),
                  set,
                )
        }
      >
        {t(outdated ? "closeRefresh" : busy ? "pending" : "practice")}
      </button>
    </div>
  );
}

export function EquivalentWording({ review }: { review: Review }) {
  const { t } = useLocale();
  const alternatives = [
    ...new Set(review.equivalents?.filter((line) => line.trim() && line !== review.answer)),
  ];
  if (!review.answer || !alternatives.length) return null;
  return (
    <div className="equivalent-wording">
      <h4>{t("equivalentWording")}</h4>
      {alternatives.map((line) => (
        <Text key={line}>{line}</Text>
      ))}
    </div>
  );
}

export function GradeChoices({ select, busy }: { select: (grade: Grade) => void; busy: boolean }) {
  const { t } = useLocale();
  return (
    <div className="grade-choices">
      {grades.map((grade, i) => {
        const Icon = gradeIcons[grade];
        return (
          <button
            key={grade}
            type="button"
            className={i === 0 ? "primary" : "secondary"}
            disabled={busy}
            onClick={() => select(grade)}
          >
            <Icon aria-hidden="true" size={17} />
            {t(grade)}
          </button>
        );
      })}
    </div>
  );
}
function ReplaceQuestion({ item, close }: { item: Review; close: () => void }) {
  const { t } = useLocale();
  const { run, busy, error } = useAction();
  const { refresh, draft } = useWorkspace();
  return (
    <Dialog title={t("swapQuestion")} close={close}>
      <p>{t("swapHelp")}</p>
      <Alert error={error} />
      <div className="buttons end">
        <button type="button" className="secondary" data-initial onClick={close}>
          {t("cancel")}
        </button>
        <button
          type="button"
          className="primary"
          disabled={busy}
          onClick={() =>
            void run(
              () =>
                api<{ replaced: boolean }>("/review/" + segment(item.id) + "/replace", {
                  version: item.version,
                }),
              (value) => {
                if (value.replaced) draft(item.id, "");
                close();
                refresh(value.replaced ? "swapDone" : "noSwap");
              },
            )
          }
        >
          {t("swapQuestion")}
        </button>
      </div>
    </Dialog>
  );
}
export function Practice({
  item,
  position,
  total,
  change,
  next,
}: {
  item: Review;
  position?: number;
  total?: number;
  change: (item: Review) => void;
  next?: () => void;
}) {
  const { t, n, fmt, recordTime, recordSource, category } = useLocale();
  const { go, drafts, draft, refresh, session } = useWorkspace();
  const [expired, expire] = useState<string>();
  const identity = JSON.stringify([
    item.id,
    item.version_id,
    item.version,
    item.deferred,
    item.revealed_at,
    item.grade,
  ]);
  const after = useRef<"answer" | "result" | "hint" | "hint2" | null>(null);
  const firstClue = useRef<HTMLHeadingElement>(null);
  const secondClue = useRef<HTMLHeadingElement>(null);
  const answerHeading = useRef<HTMLHeadingElement>(null);
  const receipt = useRef<HTMLDivElement>(null);
  const [swapping, swap] = useState(false);
  const [reflection, show] = useState<Reflection>();
  const [last, attempt] = useState<Action>();
  const { busy, error, run, clear } = useAction();
  const current = error?.current as Review | undefined;
  const denied =
    error &&
    (error.status === 403 ||
      error.status === 404 ||
      ["review_stale", "review_unavailable", "review_deferred"].includes(error.code));
  useEffect(() => {
    if (!denied) return;
    draft(item.id, "");
    show(undefined);
    refresh();
  }, [denied, item.id, draft, refresh]);
  useEffect(() => {
    if (error?.code === "review_deferred" && item.deferred) clear();
  }, [error, item.deferred, clear]);
  const more =
    error &&
    current &&
    last &&
    grades.some((grade) => last === grade) &&
    ["grade_conflict", "hint_used"].includes(error.code);
  const locked = !!item.stale || denied || expired === identity;
  const pending = !item.grade && !item.deferred && !locked;
  const answer = item.answer;
  useEffect(() => {
    if (!after.current) return;
    const target = { answer: answerHeading, result: receipt, hint: firstClue, hint2: secondClue }[
      after.current
    ].current;
    if (!target) return;
    after.current = null;
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: "nearest" });
  }, [answer, item.grade, item.deferred, item.hint, item.hint2]);
  const text = drafts[item.id] ?? "";
  const why = reasons.includes(item.reason) ? t(("why_" + item.reason) as Key) : item.reason;
  const url = "/review/" + segment(item.id);
  function apply(updated: Review) {
    clear();
    if (updated.grade || updated.deferred) after.current = "result";
    else if (updated.answer && !answer) after.current = "answer";
    change(updated);
    if (updated.grade || updated.stale) draft(item.id, "");
    if (updated.grade || updated.deferred || updated.stale || updated.answer) show(undefined);
  }
  function send(action: Action, confirmed?: Review) {
    attempt(action);
    void run(
      () => api<Review>(url, { action, version: confirmed?.version ?? item.version, confirm: !!confirmed }),
      (updated) => {
        if (action === "hint" && updated.hint) after.current = "hint";
        if (action === "hint2" && updated.hint2) after.current = "hint2";
        apply(updated);
      },
    );
  }
  function reflect() {
    attempt(undefined);
    void run(
      () => api<Reflection>(url + "/reflect", { text }),
      (value) => {
        apply(value.review);
        show(value);
      },
    );
  }
  return (
    <article className="practice" data-review-id={item.id}>
      <div className="between exercise-head">
        <span className="row eyebrow">
          <Feather aria-hidden="true" size={18} />
          {t(total ? "dailyReview" : "practice")}
        </span>
        {position && total && (
          <div className="row steps">
            {total <= 7 && (
              <span className="progress-steps" aria-hidden="true">
                {Array.from({ length: total }, (_, index) => (
                  <i key={index} className={index + 1 === position ? "active" : ""} />
                ))}
              </span>
            )}
            <span>
              {n(position)} / {n(total)}
            </span>
          </div>
        )}
      </div>
      <div className="question-intro">
        <div className="question-heading">
          <div className="row wrap meta">
            <span className="chip">{category(item.domain) || t("unclassified")}</span>
            <span>
              {t(("kind_" + item.kind) as Key)}
              {item.scene && item.scene !== item.domain && " · " + category(item.scene)}
            </span>
          </div>
          <h2 dir="auto">{item.prompt}</h2>
          <p className="muted">
            {why}
            {item.ask_count > 1 && " · " + t("timesAsked") + " " + n(item.ask_count)}
          </p>
          {item.format_reason && <small>{t(`format_${item.format_reason}`)}</small>}
        </div>
        {!answer && !item.grade && !locked && <PageArt />}
      </div>
      {pending && (
        <div className="draft-area">
          <label className="sr-only" htmlFor={"answer-" + item.id}>
            {t("answerDraft")}
          </label>
          <textarea
            id={"answer-" + item.id}
            rows={2}
            placeholder={t("writeDraft")}
            value={text}
            maxLength={4000}
            autoComplete="off"
            spellCheck={false}
            onChange={(event) => {
              draft(item.id, event.currentTarget.value);
              show(undefined);
            }}
          />
          {!text && <PenLine aria-hidden="true" className="pen" size={17} />}
          {!answer && !item.revealed_at && (
            <div className="draft-tools">
              {!!text.trim() && !reflection && (
                <div className="compare-row">
                  <small>{t("compareNotice")}</small>
                  <button type="button" disabled={busy} className="text" onClick={reflect}>
                    {t("compareEvidence")}
                  </button>
                </div>
              )}
              {!session.demo && (
                <ReviewFeedback
                  key={identity}
                  item={item}
                  text={text}
                  disabled={busy}
                  apply={apply}
                  unavailable={() => {
                    expire(identity);
                    draft(item.id, "");
                    show(undefined);
                    refresh();
                  }}
                />
              )}
            </div>
          )}
        </div>
      )}
      {pending && reflection && (
        <section className="comparison">
          {reflection.state === "uncertain" && <h3>{t("uncertainComparison")}</h3>}
          {!!reflection.matched.length && (
            <>
              <h3>{t("matchedText")}</h3>
              <Text>{reflection.matched.join("\n")}</Text>
            </>
          )}
          {!!reflection.equivalent?.length && (
            <>
              <h3>{t(reflection.state === "duration" ? "equivalentDuration" : "equivalentCheck")}</h3>
              <Text>{reflection.equivalent.join("\n")}</Text>
            </>
          )}
          {!!reflection.check.length && (
            <>
              <h3>{t("checkText")}</h3>
              <Text>{reflection.check.join("\n")}</Text>
            </>
          )}
          <p>{reflection.follow_up}</p>
          <small>{t("noGrading")}</small>
          <CorrectAnswer item={item} />
        </section>
      )}
      {item.hint && pending && !answer && (!reflection || item.has_hint2 || item.hint2_at) && (
        <aside className="notice study-hints">
          <Lightbulb aria-hidden="true" size={18} />
          <div className="stack tight">
            <h3 tabIndex={-1} ref={firstClue}>
              {t("firstClue")}
            </h3>
            <Text>{item.hint}</Text>
            {item.hint2 && item.hint2_at != null ? (
              <>
                <h3 tabIndex={-1} ref={secondClue}>
                  {t("hint2")}
                </h3>
                <Text>{item.hint2}</Text>
              </>
            ) : item.has_hint2 && !item.hint2_at ? (
              <button type="button" className="text" disabled={busy} onClick={() => send("hint2")}>
                {t("nextClue")}
              </button>
            ) : null}
          </div>
        </aside>
      )}
      {answer && !locked && !item.deferred && (
        <section className="answer">
          <h3 ref={answerHeading} tabIndex={-1}>
            {t(item.verified ? "verifiedAnswer" : "earlierAnswer")}
          </h3>
          <Text>{answer}</Text>
          <EquivalentWording review={item} />
          {item.conditions && item.conditions !== item.answer && (
            <>
              <h4>{t("conditions")}</h4>
              <Text>{item.conditions}</Text>
            </>
          )}
          {item.exceptions && item.exceptions !== item.answer && (
            <>
              <h4>{t("exceptions")}</h4>
              <Text>{item.exceptions}</Text>
            </>
          )}
          <CorrectAnswer item={item} />
        </section>
      )}
      {more && last && current ? (
        <section className="stack">
          <Alert error={error} />
          {current.grade && (
            <p>
              {t("savedGrade")} · {t(current.grade)}
              <br />
              {t("proposedGrade")} · {t(last)}
            </p>
          )}
          <div className="buttons">
            <button type="button" className="secondary" disabled={busy} onClick={() => apply(current)}>
              {t(current.grade ? "keepGrade" : "cancelGrade")}
            </button>
            <button type="button" className="primary" disabled={busy} onClick={() => send(last, current)}>
              {error.code === "hint_used" ? t("confirmHint") : t("confirmGrade", { value: t(last) })}
            </button>
          </div>
        </section>
      ) : error ? (
        <Alert
          error={error}
          retry={locked || error.status === 409 ? () => refresh() : last ? () => send(last) : reflect}
        />
      ) : null}
      {locked && !error ? <p className="notice warn">{t("review_stale")}</p> : null}
      {!more && pending && (
        <div className="practice-actions">
          {answer && (
            <>
              <h3>{t("selfRate")}</h3>
              <GradeChoices busy={busy} select={send} />
            </>
          )}
          <div className="between wrap">
            <button type="button" className="quiet defer" disabled={busy} onClick={() => send("skip")}>
              <Clock3 aria-hidden="true" size={16} />
              {t("skip")}
            </button>
            {!answer && (
              <div className="buttons">
                {!item.hint && (
                  <button type="button" className="secondary" disabled={busy} onClick={() => send("hint")}>
                    <Lightbulb aria-hidden="true" size={17} />
                    {t("hint")}
                  </button>
                )}
                <button type="button" className="primary" disabled={busy} onClick={() => send("reveal")}>
                  <Eye aria-hidden="true" size={17} />
                  {t("reveal")}
                </button>
              </div>
            )}
          </div>
        </div>
      )}
      {!locked && !more && (item.grade || item.deferred) && (
        <div className="result">
          <div role="status" ref={receipt} tabIndex={-1}>
            {item.grade ? (
              <>
                <h3 className="row">
                  <Check aria-hidden="true" size={19} />
                  {t("saved")} · {t(item.grade)}
                </h3>
                <p>
                  {t(
                    item.grade === "independent"
                      ? "why_independent"
                      : item.grade === "assisted"
                        ? "after_assisted"
                        : "after_miss",
                  )}
                </p>
                {item.due && <p>{t("scheduled", { date: fmt(item.due, "day") })}</p>}
              </>
            ) : (
              <p>{t("skipped")}</p>
            )}
          </div>
          <div className="buttons">
            {item.grade ? (
              <button
                type="button"
                className="text"
                onClick={() => go({ page: "review", id: item.knowledge_id })}
              >
                {t("showHistory")}
                <ArrowUpRight aria-hidden="true" size={16} />
              </button>
            ) : (
              <button type="button" className="secondary" disabled={busy} onClick={() => send("resume")}>
                {t("resume")}
              </button>
            )}
            {next && (
              <button type="button" className="primary" onClick={next}>
                {t("nextExercise")}
                <ArrowRight aria-hidden="true" size={16} />
              </button>
            )}
          </div>
        </div>
      )}
      {!denied && (
        <details className="source-line">
          <summary>
            <span>
              {recordSource(item.source)} · {recordTime(item.source_at, item.source_precision)} ·{" "}
              {t("promptId")} {item.id.slice(0, 8)}
              <ChevronDown aria-hidden="true" size={14} />
            </span>
          </summary>
          {total && pending && !item.revealed_at && (
            <button
              type="button"
              className="text"
              disabled={busy}
              aria-haspopup="dialog"
              onClick={() => swap(true)}
            >
              {t("swapQuestion")}
            </button>
          )}
          <small>
            {t("lastContact")} · {recordTime(item.last_at, item.last_precision, "exact")}
          </small>
          <small>
            {t("promptId")} <code>{item.id}</code>
          </small>
          <small>
            {t("sourceVersion")} <code>{item.version_id}</code>
          </small>
          <small>
            {t("source")}{" "}
            <code>
              {item.thread_id} / {item.message_id}
            </code>
          </small>
          <button
            className="text"
            type="button"
            onClick={() =>
              go({ page: "knowledge", id: item.knowledge_id, version: item.version_id, fromReview: true })
            }
          >
            {t("contextLink")}
            <ArrowUpRight aria-hidden="true" size={16} />
          </button>
        </details>
      )}
      {swapping && <ReplaceQuestion item={item} close={() => swap(false)} />}
    </article>
  );
}
