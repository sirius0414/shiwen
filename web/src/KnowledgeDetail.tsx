import { ArrowRight, Check, Edit3, Link2, NotebookPen, Plus, ShieldAlert, Unlink } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, segment, useAction, useData } from "./api";
import { AnswerFit } from "./AnswerFit";
import { ComparePreview, type Attribution, type LinkDraft, type Pair } from "./ComparePreview";
import { hasVersions, LinkChange, links, useLinkWrite } from "./LinkChange";
import { useWorkspace } from "./context";
import { useLocale, type Key } from "./i18n";
import type {
  Knowledge,
  KnowledgeDetail as Detail,
  List,
  Preference,
  Question,
  Relation,
  Version,
} from "./models";
import { ReviewAction } from "./Practice";
import { EvidenceList } from "./Questions";
import { Removal } from "./Removal";
import { needsSetup, RepairQuestion } from "./RepairQuestion";
import { QuestionLink } from "./Shared";
import { repeatedRows } from "./searchRows";
import { Alert, Dialog, Result, SearchInput, Text } from "./ui";

import { type EntryEdit, useEntryEdit, useEntryCheck } from "./EntryEditor";
type Change = "answer" | "note" | "preference" | "status";
const preferences: Preference[] = ["auto", "important", "reference", "once"];
type LinkEnd = Pick<Knowledge, "id" | "version_id" | "status" | "pending_update">;
type LinkOption = LinkEnd & Pick<Knowledge, "scope_id" | "question" | "scope" | "first_at">;
type TargetRead = LinkEnd &
  Pick<Knowledge, "scope_id"> &
  Partial<Pick<Detail, "versions" | "questions">> & {
    prompt?: Pick<Question, "text" | "sent_at" | "day" | "precision">;
  };
function endpoint({ id, version_id, status, pending_update }: LinkEnd): LinkEnd {
  return { id, version_id, status, pending_update };
}
function linkOptions(page: List<LinkOption>): List<LinkOption> {
  const items = page.items.map((entry) => {
    const { scope_id, question, scope, first_at } = entry;
    return { ...endpoint(entry), scope_id, question, scope, first_at };
  });
  return { items, total: page.total };
}

// Show only a uniquely bound user prompt, never a different turn from the same topic.
function promptOnly(record: TargetRead): TargetRead {
  const { scope_id } = record;
  const quoted = record.versions
    ?.find((version) => version.id === record.version_id)
    ?.evidence.filter(
      (quote) =>
        quote.role === "user" && quote.usage === "question" && quote.complete && quote.end > quote.start,
    );
  const questions = record.questions?.filter(
    (question) =>
      question.kind === "question" &&
      question.complete &&
      !question.pending_update &&
      question.scope_id === scope_id &&
      quoted?.some(
        (quote) =>
          quote.thread_id === question.thread_id &&
          quote.message_id === question.message_id &&
          quote.revision === question.revision &&
          Array.from(question.text).slice(quote.start, quote.end).join("") === quote.text,
      ),
  );
  const match = questions?.length === 1 ? questions[0] : undefined;
  const result: TargetRead = { ...endpoint(record), scope_id };
  if (match) {
    const { text, sent_at, day, precision } = match;
    result.prompt = { text, sent_at, day, precision };
  }
  return result;
}
const canLink = ({ status, pending_update }: LinkEnd) =>
  !pending_update && (status === "pending" || status === "confirmed");
