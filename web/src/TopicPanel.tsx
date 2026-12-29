import { ArrowRight, BookMarked, Check, FolderPen, Undo2 } from "lucide-react";
import { useId, useState } from "react";
import { api, segment, useAction, useData } from "./api";
import { useWorkspace } from "./context";
import { useLocale, type Key } from "./i18n";
import { LinkRow } from "./KnowledgeDetail";
import type { Knowledge, List, Topic, TopicDirectory, TopicReference, Wiki, WikiEntry } from "./models";
import { ReviewAction } from "./Practice";
import { SuggestedGap } from "./Shared";
import { Alert, Dialog, Pager, Result, SearchInput, Text } from "./ui";
import "./styles/topic.css";

const actions = ["rename", "create", "include", "exclude", "move", "merge", "split", "confirm"] as const;
type Action = (typeof actions)[number];
const hints: Partial<Record<Action, Key>> = {
  create: "topicCreateHelp",
  include: "topicIncludeHelp",
  exclude: "topicExcludeHelp",
  split: "topicSplitHelp",
  merge: "topicMergeHelp",
  confirm: "topicConfirmHelp",
};
const limit = 12;
function Picker({
  topic,
  include,
  chosen,
  toggle,
}: {
  topic: Topic;
  include: boolean;
  chosen: Set<string>;
  toggle: (key: string) => void;
}) {
  const { t } = useLocale();
  const { epoch } = useWorkspace();
  const [text, write] = useState("");
  const [query, search] = useState("");
  const [offset, show] = useState(0);
  const existing = new Set(topic.knowledge_ids);
  const list = useData<List<Knowledge>>(
    "/knowledge",
    {
      scope_id: topic.scope_id,
      topic_id: include ? undefined : topic.id,
      query,
      limit,
      offset,
    },
    epoch,
  );
  return (
    <div className="stack">
      <SearchInput
        value={text}
        set={write}
        send={() => {
          show(0);
          search(text.trim());
        }}
      />
      <Result resource={list}>
        {(data) => {
          const items = data.items.filter(
            (item) => !["invalid", "updated"].includes(item.status) && (!include || !existing.has(item.id)),
          );
          return (
            <fieldset className="topic-picker">
              <legend>{t("topicEntryPicker")}</legend>
              {items.map((item) => (
                <label className="check" key={item.id}>
                  <input
                    type="checkbox"
                    checked={chosen.has(item.id)}
                    onChange={() => toggle(item.id)}
                    disabled={chosen.size >= 500 && !chosen.has(item.id)}
                  />
                  <span dir="auto">
                    {item.question}
                    {item.pending_update && " · " + t("sourceUpdating")}
                  </span>
                </label>
              ))}
              {!items.length && <p className="subtext">{t("topicNoChoices")}</p>}
              <Pager offset={offset} limit={limit} total={data.total} change={show} />
            </fieldset>
          );
        }}
      </Result>
      <small aria-live="polite">{t("topicSelected", { n: chosen.size })}</small>
    </div>
  );
}

function Destination({
  topic,
  target,
  assign,
}: {
  topic: Topic;
  target: string;
  assign: (id: string) => void;
}) {
  const { t, locale } = useLocale();
  const { epoch } = useWorkspace();
  const [text, write] = useState("");
  const [query, search] = useState("");
  const [offset, show] = useState(0);
  const directory = useData<TopicDirectory>(
    "/wiki/directory",
    {
      scope_id: topic.scope_id,
      exclude_id: topic.id,
      query,
      offset,
      limit,
    },
    epoch,
    locale,
  );
  function move(value: number) {
    show(value);
    assign("");
  }
  return (
    <div className="stack">
      <SearchInput
        value={text}
        set={write}
        label={t("topicFindTarget")}
        placeholder={t("topicFindTarget")}
        send={() => {
          move(0);
          search(text.trim());
        }}
      />
      <Result resource={directory}>
        {(page) => (
          <>
            {page.items.length ? (
              <label>
                {t("topicDestination")}
                <select value={target} required onChange={(event) => assign(event.currentTarget.value)}>
                  <option value="">{t("chooseOne")}</option>
                  {page.items.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.title}
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              <p className="subtext">{t(query ? "topicNoTargetMatch" : "topicNoTargets")}</p>
            )}
            <Pager offset={page.offset} limit={page.limit} total={page.total} change={move} />
          </>
        )}
      </Result>
    </div>
  );
}

