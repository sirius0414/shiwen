import type { Locale, Models, Source } from "./models";

export const buckets = ["concept", "project", "context", "conflict", "unmapped"] as const;
export const ratings = ["useful", "unnecessary", "missing", "incorrect", "uncertain"] as const;
export type Recipient = Models["routes"][number];
export type TrialSource = { id: string; kind: Source; label: string; revision: number };
export type Group = {
  id: string;
  position: number;
  bucket: (typeof buckets)[number];
  label: string;
  source: Source;
  pages: number;
  messages: number;
  protected: number;
  window: number;
  intact: number;
  context_only: number;
  excerpts: number;
  turns: number;
  state: "queued" | "held" | "done" | "stale";
  totals: Record<string, number>;
  previous_totals?: Record<string, number>;
  review: (typeof ratings)[number] | "";
  input_bound: number;
  reservation: number;
  steps: number;
  scans: number;
};
export type Batch = {
  id: string;
  mode: "sample" | "all";
  material: "stored" | "filtered";
  window: { index: number; total: number; first: number; last: number };
  available: number;
  held: Record<string, number>;
  language: Locale;
  policy: number;
  requested: number;
  created: number;
  skipped: Record<string, number>;
  cursor: number;
  max_cost: number;
  max_calls: number;
  lease_until: number;
  busy: boolean;
  blocked_group: string | null;
  timeout_retry?: {
    position: number;
    stage: "read" | "context" | "draft";
    started_at: number;
    elapsed_ms: number;
    confirmation: string;
  };
  state: "preview" | "active" | "paused" | "complete";
  groups: Group[];
  reason: string;
  preview_id: string;
  retry_after?: number;
  usage: Usage;
  previous_usage?: Usage | null;
  repeatable?: boolean;
  organized?: boolean;
};
export type Usage = {
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_micros: number;
  reading: number;
  synthesis: number;
  supplements: number;
  uncertain: number;
};
export type Home = { sources: TrialSource[]; batch: Batch | null };
export type Excerpt = {
  ref: string;
  turn: number;
  role: "user" | "assistant";
  text: string;
  start: number;
  end: number;
  omitted?: boolean;
  follows?: boolean;
  context_only?: boolean;
};
export type Form = "concept" | "method" | "reference";
export type Decision = {
  form?: Form;
  combined?: number;
  status: "draft" | "reference" | "record" | "project" | "need" | "conflict";
  via: "read" | "copy" | "draft";
  focus: string;
  title?: string;
  question?: string;
  matches?: string[];
  refs: string[];
  need: string[];
  reason: string;
  claims?: {
    kind: "answer" | "reason" | "step" | "condition" | "exception";
    basis: "assistant" | "personal" | "both";
    text: string;
    evidence: { ref: string; start: number; end: number }[];
  }[];
  checks?: { id: string; result: "applied" | "different_scope" | "unresolved"; refs: string[] }[];
  issue?: string;
};
export type Detail = {
  decisions: string[];
  parts: Excerpt[];
  approvals: Record<string, string>;
  pages: { packet: string; upper: number; core: string[]; background: Excerpt[] }[];
  old: {
    knowledge_id: string;
    status: string;
    question: string;
    answer: string;
    conditions: string;
    exceptions: string;
    preference: "auto" | "once" | "important" | "reference";
    manual: number;
    pinned: number;
    eligible: number;
  }[];
  usage: Usage;
  previous?: { report: Report; review: Group["review"]; usage: Usage; parts: Excerpt[] | null };
  report: Report | null;
};
export type Report = {
  items: Decision[];
  changes: { effect: string; source: string[]; target: string[] }[];
  issues: string[];
  diagnostics?: {
    stage: "read" | "context" | "draft";
    packet: string;
    units?: string[];
    cause: string;
    outcome: "local" | "held" | "retried" | "recovered" | "split";
    field: string;
  }[];
};
export const endpoint = "/distillation";
export function pendingWindow(batch: Batch) {
  return batch.groups.filter((g) => g.state === "queued" && g.window === batch.window.index);
}

export function groupStatus(group: Group, batch: Batch) {
  if (group.totals.unconfirmed) return "trialSkippedGroup";
  if (group.id === batch.blocked_group) return "trialUnconfirmed";
  if (group.review) return `trialRate_${group.review}` as const;
  return (
    {
      queued: "trialQueue",
      done: "trialDone",
      held: "trialHeld",
      stale: "trialStale",
    } as const
  )[group.state];
}

export function amounts(batch: Batch) {
  const total = (fn: (g: Group) => number) => batch.groups.reduce((sum, g) => sum + fn(g), 0);
  const metric = (key: string) => total((g) => g.totals[key] ?? 0);
  return {
    size: batch.groups.length,
    intact: total((g) => g.intact),
    background: total((g) => g.context_only),
    restored: total((g) => g.protected),
    excerpts: total((g) => g.excerpts),
    pages: total((g) => g.pages),
    bound: total((g) => g.input_bound),
    cost: total((g) => g.reservation),
    done: total((g) => Number(g.state === "done" || (g.state === "held" && !g.totals.unconfirmed))),
    skipped: metric("unconfirmed"),
    pending: total((g) => Number(g.state === "queued")),
    graded: total((g) => Number(!!g.review)),
    draft: metric("draft"),
    reference: metric("reference"),
    copy: metric("excerpts"),
    record: metric("record"),
    project: metric("project"),
    need: metric("need"),
    conflict: metric("conflict"),
  };
}
