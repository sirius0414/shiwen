import { ArrowRight } from "lucide-react";
import { useState, type FormEvent } from "react";
import { api, ApiError, segment, useAction, useData } from "./api";
import { useWorkspace } from "./context";
import { useLocale } from "./i18n";
import type { KnowledgeDetail, Match, Version } from "./models";
import { ReviewAction } from "./Practice";
import { Alert, Dialog, Result, Text } from "./ui";

const reasons = [
  "forgot",
  "confirm",
  "scenario",
  "deeper",
  "not_understood",
  "application",
  "obsolete",
  "procedure",
  "prerequisite",
] as const;
type Reason = (typeof reasons)[number];
function reasonFor(match: Match): Reason | undefined {
  if (match.separated) return;
  if (match.decision) return reasons.find((value) => value === match.decision);
  if (match.reason === "needs_review") return;
  const codes = match.reason.split(",").map((code) => code.trim());
  if (codes.includes("urgent")) return;
  const explicit = reasons.filter((reason) => codes.includes(reason));
  return explicit.length === 1 ? explicit[0] : codes.includes("new_context") ? "scenario" : undefined;
}

function QuickReference({
  item,
  version,
  close,
}: {
  item: KnowledgeDetail;
  version: Version;
  close: () => void;
}) {
  const { t } = useLocale();
  const { refresh } = useWorkspace();
  const { busy, error, run } = useAction();
  const [base] = useState(item);
  const initial = [
    base.note,
    t("quickPremise") + "\n" + version.conditions,
    t("quickSteps") + "\n" + version.answer,
    t("quickCheck") + "\n",
  ]
    .filter(Boolean)
    .join("\n\n");
  const save = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const note = String(new FormData(event.currentTarget).get("note") ?? "").trim();
    const path = "/knowledge/" + segment(base.id);
    void run(
      async () => {
        const latest = await api<KnowledgeDetail>(path);
        if (
          latest.version_id !== base.version_id ||
          latest.note !== base.note ||
          latest.preference !== base.preference
        )
          throw new ApiError("quickChanged", 409);
        return api(path, { version_id: base.version_id, note, preference: "reference" }, "PATCH");
      },
      () => {
        close();
        refresh("saved");
      },
    );
  };
  return (
    <form className="stack" onSubmit={save}>
      <p className="subtext">{t("quickBlank")}</p>
      <label>
        {t("quickNote")}
        <textarea rows={8} name="note" required defaultValue={initial} maxLength={16000} />
      </label>
      <p className="notice warn">{t("quickEffect")}</p>
      <Alert error={error} />
      <div className="buttons end">
        <button type="button" className="secondary" disabled={busy} onClick={close}>
          {t("cancel")}
        </button>
        <button type="submit" className="primary" disabled={busy || error?.status === 409}>
          {t("quickSave")}
        </button>
      </div>
    </form>
  );
}

