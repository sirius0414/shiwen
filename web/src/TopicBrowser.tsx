import { BookMarked, ChevronDown, ChevronRight, LibraryBig, Search, X } from "lucide-react";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useData } from "./api";
import { useWorkspace } from "./context";
import { useLocale } from "./i18n";
import { KnowledgeDetail } from "./KnowledgeDetail";
import type { TopicDirectory, Wiki } from "./models";
import { TopicPanel, TopicUndo } from "./TopicPanel";
import { Back, Dialog, Empty, Loading, Pager, Result, SearchInput } from "./ui";

const pageSize = 20;
const singleColumn = window.matchMedia("(max-width: 49rem)");
const narrow = () => singleColumn.matches;
function observeWidth(changed: () => void) {
  singleColumn.addEventListener("change", changed);
  return () => singleColumn.removeEventListener("change", changed);
}

function DirectoryPage({
  page,
  pages,
  select,
}: {
  page: number;
  pages: number;
  select: (page: number) => void;
}) {
  const { t, n } = useLocale();
  const [visible, show] = useState(false);
  return (
    <>
      <button
        type="button"
        className="text"
        aria-haspopup="dialog"
        aria-label={t("directoryJump") + " · " + n(page) + " / " + n(pages)}
        onClick={() => show(true)}
      >
        {n(page)} / {n(pages)}
        <ChevronDown aria-hidden="true" size={14} />
      </button>
      {visible && (
        <Dialog title={t("directoryJump")} close={() => show(false)}>
          <form
            className="stack"
            onSubmit={(event) => {
              event.preventDefault();
              const chosen = Number(new FormData(event.currentTarget).get("page"));
              if (!Number.isInteger(chosen) || chosen < 1 || chosen > pages) return;
              show(false);
              select(chosen);
            }}
          >
            <label>
              {t("directoryPage", { pages })}
              <input
                data-initial
                type="number"
                inputMode="numeric"
                required
                min={1}
                max={pages}
                step={1}
                name="page"
                autoComplete="off"
                defaultValue={page}
                onFocus={(event) => event.currentTarget.select()}
              />
            </label>
            <div className="buttons end">
              <button type="button" className="secondary" onClick={() => show(false)}>
                {t("cancel")}
              </button>
              <button type="submit" className="primary">
                {t("jumpToPage")}
              </button>
            </div>
          </form>
        </Dialog>
      )}
    </>
  );
}

function DirectoryFilter({ query, submit }: { query: string; submit: (value: string) => void }) {
  const { t } = useLocale();
  const [expanded, toggle] = useState(!!query);
  const [value, write] = useState(query);
  const control = useRef<HTMLDivElement>(null);
  useEffect(() => {
    write(query);
    if (query) toggle(true);
  }, [query]);
  function change() {
    if (expanded) {
      toggle(false);
      write("");
      if (query) submit("");
    } else {
      toggle(true);
      requestAnimationFrame(() => control.current?.querySelector("input")?.focus());
    }
  }
  return (
    <div className="directory-filter" ref={control}>
      <button
        type="button"
        className="icon"
        aria-expanded={expanded}
        onClick={change}
        title={t(expanded ? (query ? "resetTopics" : "close") : "filterTopics")}
        aria-label={t(expanded ? (query ? "resetTopics" : "close") : "filterTopics")}
      >
        {expanded ? <X size={16} aria-hidden="true" /> : <Search size={16} aria-hidden="true" />}
      </button>
      {expanded && (
        <SearchInput
          label={t("filterTopics")}
          placeholder={t("topicQuery")}
          value={value}
          set={write}
          send={() => submit(value.trim())}
        />
      )}
    </div>
  );
}

function directoryOf(wiki: Wiki): TopicDirectory {
  return wiki.directory ?? { items: wiki.topics, offset: 0, total: wiki.topics.length, limit: pageSize };
}

type Destination = "heading" | "current" | "article";