function LinkEditor({ item, close }: { item: Detail; close: () => void }) {
  const { t, fmt, recordTime } = useLocale();
  const { epoch } = useWorkspace();
  const [input, write] = useState("");
  const [query, set] = useState("");
  const [selection, choose] = useState<LinkEnd>();
  const [inspect, request] = useState(false);
  const list = useData<List<LinkOption>>(
    "/knowledge",
    { scope_id: item.scope_id, query: query || undefined, limit: 30 },
    epoch,
    undefined,
    linkOptions,
  );
  const targets = (list.data?.items ?? []).filter((x) => x.id !== item.id && x.scope_id === item.scope_id);
  const positions = repeatedRows(targets);
  const current = targets.find((target) => target.id === selection?.id);
  const order = current && positions.get(current.id);
  const valid = !!current && current.version_id === selection?.version_id && canLink(current);
  const checking = inspect && valid;
  const source = useData<TargetRead>(
    checking ? "/knowledge/" + segment(current.id) : null,
    undefined,
    epoch,
    undefined,
    promptOnly,
  );
  const changed =
    checking &&
    ([403, 404, 409].includes(source.error?.status ?? 0) ||
      (!!source.data &&
        (source.data.id !== current.id ||
          source.data.scope_id !== item.scope_id ||
          source.data.version_id !== current.version_id ||
          !canLink(source.data))));
  return (
    <Dialog title={t("addLink")} close={close} large>
      <SearchInput
        value={input}
        set={write}
        send={() => {
          set(input.trim());
          choose(undefined);
          request(false);
        }}
      />
      <Result resource={list}>
        {() => (
          <>
            <label>
              {t("linkTarget")}
              <select
                required
                value={selection?.id ?? ""}
                onChange={(event) => {
                  const selected = targets.find((target) => target.id === event.currentTarget.value);
                  request(false);
                  choose(selected && endpoint(selected));
                }}
              >
                <option value="">{t("chooseOne")}</option>
                {targets.map((x) => {
                  const number = positions.get(x.id);
                  return (
                    <option key={x.id} value={x.id} disabled={x.pending_update}>
                      {number && t("listPosition", { n: number }) + " · "}
                      {x.question}
                      {number && x.scope && x.scope !== "unspecified" && " · " + x.scope}
                      {x.pending_update && " · " + t("sourceUpdating")}
                    </option>
                  );
                })}
              </select>
            </label>
            {current && valid && !changed && (order || checking) && (
              <div className="stack tight" key={"prompt-" + current.id}>
                <small>
                  {t("scope")} ·{" "}
                  <bdi dir="auto">
                    {current.scope && current.scope !== "unspecified" ? current.scope : t("unspecified")}
                  </bdi>{" "}
                  · {t("firstContact")} · {fmt(current.first_at, "day")}
                </small>
                <details
                  onToggle={(event) => {
                    if (event.currentTarget.open) request(true);
                  }}
                >
                  <summary>{t("checkLinkPrompt")}</summary>
                  {checking && (
                    <Result resource={source}>
                      {({ prompt }) =>
                        prompt ? (
                          <blockquote>
                            <small>{recordTime(prompt.sent_at, prompt.precision, "exact", prompt.day)}</small>
                            <Text>{prompt.text}</Text>
                          </blockquote>
                        ) : (
                          <p className="subtext">{t("linkPromptMissing")}</p>
                        )
                      }
                    </Result>
                  )}
                </details>
              </div>
            )}
            {selection && (
              <LinkFields
                key={selection.id}
                left={item}
                right={selection}
                current={valid && !changed}
                checking={checking && (!source.data || !!source.error)}
                close={close}
              />
            )}
          </>
        )}
      </Result>
    </Dialog>
  );
}

