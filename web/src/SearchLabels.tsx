import { useLocale } from "./i18n";
import type { SearchRow } from "./searchRows";

export function EntryLabel({
  entry,
  position,
  match,
  detail,
}: {
  entry: SearchRow;
  position?: number;
  match?: boolean;
  detail?: string;
}) {
  const { t, fmt, recordSource } = useLocale();
  const parts = [
    position && t(match ? "matchPosition" : "listPosition", { n: position }),
    entry.source && recordSource(entry.source),
    entry.scope_label,
    position && "question" in entry && t("firstContact") + " · " + fmt(entry.first_at, "day"),
    detail,
  ].filter((value): value is string => Boolean(value));
  if (!parts.length) return null;
  return (
    <small>
      {parts.map((value, index) => (
        <span key={index}>
          {index > 0 && " · "}
          <bdi dir="auto">{value}</bdi>
        </span>
      ))}
    </small>
  );
}

export function SearchDraft({ input, applied }: { input: string; applied?: string }) {
  const { t } = useLocale();
  const current = applied || "";
  if (input.trim() === current) return null;
  return (
    <small role="status">{current ? t("showingPrevious", { query: current }) : t("searchNotApplied")}</small>
  );
}
