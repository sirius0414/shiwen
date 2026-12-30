export type Locale = "zh-CN" | "en";
export type Page = "today" | "questions" | "knowledge" | "review" | "settings";
export type Route = {
  page: Page;
  id?: string;
  version?: string;
  fromReview?: boolean;
  query?: string;
  day?: string;
  topic?: string;
  topicQuery?: string;
  topicOffset?: number;
  status?: string;
  domain?: string;
};
export type Session = {
  temporary?: boolean;
  authenticated: boolean;
  demo: boolean;
  setup: boolean;
  code_required: boolean;
  has_demo?: boolean;
};
export type Source = "chat" | "work" | "codex" | "side" | "snapshot";
// A server grant may keep older records visible without a desktop history reader.
export function noHistoryReader(source: string) {
  return source === "chat" || source === "work";
}

export function canRecheck(source: Source) {
  return source === "codex" || source === "side";
}

export type PendingCheck = { day: string; start: number; stop: number; requested_at: number };
export type Coverage = {
  backfills?: PendingCheck[];
  due_at?: number | null;
  schedule?: "incremental" | "daily" | "manual" | "paused" | "disabled" | "unavailable";
  scope_id: string;
  label: string;
  kind: Source;
  device_id: string | null;
  device_label: string | null;
  status: string;
  last_seen: number | null;
  last_success: number | null;
  gaps?: { start: number; stop: number }[];
  start: number | null;
  stop: number | null;
  reason: string;
  complete: boolean;
};
export type Today = {
  practice_checks?: number;
  day: string;
  yesterday: string;
  stats: {
    messages: number;
    requests: number;
    context: number;
    questions: number;
    knowledge: number;
    repeated: number;
    conflicts: number;
    backfilled: number;
  };
  coverage: Coverage[];
  reviews: Review[];
  highlights: Question[];
  matches: Match[];
  gaps: Gap[];
  pending: number;
};
export type SearchMatch = { relation: string; differences: string[] };
export interface Question {
  scope_label?: string;
  pending_update?: boolean;
  search_match?: SearchMatch;
  id: string;
  scope_id: string;
  source: Source;
  thread_id: string;
  message_id: string;
  title: string;
  text: string;
  sent_at: number | null;
  precision: string;
  day?: string | null;
  received_at: number;
  branch?: string;
  turn_id?: string;
  revision?: number;
  archived: boolean;
  kind: "question" | "request" | "context";
  domain: string;
  scene: string;
  manual_domain?: boolean;
  manual_scene?: boolean;
  complete: boolean;
  status: string;
  knowledge_ids: string[];
}
export interface QuestionDetail extends Question {
  edit_revision?: string | null;
  answers: Evidence[];
  other_answers?: Evidence[];
  parts: {
    id: string;
    question: string;
    knowledge_id: string | null;
    scope?: string | null;
    pending_update?: boolean;
  }[];
  origins: { device_label: string; seen_at: number }[];
  matches: Match[];
}
export type Match = {
  previous_knowledge_id?: string | null;
  current_knowledge_id?: string | null;
  previous_version_id?: string | null;
  current_version_id?: string | null;
  practice_id?: string | null;
  practice_version_id?: string | null;
  separated?: boolean;
  id: string;
  current_id: string;
  previous_id: string;
  question: string;
  previous_question: string;
  sent_at: number | null;
  precision?: string;
  previous_precision?: string;
  previous_at: number | null;
  source: Source;
  previous_source: Source;
  relation: string;
  reason: string;
  decision: string | null;
};
export type List<T> = { items: T[]; total: number; limited?: boolean };
export type FactStatus =
  "pending" | "confirmed" | "conflict" | "stale" | "invalid" | "updated" | "missing" | "review";
export type Preference = "auto" | "important" | "reference" | "once";
export interface Version {
  id: string;
  historical?: boolean;
  question: string;
  answer: string;
  conditions: string;
  exceptions: string;
  reason: string;
  scope: string;
  status: FactStatus;
  created_at: number;
  evidence: Evidence[];
}
export interface Knowledge extends Omit<Version, "created_at" | "evidence"> {
  source?: Source;
  scope_label?: string;
  pending_update?: boolean;
  search_match?: SearchMatch;
  scope_id: string;
  domain: string;
  scene: string;
  first_at: number | null;
  last_at: number | null;
  ask_count: number;
  eligible: boolean;
  preference: Preference;
  version_id: string;
  note: string;
}
export type AnswerCheck = { judgment: "yes" | "no" | "uncertain"; checked_at: number };
export interface KnowledgeDetail extends Knowledge {
  answer_caution?: string | null;
  answer_checkable?: boolean;
  answer_check_blocked?: "duplicate" | "unknown_usage" | null;
  answer_check?: AnswerCheck | null;
  versions: Version[];
  questions: Question[];
  relations: Relation[];
}
export type Evidence = {
  id: string;
  usage?: string;
  revision: number;
  branch: string;
  start: number;
  end: number;
  role: string;
  text: string;
  sent_at: number | null;
  precision?: string;
  day?: string | null;
  thread_id: string;
  message_id: string;
  source: Source;
  complete: boolean;
};
export type TopicIndexItem = {
  pending_update?: boolean;
  id: string;
  title: string;
  updated_at: number;
  scope_id: string;
};
export type TopicDirectory = { items: TopicIndexItem[]; offset: number; total: number; limit: number };
export type TopicReference = { id: string; title: string; scope_id: string; knowledge_ids: string[] };
export type Wiki = {
  topic_available?: boolean;
  topic_pending_update?: boolean;
  topic_revision?: string;
  directory?: TopicDirectory;
  references?: TopicReference[];
  topics: Topic[];
  gaps: Gap[];
  relations: Relation[];
  undo?: { id: string; scope_id: string; kind: string; at: number; revision: string }[];
};
export type WikiEntry = Pick<
  Knowledge,
  "id" | "question" | "answer" | "status" | "scope" | "conditions" | "exceptions" | "pending_update"
