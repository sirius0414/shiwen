import { useState } from "react";
import { useData } from "./api";
import { useLocale } from "./i18n";
import { endpoint, type Batch, type Decision, type Form, type Group } from "./trialState";
import { Result } from "./ui";

type Lesson = {
  group: string;
  combined: number;
  title: string;
  question: string;
  form: Form;
  claims: Omit<NonNullable<Decision["claims"]>[number], "evidence" | "basis">[];
};

const forms = ["concept", "method", "reference"] as const;

function LessonView({
  lesson,
  group,
  inspect,
}: {
  lesson: Lesson;
  group: Group;
  inspect: (group: Group) => void;
}) {
  const { t } = useLocale();
  return (
    <details className="trial-lesson">
      <summary>
        <b dir="auto">{lesson.title}</b>
        <small>{t("trialGroup", { index: group.position })}</small>
      </summary>
      <div className="stack tight">
        {lesson.question !== lesson.title && (
          <p className="subtext" dir="auto">
            {lesson.question}
          </p>
        )}
        {lesson.claims.map((claim, i) => (
          <div key={i}>
            {claim.kind !== "answer" && <small>{t(`trialClaim_${claim.kind}`)}</small>}
            <p className="trial-line" dir="auto">
              {claim.text}
            </p>
          </div>
        ))}
        {lesson.combined > 1 && <small>{t("trialCombined", { count: lesson.combined })}</small>}
        <div className="buttons">
          <button className="quiet" type="button" aria-haspopup="dialog" onClick={() => inspect(group)}>
            {t("trialInspect", { index: group.position })}
          </button>
          {group.review && <small>{t(`trialRate_${group.review}`)}</small>}
        </div>
      </div>
    </details>
  );
}

export function TrialShelf({
  batch,
  window,
  inspect,
}: {
  batch: Batch;
  window: number;
  inspect: (group: Group) => void;
}) {
  const { t, n } = useLocale();
  const [query, search] = useState("");
  const shelf = useData<Lesson[]>(endpoint + "/shelf", { batch: batch.id, window });
  const term = query.trim().toLowerCase();
  const groups = new Map(
    batch.groups.filter((g) => g.state !== "stale" && g.window === window).map((g) => [g.id, g]),
  );
  return (
    <section className="glass trial-summary trial-shelf stack" aria-label={t("trialShelf")}>
      <div className="stack tight">
        <h3>
          {t("trialShelf")}
          {batch.window.total > 1 && " · " + t("trialWindow", { index: window, total: batch.window.total })}
        </h3>
        <small>{t("trialShelfHint")}</small>
      </div>
      <Result resource={shelf}>
        {(items) => {
          const visible = items
            .map((item, i) => ({ item, i, group: groups.get(item.group) }))
            .filter(
              ({ item, group }) =>
                group &&
                (!term ||
                  [item.title, item.question, ...item.claims.map((c) => c.text)].some((text) =>
                    text.toLowerCase().includes(term),
                  )),
            );
          if (!items.length) return <p>{t("trialShelfEmpty")}</p>;
          return (
            <>
              <input
                type="search"
                aria-label={t("trialFilter")}
                placeholder={t("trialFilter")}
                value={query}
                onChange={(e) => search(e.currentTarget.value)}
              />
              {term && <small role="status">{t("trialMatches", { count: visible.length })}</small>}
              {forms.map((form) => {
                const rows = visible.filter(({ item }) => item.form === form);
                if (!rows.length) return null;
                const name = (
                  <>
                    {t(`trialForm_${form}`)} · {n(rows.length)}
                  </>
                );
                const cards = rows.map(
                  ({ item, i, group }) =>
                    group && <LessonView key={i} lesson={item} group={group} inspect={inspect} />,
                );
                return form === "reference" && !term ? (
                  <details className="trial-fold" key={form}>
                    <summary>{name}</summary>
                    {cards}
                  </details>
                ) : (
                  <section className="trial-section" key={form}>
                    <h4>{name}</h4>
                    {cards}
                  </section>
                );
              })}
            </>
          );
        }}
      </Result>
    </section>
  );
}
