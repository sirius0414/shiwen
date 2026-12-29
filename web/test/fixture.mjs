import { expect, test as base } from "@playwright/test";
import { fileURLToPath } from "node:url";

const ago = 1749456000;
const question = "为什么月球总是同一面朝向地球？";
const answer = "月球自转和绕地球公转的周期相同。";
export function fixtures() {
  const item = {
    id: "q1",
    scope_id: "s1",
    source: "codex",
    thread_id: "thread1",
    message_id: "m1",
    title: "月球的运动",
    text: question,
    sent_at: ago,
    received_at: ago,
    precision: "message",
    archived: false,
    kind: "question",
    domain: "天文学",
    scene: "观测",
    complete: true,
    status: "done",
    knowledge_ids: ["k1"],
  };
  const evidence = {
    id: "e1",
    revision: 1,
    branch: "",
    start: 0,
    end: Array.from(answer).length,
    role: "assistant",
    text: answer,
    sent_at: ago,
    thread_id: "thread1",
    message_id: "m2",
    source: "codex",
    complete: true,
  };
  const entry = {
    id: "k1",
    scope_id: "s1",
    question,
    answer,
    conditions: "从地球表面观察。",
    exceptions: "月球天平动会改变可见范围。",
    reason: "",
    scope: "地月系统",
    status: "confirmed",
    domain: "天文学",
    scene: "观测",
    first_at: ago,
    last_at: ago,
    ask_count: 2,
    eligible: true,
    preference: "auto",
    version_id: "v1",
    note: "",
  };
  const version = { ...entry, id: "v1", created_at: ago, evidence: [evidence] };
  const review = {
    id: "r1",
    knowledge_id: "k1",
    version_id: "v1",
    day: "2025-06-10",
    kind: "explain",
    prompt: question,
    domain: "天文学",
    scene: "观测",
    ask_count: 2,
    reason: "repeated",
    last_at: ago,
    verified: true,
    hint: null,
    answer: null,
    conditions: null,
    exceptions: null,
    deferred: false,
    grade: null,
    answered_at: null,
    version: 1,
    due: null,
    stale: false,
    offered_at: ago + 86400,
    source_at: ago,
    hint_at: null,
    revealed_at: null,
    predicted: null,
    via: null,
    source: "codex",
    thread_id: "thread1",
    message_id: "m1",
  };
  const scope = {
    id: "s1",
    kind: "codex",
    label: "观测笔记",
    account: "observer",
    workspace: "archive",
    project: "night",
    revision: 1,
    enabled: true,
    paused: false,
    lookup: false,
    allow_model: false,
    retention: "body",
    first_at: ago,
  };
  const device = {
    id: "d1",
    label: "Desk",
    enabled: true,
    last_seen: ago,
    scope_ids: ["s1"],
    permissions: ["sync"],
  };
  const coverage = [
    {
      scope_id: "s1",
      label: scope.label,
      kind: scope.kind,
      device_id: "d1",
      device_label: device.label,
      status: "success",
      last_seen: ago,
      last_success: ago,
      start: ago - 120,
      stop: ago,
      reason: "",
      complete: true,
    },
  ];
  const gap = {
    id: "g1",
    knowledge_id: "k1",
    title: "月球天平动",
    reason: "已有记录提到了这个现象，尚未解释成因。",
  };
  const prompts = [question, "为什么会发生月食？", "How can I spot Jupiter?"];
  const questions = prompts.map((text, i) => ({ ...item, id: "q" + (i + 1), text }));
  const today = {
    day: review.day,
    yesterday: "2025-06-09",
    stats: {
      messages: 3,
      questions: 3,
      context: 0,
      requests: 0,
      knowledge: 1,
      repeated: 1,
      conflicts: 0,
      backfilled: 0,
    },
    coverage,
    reviews: prompts.map((prompt, i) => ({ ...review, id: "r" + (i + 1), prompt })),
    highlights: questions,
    matches: [],
    gaps: [gap],
    pending: 0,
  };
  const config = {
    paused: false,
    mode: "incremental",
    interval_minutes: 60,
    daily_time: "07:00",
    background: false,
    reminders: false,
    remind_time: "08:00",
    limit: 3,
    minutes: 5,
    focus: "",
    focus_scene: "",
    focus_start: null,
    focus_stop: null,
    confirmed_only: false,
    locale: "zh-CN",
  };
  const memory = {
    day: review.day,
    domains: [
      {
        domain: entry.domain,
        total: 1,
        untested: 1,
        due: 0,
        misses: 0,
        completed: 0,
        estimated: 0,
        unknown: 1,
      },
    ],
    items: [
      {
        knowledge_id: entry.id,
        ...entry,
        graded_days: 0,
        last_grade: null,
        last_review_at: null,
        due: null,
        probability: null,
      },
    ],
    next_offset: null,
    report: {
      start: ago - 604800,
      stop: ago + 86400,
      practiced: 0,
      repeated: 0,
      improved: 0,
      unverified: 0,
      needs_help: 0,
      days: 0,
      attempts: 0,
      unanswered: 1,
      calibration: [],
      outcomes: [],
      groups: [],
      retired: [],
      retired_attempts: 0,
    },
  };
  const modelConfig = {
    generate: null,
    verify: null,
    embed: null,
    background: false,
    allow_paid: false,
    allow_plan: false,
    daily_calls: 0,
    calls_per_minute: 1,
    daily_cost_micros: 0,
    on_limit: "pause",
  };
  const usage = {
    day: review.day,
    calls: 0,
    attempts_last_minute: 0,
    cost_micros: 0,
    uncertain: 0,
    input_tokens: 0,
    output_tokens: 0,
  };
  return {
    "/session": { authenticated: true, demo: false, setup: false, code_required: false, has_demo: true },
    "/today": today,
    "/knowledge": { items: [entry], total: 1 },
    "/questions": { items: questions, total: 3 },
    "/questions/q1": {
      ...item,
      edit_revision: "a".repeat(64),
      answers: [evidence],
      parts: [{ id: "part1", question, knowledge_id: "k1" }],
      origins: [{ device_label: device.label, seen_at: ago }],
      matches: [],
    },
    "/knowledge/k1": { ...entry, versions: [version], questions: [item], relations: [] },
    "/wiki": {
      topics: [
        {
          id: "t1",
          scope_id: "s1",
          revision: "1",
          manual: false,
          confirmed: true,
          changes: [],
          title: "地月系统",
          summary: "从地球观察月球的运动。",
          knowledge_ids: ["k1"],
          updated_at: ago,
          entries: [entry],
          has_more: false,
        },
      ],
      relations: [],
      gaps: [gap],
    },
    "/review": memory,
    "/review/k1": {
      knowledge_id: "k1",
      version_id: "v1",
      probability: null,
      graded_days: 0,
      curve: [],
      reviews: [review],
      events: [{ at: ago, kind: "asked", review_id: null, version_id: "", message_id: "q1" }],
    },
    "/settings": {
      config,
      browser_sessions: 1,
      server_time: ago,
      delivery: null,
      coverage,
      scopes: [scope],
      devices: [device],
      jobs: [],
      backup: { configured: false, enabled: false, last_at: null, status: "unconfigured" },
      exclusions: [],
    },
    "/categories": { domains: ["天文学"], scenes: ["观测"] },
    "/models": { config: modelConfig, usage, routes: [], last_code: null, revision: 3 },
  };
}

