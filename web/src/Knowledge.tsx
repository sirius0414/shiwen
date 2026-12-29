import { ChevronRight, SlidersHorizontal } from "lucide-react";
import { useState } from "react";
import { useData } from "./api";
import { CategoryField, type Categories } from "./Category";
import { useWorkspace } from "./context";
import { useLocale } from "./i18n";
import { KnowledgeDetail } from "./KnowledgeDetail";
import type { FactStatus, List } from "./models";
import { EntryLabel, SearchDraft } from "./SearchLabels";
import { knowledgePage, repeatedRows, type KnowledgeRow } from "./searchRows";
import { SearchCue } from "./Shared";
import { TopicBrowser } from "./TopicBrowser";
import { Back, Empty, Pager, Result, SearchInput } from "./ui";

const statuses: FactStatus[] = [
  "pending",
  "confirmed",
  "conflict",
  "stale",
  "invalid",
  "updated",
  "missing",
  "review",
];
const pageSize = 20;

function EntryBrowser() {
  const { route, go, epoch } = useWorkspace();
  const { t, label, matches, category } = useLocale();
  const [offset, set] = useState(0);
  const [filters, show] = useState(!!route.status && route.status !== "all");
  const categories = useData<Categories>(filters ? "/categories" : null, undefined, epoch);
  const current = route.status ?? "";
  const list = useData<List<KnowledgeRow>>(
    "/knowledge",
    {
      query: route.query || undefined,
      topic_id: route.topic || undefined,
      status: current && current !== "all" ? current : undefined,
      domain: route.domain || undefined,
      offset,
      limit: pageSize,
    },
    epoch,
    undefined,
    knowledgePage,
  );
  const [pinned, pin] = useState<string>();
  const active = route.id || pinned || list.data?.items[0]?.id;
  const positions = repeatedRows(list.data?.items, offset);
  const filtered = !!route.query || !!route.domain || !!route.topic || current !== "all";
  const select = (id?: string) =>
    go({ ...route, id, version: undefined, fromReview: undefined, status: route.status ?? "all" });
  return (
    <>
      <div className="filters side-filters">
        <div className="buttons">
          <button type="button" className="text" aria-expanded={filters} onClick={() => show(!filters)}>
            <SlidersHorizontal aria-hidden="true" size={16} />
            {t("filter")}
          </button>
          {filtered && (
            <button type="button" className="quiet" onClick={() => go({ page: "knowledge", status: "all" })}>
              {t("reset")}
            </button>
          )}
        </div>
        {filters && (
          <form
            className="filter-head"
            onSubmit={(event) => {
              event.preventDefault();
              const data = new FormData(event.currentTarget);
              go({
                ...route,
                status: String(data.get("status")),
                domain: String(data.get("domain") ?? "").trim(),
                id: undefined,
              });
            }}
          >
            <label>
              {t("filterStatus")}
              <select name="status" defaultValue={route.status || "all"}>
                <option value="all">{t("allStatus")}</option>
                {statuses.map((status) => (
                  <option key={status} value={status}>
                    {label(status)}
                  </option>
                ))}
              </select>
            </label>
            <CategoryField
              name="domain"
              kind="domain"
              choices={categories.data?.domains}
              initial={route.domain}
            />
            <button type="submit" className="secondary">
              {t("applyFilters")}
            </button>
          </form>
        )}
      </div>
      <div className="browse">
        <section className="result-list">
          <Result resource={list}>
            {(entries) => (
              <>
                <h2 className="section-label">
                  {t("knowledge")} · {matches(entries)}
                </h2>
                {entries.limited && <small>{t("narrowSearch")}</small>}
                {entries.items.length ? (
                  entries.items.map((entry) => (
                    <button
                      className="question-link"
                      key={entry.id}
                      type="button"
                      aria-current={active === entry.id ? "true" : undefined}
                      onClick={() => select(entry.id)}
                    >
                      <div className="note-copy">
                        <div className="clamp" dir="auto">
                          {entry.question}
                        </div>
                        <small>
                          {category(entry.domain) || t("unclassified")} ·{" "}
                          {entry.pending_update ? t("sourceUpdating") : label(entry.status)}
                        </small>
                        <EntryLabel entry={entry} position={positions.get(entry.id)} />
                        <SearchCue match={entry.search_match} />
                      </div>
                      <ChevronRight aria-hidden="true" size={16} />
                    </button>
                  ))
                ) : (
                  <Empty title={t(filtered ? "noResults" : "empty")}>
                    <p>{t(filtered ? "noResultsHint" : "emptyKnowledgeHelp")}</p>
                  </Empty>
                )}
                <Pager
                  total={entries.total}
                  offset={offset}
                  limit={pageSize}
                  change={(value) => {
                    set(value);
                    select();
                  }}
                />
              </>
            )}
          </Result>
        </section>
        {active && (
          <div className="reader">
            <Back onClick={() => select()} />
            <KnowledgeDetail
              id={active}
              key={active}
              position={positions.get(active)}
              pin={route.id ? undefined : pin}
            />
          </div>
        )}
      </div>
    </>
  );
}
export function KnowledgeBase() {
  const { route } = useWorkspace();
  return <Browse key={JSON.stringify([route.query, route.status, route.domain])} />;
}
function Browse() {
  const { t } = useLocale();
  const { go, route } = useWorkspace();
  const [input, write] = useState(route.query ?? "");
  const wiki = !!(!route.status && !route.query && (!route.id || route.topic));
  return (
    <div className={"explorer" + (route.id || (wiki && route.topic) ? " selected" : "")}>
      <div className="filters wiki-tools">
        <div className="segments">
          <button type="button" aria-pressed={!!wiki} onClick={() => go({ page: "knowledge" })}>
            {t("wiki")}
          </button>
          <button type="button" aria-pressed={!wiki} onClick={() => go({ page: "knowledge", status: "all" })}>
            {t("entries")}
          </button>
        </div>
        <SearchInput
          value={input}
          set={write}
          send={() => go({ page: "knowledge", query: input.trim(), status: "all" })}
        />
        <SearchDraft input={input} applied={route.query} />
      </div>
      {wiki ? <TopicBrowser /> : <EntryBrowser />}
    </div>
  );
}