function TopicEditor({ topic, wiki, close }: { topic: Topic; wiki: Wiki; close: () => void }) {
  const { t } = useLocale();
  const { refresh, go } = useWorkspace();
  const { busy, error, run, clear } = useAction();
  const [kind, choose] = useState<Action>("rename");
  const [revision] = useState(topic.revision);
  const [title, name] = useState(topic.title);
  const [target, assign] = useState("");
  const [chosen, select] = useState(new Set<string>());
  const others = wiki.topics.filter((other) => other.scope_id === topic.scope_id && other.id !== topic.id);
  const needsName = ["create", "rename", "split"].includes(kind);
  const needsTarget = kind === "move" || kind === "merge";
  const needsItems = ["create", "split", "include", "exclude", "move"].includes(kind);
  const disabled =
    busy ||
    revision !== topic.revision ||
    (needsName && (!title.trim() || title.trim() === topic.title)) ||
    (needsTarget && !target) ||
    (needsItems && !chosen.size) ||
    (kind === "split" && chosen.size >= topic.knowledge_ids.length);
  function submit() {
    if (disabled) return;
    const data = {
      scope_id: topic.scope_id,
      revision,
      kind,
      topic_id: kind === "create" ? undefined : topic.id,
      target_id: needsTarget ? target : undefined,
      knowledge_ids: needsItems ? [...chosen] : undefined,
      title: needsName ? title.trim() : undefined,
    };
    void run(
      () => api<{ topic_id: string | null }>("/wiki/changes", data),
      (result) => {
        close();
        refresh("saved");
        go({ page: "knowledge", topic: result.topic_id ?? undefined });
      },
    );
  }
  const hint = hints[kind];
  return (
    <Dialog title={t("topicActions")} close={close}>
      <div className="stack">
        <label>
          {t("topicAction")}
          <select
            data-initial
            value={kind}
            onChange={(event) => {
              const next = event.currentTarget.value as Action;
              choose(next);
              name(next === "rename" ? topic.title : "");
              assign("");
              select(new Set());
              clear();
            }}
          >
            {actions.map((action) => (
              <option
                value={action}
                key={action}
                disabled={
                  (!wiki.directory && !others.length && (action === "move" || action === "merge")) ||
                  (action === "split" && topic.knowledge_ids.length < 2) ||
                  (action === "confirm" && topic.confirmed)
                }
              >
                {t(("topic_" + action) as Key)}
              </option>
            ))}
          </select>
        </label>
        {hint && <p className="subtext">{t(hint)}</p>}
        {needsName && (
          <label>
            {t("topicName")}
            <input
              dir="auto"
              maxLength={96}
              value={title}
              onChange={(event) => name(event.currentTarget.value)}
              required
            />
          </label>
        )}
        {needsTarget &&
          (wiki.directory ? (
            <Destination key={kind} topic={topic} target={target} assign={assign} />
          ) : (
            <label>
              {t("topicDestination")}
              <select value={target} required onChange={(event) => assign(event.currentTarget.value)}>
                <option value="">{t("chooseOne")}</option>
                {others.map((other) => (
                  <option key={other.id} value={other.id}>
                    {other.title}
                  </option>
                ))}
              </select>
            </label>
          ))}
        {needsItems && (
          <Picker
            key={kind}
            topic={topic}
            include={kind === "include"}
            chosen={chosen}
            toggle={(key) => {
              const next = new Set(chosen);
              if (next.has(key)) next.delete(key);
              else next.add(key);
              select(next);
            }}
          />
        )}
        {(needsItems || needsTarget) && <p className="subtext">{t("topicShared")}</p>}
        {revision !== topic.revision ? (
          <Alert>{t("topic_changed")}</Alert>
        ) : (
          <Alert
            error={error}
            retry={
              error?.status === 409
                ? () => {
                    close();
                    refresh();
                  }
                : undefined
            }
          />
        )}
        <div className="buttons end">
          <button type="button" className="secondary" onClick={close}>
            {t("cancel")}
          </button>
          <button type="button" className="primary" onClick={submit} disabled={disabled}>
            {t("save")}
          </button>
        </div>
      </div>
    </Dialog>
  );
}