function LinkFields({
  left,
  right,
  current,
  checking = false,
  original,
  close,
}: {
  left: LinkEnd;
  right: LinkEnd;
  checking?: boolean;
  current: boolean;
  original?: Relation;
  close: () => void;
}) {
  const { t, locale } = useLocale();
  const { refresh } = useWorkspace();
  const { busy, error, latest, save, reset } = useLinkWrite();
  const [pair] = useState<Pair>({
    from_id: left.id,
    to_id: right.id,
    from_version_id: left.version_id,
    to_version_id: right.version_id,
  });
  const [draft, write] = useState<LinkDraft>({ kind: original?.kind ?? "related", reason: "", boundary: "" });
  const [applied, setApplied] = useState<{ previous: LinkDraft; source: Attribution }>();
  const reason = useRef<HTMLTextAreaElement>(null);
  const changed =
    !current ||
    !canLink(left) ||
    !canLink(right) ||
    !pair.from_version_id ||
    !pair.to_version_id ||
    (!!original && !hasVersions(original)) ||
    pair.from_version_id !== left.version_id ||
    pair.to_version_id !== right.version_id ||
    error?.code === "stale_version";
  const expired = !!applied && (error?.code === "stale_config" || error?.code === "stale_preview");
  const conflict = latest !== undefined;
  const disabled = busy || checking || changed || expired || latest === null || !draft.reason.trim();
  function submit(overwrite: boolean) {
    if (disabled || overwrite !== conflict) return;
    const expected_link = overwrite ? latest?.revision : original?.revision;
    save(
      draft.kind,
      () => api("/relations", { ...pair, ...draft, ...applied?.source, expected_link }),
      () => {
        close();
        refresh("saved");
      },
    );
  }
  function update(value: LinkDraft, source?: Attribution) {
    reset();
    setApplied(source ? { previous: draft, source } : undefined);
    write(value);
    reason.current?.focus();
  }
  return (
    <form
      className="stack"
      onSubmit={(event) => {
        event.preventDefault();
        submit(false);
      }}
    >
      {changed ? (
        <Alert>{t("compareChanged")}</Alert>
      ) : applied ? (
        <div className="stack tight">
          <small role="status">{t("compareUsed")}</small>
          <div className="buttons">
            <button type="button" className="text" disabled={busy} onClick={() => update(applied.previous)}>
              {t("compareUndo")}
            </button>
          </div>
        </div>
      ) : (
        !original &&
        !conflict &&
        !busy && (
          <div hidden={checking}>
            <ComparePreview
              key={locale}
              pair={pair}
              replace={!!(draft.reason || draft.boundary || draft.kind !== "related")}
              applyDraft={update}
            />
          </div>
        )
      )}
      <label>
        {t("linkType")}
        <select
          name="kind"
          disabled={!!original || busy || conflict}
          value={draft.kind}
          onChange={(event) => write({ ...draft, kind: event.currentTarget.value })}
        >
          {links.map((link) => (
            <option key={link} value={link}>
              {t(("link_" + link) as Key)}
            </option>
          ))}
        </select>
      </label>
      <label>
        {t("linkReason")}
        <textarea
          ref={reason}
          name="reason"
          rows={3}
          maxLength={2000}
          required
          readOnly={busy}
          value={draft.reason}
          onChange={(event) => write({ ...draft, reason: event.currentTarget.value })}
        />
      </label>
      <label>
        {t("linkBoundary")}
        <textarea
          name="boundary"
          rows={2}
          maxLength={1000}
          readOnly={busy}
          value={draft.boundary}
          onChange={(event) => write({ ...draft, boundary: event.currentTarget.value })}
        />
      </label>
      {!changed && !expired && conflict && <LinkChange latest={latest} />}
      {!changed && <Alert error={error}>{expired ? t("compareExpired") : undefined}</Alert>}
      <div className="buttons end">
        <button
          className="secondary"
          type="button"
          onClick={() => {
            close();
            if (conflict || changed) refresh();
          }}
        >
          {t(conflict ? "linkDiscard" : "cancel")}
        </button>
        {conflict ? (
          latest &&
          !expired &&
          !changed && (
            <button
              key={latest.revision}
              className="primary"
              type="button"
              disabled={disabled}
              onClick={() => submit(true)}
            >
              {t(latest.hidden ? "linkRestore" : "linkReplace")}
            </button>
          )
        ) : (
          <button className="primary" type="submit" disabled={disabled}>
            {t(applied ? "compareSave" : "save")}
          </button>
        )}
      </div>
    </form>
  );
}

function Recheck({ link, close }: { link: Relation; close: () => void }) {
  const { t } = useLocale();
  const { epoch } = useWorkspace();
  const left = useData<Knowledge>("/knowledge/" + segment(link.from_id), undefined, epoch);
  const right = useData<Knowledge>("/knowledge/" + segment(link.to_id), undefined, epoch);
  return (
    <Dialog title={t("compareRecheck")} close={close} large>
      <Result resource={left}>
        {(from) => (
          <Result resource={right}>
            {(to) =>
              from.scope_id === to.scope_id && from.id === link.from_id && to.id === link.to_id ? (
                <>
                  <div className="compare-data">
                    {[from, to].map((entry) => (
                      <div className="stack tight" key={entry.id}>
                        <h3 dir="auto">{entry.question}</h3>
                        <Answer value={entry} />
                      </div>
                    ))}
                  </div>
                  <LinkFields left={from} right={to} current original={link} close={close} />
                </>
              ) : (
                <Alert>{t("invalid_link")}</Alert>
              )
            }
          </Result>
        )}
      </Result>
    </Dialog>
  );
}

