import { expect } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { checkPage, openPage, settle, test } from "./fixture.mjs";

test("distinguishes an older authorization from actual gaps in the same day", async ({ page, library }) => {
  const { coverage } = library.data["/today"];
  Object.assign(coverage[0], {
    status: "grant_unverified",
    reason: "grant_changed",
    complete: false,
    gaps: [],
  });
  await openPage(page);
  const area = page.locator(".coverage-note");
  const content = page.locator("body");
  await expect(area).toContainText("Unverified under this grant");
  await expect(area.locator(".coverage details")).toHaveCount(0);
  await expect(content).toContainText("Earlier records are retained");
  await expect(content).not.toContainText("Counts may change");
  coverage.push({
    ...coverage[0],
    scope_id: "other",
    label: "Field notes",
    status: "partial",
    reason: "incomplete_window",
    gaps: [{ start: 1749456000, stop: 1749456060 }],
  });
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect(content).toContainText("Counts may change");
  await expect(content).toContainText("Earlier records are retained");
  const intervals = area.locator(".coverage details");
  await expect(intervals).toHaveCount(1);
  await intervals.locator("summary").click();
  await expect(intervals.locator("small")).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator(".head-tools .lang").click();
  await expect(area).toContainText("现授权下待核实");
  await expect(content).toContainText("旧记录仍保留");
  await expect(content).toContainText("当前统计可能不全");
  await checkPage(page);
});

test("keeps the standalone sample launcher free of sign-in controls", async ({ page, library }) => {
  Object.assign(library.data["/session"], {
    temporary: true,
    authenticated: false,
    setup: false,
    has_demo: true,
  });
  await openPage(page);
  await expect(page.locator("input")).toHaveCount(0);
  await expect(page.locator(".temporary-launch")).toContainText("Return to sample");
  await page.locator(".lang").click();
  await page.locator(".temporary-launch summary").click();
  await expect(page.locator(".temporary-launch code")).toHaveCount(2);
  await expect(page.locator("h1")).toHaveText("仅供临时体验");
  expect(library.requests.every((request) => request.key === "/session")).toBeTruthy();
});

test("does not send a password to a library destination typed into the selector", async ({
  page,
  library,
}) => {
  Object.assign(library.data["/session"], { authenticated: false, setup: true });
  await openPage(page);
  const secret = randomUUID();
  await page.locator("#password").fill(secret);
  await page.getByRole("button", { name: "Already have a library?" }).click();
  const dialog = page.getByRole("dialog");
  for (const address of [
    "https://library.invalid/path",
    "https://library.invalid/?source=example",
    "https://shiwen.invalid",
    "http://library.invalid",
  ]) {
    await dialog.locator("input[name=address]").fill(address);
    await dialog.locator("button.primary").click();
    await expect(dialog.getByRole("alert")).toContainText("HTTPS address");
  }
  await page.keyboard.press("Escape");
  await expect(page.locator("#password")).toHaveValue(secret);
  expect(library.requests.every((request) => request.key === "/session")).toBeTruthy();
  expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain(secret);
});