function EvidenceSide({
  match,
  current = false,
  reason,
  close,
}: {
  match: Match;
  current?: boolean;
  reason: Reason;
  close: () => void;
}) {
  const { t, fmt, locale } = useLocale();
  const { go, epoch } = useWorkspace();
  const id = current ? match.current_knowledge_id : match.previous_knowledge_id;
  const source = current ? match.source : match.previous_source;
  const versionId = current ? match.current_version_id : match.previous_version_id;
  const question = current ? match.current_id : match.previous_id;
  const detail = useData<KnowledgeDetail>(id ? "/knowledge/" + segment(id) : null, undefined, epoch, locale);
  return (
    <section className="setting-row">
      <small>
        {t(current ? "currentQuestion" : "previousQuestion")} · {t(source)} ·{" "}
        {fmt(current ? match.sent_at : match.previous_at, "exact")}
      </small>
      <h3 dir="auto">{current ? match.question : match.previous_question}</h3>
      {id ? (
        <Result resource={detail}>
          {(item) => {
            const version = item.versions.find((value) => value.id === versionId);
            const verified =
              version?.status === "confirmed" &&
              version.id === item.version_id &&
              version.evidence.length > 0;
            const prerequisite = item.relations.find(
              (link) =>
                link.kind === "prerequisite" &&
                link.confirmed &&
                !link.review?.needs_review &&
                !link.cycle &&
                link.from_id === item.id,
            );
            const comparing = reason === "scenario" || reason === "obsolete" || reason === "deeper";
            return (
              <>
                {!version ? (
                  <p className="subtext">{t("uncertainPair")}</p>
                ) : (
                  <>
                    <small>
                      {fmt(version.created_at, "exact")} · {t(`status_${version.status}`)}
                    </small>
                    {comparing && (
                      <>
                        <div>
                          <h4>{t("scope")}</h4>
                          <Text>
                            {version.scope && version.scope !== "unspecified"
                              ? version.scope
                              : t("noAssumption")}
                          </Text>
                        </div>
                        <div>
                          <h4>{t("conditions")}</h4>
                          <Text>{version.conditions || t("noAssumption")}</Text>
                        </div>
                        {version.exceptions && (
                          <div>
                            <h4>{t("exceptions")}</h4>
                            <Text>{version.exceptions}</Text>
                          </div>
                        )}
                      </>
                    )}
                    {reason === "prerequisite" &&
                      (prerequisite ? (
                        <div>
                          <h4>{t("checkFoundation")}</h4>
                          <p className="subtext">{prerequisite.reason}</p>
                          <button
                            type="button"
                            className="text"
                            onClick={() => go({ page: "knowledge", id: prerequisite.to_id })}
                          >
                            {prerequisite.to_question || t("contextLink")}
                            <ArrowRight aria-hidden="true" size={16} />
                          </button>
                        </div>
                      ) : (
                        <p className="subtext">{t("noFoundation")}</p>
                      ))}
                    {reason === "not_understood" && (
                      <ol className="check-steps">
                        {(
                          [
                            ["checkConditions", version.conditions],
                            ["checkReason", version.reason],
                            ["checkLimit", version.exceptions],
                          ] as const
                        ).map(([title, value]) => (
                          <li key={title}>
                            <b>{t(title)}</b>
                            <Text>{value || t("noAssumption")}</Text>
                          </li>
                        ))}
                      </ol>
                    )}
                    {!verified ? (
                      <p className="subtext">{t("unverifiedPair")}</p>
                    ) : reason === "confirm" && match.relation === "same" ? (
                      <>
                        <Text>{version.answer}</Text>
                        {version.conditions && (
                          <small>
                            {t("conditions")} · {version.conditions}
                          </small>
                        )}
                        {version.exceptions && (
                          <small>
                            {t("exceptions")} · {version.exceptions}
                          </small>
                        )}
                      </>
                    ) : reason === "procedure" ? (
                      <QuickReference item={item} version={version} close={close} />
                    ) : null}
                    <button
                      className="text"
                      type="button"
                      onClick={() => go({ page: "knowledge", id, version: version.id })}
                    >
                      {t("openComparedVersion")}
                      <ArrowRight aria-hidden="true" size={16} />
                    </button>
                  </>
                )}
              </>
            );
          }}
        </Result>
      ) : (
        <p className="subtext">{t("uncertainPair")}</p>
      )}
      <button type="button" className="text" onClick={() => go({ page: "questions", id: question })}>
        {t("openPrimary")}
        <ArrowRight aria-hidden="true" size={16} />
      </button>
    </section>
  );
}

export function RepeatAid({ match }: { match: Match }) {
  const { t } = useLocale();
  const { go } = useWorkspace();
  const [opened, open] = useState(false);
  const reason = reasonFor(match);
  if (!reason) return null;
  const compare = reason === "obsolete" || reason === "scenario" || reason === "deeper";
  const exercise = reason === "forgot" || reason === "application";
  const fallback = exercise && !match.practice_id;
  const title = t(`aid_${reason}`);
  return (
    <aside className="repeat-help">
      <span>{t(`whyAid_${reason}`)}</span>
      {exercise && match.practice_id ? (
        <ReviewAction
          id={match.practice_id}
          version={match.practice_version_id ?? undefined}
          initialKind={reason === "application" ? "apply" : "recall"}
          label={title}
        />
      ) : fallback ? (
        <button
          type="button"
          className="text"
          onClick={() => go({ page: "questions", id: match.previous_id })}
        >
          {t("openPrimary")}
          <ArrowRight size={16} aria-hidden="true" />
        </button>
      ) : (
        <button type="button" className="text" aria-haspopup="dialog" onClick={() => open(true)}>
          {title}
          <ArrowRight size={16} aria-hidden="true" />
        </button>
      )}
      {opened && (
        <Dialog title={title} close={() => open(false)} large>
          <p className="subtext">{t(`whyAid_${reason}`)}</p>
          <div className={compare ? "two" : "stack"}>
            <EvidenceSide match={match} reason={reason} close={() => open(false)} />
            {compare && <EvidenceSide match={match} current reason={reason} close={() => open(false)} />}
          </div>
          {reason === "not_understood" && match.practice_id && (
            <ReviewAction
              id={match.practice_id}
              version={match.practice_version_id ?? undefined}
              initialKind="explain"
            />
          )}
        </Dialog>
      )}
    </aside>
  );
}