export function LinkRow({ link, from }: { link: Relation; from: string }) {
  const { t } = useLocale();
  const { go } = useWorkspace();
  const [dialog, open] = useState<Relation>();
  const [checking, recheck] = useState<Relation>();
  const overdue = link.review?.needs_review;
  const target = link.from_id === from ? link.to_id : link.from_id;
  return (
    <section className="linked">
      <div className="row wrap meta">
        <span className="chip">
          {t(links.includes(link.kind) ? (("link_" + link.kind) as Key) : "link_related")}
        </span>
        {!overdue && (
          <span>
            {t(
              !link.confirmed
                ? "automaticLink"
                : link.review?.origin === "model"
                  ? "compareOrigin"
                  : "manualLink",
            )}
          </span>
        )}
      </div>
      {link.from_question && link.to_question && (
        <p className="link-ends">
          <bdi>{link.from_question}</bdi> → <bdi>{link.to_question}</bdi>
        </p>
      )}
      {link.cycle && <p className="notice warn">{t("linkCycle")}</p>}
      {overdue ? <p className="notice warn">{t("compareNeedsReview")}</p> : <Text>{link.reason}</Text>}
      {!overdue && link.boundary && (
        <p className="subtext" dir="auto">
          {link.boundary}
        </p>
      )}
      <div className="between wrap">
        <button type="button" className="text" onClick={() => go({ page: "knowledge", id: target })}>
          {t("openRelated")}
          <ArrowRight aria-hidden="true" size={15} />
        </button>
        <LinkActions
          key={link.revision}
          link={link}
          recheck={() => recheck(link)}
          unlink={() => open(link)}
        />
      </div>
      {checking && <Recheck link={checking} close={() => recheck(undefined)} />}
      {dialog && <UnlinkDialog link={dialog} close={() => open(undefined)} />}
    </section>
  );
}

function LinkActions({ link, recheck, unlink }: { link: Relation; recheck: () => void; unlink: () => void }) {
  const { t } = useLocale();
  const { refresh } = useWorkspace();
  const { save, latest, busy, error } = useLinkWrite();
  const { from_id, to_id, from_version_id, to_version_id, kind, reason, boundary, revision } = link;
  const overdue = link.review?.needs_review;
  if (latest !== undefined || error?.code === "stale_version" || !hasVersions(link)) {
    return (
      <div className="stack tight">
        {latest !== undefined ? (
          <LinkChange latest={latest} />
        ) : (
          <Alert error={error}>{!error && t("link_changed")}</Alert>
        )}
        <button type="button" className="text" onClick={() => refresh()}>
          {t("linkRefresh")}
        </button>
      </div>
    );
  }
  function confirm() {
    save(
      kind,
      () =>
        api("/relations", {
          from_id,
          to_id,
          from_version_id,
          to_version_id,
          expected_link: revision,
          kind,
          reason,
          boundary: boundary ?? "",
        }),
      () => refresh("saved"),
    );
  }
  return (
    <div className="stack tight">
      <div className="buttons">
        {overdue && links.includes(kind) && (
          <button
            type="button"
            className="text"
            aria-haspopup="dialog"
            disabled={busy || link.cycle}
            onClick={recheck}
          >
            {t("compareRecheck")}
          </button>
        )}
        {!overdue && !link.confirmed && (
          <button
            type="button"
            className="text"
            disabled={busy || link.cycle || !links.includes(kind)}
            onClick={confirm}
          >
            <Check aria-hidden="true" size={15} />
            {t("confirmLink")}
          </button>
        )}
        <button type="button" className="quiet" disabled={busy} aria-haspopup="dialog" onClick={unlink}>
          <Unlink aria-hidden="true" size={15} />
          {t("clearLink")}
        </button>
      </div>
      <Alert error={error} />
    </div>
  );
}

