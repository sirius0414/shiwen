import { Download, Plus } from "lucide-react";
import { useId, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import { useLocale, type Key } from "./i18n";
import {
  compileCatalog,
  localModels,
  maxRoutes,
  newDraft,
  type CatalogIssue,
  type CatalogRoute,
  type Kind,
  type RouteDraft,
} from "./modelCatalog";
import { Dialog } from "./ui";

const filename = "models.local.json";
const kinds: Kind[] = ["api", "compatible", "plan", "local"];

function downloadCatalog(text: string) {
  const uri = URL.createObjectURL(new Blob([text], { type: "application/json;charset=utf-8" }));
  const link = document.createElement("a");
  link.download = filename;
  link.href = uri;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(uri), 30_000);
}

function RouteEditor({
  drafts,
  index,
  save,
  close,
}: {
  drafts: RouteDraft[];
  index: number;
  save: (updated: RouteDraft[]) => void;
  close: () => void;
}) {
  const { t } = useLocale();
  const [draft, set] = useState<RouteDraft>(() => drafts[index] ?? newDraft());
  const [error, report] = useState<CatalogIssue>();
  const problemId = useId();
  const editing = !!drafts[index];
  const api = draft.kind === "api" || draft.kind === "compatible";
  const text = api && draft.purpose !== "embed";

  function change(event: ChangeEvent<HTMLInputElement | HTMLSelectElement>) {
    const { name, value } = event.currentTarget;
    report(undefined);
    if (name === "kind") {
      set(newDraft(value as Kind, draft.id));
    } else if (name === "purpose" && (value === "embed") !== (draft.purpose === "embed")) {
      set({ ...draft, purpose: value as RouteDraft["purpose"], dimensions: "", input: "", output: "" });
    } else {
      set({ ...draft, [name]: value });
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const copy = drafts.slice();
    copy[index] = draft;
    const result = compileCatalog(copy);
    if (!("issue" in result)) return save(copy);
    const { issue } = result;
    report(issue);
    const input = event.currentTarget.elements.namedItem(issue.field);
    if (input instanceof HTMLElement) {
      const group = input.closest("details");
      if (group) group.open = true;
      requestAnimationFrame(() => input.focus());
    }
  }
  const bind = (name: keyof RouteDraft) => ({
    name,
    value: draft[name],
    onChange: change,
    "aria-invalid": error?.field === name || undefined,
    "aria-describedby": error?.field === name ? problemId : undefined,
  });
  const field = (
    name: keyof RouteDraft,
    label: Key,
    hint?: Key,
    placeholder?: string,
    inputMode?: "numeric" | "decimal",
  ) => (
    <label>
      {t(label)}
      <input
        {...bind(name)}
        placeholder={placeholder}
        required={name !== "profile"}
        inputMode={inputMode}
        dir="ltr"
      />
      {hint && <small>{t(hint)}</small>}
      {error?.field === name && (
        <small className="catalog-error" role="alert" id={problemId}>
          {t(error.code)}
        </small>
      )}
    </label>
  );
  return (
    <Dialog title={t(editing ? "fileEdit" : "fileAdd")} close={close} large>
      <form
        className="stack catalog-form"
        autoComplete="off"
        autoCapitalize="none"
        autoCorrect="off"
        spellCheck={false}
        onSubmit={submit}
        noValidate
      >
        <p className="subtext">{t("fileSafety")}</p>
        <div className="two">
          <label>
            {t("fileKind")}
            <select {...bind("kind")}>
              {kinds.map((item) => (
                <option key={item} value={item}>
                  {t(item === "api" ? "fileApi" : `route_${item}`)}
                </option>
              ))}
            </select>
          </label>
          {draft.kind === "local" ? (
            <label>
              {t("fileLocalModel")}
              <select {...bind("model")}>
                {Object.entries(localModels).map(([name, model]) => (
                  <option key={model} value={model}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
          ) : (
            <label>
              {t("filePurpose")}
              <select {...bind("purpose")}>
                <option value="generate">{t("operation_generate")}</option>
                <option value="verify">{t("operation_verify")}</option>
                <option value="both">{t("fileBoth")}</option>
                {api && <option value="embed">{t("operation_embed")}</option>}
              </select>
            </label>
          )}
        </div>
        <small>{t(`fileKind_${draft.kind}`)}</small>
        <div className="two">
          {field("id", "fileId", "fileIdHelp")}
          {draft.kind === "local"
            ? field("model_dir", "fileDirectory", "fileDirectoryHelp")
            : field("model", "fileModel", "fileModelHelp")}
        </div>
        {draft.kind === "plan" && field("profile", "fileProfile", "fileProfileHelp", "default")}
        {draft.kind === "compatible" && (
          <>
            {field("base_url", "fileEndpoint", "fileEndpointHelp", "https://gateway.invalid/v1")}
            <label>
              {t("fileAuth")}
              <select {...bind("auth")}>
                <option value="system">{t("fileSystem")}</option>
                <option value="none">{t("fileNone")}</option>
              </select>
            </label>
          </>
        )}
        {api && !text && field("dimensions", "fileDimensions", undefined, "1–8192", "numeric")}
        {api && (
          <fieldset>
            <legend>{t("filePrice")}</legend>
            <div className="two">
              {field("input", "priceInput", undefined, "0.00", "decimal")}
              {field("output", "priceOutput", undefined, "0.00", "decimal")}
            </div>
            <small>{t("filePriceHelp")}</small>
          </fieldset>
        )}
        <details>
          <summary>{t(text ? "fileAdvanced" : "fileLimits")}</summary>
          <div className="stack">
            <div className="two">
              {field("max_input_bytes", "fileInputBytes", undefined, "256–1000000", "numeric")}
              {text && field("max_output_tokens", "fileOutputTokens", undefined, "32–65536", "numeric")}
            </div>
            {text && (
              <label>
                {t("fileFormat")}
                <select {...bind("format")}>
                  <option value="json_schema">json_schema</option>
                  <option value="json_object">json_object</option>
                </select>
                <small>{t("fileFormatHelp")}</small>
              </label>
            )}
          </div>
        </details>
        <div className="buttons end">
          <button type="button" className="secondary" onClick={close}>
            {t("cancel")}
          </button>
          <button type="submit" className="primary">
            {t(editing ? "fileUpdate" : "fileAppend")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

function InstallSteps({ routes }: { routes: CatalogRoute[] }) {
  const { t } = useLocale();
  const commands = new Map<string, string>();
  for (const route of routes) {
    const login = route.kind === "plan";
    if (!login && route.kind !== "api" && !(route.kind === "compatible" && route.auth === "system")) continue;
    const account = route.kind + "/" + (route.profile ?? route.base_url ?? "");
    if (!commands.has(account))
      commands.set(
        account,
        "shiwen gateway --config " + filename + (login ? " login " : " set-key ") + route.id,
      );
  }
  return (
    <section className="catalog-next">
      <h3>{t("fileNext")}</h3>
      <ol>
        <li>
          {t("fileInstall")}
          <code className="code" dir="ltr">
            shiwen gateway --config {filename} check
          </code>
        </li>
        {commands.size > 0 && (
          <li>
            {t("fileSecretStep")}
            {Array.from(commands.values()).map((command) => (
              <code dir="ltr" className="code" key={command}>
                {command}
              </code>
            ))}
          </li>
        )}
        {routes.some((r) => r.kind === "local") && <li>{t("fileLocalStep")}</li>}
        <li>
          {t("fileEnable")}
          <code dir="ltr" className="code">
            --model-config {filename}
          </code>
        </li>
      </ol>
    </section>
  );
}

export function CatalogBuilder() {
  const { t } = useLocale();
  const [drafts, update] = useState<RouteDraft[]>([]);
  const [editing, edit] = useState<number>();
  const [removing, remove] = useState<number>();
  const add = useRef<HTMLButtonElement>(null);
  const result = compileCatalog(drafts);
  const file = "text" in result ? result : undefined;
  function discard(index: number) {
    update(drafts.filter((_, i) => i !== index));
    remove(undefined);
    requestAnimationFrame(() => add.current?.focus());
  }
  return (
    <details className="catalog-builder">
      <summary>{t("fileTitle")}</summary>
      <div className="stack">
        <p className="subtext">{t("fileIntro")}</p>
        <div className="between wrap">
          {drafts.length > 0 && <b role="status">{t("fileCount", { count: drafts.length })}</b>}
          <button
            ref={add}
            type="button"
            className="secondary"
            disabled={drafts.length >= maxRoutes}
            aria-haspopup="dialog"
            onClick={() => edit(drafts.length)}
          >
            <Plus aria-hidden="true" size={16} />
            {t("fileAdd")}
          </button>
        </div>
        {file?.routes.map((route, index) => (
          <article className="setting-row" key={index}>
            <h3>
              {route.id} · {t(`route_${route.kind}`)}
            </h3>
            <code>{route.model}</code>
            <small>{route.operations.map((op) => t(`operation_${op}`)).join(" · ")}</small>
            <div className="buttons">
              <button
                type="button"
                className="text"
                aria-haspopup="dialog"
                aria-label={t("fileEdit") + " · " + route.id}
                onClick={() => edit(index)}
              >
                {t("fileEdit")}
              </button>
              <button
                type="button"
                className="text red"
                aria-haspopup="dialog"
                aria-label={t("fileRemove") + " · " + route.id}
                onClick={() => remove(index)}
              >
                {t("fileRemove")}
              </button>
            </div>
          </article>
        ))}
        {file && (
          <>
            <details>
              <summary>{t("filePreview")}</summary>
              <pre dir="ltr">{file.text}</pre>
            </details>
            <button type="button" className="secondary" onClick={() => downloadCatalog(file.text)}>
              <Download aria-hidden="true" size={16} />
              {t("fileDownload")}
            </button>
            <InstallSteps routes={file.routes} />
          </>
        )}
      </div>
      {editing != null && (
        <RouteEditor
          drafts={drafts}
          index={editing}
          close={() => edit(undefined)}
          save={(copy) => {
            update(copy);
            edit(undefined);
          }}
        />
      )}
      {removing != null && (
        <Dialog title={t("fileRemove")} close={() => remove(undefined)}>
          <h3>{drafts[removing]?.id}</h3>
          <p>{t("fileRemoveInfo")}</p>
          <div className="buttons end">
            <button type="button" data-initial className="secondary" onClick={() => remove(undefined)}>
              {t("cancel")}
            </button>
            <button type="button" className="danger" onClick={() => discard(removing)}>
              {t("fileRemove")}
            </button>
          </div>
        </Dialog>
      )}
    </details>
  );
}
