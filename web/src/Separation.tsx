import { useState, type FormEvent } from "react";
import { api, segment, useAction, useData } from "./api";
import { useWorkspace } from "./context";
import { useLocale } from "./i18n";
import type { Match } from "./models";
import { Alert, Result, Text } from "./ui";

type Choice = {
  part_id: string;
  knowledge_id: string;
  question: string;
  answer: string;
  scope: string;
  detached_question: string;
  detached_answer: string;
  detached: "current" | "previous";
  remaining: number;
  grades: number;
  pending: number;
  token: string;
};
type Applied = {
  id: string;
  knowledge_id: string;
  original_id: string | null;
  scope: string;
  can_undo: boolean;
};
type Preview = { choices: Choice[]; applied: Applied[] };

export function Separation({ match, back }: { match: Match; back: () => void }) {
  const { t, n } = useLocale();
  const { go, refresh } = useWorkspace();
  const [confirm, ask] = useState<string>();
  const [revision, bump] = useState(0);
  const endpoint = "/matches/" + segment(match.id) + "/separation";
  const result = useData<Preview>(endpoint + "/preview", {}, revision);
  const { busy, error, run, clear } = useAction();
  const disabled =
    busy || result.loading || error?.code === "stale_preview" || error?.code === "split_changed";
  const reload = () => {
    ask(undefined);
    clear();
    bump((v) => v + 1);
  };
  const done = () => {
    reload();
    refresh("saved");
  };
  function submit(e: FormEvent<HTMLFormElement>, choice: Choice) {
    e.preventDefault();
    const scope = String(new FormData(e.currentTarget).get("scope") ?? "").trim();
    if (disabled || !scope) return;
    void run(() => api(endpoint, { part_id: choice.part_id, token: choice.token, scope }), done);
  }
  return (
    <div className="stack">
      <button type="button" data-initial className="text" disabled={busy} onClick={back}>
        {t("compareQuestions")}
      </button>
      <p className="subtext">{t("splitIndependent")}</p>
      <p className="notice warn">{t("splitProtected")}</p>
      <Result resource={result}>
        {(data) => (
          <>
            {data.applied.map((entry) => (
              <section className="setting-row" key={entry.id}>
                <h3 dir="auto">{entry.scope}</h3>
                <div className="buttons">
                  <button
                    type="button"
                    className="text"
                    onClick={() => go({ page: "knowledge", id: entry.knowledge_id })}
                  >
                    {t("splitReview")}
                  </button>
                  {entry.original_id && (
                    <button
                      type="button"
                      className="text"
                      onClick={() => go({ page: "knowledge", id: entry.original_id ?? undefined })}
                    >
                      {t("splitOriginalLink")}
                    </button>
                  )}
                </div>
                {!entry.original_id ? (
                  <small>{t("splitNoOriginal")}</small>
                ) : !entry.can_undo ? (
                  <small>{t("splitLocked")}</small>
                ) : confirm === entry.id ? (
                  <div className="buttons">
                    <button
                      type="button"
                      className="secondary"
                      disabled={busy}
                      onClick={() => ask(undefined)}
                    >
                      {t("cancel")}
                    </button>
                    <button
                      type="button"
                      className="primary"
                      disabled={disabled}
                      onClick={() =>
                        void run(() => api("/separations/" + segment(entry.id) + "/undo", {}), done)
                      }
                    >
                      {t("splitConfirmUndo")}
                    </button>
                  </div>
                ) : (
                  <button className="quiet" type="button" disabled={disabled} onClick={() => ask(entry.id)}>
                    {t("splitUndo")}
                  </button>
                )}
              </section>
            ))}
            {data.choices.map((value) => (
              <form
                key={value.part_id + "-" + revision}
                className="setting-row"
                onSubmit={(e) => submit(e, value)}
              >
                <h3>{t("splitOriginal")}</h3>
                <b dir="auto">{value.question}</b>
                <Text>{value.answer}</Text>
                {value.scope && (
                  <small>
                    {t("scope")} · {value.scope === "unspecified" ? t("unspecified") : value.scope}
                  </small>
                )}
                <h3>{t(value.detached === "current" ? "splitLater" : "splitEarlier")}</h3>
                <b dir="auto">{value.detached_question}</b>
                <Text>{value.detached_answer}</Text>
                <dl className="counts">
                  {(
                    [
                      ["splitRemaining", value.remaining],
                      ["splitGrades", value.grades],
                      ["splitWaiting", value.pending],
                    ] as const
                  ).map(([name, count]) => (
                    <div key={name}>
                      <dt>{t(name)}</dt>
                      <dd>{n(count)}</dd>
                    </div>
                  ))}
                </dl>
                <label>
                  {t("splitScopeLabel")}
                  <input name="scope" maxLength={300} autoComplete="off" required pattern=".*\S.*" />
                </label>
                <div className="buttons end">
                  <button type="submit" className="primary" disabled={disabled}>
                    {t("splitApply")}
                  </button>
                </div>
              </form>
            ))}
            {!data.choices.length && !data.applied.length && <p>{t("splitEmpty")}</p>}
          </>
        )}
      </Result>
      <Alert error={error} retry={disabled && !busy ? reload : undefined} />
    </div>
  );
}