function UnlinkDialog({ link, close }: { link: Relation; close: () => void }) {
  const { t } = useLocale();
  const { refresh } = useWorkspace();
  const { save, latest, error, busy } = useLinkWrite();
  const conflict = latest !== undefined;
  function dismiss() {
    close();
    if (conflict || error) refresh();
  }
  function remove() {
    const revision = latest?.revision ?? link.revision;
    save(
      link.kind,
      () =>
        api("/relations/" + segment(link.id) + "?expected_link=" + segment(revision), undefined, "DELETE"),
      () => {
        close();
        refresh("saved");
      },
    );
  }
  return (
    <Dialog title={t("clearLink")} close={dismiss}>
      <p>{t("unlinkHelp")}</p>
      {conflict ? <LinkChange latest={latest} /> : !link.review?.needs_review && <Text>{link.reason}</Text>}
      <Alert error={error} />
      <div className="buttons end">
        <button type="button" data-initial className="secondary" onClick={dismiss}>
          {t("cancel")}
        </button>
        {latest !== null && !latest?.hidden && error?.code !== "not_found" && (
          <button
            key={latest?.revision ?? "initial"}
            type="button"
            disabled={busy}
            className="danger"
            onClick={remove}
          >
            {t(conflict ? "linkRemoveLatest" : "clearLink")}
          </button>
        )}
      </div>
    </Dialog>
  );
}
function EditEntry(props: EntryEdit<Detail> & { mode: Change }) {
  const { item, mode, close } = props;
  const { t } = useLocale();
  const { refresh } = useWorkspace();
  const action = useAction();
  const { run, busy } = action;
  const { blocked, notice } = useEntryCheck(
    props,
    (next) =>
      next.version_id !== item.version_id ||
      next.status !== item.status ||
      (mode === "note" && next.note !== item.note) ||
      (mode === "preference" && next.preference !== item.preference) ||
      (!item.pending_update && !!next.pending_update),
    action,
  );
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (blocked) return;
    const fields = Object.fromEntries(new FormData(event.currentTarget));
    void run(
      () => api("/knowledge/" + segment(item.id), { version_id: item.version_id, ...fields }, "PATCH"),
      () => {
        close();
        refresh("saved");
      },
    );
  }
  return (
    <Dialog
      title={t(
        (
          {
            answer: "editEntry",
            note: "editNote",
            status: "reviewStatus",
            preference: "preferences",
          } as const
        )[mode],
      )}
      large={mode === "answer"}
      close={close}
    >
      <form className="stack" onSubmit={submit}>
        {mode === "answer" ? (
          <>
            <p className="subtext">{t("editEntryHelp")}</p>
            <label>
              {t("question")}
              <textarea rows={2} required maxLength={4000} name="question" defaultValue={item.question} />
            </label>
            <label>
              {t("answer")}
              <textarea rows={4} required maxLength={16000} name="answer" defaultValue={item.answer} />
            </label>
            <label>
              {t("conditions")}
              <textarea rows={2} maxLength={8000} name="conditions" defaultValue={item.conditions} />
            </label>
            <label>
              {t("exceptions")}
              <textarea rows={2} maxLength={8000} name="exceptions" defaultValue={item.exceptions} />
            </label>
            <label>
              {t("scope")}
              <input
                name="scope"
                maxLength={300}
                defaultValue={item.scope === "unspecified" ? "" : item.scope}
                placeholder={t("unspecified")}
              />
            </label>
          </>
        ) : mode === "note" ? (
          <>
            <label>
              {t("myNote")}
              <textarea rows={6} maxLength={16000} name="note" defaultValue={item.note} />
            </label>
            <small>{t("noteHelp")}</small>
          </>
        ) : mode === "preference" ? (
          <>
            <fieldset>
              <legend>{t("preferences")}</legend>
              {preferences.map((value) => (
                <label key={value} className="check">
                  <input
                    type="radio"
                    name="preference"
                    value={value}
                    defaultChecked={item.preference === value}
                  />
                  {t(("pref_" + value) as Key)}
                </label>
              ))}
            </fieldset>
            <small>{t("preferenceHelp")}</small>
          </>
        ) : (
          <>
            <h3 dir="auto">{item.question}</h3>
            <Answer value={item} />
            <fieldset>
              <legend>{t("reviewStatus")}</legend>
              {(
                [
                  ["confirmed", "verify"],
                  ["stale", "markStale"],
                  ["invalid", "invalidate"],
                ] as const
              ).map(([value, key]) => (
                <label key={value} className="check">
                  <input type="radio" name="status" value={value} required />
                  {t(key)}
                </label>
              ))}
            </fieldset>
          </>
        )}
        {notice}
        <div className="buttons end">
          <button type="button" className="secondary" onClick={close}>
            {t("cancel")}
          </button>
          <button type="submit" className="primary" disabled={busy || blocked}>
            {t("save")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
const answerCautions = new Map<string, Key>([
  ["direction", "cautionDirection"],
  ["object", "cautionObject"],
  ["property", "cautionProperty"],
  ["language", "cautionLanguage"],
  ["circumstance", "cautionCircumstance"],
  ["unlinked", "cautionUnlinked"],
  ["partial", "cautionPartial"],
  ["missing_setup", "cautionMissingSetup"],
  ["hidden_setup", "cautionHiddenSetup"],
]);

function AnswerCaution({ code, repair }: { code: Detail["answer_caution"]; repair?: () => void }) {
  const { t } = useLocale();
  const message = code && answerCautions.get(code);
  if (!message) return null;
  return (
    <div className="notice warn" role="note">
      <ShieldAlert aria-hidden="true" size={19} />
      <div className="stack tight">
        <strong>{t("answerCaution")}</strong>
        <span>{t(message)}</span>
        {repair && (
          <div className="buttons">
            <button type="button" className="text" aria-haspopup="dialog" onClick={repair}>
              {t("repairQuestion")}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

export function Answer({
  value,
}: {
  value: Pick<Version, "answer" | "conditions" | "exceptions" | "scope"> & { reason?: string };
}) {
  const { t } = useLocale();
  return (
    <div className="fact">
      <Text>{value.answer || t("noAnswer")}</Text>
      {(["scope", "reason", "conditions", "exceptions"] as const).map(
        (key) =>
          value[key] &&
          value[key] !== value.answer && (
            <div key={key}>
              <h4>{t(key === "reason" ? "reasoning" : key)}</h4>
              <Text>{key === "scope" && value[key] === "unspecified" ? t("unspecified") : value[key]}</Text>
            </div>
          ),
      )}
    </div>
  );
}
function Resolve({
  item,
  selected,
  split,
  close,
}: {
  item: Detail;
  selected: Version;
  split: boolean;
  close: () => void;
}) {
  const { t } = useLocale();
  const { refresh } = useWorkspace();
  const { run, error, busy } = useAction();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = Object.fromEntries(new FormData(event.currentTarget));
    void run(
      () =>
        api("/knowledge/" + segment(item.id) + "/resolve", {
          version_id: selected.id,
          expected_version_id: item.version_id,
          action: split ? "split" : "accept",
          ...fields,
        }),
      () => {
        close();
        refresh("saved");
      },
    );
  }
  return (
    <Dialog title={t(split ? "splitScope" : "acceptVersion")} close={close} large>
      <p>{t(split ? "splitScopeHelp" : "confirmVersionHelp")}</p>
      {selected.historical && (
        <p className="notice warn">{t(split ? "historicalSplit" : "historicalSource")}</p>
      )}
      <Answer value={selected} />
      <form className="stack" onSubmit={submit}>
        {split && (
          <label>
            {t("scope")}
            <input name="scope" required maxLength={300} />
          </label>
        )}
        <Alert error={error} />
        <div className="buttons end">
          <button className="secondary" type="button" onClick={close}>
            {t("cancel")}
          </button>
          <button className="primary" type="submit" disabled={busy}>
            {t("confirm")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
function History({ item }: { item: Detail }) {
  const { t, fmt, label } = useLocale();
  const [selected, set] = useState<{ item: Detail; version: Version; split: boolean }>();
  const conflict = item.status === "conflict";
  const { route } = useWorkspace();
  const highlight = route.id === item.id ? route.version : undefined;
  const reviewSource = route.fromReview && !route.topic;
  const target = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!highlight) return;
    const frame = requestAnimationFrame(() => {
      target.current?.focus({ preventScroll: true });
      target.current?.scrollIntoView({ block: "center" });
    });
    return () => cancelAnimationFrame(frame);
  }, [highlight]);
  return (
    <section>
      <h3>{t(conflict ? "resolve" : "versionHistory")}</h3>
      {highlight && !item.versions.some((version) => version.id === highlight) && (
        <p className="notice warn">{t(reviewSource ? "practiceUnavailable" : "versionUnavailable")}</p>
      )}
      {item.versions.map((version) => {
        const active = version.id === item.version_id;
        const candidate =
          !item.pending_update && conflict && !(["updated", "invalid"] as string[]).includes(version.status);
        const selected = version.id === highlight;
        return (
          <details className="version" key={version.id} open={candidate || selected || undefined}>
            <summary ref={selected ? target : undefined}>
              {selected && t(reviewSource ? "reviewVersion" : "sourceVersion") + " · "}
              {fmt(version.created_at, "exact")} · {active ? t("activeVersion") : label(version.status)}
            </summary>
            <small>
              {t("sourceVersion")} · <code>{version.id}</code>
            </small>
            {version.historical && (
              <p className="notice warn">
                {t("historicalSource")} {candidate && t("historicalSplit")}
              </p>
            )}
            {(!active || conflict) && (
              <>
                <h4 dir="auto">{version.question}</h4>
                <Answer value={version} />
              </>
            )}
            {version.evidence.length ? (
              <EvidenceList items={version.evidence} />
            ) : (
              <small>{t("noCitations")}</small>
            )}
            {candidate && (
              <div className="buttons">
                <button
                  className="secondary"
                  type="button"
                  aria-haspopup="dialog"
                  onClick={() => set({ item, version, split: false })}
                >
                  <Check aria-hidden="true" size={15} />
                  {t("acceptVersion")}
                </button>
                <button
                  className="text"
                  type="button"
                  aria-haspopup="dialog"
                  onClick={() => set({ item, version, split: true })}
                >
                  {t("splitScope")}
                </button>
              </div>
            )}
          </details>
        );
      })}
      {selected && (
        <Resolve
          item={selected.item}
          selected={selected.version}
          split={selected.split}
          close={() => set(undefined)}
        />
      )}
    </section>
  );
}
function questionPrecision(item: Detail, at: number | null) {
  if (at === null) return null;
  let approximate = false;
  for (const question of item.questions) {
    if (question.sent_at !== at || question.day === null) continue;
    if (question.precision === "message") return "message";
    if (question.precision === "turn") approximate = true;
  }
  return approximate ? "turn" : null;
}

export function KnowledgeDetail({
  id,
  pin,
  position,
}: {
  id: string;
  pin?: (id?: string) => void;
  position?: number;
}) {
  const { t, n, recordTime, category, locale } = useLocale();
  const { go, epoch } = useWorkspace();
  const result = useData<Detail>("/knowledge/" + segment(id), undefined, epoch, locale);
  const { editor, edit } = useEntryEdit<Detail, Change | "repair">(result, pin);
  const heading = useRef<HTMLHeadingElement>(null);
  const repaired = useRef(false);
  useEffect(() => {
    if (repaired.current && result.data && !result.loading) {
      repaired.current = false;
      if (document.activeElement === document.body) heading.current?.focus();
    }
  }, [result.data, result.loading]);
  const [link, connect] = useState(false);
  return (
    <>
      <Result resource={result}>
        {(item) => (
          <article className="article">
            <header>
              <div className="row wrap meta">
                {position && <span>{t("listPosition", { n: position })}</span>}
                <span className="chip">{category(item.domain) || t("unclassified")}</span>
                {item.scene && item.scene !== item.domain && <span>{category(item.scene)}</span>}
              </div>
              <h2 dir="auto" tabIndex={-1} ref={heading}>
                {item.question}
              </h2>
              <small className="record-info">
                <span>
                  {t("firstContact")} ·{" "}
                  {recordTime(item.first_at, questionPrecision(item, item.first_at), "day")}
                </span>
                <span>
                  {t("lastContact")} ·{" "}
                  {recordTime(item.last_at, questionPrecision(item, item.last_at), "day")}
                </span>
                <span>
                  {t("timesAsked")} · {n(item.ask_count)}
                </span>
              </small>
            </header>
            {item.pending_update ? (
              <>
                <div className="notice warn" role="status">
                  <ShieldAlert aria-hidden="true" size={19} />
                  <div className="stack tight">
                    <strong>{t("sourceUpdating")}</strong>
                    <span>{t("sourceUpdatingReason")}</span>
                  </div>
                </div>
                {item.status !== "conflict" && (
                  <details>
                    <summary>{t("beforeUpdate")}</summary>
                    <Answer value={item} />
                  </details>
                )}
              </>
            ) : item.status === "conflict" ? (
              <>
                <div className="notice warn">
                  <ShieldAlert aria-hidden="true" size={19} />
                  <span>{t("status_conflict")}</span>
                </div>
                <History item={item} />
              </>
            ) : (
              <>
                <p className={"eyebrow" + (["invalid", "stale"].includes(item.status) ? " red" : "")}>
                  {t(("status_" + item.status) as Key)}
                </p>
                <AnswerCaution
                  code={item.answer_caution}
                  repair={
                    needsSetup(item)
                      ? () => {
                          edit({ item, mode: "repair" });
                          result.refresh();
                        }
                      : undefined
                  }
                />
                <Answer value={item} />
                {(item.answer_check || item.answer_check_blocked || item.answer_checkable === true) && (
                  <AnswerFit
                    key={JSON.stringify([item.id, item.version_id])}
                    item={item}
                    refresh={result.refresh}
                    invalidate={result.invalidate}
                  />
                )}
              </>
            )}
            <div className="buttons">
              {!item.pending_update && item.eligible && item.status !== "conflict" && (
                <ReviewAction id={item.id} version={item.version_id} />
              )}
              <button type="button" className="text" onClick={() => go({ page: "review", id: item.id })}>
                {t("showHistory")}
              </button>
              <button
                type="button"
                className="quiet"
                aria-haspopup="dialog"
                onClick={() => edit({ item, mode: "preference" })}
              >
                {t(("pref_" + item.preference) as Key)}
                <Edit3 aria-hidden="true" size={14} />
              </button>
            </div>
            <div className="buttons">
              <button
                type="button"
                className="text"
                aria-haspopup="dialog"
                onClick={() => edit({ item, mode: "answer" })}
              >
                <Edit3 aria-hidden="true" size={16} />
                {t("editEntry")}
              </button>
              {!item.pending_update && item.status !== "conflict" && (
                <button
                  type="button"
                  className="text"
                  aria-haspopup="dialog"
                  onClick={() => edit({ item, mode: "status" })}
                >
                  <Check aria-hidden="true" size={16} />
                  {t("reviewStatus")}
                </button>
              )}
            </div>
            {(item.pending_update || item.status !== "conflict") && <History item={item} />}
            <section>
              <div className="between">
                <h3>{t("myNote")}</h3>
                <button
                  type="button"
                  className="text"
                  aria-haspopup="dialog"
                  onClick={() => edit({ item, mode: "note" })}
                >
                  <NotebookPen aria-hidden="true" size={16} />
                  {t(item.note ? "editNote" : "addNote")}
                </button>
              </div>
              {item.note && <Text>{item.note}</Text>}
            </section>
            <section>
              <h3>{t("openSources")}</h3>
              {item.questions.map((q) => (
                <QuestionLink key={q.id} question={q} />
              ))}
            </section>
            <section>
              <div className="between wrap">
                <h3 className="row">
                  <Link2 aria-hidden="true" size={17} />
                  {t("related")}
                </h3>
                <button
                  type="button"
                  className="text"
                  aria-haspopup="dialog"
                  disabled={item.pending_update}
                  onClick={() => connect(true)}
                >
                  <Plus aria-hidden="true" size={16} />
                  {t("addLink")}
                </button>
              </div>
              {item.relations.map((r) => (
                <LinkRow key={r.id} link={r} from={item.id} />
              ))}
            </section>
            <section>
              <Removal id={item.id} kind="knowledge" />
            </section>
            {link && <LinkEditor item={item} close={() => connect(false)} />}
          </article>
        )}
      </Result>
      {editor &&
        (editor.mode === "repair" ? (
          <RepairQuestion
            {...editor}
            saved={() => {
              repaired.current = true;
            }}
          />
        ) : (
          <EditEntry {...editor} mode={editor.mode} />
        ))}
    </>
  );
}
