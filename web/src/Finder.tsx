import { ArrowUpRight, BookOpen, History } from "lucide-react";
import { useState } from "react";
import { useData } from "./api";
import { useWorkspace } from "./context";
import { useLocale } from "./i18n";
import type { List } from "./models";
import { EntryLabel } from "./SearchLabels";
import { knowledgePage, questionPage, repeatedRows, type KnowledgeRow, type QuestionRow } from "./searchRows";
import { SearchCue } from "./Shared";
import { SemanticSearch } from "./ModelPanel";
import { Dialog, Empty, Result, SearchInput } from "./ui";
export function Finder({ close }: { close: () => void }) {
  const { t, recordTime, matches, category } = useLocale();
  const { go, epoch } = useWorkspace();
  const [input, write] = useState("");
  const [semantic, enable] = useState(false);
  const [query, submit] = useState("");
  function set(value: string) {
    write(value);
    submit("");
  }
  function switchSearch(value: boolean) {
    if (value === semantic) return;
    submit("");
    enable(value);
  }
  const body = { query, limit: 5 };
  const knowledge = useData<List<KnowledgeRow>>(
    query ? "/knowledge" : null,
    body,
    epoch,
    undefined,
    knowledgePage,
  );
  const questions = useData<List<QuestionRow>>(
    query ? "/questions" : null,
    body,
    epoch,
    undefined,
    questionPage,
  );
  const messagePositions = repeatedRows(questions.data?.items);
  const positions = repeatedRows(knowledge.data?.items);
  return (
    <Dialog title={t("searchLibrary")} close={close} large>
      <div className="segments">
        <button type="button" aria-pressed={!semantic} onClick={() => switchSearch(false)}>
          {t("keyword")}
        </button>
        <button type="button" aria-pressed={semantic} onClick={() => switchSearch(true)}>
          {t("semantic")}
        </button>
      </div>
      {semantic ? (
        <SemanticSearch input={input} set={set} />
      ) : (
        <>
          <SearchInput initial value={input} set={set} send={() => submit(input.trim())} />
          {!query ? (
            <p className="muted">{t("keywordHelp")}</p>
          ) : (
            <Result resource={knowledge}>
              {(k) => (
                <Result resource={questions}>
                  {(q) =>
                    !k.total && !q.total ? (
                      <Empty title={t("noResults")}>
                        <p>{t("noResultsHint")}</p>
                      </Empty>
                    ) : (
                      <>
                        {(k.limited || q.limited) && <small>{t("narrowSearch")}</small>}
                        {k.total > 0 && (
                          <section className="found">
                            <div className="between">
                              <h3 className="row">
                                <BookOpen aria-hidden="true" size={17} />
                                {t("knowledge")} · {matches(k)}
                              </h3>
                              <button
                                type="button"
                                className="text"
                                onClick={() => go({ page: "knowledge", query })}
                              >
                                {t("seeAll")}
                                <ArrowUpRight aria-hidden="true" size={16} />
                              </button>
                            </div>
                            {k.items.map((item) => (
                              <button
                                key={item.id}
                                type="button"
                                className="list-link"
                                onClick={() => go({ page: "knowledge", query, id: item.id })}
                              >
                                <span className="search-result">
                                  <span className="clamp" dir="auto">
                                    {item.question}
                                  </span>
                                  {item.pending_update && <small>{t("sourceUpdating")}</small>}
                                  <EntryLabel entry={item} position={positions.get(item.id)} match />
                                  <SearchCue match={item.search_match} />
                                </span>
                                <small>{category(item.domain)}</small>
                              </button>
                            ))}
                          </section>
                        )}
                        {q.total > 0 && (
                          <section className="found">
                            <div className="between">
                              <h3 className="row">
                                <History aria-hidden="true" size={17} />
                                {t("questions")} · {matches(q)}
                              </h3>
                              <button
                                type="button"
                                className="text"
                                onClick={() => go({ page: "questions", query })}
                              >
                                {t("seeAll")}
                                <ArrowUpRight aria-hidden="true" size={16} />
                              </button>
                            </div>
                            {q.items.map((item) => (
                              <button
                                key={item.id}
                                type="button"
                                className="list-link"
                                onClick={() => go({ page: "questions", query, id: item.id })}
                              >
                                <span className="search-result">
                                  <span className="clamp" dir="auto">
                                    {item.text}
                                  </span>
                                  <EntryLabel entry={item} position={messagePositions.get(item.id)} match />
                                  {item.pending_update && <small>{t("sourceUpdating")}</small>}
                                  <SearchCue match={item.search_match} />
                                </span>
                                <small>
                                  {recordTime(item.sent_at, item.precision, "timestamp", item.day)}
                                </small>
                              </button>
                            ))}
                          </section>
                        )}
                      </>
                    )
                  }
                </Result>
              )}
            </Result>
          )}
        </>
      )}
    </Dialog>
  );
}