test("rejects a wrong current password but preserves the active session", async ({ page, library }) => {
  library.handlers.set("/account/logout-others", (route) =>
    route.fulfill({ status: 403, json: { code: "invalid_password" } }),
  );
  await openPage(page, "/#settings");
  await page.locator(".account summary").click();
  await page.getByRole("button", { name: "Sign out other browsers", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  const secret = randomUUID();
  await dialog.locator("input[name=password]").fill(secret);
  await dialog.locator("button.danger").click();
  await expect(dialog.getByRole("alert")).toContainText("Incorrect current password");
  await expect(page.locator(".workspace")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator("input[type=password]")).toHaveCount(0);
  expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain(secret);
});

test("uses the server clock when showing the next eligible scan", async ({ page, library }) => {
  const settings = library.data["/settings"];
  const source = settings.coverage[0];
  source.schedule = "incremental";
  source.due_at = settings.server_time + 3600;
  await openPage(page, "/#settings");
  await expect(page.locator(".coverage")).toContainText("Earliest next check");
  settings.server_time += 3600;
  await page.locator(".refresh").click();
  await expect(page.locator(".coverage")).toContainText("Waiting for a device to check");
  source.schedule = "unavailable";
  source.due_at = null;
  await page.locator(".refresh").click();
  await expect(page.locator(".coverage")).toContainText("Automatic checks unavailable");
  await expect(page.locator(".coverage")).not.toContainText("Earliest next check");
});

test("distinguishes equivalent durations from exact matches without assigning a grade", async ({
  page,
  library,
}) => {
  const item = library.data["/today"].reviews[0];
  let calls = 0;
  library.handlers.set("/review/" + item.id + "/reflect", (route) => {
    calls++;
    item.hint_at = 1749456100;
    return route.fulfill({
      json: {
        state: "duration",
        matched: [],
        equivalent: ["30 seconds"],
        check: [],
        follow_up: "Check the unit.",
        review: item,
      },
    });
  });
  await openPage(page);
  await page.locator(".practice textarea").fill("0.5 minute");
  expect(calls).toBe(0);
  await page.getByRole("button", { name: "Compare with evidence" }).click();
  await expect(page.locator(".comparison")).toContainText("Phrases with equivalent durations");
  await expect(page.locator(".comparison")).not.toContainText("Matching phrases");
  await expect(page.locator(".comparison")).toContainText("30 seconds");
  await expect(page.locator(".grade-choices")).toHaveCount(0);
  await page.locator(".head-tools .lang").click();
  await expect(page.locator(".comparison")).toContainText("换算后时长相同的表述");
  expect(item.grade).toBeNull();
  expect(calls).toBe(1);
});

test("shows search clues separately from an explicit wrong-match decision", async ({ page, library }) => {
  library.data["/knowledge"].items[0].search_match = { relation: "same", differences: [] };
  library.data["/questions"].items[0].search_match = {
    relation: "related",
    differences: ["quantity", "blocked"],
  };
  const entry = library.data["/questions/q1"];
  entry.matches = [
    {
      id: "m",
      current_id: "q1",
      previous_id: "q2",
      sent_at: 1749456000,
      previous_at: 1749455900,
      question: entry.text,
      previous_question: "Which side of the Moon?",
      source: "chat",
      previous_source: "chat",
      relation: "same",
      reason: "semantic",
      decision: "wrong",
    },
  ];
  await openPage(page);
  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("searchbox").fill("月球");
  await page.keyboard.press("Enter");
  await expect(dialog).toContainText("Same wording");
  await expect(dialog).toContainText("Possibly related · Quantities or units · Needs checking");
  await dialog.locator(".found").last().locator(".list-link").first().click();
  await page.locator(".article .question-link").first().click();
  await expect(dialog).toContainText("Marked as a wrong match");
  await expect(dialog).not.toContainText("Same question");
  await expect(dialog).not.toContainText("Similar meaning");
  await checkPage(page);
});

test("jumps from an earlier attempt to its own evidence across a long timeline", async ({
  page,
  library,
}) => {
  const timeline = library.data["/review/k1"];
  const prior = timeline.reviews[0];
  Object.assign(prior, {
    id: "early",
    version_id: "prior",
    grade: "miss",
    stale: true,
    answer: "Previous version",
    answered_at: 1749456000,
  });
  timeline.events = [{ kind: "miss", at: 1749456000, review_id: prior.id, version_id: prior.version_id }];
  for (let i = 1; i < 30; i++)
    timeline.events.push({
      kind: "asked_again",
      at: 1749456000 + i * 600,
      review_id: null,
      version_id: "",
      message_id: "q1",
    });
  const report = library.data["/review"].report;
  report.retired = [
    {
      knowledge_id: "k1",
      question: prior.prompt,
      version_id: "prior",
      kind: prior.kind,
      review_ids: [prior.id],
      needs_help: true,
    },
  ];
  report.retired_attempts = 1;
  const entry = library.data["/knowledge/k1"];
  const original = entry.versions[0];
  entry.versions.push({
    ...original,
    id: "prior",
    answer: prior.answer,
    status: "updated",
    evidence: [{ ...original.evidence[0], text: "Earlier source excerpt" }],
  });
  await openPage(page, "/#review");
  const earlier = page.locator(".period>details").filter({ hasText: "Earlier versions" });
  await earlier.locator("summary").click();
  await earlier.locator("button.list-link").click();
  const event = page.locator(".events details[open]");
  await expect(event.locator("summary").first()).toBeFocused();
  await event.getByRole("button", { name: "Open knowledge and sources" }).click();
  const version = page.locator(".version[open]");
  await expect(version.locator("summary").first()).toBeFocused();
  await expect(version).toContainText("Version used for practice");
  await expect(version).toContainText("Earlier source excerpt");
  await expect(page.locator(".article>.fact")).toContainText(entry.answer);
  await settle(page);
  expect(page.url()).not.toContain("early");
  expect(page.url()).not.toContain("prior");
});
test("keeps historical events separate from predictions and lets a marker open its source", async ({
  page,
  library,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const timeline = library.data["/review/k1"];
  const review = timeline.reviews[0];
  const start = 1749456000;
  const gradeAt = start + 86400;
  Object.assign(review, {
    answered_at: gradeAt,
    grade: "assisted",
    hint_at: gradeAt - 20,
    answer: "On the Moon",
  });
  const question = { review_id: null, version_id: null, message_id: "q1" };
  const event = { review_id: review.id, version_id: "v1", message_id: null };
  timeline.events = [
    { ...question, kind: "asked", at: start },
    { ...question, kind: "asked_again", at: start + 90 },
    { ...question, kind: "forgot", at: start + 100 },
    { ...event, kind: "practice", at: gradeAt - 60 },
    { ...event, kind: "hint", at: gradeAt - 20 },
    { ...event, kind: "assisted", at: gradeAt },
  ];
  timeline.graded_days = 1;
  await openPage(page, "/#review");
  await expect(page.locator(".curve-placeholder")).toBeVisible();
  await expect(page.locator(".chart")).toHaveCount(0);
  const chart = page.locator(".observations");
  await expect(chart).toContainText("Marked as forgotten");
  await expect(chart.getByRole("button", { name: /Hint viewed/ })).toHaveCount(1);
  const grade = chart.getByRole("button", { name: /Recalled with a hint/ });
  await grade.click();
  const entries = page.locator(".events li");
  await expect(entries).toHaveCount(1);
  await expect(entries.locator("details[open]")).toContainText("Recalled with a hint");
  await expect(entries).toContainText("thread1 / m1");
  await expect(entries).toContainText(review.prompt);
  await page.getByRole("button", { name: "Show all records" }).click();
  await expect(entries).toHaveCount(6);
  await chart.getByRole("button", { name: /First asked/ }).click();
  await expect(entries).toHaveCount(3);
  await entries.getByRole("button", { name: /Asked again/ }).click();
  await expect(page.locator(".article")).toContainText(library.data["/questions/q1"].text);
  await checkPage(page);
});

test("sizes clustered activity markers for narrow screens and keeps a long trail accessible", async ({
  page,
  library,
}) => {
  const timeline = library.data["/review/k1"];
  const [initial] = timeline.events;
  const start = initial.at;
  const day = 86400;
  timeline.events = Array.from({ length: 365 }, (_, i) => ({
    ...initial,
    kind: i ? "asked_again" : "asked",
    at: start + i * day,
  }));
  Object.assign(timeline, {
    graded_days: 3,
    probability: 0.73,
    curve: [
      { at: start + 365 * day, probability: 1 },
      { at: start + 373 * day, probability: 0.64 },
    ],
  });
  await openPage(page, "/#review");
  await expect(page.locator(".curve figcaption")).toContainText("73%");
  await expect(page.locator(".chart path")).toHaveAttribute("d", /^M/);
  for (const width of [1440, 820, 390, 320]) {
    await page.setViewportSize({ width, height: 850 });
    const buttons = page.locator(".observation-bins button");
    await expect
      .poll(() =>
        buttons.evaluateAll(
          (items) =>
            items.length > 0 && items.every((item) => item.offsetWidth >= 44 && item.offsetHeight >= 44),
        ),
      )
      .toBeTruthy();
    await checkPage(page);
  }
  await page.locator(".observation-bins button").first().click();
  await expect(page.locator(".events li")).toHaveCount(12);
  await page.locator(".head-tools .lang").click();
  await expect(page.locator(".observations")).toContainText("再次提问");
  await page.getByRole("button", { name: "显示全部记录" }).click();
  await expect(page.locator(".observations [aria-pressed=true]")).toHaveCount(0);
  await checkPage(page);
});
test("offers the live queue instead of five empty metrics and focuses the next valid exercise", async ({
  page,
  library,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const list = library.data["/today"].reviews;
  list[0].stale = true;
  list[1].deferred = true;
  await openPage(page, "/#review");
  const period = page.locator(".period");
  await expect(page.locator(".period-stats")).toHaveCount(0);
  await expect(period).toContainText("One question left today");
  const button = period.getByRole("button", { name: "Continue review" });
  await button.focus();
  await page.keyboard.press("Enter");
  await expect(page.locator(".desk")).toBeFocused();
  await expect(page.locator(".practice")).toHaveAttribute("data-review-id", list[2].id);
  await expect(page.locator(".practice textarea")).toBeInViewport();
  await expect(page.locator(".practice .answer")).toHaveCount(0);
  expect(library.requests.some((r) => r.method === "POST" && r.key.startsWith("/review/"))).toBeFalsy();
  await checkPage(page);
});

test("respects a deferral and offers practice only after choosing an eligible entry", async ({
  page,
  library,
}) => {
  const list = library.data["/today"].reviews;
  list[0].grade = "assisted";
  list[1].deferred = true;
  list[2].stale = true;
  await openPage(page, "/#review");
  const period = page.locator(".period");
  await expect(period).toContainText("Deferred today · 1");
  await period.getByRole("button", { name: "View deferred question" }).click();
  await expect(page.locator(".desk")).toBeFocused();
  await expect(page.locator(".practice")).toHaveAttribute("data-review-id", list[1].id);
  await expect(page.locator(".practice textarea")).toHaveCount(0);
  library.data["/today"].reviews = [];
  await page.reload();
  await page.locator('nav a[href="#review"]').click();
  await period.getByRole("button", { name: "Try this question" }).click();
  await expect(page.getByRole("dialog").getByRole("combobox")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(period.getByRole("button", { name: "Try this question" })).toBeFocused();
  expect(library.requests.some((r) => r.method === "POST" && r.key.startsWith("/review/"))).toBeFalsy();
  await checkPage(page);
});

test("keeps statistics visible for a single confirmed grade", async ({ page, library }) => {
  Object.assign(library.data["/review"].report, { attempts: 1, practiced: 1, days: 1 });
  await openPage(page, "/#review");
  await expect(page.locator(".period-stats dd")).toHaveText(["1", "0", "0", "0", "0"]);
  await expect(page.locator(".period .empty-period")).toHaveCount(0);
  await checkPage(page);
});