export const test = base.extend({
  library: async ({ page }, use) => {
    const faults = [];
    const requests = [];
    const data = fixtures();
    const handlers = new Map();
    page.on("pageerror", (error) => faults.push(error.name));
    await page.route("**/*", async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== "https://shiwen.invalid") {
        faults.push("outbound request");
        return route.abort();
      }
      const path = url.pathname.replace(/^\/demo(?=\/)/, "");
      if (path.startsWith("/api/")) {
        const key = path.slice(4);
        if (request.headers()["x-shiwen"] !== "1") faults.push("missing request header");
        requests.push({ method: request.method(), key });
        if (handlers.has(key)) return handlers.get(key)(route);
        if (!Object.hasOwn(data, key)) {
          faults.push("unexpected endpoint " + key);
          return route.fulfill({ status: 404, json: { code: "not_found" } });
        }
        return route.fulfill({ json: data[key] });
      }
      if (
        path !== "/" &&
        path !== "/mark.svg" &&
        path !== "/licenses.md" &&
        !/^\/assets\/[a-zA-Z0-9_.-]+$/.test(path)
      )
        return route.abort();
      return route.fulfill({
        path: fileURLToPath(new URL("../dist" + (path === "/" ? "/index.html" : path), import.meta.url)),
      });
    });
    await use({ data, requests, handlers });
    expect(faults).toEqual([]);
  },
});

export async function openPage(page, path = "/") {
  await page.goto(path);
  await expect(page.locator("h1")).toBeVisible();
  await settle(page);
}
export async function settle(page) {
  await expect(page.locator(".loading")).toHaveCount(0);
  await expect(page.locator(".spin")).toHaveCount(0);
  await page.evaluate(() => document.fonts.ready);
}
export async function selectPage(page, name) {
  await page.locator('nav a[href="#' + name + '"]').click();
  await expect(page.locator('nav a[aria-current="page"]')).toHaveAttribute("href", "#" + name);
  await settle(page);
}
export async function checkPage(page) {
  await expect(page.locator('[role="alert"]')).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText("NaN");
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  expect(overflow).toBeLessThanOrEqual(1);
}
