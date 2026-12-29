import type { Models, Operation } from "./models";

export type Kind = Models["routes"][number]["kind"];
export const localModels = {
  MiniLM: "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
  E5: "intfloat/multilingual-e5-small",
} as const;
export const maxRoutes = 64;
const maxBytes = 131_072;

export interface RouteDraft {
  kind: Kind;
  id: string;
  model: string;
  purpose: Operation | "both";
  profile: string;
  base_url: string;
  auth: "system" | "none";
  model_dir: string;
  dimensions: string;
  input: string;
  output: string;
  max_input_bytes: string;
  max_output_tokens: string;
  format: "json_schema" | "json_object";
}

export function newDraft(kind: Kind = "api", id = ""): RouteDraft {
  return {
    kind,
    id,
    model: kind === "local" ? localModels.MiniLM : "",
    purpose: kind === "local" ? "embed" : "generate",
    profile: "default",
    base_url: "",
    auth: kind === "local" ? "none" : "system",
    model_dir: "",
    dimensions: kind === "local" ? "384" : "",
    input: "",
    output: "",
    max_input_bytes: "65536",
    max_output_tokens: "2048",
    format: "json_schema",
  };
}

// Keep price text intact until both parts are whole numbers. Never round a rate.
export function rateMicros(text: string): number | undefined {
  if (!/^(?:[0-9]{1,5}(?:\.[0-9]{1,6})?|\.[0-9]{1,6})$/.test(text)) return;
  const [whole, fraction = ""] = text.split(".");
  const value = Number(whole + fraction.padEnd(6, "0"));
  if (value <= 10_000_000_000) return value;
}

function positiveInteger(text: string, low: number, high: number) {
  const n = Number(text);
  if (/^[0-9]{1,7}$/.test(text) && n >= low && n <= high) return n;
}

const identifier = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const modelName = /^[A-Za-z0-9][A-Za-z0-9:._/+-]{0,159}$/;

