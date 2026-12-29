import { ArrowRight, ChevronDown } from "lucide-react";
import { useId, useState } from "react";
import { segment, useData } from "./api";
import { useWorkspace } from "./context";
import { useLocale } from "./i18n";
import type { Gap, KnowledgeDetail } from "./models";
import { Alert, Result } from "./ui";

function excerpt(text: string) {
  const chars = Array.from(text);
  return chars.length > 180 ? chars.slice(0, 180).join("") + "…" : text;
}

function Explanation({ id }: { id: string }) {
  const { t } = useLocale();
  const { go } = useWorkspace();
  const item = useData<KnowledgeDetail>("/knowledge/" + segment(id));
  if (item.error && (item.error.status === 403 || item.error.status === 404))
    return <Alert>{t("meaningGone")}</Alert>;
  return (
    <Result resource={item}>
      {(entry) => {
        const current = entry.versions.find((version) => version.id === entry.version_id);
        if (entry.pending_update) return <p role="status">{t("sourceUpdating")}</p>;
        if (
          entry.id !== id ||
          !current ||
          current.historical ||
          !["confirmed", "pending"].includes(entry.status)
        )
          return <p role="status">{t("meaningGone")}</p>;
        const evidence = current.evidence.find(
          (source) =>
            source.role === "assistant" &&
            source.complete &&
            (source.usage === "support" || (source.usage == null && source.text === current.answer)),
        );
        return (
          <>
            <strong dir="auto">{current.question}</strong>
            {evidence ? (
              <>
                <small>{t("meaningQuote")}</small>
                <blockquote dir="auto">{excerpt(evidence.text)}</blockquote>
              </>
            ) : (
              <small>{t("noCitations")}</small>
            )}
            <small>{t("meaningNotice")}</small>
            <button
              type="button"
              className="text"
              aria-label={t("meaningSource") + " · " + current.question}
              onClick={() => go({ page: "knowledge", id, version: current.id })}
            >
              {t("meaningSource")}
              <ArrowRight aria-hidden="true" size={16} />
            </button>
          </>
        );
      }}
    </Result>
  );
}

export function PossibleMeanings({ gap }: { gap: Gap }) {
  const { epoch, today } = useWorkspace();
  const { t, n } = useLocale();
  const [selected, select] = useState<{ id: string; epoch: number }>();
  const prefix = useId();
  const ids = [...new Set(gap.possible_explanations)]
    .filter((id) => id && id !== gap.knowledge_id)
    .slice(0, 2);
  if (!ids.length) return null;
  const warning = prefix + "-notice";
  const masked = today.data?.reviews.some(
    (r) => ids.includes(r.knowledge_id) && !r.grade && !r.stale && !r.revealed_at,
  );
  return (
    <div className="gap-meanings">
      {masked && <small id={warning}>{t("meaningDisclosure")}</small>}
      {ids.map((id, index) => {
        // A fresh library snapshot or another selection invalidates any earlier read.
        const expanded = selected?.epoch === epoch && selected.id === id;
        const panel = prefix + "-entry-" + index;
        const toggle = prefix + "-show-" + index;
        const label = t("possibleMeaning") + (ids.length > 1 ? " " + n(index + 1) : "");
        return (
          <div key={id} className={"gap-meaning" + (expanded ? " expanded" : "")}>
            <button
              type="button"
              id={toggle}
              className="text"
              aria-expanded={expanded}
              aria-controls={panel}
              aria-describedby={masked ? warning : undefined}
              aria-label={label + " · " + gap.title}
              onClick={() => select(expanded ? undefined : { id, epoch })}
            >
              {label}
              <ChevronDown aria-hidden="true" size={15} />
            </button>
            <div hidden={!expanded} id={panel} role="region" aria-live="polite" aria-labelledby={toggle}>
              {expanded && <Explanation id={id} />}
            </div>
          </div>
        );
      })}
    </div>
  );
}
