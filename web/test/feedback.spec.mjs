import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, settle, test } from "./fixture.mjs";
const path = "/review/r1/feedback";
const draft = "The Moon turns once per orbit. Could a different observer see another side?";
const endpoint = (root, name) => root.getByRole("button", { name, exact: true });
const dialog = (page) => page.locator("dialog[open]").last();
const practice = (page) => page.locator(".practice").last();
const trigger = (page) => practice(page).locator(".feedback-trigger");
const consent = (page) => dialog(page).getByRole("checkbox");
const submit = (page) => dialog(page).locator("button.primary");
const report = (page) => practice(page).locator(".feedback-report");
const answer = (page) => practice(page).locator("textarea");

function fixture(library, locale = "en") {
  const models = library.data["/models"];
  const route = {
    id: "tutor",
    model: "Reading lab",
    kind: "compatible",
    profile: null,
    paid: true,
    max_cost_micros: 12345,
    max_output_tokens: 654,
  };
  Object.assign(models.config, { generate: route.id, allow_paid: true, daily_calls: 5 });
  models.routes = [{ ...route, ready: true, operations: ["generate"] }];
  const item = library.data["/today"].reviews[0];
  const payload = {
    kind: item.kind,
    locale,
    question: item.prompt,
    answer: [
      { id: 1, text: "The Moon turns once per orbit." },
      { id: 2, text: "Could a different observer see another side?" },
    ],
    evidence: [
      { id: 1, type: "support", text: "One spin takes as long as one orbit." },
      { id: 2, type: "condition", text: "For an observer on Earth." },
      { id: 3, type: "exception", text: "Small changes in viewing angle are possible." },
    ],
  };
  const preview = { preview_id: "d".repeat(64), route, payload };
  const result = {
    findings: [
      { evidence_id: 1, answer_id: 1, judgment: "matched" },
      { evidence_id: 2, answer_id: null, judgment: "missing" },
      { evidence_id: 3, answer_id: 2, judgment: "uncertain" },
    ],
    follow_up: "Where is the observer?",
  };
  const events = [];
  const controls = { models, item, preview, result, events, blocked: null, stopped: null };
  library.handlers.set(path + "/preview", (r) => {
    events.push(["preview", r.request().postDataJSON()]);
    if (controls.blocked) return r.fulfill(controls.blocked);
    item.hint_at = item.offered_at + 60;
    return r.fulfill({ json: { ...preview, review: item } });
  });
  library.handlers.set(path, (r) => {
    events.push(["send", r.request().postDataJSON()]);
    if (controls.stopped) return r.fulfill(controls.stopped);
    return r.fulfill({ json: { ...result, review: item } });
  });
  return controls;
}