// Reject credential-shaped material before it can become part of the draft file.
// Arbitrary user-chosen strings cannot in general be identified as credentials.
function sensitive(value: string) {
  return (
    /(?:^|[^a-z0-9])(?:sk[-_]|rk[-_]|sess[-_]|hf_|gh[opusr]_|github_pat_|xox[baprs]-|AKIA|ASIA[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{25}|eyJ[\w-]{5,}\.|bearer[ :_-]|(?:api[-_]?key|access[-_]?token|password|secret|token)[ :/=_-])/i.test(
      value,
    ) || /(?:^|[^a-f0-9])[a-f0-9]{32,}(?:$|[^a-f0-9])/i.test(value)
  );
}

function endpoint(value: string) {
  if (value.length > 512 || /[^\x21-\x7e]|[\\%?#@]/.test(value) || value.endsWith("/")) return false;
  // Validate the raw path and loopback literal before URL parsing can normalize them.
  const parts = /^(https?):\/\/(\[[a-f0-9:]+\]|[a-z0-9.-]+)(?::([0-9]{1,5}))?(\/.*)?$/i.exec(value);
  if (!parts) return false;
  const [, scheme, rawHost = "", port, path] = parts;
  const host = rawHost.toLowerCase();
  if (scheme?.toLowerCase() === "http" && host !== "127.0.0.1" && host !== "[::1]") return false;
  if (port && !positiveInteger(port, 1, 65_535)) return false;
  if (
    path
      ?.slice(1)
      .split("/")
      .some((segment) => !segment || segment === "." || segment === "..")
  )
    return false;
  try {
    const url = new URL(value);
    if (host.startsWith("[")) return url.hostname.startsWith("[");
    return (
      url.hostname === host &&
      host.split(".").every((label) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label))
    );
  } catch {
    return false;
  }
}

function relativeDirectory(value: string) {
  if (
    Array.from(value).length > 4096 ||
    /[\p{C}<>:"|?*#@%]/u.test(value) ||
    /[\p{Z}]/u.test(value.replaceAll(" ", ""))
  )
    return false;
  return value
    .split("/")
    .every(
      (folder) =>
        folder &&
        folder === folder.trim() &&
        !folder.endsWith(".") &&
        !/^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(folder),
    );
}

export interface CatalogRoute {
  id: string;
  kind: Kind;
  model: string;
  operations: Operation[];
  max_input_bytes: number;
  profile?: string;
  base_url?: string;
  auth?: RouteDraft["auth"];
  model_dir?: string;
  input_micros?: number;
  output_micros?: number;
  dimensions?: number;
  max_output_tokens?: number;
  format?: RouteDraft["format"];
}

export type CatalogIssue = {
  field: keyof RouteDraft;
  code:
    | "fileIdError"
    | "fileDuplicate"
    | "fileModelError"
    | "fileSensitive"
    | "filePurposeError"
    | "fileUrlError"
    | "fileDirectoryError"
    | "fileInputError"
    | "fileOutputError"
    | "fileDimensionError"
    | "fileRateError"
    | "filePositiveRate"
    | "fileLimitError"
    | "fileBytesError"
    | "fileInvalidChoice";
};

export function compileRoute(draft: RouteDraft): { route: CatalogRoute } | { issue: CatalogIssue } {
  const issue = (field: CatalogIssue["field"], code: CatalogIssue["code"]) => ({ issue: { field, code } });
  const { kind, id, model, purpose } = draft;
  if (!["api", "compatible", "plan", "local"].includes(kind)) return issue("kind", "fileInvalidChoice");
  for (const field of ["id", "model", "base_url", "profile", "model_dir"] as const) {
    if (sensitive(draft[field])) return issue(field, "fileSensitive");
  }
  if (!identifier.test(id)) return issue("id", "fileIdError");
  if (!modelName.test(model) || model.includes("://")) return issue("model", "fileModelError");
  if (!["generate", "verify", "both", "embed"].includes(purpose) || (kind === "plan" && purpose === "embed"))
    return issue("purpose", "filePurposeError");
  const maxInput = positiveInteger(draft.max_input_bytes, 256, 1_000_000);
  if (!maxInput) return issue("max_input_bytes", "fileInputError");
  const route: CatalogRoute = {
    id,
    kind,
    model,
    operations: purpose === "both" ? ["generate", "verify"] : [purpose],
    max_input_bytes: maxInput,
  };
  if (kind === "local") {
    if (model !== localModels.MiniLM && model !== localModels.E5) return issue("model", "fileModelError");
    if (purpose !== "embed") return issue("purpose", "filePurposeError");
    const dir = draft.model_dir.replaceAll("\\", "/");
    if (!relativeDirectory(dir)) return issue("model_dir", "fileDirectoryError");
    return { route: { ...route, dimensions: 384, auth: "none", model_dir: dir } };
  }
  if (kind === "plan") {
    if (draft.profile && !identifier.test(draft.profile)) return issue("profile", "fileIdError");
    return { route: { ...route, profile: draft.profile || "default" } };
  }
  if (kind === "compatible") {
    if (!endpoint(draft.base_url)) return issue("base_url", "fileUrlError");
    if (draft.auth !== "system" && draft.auth !== "none") return issue("auth", "fileInvalidChoice");
    route.base_url = draft.base_url;
    route.auth = draft.auth;
  }
  if (purpose === "embed") {
    const dimensions = positiveInteger(draft.dimensions, 1, 8192);
    if (!dimensions) return issue("dimensions", "fileDimensionError");
    route.dimensions = dimensions;
  } else {
    const maxOutput = positiveInteger(draft.max_output_tokens, 32, 65_536);
    if (!maxOutput) return issue("max_output_tokens", "fileOutputError");
    if (draft.format !== "json_schema" && draft.format !== "json_object")
      return issue("format", "fileInvalidChoice");
    route.max_output_tokens = maxOutput;
    route.format = draft.format;
  }
  const input = rateMicros(draft.input);
  const output = rateMicros(draft.output);
  if (input == null) return issue("input", "fileRateError");
  if (kind === "api" && !input) return issue("input", "filePositiveRate");
  if (output == null) return issue("output", "fileRateError");
  if (kind === "api" && purpose !== "embed" && !output) return issue("output", "filePositiveRate");
  return { route: { ...route, input_micros: input, output_micros: output } };
}

export function compileCatalog(
  drafts: RouteDraft[],
): { text: string; routes: CatalogRoute[] } | { issue: CatalogIssue } {
  const reject = (code: CatalogIssue["code"]) => ({ issue: { field: "id", code } as const });
  if (!drafts.length || drafts.length > maxRoutes) return reject("fileLimitError");
  const seen = new Set<string>();
  const routes: CatalogRoute[] = [];
  for (const draft of drafts) {
    const compiled = compileRoute(draft);
    if ("issue" in compiled) return compiled;
    if (seen.has(compiled.route.id)) return reject("fileDuplicate");
    seen.add(compiled.route.id);
    routes.push(compiled.route);
  }
  const text = JSON.stringify({ routes }, null, 2) + "\n";
  if (new TextEncoder().encode(text).byteLength > maxBytes) return reject("fileBytesError");
  return { routes, text };
}
