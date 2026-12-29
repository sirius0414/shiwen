import { Trash2 } from "lucide-react";
import { useState } from "react";
import { api, useAction, useData } from "./api";
import { useWorkspace } from "./context";
import { useLocale } from "./i18n";
import type { ExclusionReceipt, Impact } from "./models";
import { Alert, Dialog, Result, Text } from "./ui";

export function Removal({ kind, id }: { kind: "thread" | "knowledge"; id: string }) {
  const { t } = useLocale();
  const [open, show] = useState(false);
  return (
    <>
      <button type="button" className="text red" aria-haspopup="dialog" onClick={() => show(true)}>
        <Trash2 aria-hidden="true" size={16} />
        {t(kind === "thread" ? "removeConversation" : "removeKnowledge")}
      </button>
      {open && <ConfirmRemoval kind={kind} id={id} close={() => show(false)} />}
    </>
  );
}
function ConfirmRemoval({
  kind,
  id,
  close,
}: {
  kind: "thread" | "knowledge";
  id: string;
  close: () => void;
}) {
  const { t, n } = useLocale();
  const { afterRemoval, refresh } = useWorkspace();
  const [exclude, select] = useState(true);
  const preview = useData<Impact>("/removal/preview", { kind, id });
  const { run, error, busy, clear } = useAction();
  return (
    <Dialog title={t("removalTitle")} close={close}>
      <Result resource={preview}>
        {(impact) => (
          <>
            <p>{t("removalBody")}</p>
            <small>{t(kind === "knowledge" ? "removalKnowledgeHelp" : "removalThreadHelp")}</small>
            {impact.summary && (
              <blockquote>
                <Text>{impact.summary}</Text>
              </blockquote>
            )}
            <dl className="counts">
              {(
                [
                  ["removalMessages", impact.messages],
                  ["removalEvidence", impact.evidence],
                  ["removalIndex", impact.indexes],
                  ["removalDays", impact.days],
                  ["jobs", impact.jobs],
                  ["knowledge", impact.knowledge],
                  ["removalVersion", impact.versions],
                  ["practiceHistory", impact.reviews],
                  ["removalRelations", impact.relations],
                ] as const
              ).map(([label, number]) => (
                <div key={label}>
                  <dt>{t(label)}</dt>
                  <dd>{n(number)}</dd>
                </div>
              ))}
            </dl>
            {impact.mirrors > 0 && <small>{t("removalMirrors", { n: impact.mirrors })}</small>}
            {impact.disabled_mirrors > 0 && (
              <p className="notice warn">{t("removalHidden", { n: impact.disabled_mirrors })}</p>
            )}
            {impact.separations > 0 && <small>{t("removeSplits", { n: impact.separations })}</small>}
            {impact.detached_separations > 0 && (
              <small>{t("detachSplits", { n: impact.detached_separations })}</small>
            )}
            {impact.preserved > 0 && <small>{t("removalPreserved", { n: impact.preserved })}</small>}
            <label className="check">
              <input
                type="checkbox"
                disabled={busy}
                checked={exclude}
                aria-describedby={exclude ? "prevent-mirrors" : undefined}
                onChange={(event) => select(event.target.checked)}
              />
              {t("removalExclude")}
            </label>
            {exclude && (
              <small id="prevent-mirrors">
                {t(kind === "thread" ? "preventMirrors" : "preventKnowledge")}
              </small>
            )}
            <small>{t("removalHelp")}</small>
            {error?.status === 409 ? (
              <Alert
                retry={() => {
                  clear();
                  preview.refresh();
                }}
              >
                {t("removalChanged")}
              </Alert>
            ) : (
              <Alert error={error} />
            )}
            <div className="buttons end">
              <button type="button" data-initial className="secondary" onClick={close}>
                {t("cancel")}
              </button>
              <button
                type="button"
                className="danger"
                disabled={busy || preview.loading || error?.status === 409}
                onClick={() => {
                  void run(
                    async () => {
                      const removed = await api<{ receipts: ExclusionReceipt[] }>("/removal", {
                        kind,
                        id,
                        token: impact.token,
                        exclude,
                      });
                      // Reconcile other views even if the confirmation was dismissed in flight.
                      refresh(removed.receipts?.length ? undefined : "deleted");
                      return removed;
                    },
                    (result) => {
                      close();
                      afterRemoval(kind, result.receipts ?? []);
                    },
                  );
                }}
              >
                {t(exclude ? "removalSubmit" : "removalOnly")}
              </button>
            </div>
          </>
        )}
      </Result>
    </Dialog>
  );
}
