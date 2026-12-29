import { expect } from "@playwright/test";
import { checkPage, openPage, settle, test } from "./fixture.mjs";

test("checks inclusive Beijing dates and delivery confirmation independently", async ({ page, library }) => {
  const settings = library.data["/settings"];
  settings.delivery = { day: "2025-06-10", channel: "codex", claimed_at: 1749456200, delivered_at: null };
  let sent;
  library.handlers.set("/settings", (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: settings });
    sent = route.request().postDataJSON();
    Object.assign(settings.config, sent);
    settings.delivery.delivered_at = 1749456250;
    return route.fulfill({ json: settings.config });
  });
  await openPage(page, "/#settings");
  await page.getByRole("button", { name: "Sync & practice" }).click();
  await expect(page.locator(".options")).toContainText("Delivery not yet confirmed");
  await page.locator("select[name=focus]").selectOption("天文学");
  await page.locator("select[name=focus_scene]").selectOption("观测");
  await page.locator("input[name=focus_start]").fill("2025-12-31");
  await page.locator("input[name=focus_end]").fill("2026-01-01");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.locator(".options")).toContainText("Delivery confirmed");
  expect(sent).toEqual({
    focus: "天文学",
    focus_scene: "观测",
    focus_start: Date.UTC(2025, 11, 30, 16) / 1000,
    focus_stop: Date.UTC(2026, 0, 1, 16) / 1000,
  });
  await expect(page.locator("input[name=focus_start]")).toHaveValue("2025-12-31");
  await expect(page.locator("input[name=focus_end]")).toHaveValue("2026-01-01");
  await page.locator(".head-tools .lang").click();
  await expect(page.locator(".options")).toContainText("已确认送达");
  await checkPage(page);
});