> & {
  version_id: string;
  kind: "principle" | "method" | "fact" | "advice" | "observation" | "temporary" | "open";
  origin: "rules" | "model" | "manual";
  reason: string;
  updated_at: number;
  verified: boolean;
  source_count: number;
  context_question?: string;
  verbatim?: boolean;
  note?: string;
  changed_fields?: string[];
  previous_version_id?: string | null;
};
export type TopicSection = {
  kind: "principles" | "methods" | "scenarios" | "observations" | "open";
  title: string;
  knowledge_ids: string[];
};
export type Topic = {
  pending_update?: boolean;
  sections: TopicSection[];
  id: string;
  scope_id: string;
  revision: string;
  manual: boolean;
  confirmed: boolean;
  changes: { kind: string; at: number; count: number; knowledge_id?: string; version_id?: string }[];
  title: string;
  summary: string;
  practice_ids?: string[];
  knowledge_ids: string[];
  updated_at: number;
  entries: WikiEntry[];
  has_more: boolean;
};
export type Gap = {
  id: string;
  knowledge_id: string;
  title: string;
  reason: string;
  possible_explanations?: string[];
};
export type Relation = {
  from_version_id: string;
  to_version_id: string;
  revision: string;
  review?: {
    origin: "owner" | "model";
    from_version_id: string;
    to_version_id: string;
    needs_review: boolean;
  } | null;
  id: string;
  from_id: string;
  to_id: string;
  from_question?: string;
  to_question?: string;
  kind: string;
  reason: string;
  confirmed: boolean;
  boundary?: string;
  cycle?: boolean;
};
export function isReadyForReview(item: Review) {
  return !item.grade && !item.stale && !item.deferred;
}
export type Grade = "independent" | "assisted" | "miss";
export type Kind = "recall" | "explain" | "compare" | "apply" | "counterexample" | "transfer";
export type Action = "hint" | "hint2" | "reveal" | "skip" | "resume" | Grade;
type TimePrecision = "turn" | "message" | null;
export type Review = {
  source_precision?: TimePrecision;
  last_precision?: TimePrecision;
  format_reason?: "advance" | "retry" | "simplify" | "consolidate" | null;
  id: string;
  knowledge_id: string;
  version_id: string;
  day: string;
  kind: Kind;
  prompt: string;
  domain: string;
  scene: string;
  ask_count: number;
  reason: string;
  last_at: number | null;
  verified: boolean;
  hint: string | null;
  has_hint2?: boolean;
  hint2?: string | null;
  hint2_at?: number | null;
  equivalents?: string[];
  answer: string | null;
  conditions: string | null;
  exceptions: string | null;
  deferred: boolean;
  grade: Grade | null;
  answered_at: number | null;
  version: number;
  due: number | null;
  stale: boolean;
  offered_at: number;
  source_at: number | null;
  hint_at: number | null;
  revealed_at: number | null;
  predicted: number | null;
  via: string | null;
  source: Source;
  thread_id: string;
  message_id: string;
  changes?: { at: number; grade: Grade; version: number; via: "web" | "codex" }[];
};
export type MemoryItem = {
  first_precision?: TimePrecision;
  last_precision?: TimePrecision;
  last_asked_precision?: TimePrecision;
  last_asked_at?: number | null;
  knowledge_id: string;
  version_id: string;
  question: string;
  domain: string;
  ask_count: number;
  first_at: number | null;
  last_at: number | null;
  eligible: boolean;
  important: boolean;
  graded_days: number;
  last_grade: Grade | null;
  last_review_at: number | null;
  due: number | null;
  probability: number | null;
};
export type ReportGroup = {
  knowledge_id: string;
  version_id: string;
  question: string;
  kind: Kind;
  review_ids: string[];
  repeated: boolean;
  improved: boolean;
  needs_help: boolean;
};
export type Memory = {
  day: string;
  domains: {
    domain: string;
    total: number;
    untested: number;
    due: number;
    misses: number;
    completed: number;
    estimated: number;
    unknown: number;
  }[];
  items: MemoryItem[];
  next_offset: number | null;
  report: {
    start: number;
    stop: number;
    practiced: number;
    repeated: number;
    improved: number;
    unverified: number;
    needs_help: number;
    days: number;
    attempts: number;
    unanswered: number;
    calibration: {
      kind: Kind;
      hinted: boolean;
      lower: number;
      upper: number;
      samples: number;
      expected: number;
      observed: number;
      independent: number;
      same_day: boolean;
      model: string;
    }[];
    outcomes: {
      kind: Kind;
      hinted: boolean;
      same_day: boolean;
      samples: number;
      independent: number;
      assisted: number;
      miss: number;
      observed: number;
    }[];
    groups: ReportGroup[];
    retired: ReportGroup[];
    retired_attempts: number;
  };
};
export type Timeline = {
  knowledge_id: string;
  version_id: string | null;
  probability: number | null;
  graded_days: number;
  curve: { at: number; probability: number }[];
  reviews: Review[];
  events: {
    precision?: TimePrecision;
    at: number;
    kind: string;
    review_id: string | null;
    version_id: string | null;
    message_id?: string | null;
  }[];
};
export type Settings = {
  paused: boolean;
  mode: "incremental" | "daily";
  interval_minutes: number;
  daily_time: string;
  background: boolean;
  reminders: boolean;
  remind_time: string;
  limit: number;
  minutes: number;
  focus: string;
  focus_scene: string;
  focus_start: number | null;
  focus_stop: number | null;
  confirmed_only: boolean;
  locale: Locale;
};
export type Scope = {
  id: string;
  kind: Source;
  label: string;
  account: string;
  workspace: string;
  project: string;
  revision: number;
  enabled: boolean;
  paused: boolean;
  lookup: boolean;
  allow_model: boolean;
  retention: "body" | "summary";
  first_at: number;
};
export type DeviceState = "pending" | "expired" | "paired" | "revoked";
export type Device = {
  state?: DeviceState;
  expires_at?: number | null;
  id: string;
  label: string;
  enabled: boolean;
  last_seen: number | null;
  scope_ids: string[];
  permissions: string[];
};
export type Pairing = { device_id: string; code: string; expires_at: number };
export type JobContext = { triggers: string[]; outcome: string; turns: number; total_bytes: number };
export type Job = {
  can_retry: boolean;
  question_id?: string | null;
  context?: JobContext | null;
  id: string;
  kind: string;
  state: string;
  scope_id: string;
  attempts: number;
  reason: string;
  next_at: number;
  updated_at: number;
};
export type ExclusionReceipt = {
  id: string;
  kind: "thread" | "knowledge" | "part" | "claim" | "unknown";
  created_at: number | null;
  scope_label?: string;
};
export type Admin = {
  practice_checks?: number;
  browser_sessions: number;
  server_time: number;
  delivery: { day: string; channel: string; claimed_at: number; delivered_at: number | null } | null;
  config: Settings;
  scopes: Scope[];
  devices: Device[];
  coverage: Coverage[];
  jobs: Job[];
  backup: {
    configured: boolean;
    enabled: boolean;
    last_at: number | null;
    status: string;
    interval_days: number;
    keep: number;
    last_attempt: number | null;
    next_due: number | null;
    error: string | null;
  };
  exclusions: (ExclusionReceipt & { scope_id: string; thread_id: string })[];
};
export type Operation = "generate" | "verify" | "embed";
export const reasoningEfforts = ["none", "minimal", "low", "medium", "high", "xhigh", "max"] as const;
export type ReasoningEffort = (typeof reasoningEfforts)[number];
export type ModelConfig = Record<Operation, string | null> & {
  background: boolean;
  allow_paid: boolean;
  allow_plan: boolean;
  daily_calls: number;
  calls_per_minute: number;
  daily_cost_micros: number;
  on_limit: "pause" | "rules";
};
export type Models = {
  config: ModelConfig;
  can_remember?: boolean;
  trial_reconnect?: {
    preview_id: string;
    groups: number;
    other_sources: number;
    sources: string[];
  };
  routes: {
    id: string;
    connection?: {
      label: string;
      protocol: "responses" | "chat";
      reasoning_effort?: ReasoningEffort | null;
      base_url: string;
      remember: boolean;
      format: "json_schema" | "json_object";
      version: string;
      unpriced: boolean;
    };
    kind: "api" | "compatible" | "plan" | "local";
    input_micros: number | null;
    output_micros: number | null;
    model: string;
    display_name?: string;
    profile?: string | null;
    operations: Operation[];
    paid: boolean;
    ready: boolean;
  }[];
  usage: {
    unpriced?: number;
    day: string;
    calls: number;
    attempts_last_minute: number;
    cost_micros: number;
    uncertain: number;
    input_tokens: number;
    output_tokens: number;
  };
  revision: number;
  last_code: string | null;
};
export type Impact = {
  separations: number;
  detached_separations: number;
  evidence: number;
  indexes: number;
  days: number;
  jobs: number;
  preserved: number;
  mirrors: number;
  disabled_mirrors: number;
  token: string;
  summary: string;
  messages: number;
  knowledge: number;
  versions: number;
  reviews: number;
  relations: number;
};