async function ask(page) {
  await openPage(page);
  await answer(page).fill(draft);
  await trigger(page).focus();
  await page.keyboard.press("Enter");
  await expect(dialog(page)).toBeVisible();
  await settle(page);
}
async function preview(page) {
  await submit(page).click();
  await expect(consent(page)).toBeVisible();
  await expect(consent(page)).not.toBeChecked();
  await expect(submit(page)).toBeDisabled();
}
async function confirm(page) {
  await consent(page).check();
  await submit(page).click();
}
async function a11y(page) {
  const scan = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(scan.violations.map((v) => [v.id, v.nodes.map((n) => n.target)])).toEqual([]);
  await checkPage(page);
}
test("requires a separate opt-in after preview, shows cited excerpts and never grades", async ({
  page,
  library,
}) => {
  const { item, preview: source, events } = fixture(library);
  await openPage(page);
  await expect(trigger(page)).toHaveCount(0);
  await answer(page).fill(draft);
  expect(library.requests.filter((r) => r.key === "/models")).toHaveLength(0);
  await trigger(page).click();
  const modal = dialog(page);
  await expect(modal).toContainText("counts as a hint");
  await expect(modal).not.toContainText(source.payload.evidence[0].text);
  expect(events).toHaveLength(0);
  await submit(page).evaluate((button) => {
    button.click();
    button.click();
  });
  await expect(modal.locator("h3")).toBeFocused();
  await expect(modal).toContainText("Recorded as a hint");
  await expect(modal).toContainText("Reading lab");
  await expect(modal).toContainText("0.012345");
  await expect(modal).toContainText("654 output tokens");
  await expect(modal).toContainText("cannot be recalled");
  await expect(submit(page)).toBeDisabled();
  await modal.locator("summary").click();
  expect(JSON.parse(await modal.locator("pre").innerText())).toEqual(source.payload);
  const request = {
    version_id: item.version_id,
    version: item.version,
    text: draft,
    locale: "en",
    expected_revision: 3,
  };
  expect(events).toEqual([["preview", request]]);
  await consent(page).check();
  await submit(page).evaluate((button) => {
    button.click();
    button.click();
  });
  await expect(report(page).getByRole("heading").first()).toBeFocused();
  await expect(report(page)).toContainText("May express the same idea");
  await expect(report(page)).toContainText("Worth checking for an omission");
  await expect(report(page)).toContainText("Unable to tell");
  await expect(report(page)).toContainText(source.payload.evidence[1].text);
  await expect(report(page)).toContainText("Where is the observer?");
  expect(events).toEqual([
    ["preview", request],
    ["send", { ...request, preview_id: source.preview_id, confirm: true }],
  ]);
  await expect(practice(page).locator(".answer,.grade-choices,.result")).toHaveCount(0);
  expect(library.requests.filter((r) => r.key === "/review/r1")).toHaveLength(0);
  expect(
    await page.evaluate(() => JSON.stringify([history.state, location.href, localStorage, sessionStorage])),
  ).not.toContain(draft);
  await a11y(page);
  await endpoint(report(page), "Check sources or correct the reference answer").click();
  await expect(page.locator(".version[open] summary").first()).toContainText("Version used for practice");
  await expect(page.getByRole("button", { name: "Edit answer" })).toBeVisible();
});
test("returns to the exact reference version from practice inside the knowledge detail", async ({
  page,
  library,
}) => {
  const { item } = fixture(library);
  library.handlers.set("/review/practice", (r) => r.fulfill({ json: item }));
  await openPage(page, "/#knowledge");
  await page.locator(".chapter button").last().click();
  await endpoint(page, "Practice").click();
  await endpoint(dialog(page), "Practice").click();
  await answer(page).fill(draft);
  await trigger(page).press("Enter");
  await preview(page);
  await expect(page.locator("dialog[open]")).toHaveCount(2);
  await a11y(page);
  await confirm(page);
  await expect(page.locator("dialog[open]")).toHaveCount(1);
  await expect(report(page).locator("h3")).toBeFocused();
  await endpoint(report(page), "Check sources or correct the reference answer").press("Enter");
  await expect(page.locator("dialog[open]")).toHaveCount(0);
  await expect(page.locator(".version[open] summary").first()).toBeFocused();
  await expect(page.getByRole("button", { name: "Edit answer" })).toBeVisible();
});
test("keeps a single slow foreground generation alive beyond the ordinary request timeout", async ({
  page,
  library,
}) => {
  const { item, result } = fixture(library);
  let release;
  const pending = new Promise((resolve) => {
    release = resolve;
  });
  let attempts = 0;
  library.handlers.set(path, async (r) => {
    attempts++;
    await pending;
    return r.fulfill({ json: { review: item, ...result } });
  });
  await page.clock.install();
  await ask(page);
  await preview(page);
  await confirm(page);
  await expect.poll(() => attempts).toBe(1);
  await page.clock.fastForward(35_000);
  await expect(dialog(page).getByRole("status")).toContainText("Requesting feedback");
  release();
  await expect(report(page)).toBeVisible();
  await expect(practice(page).locator(".grade-choices")).toHaveCount(0);
  expect(attempts).toBe(1);
});
test("discards delayed responses when the feedback dialog closes during a request", async ({
  page,
  library,
}) => {
  const { item, result } = fixture(library);
  let release;
  const stopped = new Promise((resolve) => {
    release = resolve;
  });
  let sent = 0;
  library.handlers.set(path, async (r) => {
    sent++;
    await stopped;
    return r.fulfill({ json: { review: item, ...result } });
  });
  await ask(page);
  await preview(page);
  await confirm(page);
  await expect.poll(() => sent).toBe(1);
  await page.keyboard.press("Escape");
  await expect(practice(page).locator(".feedback-receipt")).toBeFocused();
  const response = page.waitForResponse((r) => r.url().endsWith(path));
  release();
  await response;
  await settle(page);
  await expect(report(page)).toHaveCount(0);
  await expect(trigger(page)).toHaveCount(0);
  await expect(endpoint(practice(page), "Show answer")).toBeEnabled();
  await expect(answer(page)).toHaveValue(draft);
  expect(sent).toBe(1);
});
test("reveals no reference to an untouched draft and preserves the local comparison", async ({
  page,
  library,
}) => {
  const { events, item } = fixture(library);
  library.data["/session"].demo = true;
  library.handlers.set("/review/r1/reflect", (r) =>
    r.fulfill({
      json: {
        review: { ...item, hint_at: item.offered_at + 1 },
        state: "uncertain",
        matched: [],
        check: ["Observer position"],
        follow_up: "Which side?",
      },
    }),
  );
  await openPage(page);
  await answer(page).fill(draft);
  await expect(trigger(page)).toHaveCount(0);
  await endpoint(practice(page), "Compare with evidence").click();
  await expect(page.locator(".comparison")).toContainText("Observer position");
  expect(events).toHaveLength(0);
  expect(library.requests.filter((r) => r.key === "/models")).toHaveLength(0);
});
test("keeps practice available when a generation model is disabled", async ({ page, library }) => {
  const { events, models } = fixture(library);
  models.config.allow_paid = false;
  await ask(page);
  await expect(dialog(page)).toContainText("No generation model");
  await expect(submit(page)).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(trigger(page)).toBeFocused();
  await expect(answer(page)).toHaveValue(draft);
  await expect(endpoint(practice(page), "Show answer")).toBeEnabled();
  expect(events).toHaveLength(0);
});
test("cancelling after a hint never submits, and a new draft clears prior advice", async ({
  page,
  library,
}) => {
  const { events } = fixture(library);
  await ask(page);
  await preview(page);
  await page.keyboard.press("Escape");
  await expect(trigger(page)).toBeFocused();
  expect(events.map(([kind]) => kind)).toEqual(["preview"]);
  await trigger(page).click();
  await preview(page);
  await confirm(page);
  await expect(report(page)).toBeVisible();
  await answer(page).fill("Revised wording");
  await expect(report(page)).toHaveCount(0);
  await expect(trigger(page)).toHaveCount(0);
  await expect(practice(page)).toContainText("already requested");
  await expect(endpoint(practice(page), "Compare with evidence")).toBeEnabled();
  await answer(page).fill(draft);
  await expect(report(page)).toHaveCount(0);
  expect(events.map(([kind]) => kind)).toEqual(["preview", "preview", "send"]);
});
test("allows an approved plan only after showing its label and credits", async ({ page, library }) => {
  const { models, preview: source } = fixture(library);
  for (const recipient of [models.routes[0], source.route])
    Object.assign(recipient, {
      paid: false,
      kind: "plan",
      profile: "Reading account",
      max_cost_micros: null,
      max_output_tokens: null,
    });
  models.config.allow_plan = true;
  await ask(page);
  await preview(page);
  const modal = dialog(page);
  await expect(modal).toContainText("Reading account");
  await expect(consent(page)).toHaveAccessibleName(/Reading account/);
  await expect(modal).toContainText("credits");
  await expect(modal).not.toContainText("output tokens");
  await expect(modal).not.toContainText("USD");
  await expect(modal.getByRole("link")).toHaveAttribute("href", "https://chatgpt.com/settings/usage");
});
test("rejects a switched recipient before approval", async ({ page, library }) => {
  const { events, preview: source } = fixture(library);
  source.route.id = "changed";
  await ask(page);
  await submit(page).click();
  await expect(dialog(page).getByRole("alert")).toBeVisible();
  await expect(dialog(page).getByRole("checkbox")).toHaveCount(0);
  await expect(dialog(page)).not.toContainText(source.payload.evidence[0].text);
  expect(events).toHaveLength(1);
});
for (const [code, status] of [
  ["quota", 429],
  ["protected", 409],
  ["authorization", 403],
  ["insufficient_evidence", 409],
]) {
  test("keeps the draft and local practice after a preview refusal · " + code, async ({ page, library }) => {
    const state = fixture(library);
    state.blocked = { status, json: { code } };
    await ask(page);
    await submit(page).click();
    await expect(dialog(page).getByRole("alert")).toBeVisible();
    await expect(submit(page)).toHaveCount(0);
    await endpoint(dialog(page), "Back to practice").click();
    await expect(answer(page)).toHaveValue(draft);
    await expect(endpoint(practice(page), "Show answer")).toBeEnabled();
    await expect(endpoint(practice(page), "Compare with evidence")).toBeEnabled();
    expect(state.events.map(([action]) => action)).toEqual(["preview"]);
  });
}
for (const code of ["unknown_usage", "timeout", "duplicate", "stale_preview", "authorization"]) {
  test(
    "prevents automatic retries and retains independent grading after " + code,
    async ({ page, library }) => {
      const state = fixture(library);
      state.stopped = {
        status: code === "timeout" ? 504 : code === "authorization" ? 403 : 409,
        json: { code },
      };
      library.handlers.set("/review/r1", (r) => {
        const action = r.request().postDataJSON().action;
        if (action === "reveal")
          Object.assign(state.item, { answer: "Reference text", revealed_at: state.item.offered_at + 10 });
        if (action === "assisted") Object.assign(state.item, { grade: "assisted", version: 1 });
        return r.fulfill({ json: state.item });
      });
      await ask(page);
      await preview(page);
      await confirm(page);
      await expect(dialog(page).getByRole("alert")).toBeVisible();
      await expect(submit(page)).toHaveCount(0);
      await page.keyboard.press("Escape");
      if (!["authorization", "stale_preview"].includes(code)) await expect(trigger(page)).toHaveCount(0);
      await expect(answer(page)).toHaveValue(draft);
      expect(state.item.grade).toBeNull();
      await endpoint(practice(page), "Show answer").click();
      await practice(page).locator(".grade-choices button").nth(1).click();
      await expect(practice(page).locator(".result")).toBeVisible();
      expect(state.events).toHaveLength(2);
      expect(state.item.grade).toBe("assisted");
    },
  );
}
test("discards invented citation identifiers and never renders provider markup", async ({
  page,
  library,
}) => {
  const state = fixture(library);
  state.result.findings[1].evidence_id = 4;
  state.result.follow_up = "<img src=x onerror=alert(1)>";
  await ask(page);
  await preview(page);
  await confirm(page);
  await expect(dialog(page).getByRole("alert")).toBeVisible();
  await expect(report(page)).toHaveCount(0);
  await expect(page.locator(".feedback-check img")).toHaveCount(0);
  await expect(dialog(page)).not.toContainText("onerror");
});
test("closes stale exercise inputs and does not reveal the answer", async ({ page, library }) => {
  const state = fixture(library);
  state.stopped = { status: 409, json: { code: "review_stale" } };
  await ask(page);
  await preview(page);
  await confirm(page);
  await expect(dialog(page).getByRole("alert")).toBeVisible();
  await endpoint(dialog(page), "Close and refresh").click();
  await expect(report(page)).toHaveCount(0);
  await expect(answer(page)).toHaveCount(0);
  await expect(practice(page).locator(".answer,.grade-choices")).toHaveCount(0);
});
test.describe("Chinese compact feedback", () => {
  test.use({
    locale: "zh-CN",
    colorScheme: "dark",
    viewport: { width: 390, height: 844 },
    reducedMotion: "reduce",
  });
  test("supports keyboard preview in dark mode and holds the approved language across a switch", async ({
    page,
    library,
  }) => {
    const { events, preview: source } = fixture(library, "zh-CN");
    source.payload.answer[0].text = "<script>inert()</script>" + "长句".repeat(45);
    await ask(page);
    const modal = dialog(page);
    await expect(modal).toContainText("计作查看提示");
    await submit(page).press("Enter");
    await expect(modal.getByRole("heading", { name: "核对发送内容" })).toBeFocused();
    await expect(modal.locator("script")).toHaveCount(0);
    await expect(modal).toContainText("<script>inert()</script>");
    await expect(submit(page)).toBeDisabled();
    await a11y(page);
    await modal.locator(".lang").click();
    await expect(submit(page)).toHaveText("Confirm and send once");
    await expect(modal).toContainText("简体中文");
    await consent(page).focus();
    await page.keyboard.press("Space");
    await expect(submit(page)).toBeEnabled();
    await submit(page).press("Enter");
    await expect(report(page)).toContainText("Unable to tell");
    expect(events[1][1].locale).toBe("zh-CN");
    await expect(answer(page)).toHaveValue(draft);
    await a11y(page);
    await endpoint(report(page), "Dismiss and clear feedback").press("Enter");
    await expect(practice(page).locator(".feedback-receipt")).toBeFocused();
    await expect(report(page)).toHaveCount(0);
  });
});