type Undo = NonNullable<Wiki["undo"]>[number];
function UndoButton({ item }: { item: Undo }) {
  const { t, fmt } = useLocale();
  const { refresh, go } = useWorkspace();
  const [revision, open] = useState<string>();
  const { busy, error, run, clear } = useAction();
  const changed = revision !== item.revision || error?.status === 409 || error?.status === 404;
  const close = () => {
    open(undefined);
    clear();
  };
  return (
    <>
      <button type="button" className="quiet" aria-haspopup="dialog" onClick={() => open(item.revision)}>
        <Undo2 size={16} />
        {t("topicUndo")}
      </button>
      {revision && (
        <Dialog title={t("topicUndo")} close={close}>
          <p className="subtext">
            {t(("topicHistory_" + item.kind) as Key)} · {fmt(item.at, "exact")}
          </p>
          {changed ? (
            <Alert>{t("topic_changed")}</Alert>
          ) : (
            <>
              <p>{t("topicUndoHelp")}</p>
              <Alert error={error} />
            </>
          )}
          <div className="buttons end">
            <button type="button" className="secondary" data-initial onClick={close}>
              {t("cancel")}
            </button>
            <button
              type="button"
              className="primary"
              disabled={busy}
              onClick={() => {
                if (changed) {
                  close();
                  refresh();
                  return;
                }
                void run(
                  () =>
                    api("/wiki/changes/" + segment(item.id) + "/undo", {
                      scope_id: item.scope_id,
                      revision,
                    }),
                  () => {
                    close();
                    refresh("saved");
                    go({ page: "knowledge" });
                  },
                );
              }}
            >
              {t(changed ? "refresh" : "topicUndo")}
            </button>
          </div>
        </Dialog>
      )}
    </>
  );
}

export function TopicUndo({ wiki, scope }: { wiki: Wiki; scope?: string }) {
  return (
    <>
      {wiki.undo
        ?.filter(
          (change) =>
            !scope ||
            change.scope_id === scope ||
            !wiki.topics.some((page) => page.scope_id === change.scope_id),
        )
        .map((change) => (
          <UndoButton key={change.id} item={change} />
        ))}
    </>
  );
}

function TopicPractice({ topic }: { topic: Topic }) {
  const { t } = useLocale();
  const [selected, choose] = useState("");
  const eligible = new Set(topic.practice_ids);
  const items = topic.entries.filter((entry) => eligible.has(entry.id) && !entry.pending_update);
  const first = items.at(0);
  if (!first) return null;
  const active = items.find((entry) => entry.id === selected) ?? first;
  return (
    <details className="topic-practice">
      <summary>{t("topicPractice")}</summary>
      <p className="subtext">{t("topicPracticeHelp")}</p>
      <div className="topic-practice-controls">
        <label>
          {t("topicPracticeChoice")}
          <select value={active.id} onChange={(event) => choose(event.currentTarget.value)}>
            {items.map((entry) => (
              <option key={entry.id} value={entry.id}>
                {entry.question}
              </option>
            ))}
          </select>
        </label>
        <ReviewAction key={active.id} id={active.id} version={active.version_id} />
      </div>
    </details>
  );
}

type Visit = (id: string, version?: string) => void;

const fieldNames: Record<string, Key> = {
  question: "question",
  answer: "answer",
  scope: "scope",
  reason: "reasoning",
  conditions: "conditions",
  exceptions: "exceptions",
};

