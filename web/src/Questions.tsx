import {
  ArrowUpRight,
  CalendarDays,
  ChevronDown,
  PenLine,
  RotateCcw,
  SlidersHorizontal,
  Split,
  Workflow,
} from "lucide-react";
import { useId, useState, type FormEvent } from "react";
import { api, segment, useAction, useData } from "./api";
import { useWorkspace } from "./context";
import { dayOf, useLocale } from "./i18n";
import { noHistoryReader } from "./models";
import type { Evidence, List, QuestionDetail, Source } from "./models";
import { type EntryEdit, useEntryEdit, useEntryCheck } from "./EntryEditor";
import { ModelPreview } from "./ModelPreview";
import { CategoryField, type Categories } from "./Category";
import { Removal } from "./Removal";
import { SearchDraft } from "./SearchLabels";
import { questionPage, repeatedRows, type QuestionRow } from "./searchRows";
import { QuestionLink, Repeat } from "./Shared";
import { Alert, Back, Dialog, Empty, Pager, Result, SearchInput, Text } from "./ui";

const sources: Source[] = ["chat", "work", "codex", "side", "snapshot"];
const pageSize = 25;
export function Questions() {
  const { route } = useWorkspace();
  return <BrowseQuestions key={JSON.stringify([route.query, route.day, route.domain])} />;
}
function BrowseQuestions() {
  const { t, matches } = useLocale();
  const { route, go, today, epoch } = useWorkspace();
  const [day, pick] = useState(route.day ?? "");
  const [source, setSource] = useState("");
  const [domain, setDomain] = useState(route.domain ?? "");
  const [input, write] = useState(route.query ?? "");
  const [query, search] = useState(input);
  const [offset, move] = useState(0);
  const [advanced, expand] = useState(false);
  const [custom, open] = useState(false);
  const categories = useData<Categories>(advanced ? "/categories" : null, undefined, epoch);
  const filtered = Boolean(query || day || domain || source);
  const list = useData<List<QuestionRow>>(
    "/questions",
    {
      day: day || undefined,
      source: source || undefined,
      domain: domain || undefined,
      query: query || undefined,
      offset,
      limit: pageSize,
    },
    epoch,
    undefined,
    questionPage,
  );
  const positions = repeatedRows(list.data?.items, offset);
  const select = (id?: string) => go({ ...route, id });
  const [pinned, pin] = useState<string>();
  const active = route.id ?? pinned ?? list.data?.items[0]?.id;
  function change() {
    move(0);
    if (route.id) select();
  }
  function date(next: string) {
    pick(next);
    change();
  }
  function reset() {
    pick("");
    setSource("");
    setDomain("");
    write("");
    search("");
    open(false);
    expand(false);
    change();
  }
  return (
    <div className={"explorer" + (route.id ? " selected" : "")}>
      <div className="filters">
        <div className="filter-head">
          <SearchInput
            value={input}
            set={write}
            send={() => {
              search(input.trim());
              change();
            }}
          />
          <button
            type="button"
            className="secondary"
            aria-expanded={advanced}
            onClick={() => expand(!advanced)}
          >
            <SlidersHorizontal aria-hidden="true" size={16} />
            {t("filter")}
          </button>
        </div>
        <SearchDraft input={input} applied={query} />
        {advanced && (
          <div className="two">
            <label>
              {t("source")}
              <select
                value={source}
                onChange={(e) => {
                  setSource(e.target.value);
                  change();
                }}
              >
                <option value="">{t("allSources")}</option>
                {sources.map((key) => (
                  <option key={key} value={key}>
                    {t(key)}
                  </option>
                ))}
              </select>
            </label>
            <form
              className="filter-head"
              onSubmit={(e) => {
                e.preventDefault();
                setDomain(String(new FormData(e.currentTarget).get("domain")).trim());
                change();
              }}
            >
              <CategoryField
                key={domain}
                name="domain"
                kind="domain"
                initial={domain}
                choices={categories.data?.domains}
              />
              <button type="submit" className="text">
                {t("applyFilters")}
              </button>
            </form>
          </div>
        )}
        {noHistoryReader(source) && <small role="status">{t("historyFilter")}</small>}
        <div className="buttons tight">
          <div className="segments">
            {(
              [
                ["allDays", ""],
                ["yesterday", today.data?.yesterday],
                ["today", today.data?.day],
              ] as const
            ).map(([key, value]) => (
              <button
                key={key}
                type="button"
                aria-pressed={!custom && day === value}
                disabled={value === undefined}
                onClick={() => {
                  date(value ?? "");
                  open(false);
                }}
              >
                {t(key)}
              </button>
            ))}
          </div>
          <button type="button" className="quiet" aria-expanded={custom} onClick={() => open(!custom)}>
            <CalendarDays aria-hidden="true" size={16} />
            {day && day !== today.data?.day && day !== today.data?.yesterday ? day : t("dayFilter")}
            <ChevronDown aria-hidden="true" size={13} />
          </button>
          {filtered && (
            <button type="button" className="text" onClick={reset}>
              {t("reset")}
            </button>
          )}
        </div>
        {custom && (
          <label>
            {t("dayFilter")} · {t("beijing")}
            <input
              className="date-input"
              type="date"
              max={today.data?.day}
              value={day}
              onChange={(e) => date(e.target.value)}
            />
          </label>
        )}
      </div>
      <div className="browse">
        <section className="result-list">
          <Result resource={list}>
            {(items) => (
              <>
                <h2 className="section-label">
                  {t("allMessages")} · {matches(items)}
                </h2>
                {items.limited && <small>{t("narrowSearch")}</small>}
                {items.items.length ? (
                  items.items.map((q) => (
                    <QuestionLink
                      key={q.id}
                      question={q}
                      position={positions.get(q.id)}
                      selected={active === q.id}
                      onChoose={() => select(q.id)}
                    />
                  ))
                ) : (
                  <Empty title={t(filtered ? "noResults" : "empty")}>
                    <p>{t(filtered ? "noResultsHint" : "emptyQuestionsHelp")}</p>
                    <button
                      type="button"
                      className="text"
                      onClick={filtered ? reset : () => go({ page: "settings" })}
                    >
                      {t(filtered ? "reset" : "seeSettings")}
                    </button>
                  </Empty>
                )}
                <Pager
                  offset={offset}
                  limit={pageSize}
                  total={items.total}
                  change={(value) => {
                    move(value);
                    select();
                  }}
                />
              </>
            )}
          </Result>
        </section>
        {!!active && (
          <div className="reader">
            <Back onClick={() => select()} />
            <QuestionView
              id={active}
              key={active}
              position={positions.get(active)}
              pin={route.id ? undefined : pin}
            />
          </div>
        )}
      </div>
    </div>
  );
}
export function EvidenceList({ items }: { items: Evidence[] }) {
  const { t, recordTime, recordSource, label, n } = useLocale();
  return (
    <div className="evidence">
      {items.map((item, index) => (
        <blockquote key={[item.id, item.start, index].join("-")}>
          <div className="row wrap meta">
            <b>{label(item.role)}</b>
            <span>
              {recordSource(item.source)} · {recordTime(item.sent_at, item.precision, "exact", item.day)}
            </span>
            {!item.complete && <span className="chip warn">{label("incomplete")}</span>}
          </div>
          <Text>{item.text}</Text>
          <details>
            <summary>{t("origins")}</summary>
            <small>
              {t("conversation")} · <code>{item.thread_id}</code>
            </small>
            <small>
              {t("messageId")} · <code>{item.message_id}</code>
            </small>
            {item.branch && (
              <small>
                {t("branch")} · <code>{item.branch}</code>
              </small>
            )}
            {item.revision != null && (
              <small>
                {t("revision")} · {n(item.revision)}
              </small>
            )}
            {item.end > item.start && (
              <small>
                {t("evidenceRange")} · {n(item.start)} – {n(item.end)}
              </small>
            )}
          </details>
        </blockquote>
      ))}
    </div>
  );
}
function OtherReplies({ items }: { items: Evidence[] }) {
  const { t, n } = useLocale();
  const help = useId();
  const [expanded, show] = useState(false);
  return (
    <section>
      <small id={help}>{t("otherRepliesHelp")}</small>
      <details onToggle={(event) => show(event.currentTarget.open)}>
        <summary aria-describedby={help}>{t("otherReplies", { n: n(items.length) })}</summary>
        {expanded && <EvidenceList items={items} />}
      </details>
    </section>
  );
}
function canRematch(item: QuestionDetail) {
  return (
    item.kind === "question" &&
    item.complete &&
    item.sent_at != null &&
    ["message", "turn"].includes(item.precision)
  );
}
type ChangeMode = "kind" | "parts";
function QuestionView({ id, pin, position }: { id: string; pin?: (id?: string) => void; position?: number }) {
  const { epoch, go, refresh } = useWorkspace();
  const { t, fmt, recordTime, recordSource, label, category } = useLocale();
  const [preview, openPreview] = useState(false);
  const { run, error, busy } = useAction();
  const url = "/questions/" + segment(id);
  const data = useData<QuestionDetail>(url, undefined, epoch);
  const { editor, edit } = useEntryEdit<QuestionDetail, ChangeMode>(data, pin);
  return (
    <>
      <Result resource={data}>
        {(item) => (
          <article className="article">
            <header>
              <div className="row wrap meta">
                {position && <span>{t("listPosition", { n: position })}</span>}
                <span className="chip">{recordSource(item.source)}</span>
                <span>{label(item.kind)}</span>
                {item.domain && <span>{category(item.domain, item.manual_domain)}</span>}
                {item.scene &&
                  category(item.scene, item.manual_scene) !== category(item.domain, item.manual_domain) && (
                    <span>{category(item.scene, item.manual_scene)}</span>
                  )}
              </div>
              <h2 dir="auto">{item.title || t("myQuestion")}</h2>
              {noHistoryReader(item.source) && <small>{t("historyFilter")}</small>}
              <small>
                {recordTime(item.sent_at, item.precision, "exact", item.day)}
                {item.sent_at != null &&
                  item.day !== null &&
                  item.precision === "message" &&
                  " · " + label(item.precision)}
                {item.archived && " · " + label("archived")}
              </small>
            </header>
            <Text>{item.text}</Text>
            <div className="buttons">
              <button
                type="button"
                className="text"
                aria-haspopup="dialog"
                onClick={() => edit({ item, mode: "kind" })}
              >
                <PenLine aria-hidden="true" size={16} />
                {t("classify")}
              </button>
              <button
                type="button"
                className="text"
                aria-haspopup="dialog"
                onClick={() => edit({ item, mode: "parts" })}
              >
                <Split aria-hidden="true" size={16} />
                {t("splitQuestions")}
              </button>
            </div>
            <section>
              <div className="row wrap meta">
                <b>{t("processStatus")}</b>
                <span>{label(item.status)}</span>
                {item.pending_update && <span className="chip warn">{t("sourceUpdating")}</span>}
                {!item.complete && <span className="chip warn">{label("incomplete")}</span>}
              </div>
              {!!item.parts.length && <h3>{t("relatedKnowledge")}</h3>}
              {item.parts.map((part) =>
                part.knowledge_id ? (
                  <button
                    type="button"
                    key={part.id}
                    className="list-link"
                    onClick={() => go({ page: "knowledge", id: part.knowledge_id! })}
                  >
                    <span className="stack tight">
                      <span dir="auto">{part.question}</span>
                      {part.pending_update && <small>{t("sourceUpdating")}</small>}
                      {item.parts.some(
                        (other) =>
                          other.id !== part.id && other.knowledge_id && other.question === part.question,
                      ) && (
                        <small>
                          {t("scope")} ·{" "}
                          <bdi>
                            {part.scope && part.scope !== "unspecified" ? part.scope : t("unspecified")}
                          </bdi>
                        </small>
                      )}
                    </span>
                    <ArrowUpRight aria-hidden="true" size={17} />
                  </button>
                ) : (
                  <p className="subtext" key={part.id} dir="auto">
                    {part.question}
                  </p>
                ),
              )}
              {!item.parts.length && <p className="subtext">{t("noAssociation")}</p>}
            </section>
            <section aria-busy={data.loading}>
              <h3>{t(item.other_answers ? "versionReplies" : "retainEvidence")}</h3>
              {item.answers.length ? (
                <EvidenceList items={item.answers} />
              ) : (
                <p className="muted">{t(item.other_answers ? "noVersionReply" : "answerLater")}</p>
              )}
            </section>
            {!!item.other_answers?.length && (
              <OtherReplies
                key={JSON.stringify([item.id, item.revision, item.complete])}
                items={item.other_answers}
              />
            )}
            {(!!item.matches.length || canRematch(item)) && (
              <section>
                <h3>{t("repeatedQuestions")}</h3>
                {item.matches.map((match) => (
                  <Repeat key={match.id} match={match} />
                ))}
                {canRematch(item) && (
                  <>
                    <button
                      className="text"
                      type="button"
                      disabled={busy}
                      onClick={() =>
                        void run(
                          () => api<QuestionDetail>(url + "/rematch", {}),
                          (result) => refresh(result.matches.length ? "rematched" : "noRematch"),
                        )
                      }
                    >
                      <RotateCcw aria-hidden="true" size={16} />
                      {t("rematch")}
                    </button>
                    <p className="subtext">{t("rematchHelp")}</p>
                  </>
                )}
              </section>
            )}
            <section>
              <details>
                <summary>{t("origins")}</summary>
                <small>{t("locate")}</small>
                <p className="subtext">
                  {t("received")} · {fmt(item.received_at, "exact")}
                  {item.sent_at != null &&
                    item.day != null &&
                    ["message", "turn"].includes(item.precision) &&
                    item.day < dayOf(item.received_at) &&
                    " · " + t("backfill")}
                </p>
                <small>
                  {t("conversation")} · <code>{item.thread_id}</code>
                </small>
                <small>
                  {t("messageId")} · <code>{item.message_id}</code>
                </small>
                {item.branch && (
                  <small>
                    {t("branch")} · <code>{item.branch}</code>
                  </small>
                )}
                {item.turn_id && (
                  <small>
                    {t("turnLabel")} · <code>{item.turn_id}</code>
                  </small>
                )}
                {item.revision != null && (
                  <small>
                    {t("revision")} · {item.revision}
                  </small>
                )}
                {item.origins.map((origin, index) => (
                  <small key={index}>
                    {origin.device_label} · {fmt(origin.seen_at, "exact")}
                  </small>
                ))}
              </details>
              <div className="between wrap">
                <button
                  type="button"
                  className="text"
                  disabled={busy}
                  onClick={() =>
                    void run(
                      () => api(url + "/retry", {}),
                      () => refresh("queued"),
                    )
                  }
                >
                  <RotateCcw aria-hidden="true" size={16} />
                  {t("reprocess")}
                </button>
                <button
                  type="button"
                  className="text"
                  aria-haspopup="dialog"
                  onClick={() => openPreview(true)}
                >
                  <Workflow aria-hidden="true" size={16} />
                  {t("process")}
                </button>
                <Removal id={id} kind="thread" />
              </div>
              <Alert error={error} />
            </section>
            {preview && <ModelPreview id={id} close={() => openPreview(false)} />}
          </article>
        )}
      </Result>
      {editor && <ChangeQuestion {...editor} />}
    </>
  );
}
function ChangeQuestion(props: EntryEdit<QuestionDetail> & { mode: ChangeMode }) {
  const { item, mode, close } = props;
  // Keep the version that was open when editing began, even after a background refresh.
  const revision = item.edit_revision;
  const readOnly = typeof revision !== "string" || !/^[a-f0-9]{64}$/.test(revision);
  const { refresh } = useWorkspace();
  const { t, label } = useLocale();
  const action = useAction();
  const { busy, run } = action;
  const { blocked, notice } = useEntryCheck(
    props,
    (next) =>
      next.edit_revision !== revision ||
      next.revision !== item.revision ||
      next.complete !== item.complete ||
      next.text !== item.text ||
      (mode === "kind"
        ? next.kind !== item.kind || next.domain !== item.domain || next.scene !== item.scene
        : next.parts.length !== item.parts.length ||
          next.parts.some(
            (part, i) => part.id !== item.parts[i]?.id || part.question !== item.parts[i]?.question,
          )),
    action,
  );
  const disabled = busy || blocked || readOnly || props.current.loading;
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (disabled) return;
    const fields = Object.fromEntries(new FormData(e.currentTarget));
    const body =
      mode === "parts"
        ? {
            parts: String(fields.parts)
              .split("\n")
              .map((s) => s.trim())
              .filter(Boolean),
          }
        : Object.fromEntries(
            Object.entries(fields).filter(([key, value]) => value !== item[key as keyof QuestionDetail]),
          );
    void run(
      () => api("/questions/" + segment(item.id), { ...body, expected_revision: revision }, "PATCH"),
      () => {
        close();
        refresh("saved");
      },
    );
  }
  return (
    <Dialog title={t(mode === "parts" ? "splitQuestions" : "classify")} close={close}>
      <form className="stack" onSubmit={submit}>
        {readOnly && !blocked && <Alert>{t("questionEditUnavailable")}</Alert>}
        {mode === "kind" ? (
          <>
            <label>
              {t("messageKind")}
              <select name="kind" disabled={readOnly} defaultValue={item.kind}>
                {["question", "request", "context"].map((k) => (
                  <option key={k} value={k}>
                    {label(k)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              {t("domain")}
              <input name="domain" readOnly={readOnly} defaultValue={item.domain} maxLength={64} required />
            </label>
            <label>
              {t("scene")}
              <input name="scene" readOnly={readOnly} defaultValue={item.scene} maxLength={64} required />
            </label>
          </>
        ) : (
          <>
            <label>
              {t("splitHelp")}
              <textarea
                name="parts"
                readOnly={readOnly}
                rows={7}
                required
                defaultValue={[...new Set(item.parts.map((p) => p.question.trim()))].join("\n") || item.text}
              />
            </label>
            <small>{t("splitWarn")}</small>
          </>
        )}
        {notice}
        <div className="buttons end">
          <button type="button" className="secondary" onClick={close}>
            {t("cancel")}
          </button>
          <button type="submit" className="primary" disabled={disabled}>
            {t("save")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