export function TopicBrowser() {
  const { t, fmt, n, locale } = useLocale();
  const { go, route, epoch } = useWorkspace();
  const mobile = useSyncExternalStore(observeWidth, narrow);
  const query = route.topicQuery ?? "";
  const showingEntry = !!route.id && !!route.topic;
  const reading = !!route.topic;
  const indexOnly = mobile && !reading;
  const pinned = reading && !mobile && (!!query || route.topicOffset !== undefined);
  const index = { query: query || undefined, offset: route.topicOffset, limit: pageSize };
  // Direct visits resolve the selected topic's page at the server. Separate directory
  // reads preserve the reader and open editors while paging through other titles.
  const wiki = useData<Wiki>(
    mobile && showingEntry ? null : "/wiki",
    reading ? { topic_id: route.topic, limit: pageSize } : { ...index, directory_only: indexOnly },
    epoch,
    locale,
  );
  const filtered = useData<Wiki>(
    pinned ? "/wiki" : null,
    { ...index, topic_id: route.topic, directory_only: true },
    epoch,
    locale,
  );
  // Drop an old article as soon as another directory read reports a scope or content
  // change. A newer full snapshot wins if further edits arrived during this request.
  const [checked, markChecked] = useState<Wiki>();
  const changed = !!(
    filtered.data &&
    !filtered.loading &&
    wiki.data &&
    !wiki.loading &&
    ((filtered.data.topic_available === false && wiki.data.topics.length) ||
      (filtered.data.topic_pending_update != null &&
        filtered.data.topic_pending_update !== wiki.data.topic_pending_update) ||
      (filtered.data.topic_revision && filtered.data.topic_revision !== wiki.data.topic_revision)) &&
    checked !== filtered.data
  );
  useEffect(() => {
    if (!changed) {
      if (checked && checked !== filtered.data) markChecked(undefined);
      return;
    }
    markChecked(filtered.data);
    wiki.invalidate();
  }, [changed, checked, filtered.data, wiki.invalidate]);
  const catalog = pinned ? filtered : wiki;
  const topics = catalog.data ? directoryOf(catalog.data) : undefined;
  const activeId = route.topic ?? wiki.data?.topics[0]?.id;
  const page = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const selected = useRef<HTMLButtonElement>(null);
  const pending = useRef<Destination | undefined>(undefined);
  const previous = useRef(route);
  const origin = useRef<string | undefined>(undefined);
  useEffect(() => {
    const last = previous.current;
    previous.current = route;
    if (route.id) {
      pending.current = undefined;
      return;
    }
    if (route.topic && (route.topic !== last.topic || last.id) && !pending.current)
      pending.current = "article";
    if (!route.topic && last.topic && mobile) {
      origin.current = last.topic;
      pending.current = "current";
    }
  }, [route, mobile]);
  useEffect(() => {
    if (!pending.current) return;
    const article = pending.current === "article";
    if ((article ? wiki : catalog).loading) return;
    const frame = requestAnimationFrame(() => {
      const target =
        pending.current === "article"
          ? (page.current?.querySelector<HTMLElement>(".topic > header h2") ??
            page.current?.querySelector<HTMLElement>(
              mobile ? ".reader .back" : ".reader .notice button, .reader .empty button",
            ))
          : pending.current === "current"
            ? selected.current
            : heading.current;
      pending.current = undefined;
      // A slow response must not steal focus if the reader already began typing again.
      if (document.activeElement !== document.body && document.activeElement?.tagName !== "H1") return;
      const el = target ?? heading.current;
      el?.focus({ preventScroll: true });
      el?.scrollIntoView({ block: "nearest" });
    });
    return () => cancelAnimationFrame(frame);
  }, [route, wiki.loading, catalog.loading, mobile]);

  function browse(offset: number, term = query) {
    pending.current = "heading";
    origin.current = undefined;
    go({ ...route, topicOffset: offset, topicQuery: term || undefined });
  }
  function select(topic: string) {
    pending.current = "article";
    origin.current = topic;
    go({
      page: "knowledge",
      topic,
      topicQuery: query || undefined,
      topicOffset: query ? topics?.offset : undefined,
    });
  }
  function back() {
    if (showingEntry) {
      pending.current = "article";
      go({ ...route, id: undefined, version: undefined, fromReview: undefined });
      return;
    }
    origin.current = route.topic;
    pending.current = "current";
    go({
      page: "knowledge",
      topicQuery: query || undefined,
      topicOffset: route.topicOffset ?? topics?.offset,
    });
  }
  function locate() {
    pending.current = "current";
    go({ page: "knowledge", topic: route.topic, id: route.id, version: route.version });
  }
  const noTopics = !query && topics?.total === 0 && !reading;
  if (noTopics && catalog.data)
    return (
      <Empty icon={<LibraryBig aria-hidden="true" size={36} />} title={t("noWiki")}>
        <p>{t("noWikiHelp")}</p>
        <TopicUndo wiki={catalog.data} />
      </Empty>
    );
  return (
    <div className="browse wiki-browser" ref={page}>
      {(!mobile || !reading) && (
        <section className="result-list topic-index" aria-busy={catalog.loading}>
          <div className="directory-head">
            <h2 className="section-label" tabIndex={-1} ref={heading}>
              {t("topicList")}
              {topics && " · " + n(topics.total)}
            </h2>
            <DirectoryFilter query={query} submit={(value) => browse(0, value)} />
          </div>
          <Result resource={catalog}>
            {(data) => {
              const { items, offset, total, limit } = directoryOf(data);
              return (
                <>
                  <Pager
                    offset={offset}
                    limit={limit}
                    total={total}
                    change={(value) => browse(value)}
                    jump={(current, pages) => (
                      <DirectoryPage
                        page={current}
                        pages={pages}
                        select={(chosen) => browse((chosen - 1) * limit)}
                      />
                    )}
                  />
                  {!items.length && (
                    <p role="status" className="subtext">
                      {t("topicMissing")}
                    </p>
                  )}
                  {route.topic &&
                    !items.some((topic) => topic.id === route.topic) &&
                    wiki.data?.topics.some((topic) => topic.id === route.topic) && (
                      <button type="button" className="text" onClick={locate}>
                        {t("locateTopic")}
                      </button>
                    )}
                  {items.map((topic) => (
                    <button
                      key={topic.id}
                      type="button"
                      className="question-link topic-link"
                      ref={topic.id === (route.topic ?? origin.current) ? selected : undefined}
                      aria-current={!indexOnly && topic.id === activeId ? "true" : undefined}
                      onClick={() => select(topic.id)}
                    >
                      <BookMarked aria-hidden="true" size={20} />
                      <div className="note-copy">
                        <div className="clamp" dir="auto">
                          {topic.title}
                        </div>
                        <small>
                          {fmt(topic.updated_at, "day")}
                          {topic.pending_update && " · " + t("sourceUpdating")}
                        </small>
                      </div>
                      <ChevronRight aria-hidden="true" size={16} />
                    </button>
                  ))}
                  {items.length >= 10 && (
                    <button
                      type="button"
                      className="text"
                      onClick={() => {
                        heading.current?.focus({ preventScroll: true });
                        heading.current?.scrollIntoView({ block: "start" });
                      }}
                    >
                      {t("returnToIndex")}
                    </button>
                  )}
                </>
              );
            }}
          </Result>
        </section>
      )}
      {!indexOnly && (
        <div className="reader">
          {showingEntry ? (
            <button type="button" className="text" onClick={back}>
              ← {t("topicContent")}
            </button>
          ) : (
            <Back onClick={back} />
          )}
          {changed || (showingEntry && !mobile && wiki.loading && !wiki.data) ? (
            <Loading />
          ) : showingEntry && route.id && wiki.data?.topic_available !== false ? (
            <KnowledgeDetail id={route.id} key={route.id} />
          ) : (
            <Result resource={wiki}>
              {(data) => {
                const active = route.topic
                  ? data.topics.find((item) => item.id === route.topic)
                  : data.topics[0];
                if (active)
                  return (
                    <TopicPanel
                      key={active.id}
                      topic={active}
                      wiki={data}
                      all={() => go({ page: "knowledge", topic: active.id, status: "all" })}
                    />
                  );
                if (!route.topic) return null;
                return (
                  <Empty title={t("topicGone")}>
                    <button type="button" className="text" onClick={back}>
                      {t("returnToIndex")}
                    </button>
                  </Empty>
                );
              }}
            </Result>
          )}
        </div>
      )}
    </div>
  );
}