function Passage({ entry }: { entry: WikiEntry }) {
  const { t } = useLocale();
  const details = [
    ["scope", entry.scope === "unspecified" ? "" : entry.scope],
    ["exceptions", entry.exceptions],
    ["conditions", entry.conditions],
    [entry.origin === "manual" && !entry.verbatim ? "topicPriorReason" : "reasoning", entry.reason],
  ] as const;
  const seen = new Set<string>();
  const extra = details.flatMap(([label, value]) => {
    const lines = (value ?? "").split("\n").filter((line) => {
      if (!line || entry.answer.includes(line) || seen.has(line)) return false;
      seen.add(line);
      return true;
    });
    return lines.length ? [{ label, text: lines.join("\n") }] : [];
  });
  return (
    <div className="topic-passage">
      <Text>{entry.answer}</Text>
      {!!extra.length && (
        <dl>
          {extra.map(({ label, text }) => (
            <div key={label}>
              <dt>{t(label)}</dt>
              <dd>
                <Text>{text}</Text>
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

function Chapter({
  entry,
  open,
  repeated,
  shared,
  visit,
}: {
  entry: WikiEntry;
  open: boolean;
  repeated: boolean;
  shared?: TopicReference[];
  visit: Visit;
}) {
  const { t, fmt, locale } = useLocale();
  const { go } = useWorkspace();
  const changed = entry.changed_fields
    ?.flatMap((field) =>
      Object.hasOwn(fieldNames, field) && fieldNames[field] ? [t(fieldNames[field])] : [],
    )
    .join(locale === "zh-CN" ? "、" : ", ");
  const answerAvailable =
    !open && !!entry.answer && !entry.pending_update && ["pending", "confirmed"].includes(entry.status);
  const status = entry.status === "pending" ? "topicUnchecked" : (("status_" + entry.status) as Key);
  const byline =
    entry.origin === "manual"
      ? "topicEdited"
      : entry.verbatim
        ? "topicExtract"
        : entry.origin === "model"
          ? "topicRephrased"
          : "topicDerived";
  return (
    <div className="chapter">
      {!repeated && entry.context_question && (
        <small className="topic-prior">
          {t("topicFollowup")} · <bdi>{entry.context_question}</bdi>
        </small>
      )}
      <h4 dir="auto" className={repeated ? "sr-only" : undefined}>
        {entry.question}
      </h4>
      <div className="topic-attribution">
        {answerAvailable && (
          <small>
            {entry.kind === "advice"
              ? t("topicAdvice") + " · "
              : entry.kind === "observation"
                ? t("topicObservation") + " · "
                : ""}
            {t(byline)}
          </small>
        )}
        <small className={entry.status === "conflict" ? "red" : undefined}>
          {t(entry.pending_update ? "sourceUpdating" : status)}
        </small>
      </div>
      {entry.pending_update ? (
        <p className="notice warn">{t("sourceUpdatingReason")}</p>
      ) : answerAvailable ? (
        <Passage entry={entry} />
      ) : (
        <p className="subtext">{t(entry.kind === "temporary" ? "topicTemporary" : "topicIncomplete")}</p>
      )}
      {entry.note && (
        <aside className="topic-note">
          <strong>{t("myNote")}</strong>
          <Text>{entry.note}</Text>
        </aside>
      )}
      {!!shared?.length && (
        <div className="topic-references">
          <small>{t("topicRelated")}</small>
          {shared.map((other) => (
            <button
              key={other.id}
              type="button"
              className="text"
              onClick={() => go({ page: "knowledge", topic: other.id })}
            >
              <span dir="auto">{other.title}</span>
            </button>
          ))}
        </div>
      )}
      {entry.previous_version_id && (
        <div className="topic-revision">
          <small>
            {fmt(entry.updated_at, "day")} ·{" "}
            {changed ? t("topicChangedFields", { fields: changed }) : t("topicHistory_updated")}
          </small>
          <button
            type="button"
            className="text"
            onClick={() => visit(entry.id, entry.previous_version_id ?? undefined)}
          >
            {t("topicPrevious")}
          </button>
        </div>
      )}
      <div className="topic-sources">
        {entry.version_id && entry.source_count > 0 && (
          <button type="button" className="text" onClick={() => visit(entry.id, entry.version_id)}>
            {t(entry.source_count === 1 ? "topicSourceOne" : "topicSourceMany", { n: entry.source_count })}
          </button>
        )}
        <button className="text" type="button" onClick={() => visit(entry.id)}>
          {t("contextLink")}
          <ArrowRight size={16} />
        </button>
      </div>
    </div>
  );
}

function ArticleBody({
  topic,
  shared,
  visit,
}: {
  topic: Topic;
  shared: Map<string, TopicReference[]>;
  visit: Visit;
}) {
  const { t } = useLocale();
  const prefix = useId();
  const sections = topic.sections?.length
    ? topic.sections
    : [{ kind: "other", title: t("topicContent"), knowledge_ids: topic.entries.map((e) => e.id) }];
  const index = new Map(topic.entries.map((e) => [e.id, e]));
  return (
    <>
      {sections.length > 2 && (
        <nav aria-label={t("topicContent")} className="topic-sections">
          {sections.map((section) => (
            <button
              key={section.kind}
              type="button"
              className="text"
              onClick={() => {
                const heading = document.getElementById(prefix + section.kind);
                heading?.focus({ preventScroll: true });
                heading?.scrollIntoView({ block: "start" });
              }}
            >
              {section.title}
            </button>
          ))}
        </nav>
      )}
      {sections.map((section) => (
        <section key={section.kind} className="topic-section" aria-labelledby={prefix + section.kind}>
          <h3 tabIndex={-1} id={prefix + section.kind}>
            {section.title}
          </h3>
          {section.knowledge_ids.map((kid, i, keys) => {
            const entry = index.get(kid);
            if (!entry) return null;
            const prev = index.get(keys[i - 1] ?? "");
            const repeated =
              section.kind === "scenarios" &&
              prev?.question === entry.question &&
              prev.context_question === entry.context_question &&
              (prev.scope !== entry.scope ||
                prev.conditions !== entry.conditions ||
                prev.exceptions !== entry.exceptions);
            return (
              <Chapter
                key={kid}
                entry={entry}
                repeated={repeated}
                shared={shared.get(kid)}
                open={section.kind === "open"}
                visit={visit}
              />
            );
          })}
        </section>
      ))}
    </>
  );
}

export function TopicPanel({ topic, wiki, all }: { topic: Topic; wiki: Wiki; all: () => void }) {
  const { t, fmt } = useLocale();
  const { go, route } = useWorkspace();
  const [editing, open] = useState(false);
  const ids = new Set(topic.knowledge_ids);
  const links = wiki.relations.filter((r) => ids.has(r.from_id) || ids.has(r.to_id));
  const gaps = wiki.gaps.filter((g) => ids.has(g.knowledge_id));
  const shared = new Map<string, TopicReference[]>();
  for (const other of wiki.references ?? wiki.topics) {
    if (other.id === topic.id || other.scope_id !== topic.scope_id) continue;
    for (const kid of other.knowledge_ids) {
      if (ids.has(kid)) shared.set(kid, [...(shared.get(kid) ?? []), other]);
    }
  }
  const visit: Visit = (key, version) => go({ ...route, id: key, topic: topic.id, version });
  return (
    <article className="article topic">
      <header>
        <div className="between wrap">
          <span className="row eyebrow">
            <BookMarked size={18} />
            {t("wiki")}
          </span>
          <button className="quiet" type="button" aria-haspopup="dialog" onClick={() => open(true)}>
            <FolderPen size={16} />
            {t("topicActions")}
          </button>
        </div>
        <h2 dir="auto" tabIndex={-1}>
          {topic.title}
        </h2>
        <div className="topic-byline">
          <small>
            {t("updatedAt")} · {fmt(topic.updated_at, "day")}
          </small>
          <small>
            {!topic.pending_update && topic.confirmed && <Check size={14} />}
            {t(
              topic.pending_update
                ? "sourceUpdating"
                : topic.confirmed
                  ? "topic_verified"
                  : topic.manual
                    ? "topic_manual"
                    : "topic_auto",
            )}
          </small>
          <TopicUndo wiki={wiki} scope={topic.scope_id} />
        </div>
      </header>
      <TopicPractice topic={topic} />
      {topic.summary && <Text>{topic.summary}</Text>}
      {!!topic.changes.length && (
        <details className="topic-history">
          <summary>{t("topicHistory")}</summary>
          <ol>
            {topic.changes.map((change, index) => {
              const kid = change.knowledge_id;
              const entry = topic.entries.find((e) => e.id === kid);
              return (
                <li key={index}>
                  <div className="between wrap">
                    <strong>{t(("topicHistory_" + change.kind) as Key)}</strong>
                    <small>{fmt(change.at)}</small>
                  </div>
                  {entry && kid ? (
                    <button type="button" className="text" onClick={() => visit(kid, change.version_id)}>
                      <span dir="auto">{entry.question}</span>
                      <ArrowRight size={15} />
                    </button>
                  ) : (
                    <small>{t("topicHistoryCount", { n: change.count })}</small>
                  )}
                </li>
              );
            })}
          </ol>
        </details>
      )}
      <ArticleBody topic={topic} shared={shared} visit={visit} />
      {topic.has_more && (
        <button type="button" className="secondary" onClick={all}>
          {t("seeAll")}
        </button>
      )}
      {!!links.length && (
        <section>
          <h3>{t("related")}</h3>
          {links.map((link) => (
            <LinkRow key={link.id} link={link} from={ids.has(link.from_id) ? link.from_id : link.to_id} />
          ))}
        </section>
      )}
      {gaps.map((gap) => (
        <SuggestedGap key={gap.id} gap={gap} />
      ))}
      {editing && <TopicEditor topic={topic} wiki={wiki} close={() => open(false)} />}
    </article>
  );
}