test("refuses to replay a permission change after another device edits the source", async ({
  page,
  library,
}) => {
  const scope = library.data["/settings"].scopes[0];
  scope.kind = "chat";
  const changes = [];
  library.handlers.set("/scopes/" + scope.id, (route) => {
    changes.push(route.request().postDataJSON());
    scope.revision += 1;
    scope.enabled = false;
    return route.fulfill({ status: 409, json: { code: "grant_changed" } });
  });
  await openPage(page, "/#settings");
  await page.getByRole("button", { name: "Manage source" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.locator("input[name=lookup]").check();
  await expect(dialog).toContainText("current Codex conversation");
  await expect(dialog).toContainText("can’t recall delivered excerpts");
  await dialog.getByRole("button", { name: "Save", exact: true }).click();
  await expect(dialog.getByRole("alert")).toContainText("Permissions changed");
  await expect(dialog.getByRole("button", { name: "Save", exact: true })).toBeDisabled();
  await page.keyboard.press("Escape");
  await expect(page.locator(".setting-row .chip").first()).toHaveText("Chat · Off");
  await page.getByRole("button", { name: "Manage source" }).click();
  await expect(dialog.locator("input[name=lookup]")).not.toBeChecked();
  await expect(dialog.locator("input[name=enabled]")).not.toBeChecked();
  expect(changes).toEqual([{ expected_revision: 1, lookup: true }]);
});

test("drops the active answer and draft after the server withdraws access", async ({ page, library }) => {
  const data = library.data["/today"];
  const question = data.reviews[0];
  const saved = { ...data };
  library.handlers.set("/review/" + question.id, (route) => {
    Object.assign(data, { reviews: [], coverage: [], highlights: [], matches: [], gaps: [] });
    return route.fulfill({ status: 403, json: { code: "scope_denied" } });
  });
  await openPage(page);
  await page.locator(".practice textarea").fill("Unsubmitted reasoning");
  await page.getByRole("button", { name: "Show answer" }).click();
  await expect(page.getByRole("alert")).toContainText("Drafts were cleared");
  await expect(page.locator(".cover")).toBeVisible();
  await expect(page.locator("body")).not.toContainText(question.prompt);
  await expect(page.locator(".grade-choices")).toHaveCount(0);
  await page.getByRole("alert").locator("button").click();
  Object.assign(data, saved);
  await page.locator(".head-tools .refresh").click();
  await expect(page.locator(".practice textarea")).toHaveValue("");
  await checkPage(page);
});

test("separates the match relationship from evidence and recorded self-assessment", async ({
  page,
  library,
}) => {
  const data = library.data["/today"];
  const match = {
    id: "pair",
    previous_id: "q0",
    current_id: "q1",
    question: data.highlights[0].text,
    previous_question: "Why does the Moon always face us?",
    previous_at: 1749456000 - 86400,
    sent_at: 1749456000,
    source: "chat",
    previous_source: "codex",
    relation: "different_context",
    reason: "semantic,environment,quantity",
    decision: null,
  };
  data.matches = [match];
  let sent;
  library.handlers.set("/matches/pair", (route) => {
    sent = route.request().postDataJSON();
    match.decision = sent.decision;
    return route.fulfill({ json: { ok: true } });
  });
  await openPage(page);
  await page.locator(".again button").first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Different context");
  await expect(dialog).toContainText("Similar meaning · Environment · Quantities or units");
  await expect(dialog).toContainText("don’t tell us whether you forgot");
  await dialog.getByRole("button", { name: "Just checking" }).click();
  await expect(page.locator(".again")).toContainText("Just checking");
  expect(sent).toEqual({ decision: "confirm" });
  expect(library.requests.some((r) => r.key.startsWith("/review/"))).toBeFalsy();
  await page.locator(".head-tools .lang").click();
  await page.locator(".again button").first().click();
  await expect(dialog).toContainText("场景不同");
  await expect(dialog).toContainText("语义相近 · 使用环境 · 数量或单位");
});

test("confirms the proposed direction and boundary while rejecting cycles", async ({ page, library }) => {
  const link = {
    id: "suggestion",
    from_id: "k2",
    to_id: "k1",
    from_version_id: "v2",
    to_version_id: "v1",
    revision: "a".repeat(64),
    kind: "prerequisite",
    reason: "Requires lunar orbits",
    boundary: "In the Earth–Moon system",
    confirmed: false,
    from_question: "What is an orbit?",
    to_question: "What is synchronous rotation?",
  };
  library.data["/wiki"].relations = [
    link,
    {
      ...link,
      id: "blocked",
      from_id: "k1",
      to_id: "k2",
      from_version_id: "v1",
      to_version_id: "v2",
      cycle: true,
    },
  ];
  let sent;
  library.handlers.set("/relations", (route) => {
    sent = route.request().postDataJSON();
    link.confirmed = true;
    return route.fulfill({ json: { id: link.id } });
  });
  await openPage(page, "/#knowledge");
  const rows = page.locator(".linked");
  const confirm = page.getByRole("button", { name: "Confirm link" });
  await expect(confirm).toHaveCount(2);
  await expect(rows.first()).toContainText("What is an orbit?");
  await expect(rows.first()).toContainText(link.boundary);
  await expect(confirm.last()).toBeDisabled();
  await confirm.first().click();
  await expect(confirm).toHaveCount(1);
  expect(sent).toEqual({
    from_id: "k2",
    to_id: "k1",
    from_version_id: "v2",
    to_version_id: "v1",
    expected_link: link.revision,
    kind: link.kind,
    reason: link.reason,
    boundary: link.boundary,
  });
  await settle(page);
  await checkPage(page);
});

test("keeps unsaved corrections in a bilingual editor while a localized projection refreshes", async ({
  page,
  library,
}) => {
  const entry = library.data["/knowledge/k1"];
  await openPage(page, "/#knowledge");
  await page.locator(".chapter button").last().click();
  await page.getByRole("button", { name: "Edit answer" }).click();
  const dialog = page.getByRole("dialog");
  const except = dialog.locator("textarea[name=exceptions]");
  await expect(except).toHaveValue(entry.exceptions);
  await except.fill("A correction to the exceptions.");
  await dialog.locator(".lang").click();
  await settle(page);
  await expect(dialog).toContainText("修正结论");
  await expect(except).toHaveValue("A correction to the exceptions.");
  await dialog.locator(".lang").click();
  await settle(page);
  await expect(except).toHaveValue("A correction to the exceptions.");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: "Edit answer" })).toBeFocused();
  expect(library.requests.filter((r) => r.method === "PATCH")).toHaveLength(0);
});

test("describes local context decisions and shows the progression reason without a score", async ({
  page,
  library,
}) => {
  library.data["/today"].reviews[0].format_reason = "advance";
  const job = {
    id: "local",
    kind: "rules",
    state: "done",
    scope_id: "s1",
    attempts: 1,
    reason: "",
    next_at: 0,
    updated_at: 1749456000,
  };
  library.data["/settings"].jobs = [
    {
      ...job,
      context: { triggers: ["reference", "qualification"], outcome: "used", turns: 2, total_bytes: 360 },
    },
    {
      ...job,
      id: "limited",
      context: { triggers: ["correction", "conflict"], outcome: "over_budget", turns: 0, total_bytes: 0 },
    },
  ];
  await openPage(page);
  await expect(page.locator(".question-heading")).toContainText("twice on different days");
  await expect(page.locator(".practice .result")).toHaveCount(0);
  await page.locator('nav a[href="#settings"]').click();
  await page.getByRole("button", { name: "Processing jobs" }).click();
  await expect(page.locator(".options")).toContainText("Local reading limit exceeded");
  await page.locator(".setting-row details summary").first().click();
  await expect(page.locator(".options")).toContainText("Unclear reference");
  await expect(page.locator(".options")).toContainText("No extra history was sent");
  await expect(page.locator(".options")).toContainText("360");
  await page.locator(".head-tools .lang").click();
  await expect(page.locator(".options")).toContainText("补充前提");
  await expect(page.locator(".options")).toContainText("超出本地读取上限");
  await checkPage(page);
});

test("runs a manual rematch only on complete questions with reliable timing", async ({ page, library }) => {
  const entry = library.data["/questions/q1"];
  library.data["/questions/q1/rematch"] = entry;
  await openPage(page, "/#questions");
  const button = page.getByRole("button", { name: "Find similar questions again" });
  await expect(page.locator(".article")).toContainText("won’t call a model or change practice records");
  await button.click();
  await expect(page.locator(".live")).toContainText("No similar questions found");
  expect(library.requests.filter((r) => r.key.endsWith("/rematch"))).toEqual([
    { method: "POST", key: "/questions/q1/rematch" },
  ]);
  for (const edits of [
    { precision: "boundary" },
    { precision: "message", complete: false },
    { complete: true, kind: "context" },
  ]) {
    Object.assign(entry, edits);
    await page.locator(".refresh").click();
    await settle(page);
    await expect(button).toHaveCount(0);
  }
});
test("keeps partial proposals and directs partial jobs to a new source preview without resending", async ({
  page,
  library,
}) => {
  const job = {
    id: "partial",
    kind: "generate",
    can_retry: false,
    state: "failed",
    scope_id: "s1",
    attempts: 1,
    reason: "partial_proposal",
    next_at: 0,
    updated_at: 1749456000,
  };
  library.data["/settings"].jobs = [
    { ...job, question_id: "q1" },
    { ...job, id: "private", question_id: null },
    ...[
      "timeout",
      "unknown_usage",
      "grant_changed",
      "stale_config",
      "invalid_supplement",
      "supplemented",
      "needs_review",
    ].map((reason) => ({ ...job, id: reason, reason })),
    { ...job, id: "busy", reason: "provider", can_retry: false },
  ];
  await openPage(page, "/#settings");
  await page.getByRole("button", { name: "Processing jobs" }).click();
  const panel = page.locator(".options");
  await expect(panel).toContainText("Some proposals are pending");
  await expect(panel).toContainText("Check source permissions, recipient and usage limits");
  await expect(panel.getByRole("button", { name: "Retry" })).toHaveCount(0);
  const open = panel.getByRole("button", { name: "Open source question" });
  await expect(open).toHaveCount(1);
  await open.click();
  await expect(page.getByRole("button", { name: "Process with a model" })).toBeVisible();
  expect(library.requests.some((r) => r.key.endsWith("/process") || r.key.endsWith("/preview"))).toBeFalsy();
  await checkPage(page);
});
test("uses the server retry decision for a job with an otherwise identical state", async ({
  page,
  library,
}) => {
  const job = {
    kind: "generate",
    state: "failed",
    scope_id: "s1",
    attempts: 1,
    reason: "provider",
    next_at: 0,
    updated_at: 1749456000,
  };
  library.data["/settings"].jobs = [
    { ...job, id: "latest", can_retry: true },
    { ...job, id: "stale", can_retry: false },
  ];
  const requests = [];
  library.handlers.set("/jobs/latest", (route) => {
    requests.push(route.request().postDataJSON());
    return route.fulfill({ json: { queued: true } });
  });
  await openPage(page, "/#settings");
  await page.getByRole("button", { name: "Processing jobs" }).click();
  const rows = page.locator(".options .setting-row");
  await expect(rows.last().getByRole("button", { name: "Retry" })).toHaveCount(0);
  await rows.first().getByRole("button", { name: "Retry" }).click();
  await expect(page.locator(".live")).toContainText("Added to the queue");
  expect(requests).toEqual([{ action: "retry" }]);
  await checkPage(page);
});
