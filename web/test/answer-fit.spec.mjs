import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, test } from "./fixture.mjs";

const path = "/knowledge/k1/answer-check";
const button = (page) => page.getByRole("button", { name: /^(Check answer fit|请模型核对问答)$/ });
const modal = (page) => page.getByRole("dialog");
const submit = (page) => modal(page).locator("button.primary");
const result = (page) => page.locator(".article").getByRole("status");
const title = (page) => page.locator(".article h2");
const reads = (library) =>
  library.requests.filter((r) => r.key.includes("/answer-check") || r.key === "/models");
const receipt = { judgment: "no", checked_at: 1749456000 };

function setup(library) {
  const item = library.data["/knowledge/k1"];
  Object.assign(item, {
    status: "review",
    eligible: false,
    answer_caution: "object",
    answer_checkable: true,
    answer_check: null,
  });
  const preview = {
    preview_id: "9".repeat(64),
    route: {
      id: "editorial",
      kind: "api",
      model: "Reviewer",
      profile: null,
      paid: true,
      max_output_tokens: 350,
      max_cost_micros: 12345,
    },
    payload: {
      question: item.question,
      reply: item.answer,
      conditions: item.conditions,
      exceptions: item.exceptions,
    },
  };
  const calls = [];
  library.handlers.set(path + "/preview", (route) => {
    calls.push(route.request().postDataJSON());
    return route.fulfill({ json: preview });
  });
  library.handlers.set(path, (route) => {
    calls.push(route.request().postDataJSON());
    Object.assign(item, { answer_checkable: false, answer_check: receipt });
    return route.fulfill({ json: receipt });
  });
  return { item, preview, calls };
}

async function enter(page) {
  await openPage(page, "/#knowledge");
  await expect(button(page)).toHaveCount(0);
  await page.locator(".wiki-tools .segments button").nth(1).press("Enter");
  await page.locator(".result-list .question-link").first().press("Enter");
  await expect(title(page)).toBeVisible();
}
async function previewed(page) {
  await button(page).press("Enter");
  await expect(modal(page).getByRole("checkbox")).toBeVisible();
}
async function allow(page) {
  await previewed(page);
  const consent = modal(page).getByRole("checkbox");
  await expect(
    modal(page).getByRole("heading", { level: 3, name: "Review the question and reply" }),
  ).toBeFocused();
  await consent.press("Space");
  await expect(consent).toBeFocused();
  await expect(consent).toBeChecked();
  await expect(submit(page)).toBeEnabled();
  await submit(page).press("Enter");
}
async function audit(page) {
  await checkPage(page);
  const scan = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(scan.violations.map((issue) => issue.id)).toEqual([]);
}

test("previews exactly one version and requires a separate one-time approval", async ({ page, library }) => {
  const { item, preview, calls } = setup(library);
  await enter(page);
  expect(reads(library)).toEqual([]);
  await previewed(page);
  const dialog = modal(page);
  const checkbox = dialog.getByRole("checkbox");
  await expect(checkbox).not.toBeChecked();
  await expect(checkbox).toHaveAccessibleName(/editorial · Reviewer/);
  await expect(submit(page)).toBeDisabled();
  for (const value of Object.values(preview.payload)) await expect(dialog).toContainText(value);
  await expect(dialog).toContainText("0.012345");
  await expect(dialog).toContainText("350 output tokens");
  await expect(dialog).toContainText("15 minutes");
  await expect(dialog).toContainText("doesn’t verify facts");
  await expect(dialog).toContainText("practice and grades stay unchanged");
  await dialog.locator("details summary").press("Enter");
  expect(JSON.parse(await dialog.locator("pre").innerText())).toEqual(preview.payload);
  await audit(page);
  await checkbox.check();
  await page.keyboard.press("Escape");
  await expect(button(page)).toBeFocused();
  expect(calls).toEqual([{ version_id: "v1", locale: "en" }]);
  await previewed(page);
  await expect(checkbox).not.toBeChecked();
  await checkbox.press("Space");
  await submit(page).press("Enter");
  await expect(dialog).toHaveCount(0);
  await expect(result(page)).toContainText("The reply may not address the original question.");
  await expect(result(page)).toContainText("Beijing");
  await expect(result(page)).toBeFocused();
  await expect(button(page)).toHaveCount(0);
  await expect(page.locator(".article .fact").first()).toContainText(item.answer);
  await expect(page.locator(".article").getByRole("note")).toContainText("different subject");
  await audit(page);
  const input = { version_id: "v1", locale: "en" };
  expect(calls).toEqual([input, input, { ...input, preview_id: preview.preview_id, confirm: true }]);
  expect(reads(library).map(({ key }) => key)).toEqual([path + "/preview", path + "/preview", path]);
  await page.locator(".head-tools .lang").click();
  await expect(result(page)).toContainText("回答可能没有回应原问题");
  expect(calls).toHaveLength(3);
});

test.describe("narrow screen", () => {
  test.use({
    locale: "zh-CN",
    colorScheme: "dark",
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    reducedMotion: "reduce",
  });
  test("discloses plan credits and discards the approval after a language change", async ({
    page,
    library,
  }) => {
    const { calls, preview } = setup(library);
    Object.assign(preview.route, {
      kind: "plan",
      profile: "Reading",
      paid: false,
      max_output_tokens: null,
      max_cost_micros: null,
    });
    await enter(page);
    await previewed(page);
    await expect(modal(page)).toContainText("已启用的额外点数");
    await expect(modal(page)).not.toContainText("USD");
    await expect(modal(page)).not.toContainText("输出上限");
    const checkbox = modal(page).getByRole("checkbox");
    await expect(checkbox).toHaveAccessibleName(/Reading/);
    await checkbox.check();
    await audit(page);
    await modal(page).locator(".lang").click();
    await expect(modal(page)).toHaveCount(0);
    await previewed(page);
    await expect(checkbox).not.toBeChecked();
    await expect(submit(page)).toBeDisabled();
    await audit(page);
    expect(calls).toEqual([
      { version_id: "v1", locale: "zh-CN" },
      { version_id: "v1", locale: "en" },
    ]);
  });
});

for (const [judgment, hint] of [
  ["uncertain", "It is unclear"],
  ["yes", "appears to address"],
]) {
  test("reads an existing " + judgment + " opinion without requesting a model", async ({ page, library }) => {
    const { item } = setup(library);
    Object.assign(item, { answer_checkable: false, answer_check: { ...receipt, judgment } });
    await enter(page);
    await expect(result(page)).toContainText(hint);
    await expect(button(page)).toHaveCount(0);
    expect(reads(library)).toEqual([]);
  });
}

for (const [name, modify] of [
  ["a missing fee", (p) => delete p.route.max_cost_micros],
  [
    "unlisted data",
    (p) => {
      p.payload.other = "Unlisted";
    },
  ],
  [
    "a changed answer",
    (p) => {
      p.payload.reply = "Different";
    },
  ],
  [
    "a malformed receipt",
    (p) => {
      p.preview_id = "bad";
    },
  ],
]) {
  test("withholds consent for " + name, async ({ page, library }) => {
    const { preview, calls } = setup(library);
    modify(preview);
    await enter(page);
    await button(page).press("Enter");
    await expect(modal(page).getByRole("alert")).toBeVisible();
    await expect(modal(page).getByRole("checkbox")).toHaveCount(0);
    await expect(submit(page)).toHaveCount(0);
    expect(calls).toHaveLength(1);
  });
}

for (const code of ["unknown_usage", "duplicate", "network_error", "invalid_proposal"]) {
  test("permits a read-only refresh after " + code, async ({ page, library }) => {
    const { item } = setup(library);
    library.handlers.set(path, (route) =>
      code === "network_error" ? route.abort() : route.fulfill({ status: 409, json: { code } }),
    );
    await enter(page);
    await allow(page);
    await expect(modal(page).getByRole("alert")).toContainText("won’t resend");
    await expect(submit(page)).toHaveCount(0);
    await modal(page).getByRole("button", { name: "Refresh check result" }).press("Enter");
    await expect(button(page)).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Refresh check result" })).toBeFocused();
    Object.assign(item, { answer_check: receipt, answer_checkable: false });
    await page.getByRole("button", { name: "Refresh check result" }).press("Enter");
    await expect(result(page)).toContainText("Model suggestion");
    await expect(result(page)).toBeFocused();
    expect(reads(library).map((r) => r.key)).toEqual([path + "/preview", path]);
  });
}

test("restores focus after checking a lost reply without displacing an active editor", async ({
  page,
  library,
}) => {
  const { item } = setup(library);
  library.handlers.set(path, (route) => route.abort());
  await enter(page);
  await allow(page);
  await expect(modal(page).getByRole("alert")).toBeVisible();
  let finish;
  const done = new Promise((resolve) => {
    finish = resolve;
  });
  library.handlers.set("/knowledge/k1", async (route) => {
    await done;
    Object.assign(item, { answer_check: receipt, answer_checkable: false });
    await route.fulfill({ json: item });
  });
  await modal(page).getByRole("button", { name: "Refresh check result" }).press("Enter");
  await expect(page.getByRole("button", { name: "Refresh check result" })).toBeFocused();
  await page.getByRole("button", { name: "Edit answer" }).press("Enter");
  const field = modal(page).locator("textarea[name=answer]");
  await field.fill("Unsaved note");
  finish();
  await expect(result(page)).toContainText("Model suggestion");
  await expect(field).toBeFocused();
  await expect(field).toHaveValue("Unsaved note");
  expect(reads(library).map((r) => r.key)).toEqual([path + "/preview", path]);
});

test("drops stale inputs if another device replaced the source version", async ({ page, library }) => {
  const { item, calls } = setup(library);
  await enter(page);
  await previewed(page);
  await modal(page).getByRole("checkbox").check();
  Object.assign(item, { version_id: "v2", answer: "Fresh text" });
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect(modal(page)).toHaveCount(0);
  await expect(page.locator(".article .fact").first()).toContainText("Fresh text");
  await expect(button(page)).toBeEnabled();
  expect(calls).toHaveLength(1);
});

for (const [code, status] of [
  ["authorization", 403],
  ["budget", 409],
  ["stale_preview", 409],
]) {
  test("keeps the entry readable after " + code, async ({ page, library }) => {
    setup(library);
    library.handlers.set(path, (route) => route.fulfill({ status, json: { code } }));
    await enter(page);
    await allow(page);
    await expect(modal(page).getByRole("alert")).toBeVisible();
    await expect(modal(page).getByRole("checkbox")).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(page.getByRole("button", { name: "Edit answer" })).toBeEnabled();
    expect(reads(library).map((r) => r.key)).toEqual([path + "/preview", path]);
  });
}

for (const code of ["not_found", "stale_version"]) {
  test("discards the preview and reads the latest item after " + code, async ({ page, library }) => {
    const { item } = setup(library);
    const original = item.answer;
    library.handlers.set(path, (route) => {
      if (code === "not_found") {
        library.handlers.set("/knowledge/k1", (r) => r.fulfill({ status: 404, json: { code } }));
      } else {
        Object.assign(item, {
          version_id: "changed",
          answer_checkable: false,
          answer_caution: null,
          answer: "A different conclusion.",
        });
      }
      return route.fulfill({ status: code === "not_found" ? 404 : 409, json: { code } });
    });
    await enter(page);
    await allow(page);
    await expect(modal(page)).toHaveCount(0);
    await expect(button(page)).toHaveCount(0);
    if (code === "not_found") {
      await expect(page.getByRole("alert")).toContainText("no longer available");
      await expect(page.locator(".article")).toHaveCount(0);
    } else {
      await expect(page.locator(".article .fact").first()).toContainText("A different conclusion");
      await expect(page.locator(".article .fact").first()).not.toContainText(original);
    }
    expect(reads(library).map((r) => r.key)).toEqual([path + "/preview", path]);
  });
}

test("does not steal focus or send again when the owner leaves a running check", async ({
  page,
  library,
}) => {
  const { item } = setup(library);
  let resume;
  const wait = new Promise((resolve) => {
    resume = resolve;
  });
  library.handlers.set(path, async (route) => {
    await wait;
    Object.assign(item, { answer_check: receipt, answer_checkable: false });
    await route.fulfill({ json: receipt });
  });
  await enter(page);
  await allow(page);
  await expect(modal(page)).toContainText("Closing this dialog cannot recall");
  await page.keyboard.press("Escape");
  await expect(button(page)).toBeDisabled();
  const other = page.getByRole("button", { name: "Edit answer" });
  await other.press("Enter");
  const field = modal(page).locator("textarea[name=answer]");
  await field.fill("A local revision");
  resume();
  await expect(result(page)).toContainText("Model suggestion");
  await expect(field).toBeFocused();
  await expect(field).toHaveValue("A local revision");
  expect(reads(library).map((r) => r.key)).toEqual([path + "/preview", path]);
});

const refreshFit = (page) => page.getByRole("button", { name: /^(刷新核对结果|Refresh check result)$/ });
const reread = (page) => page.evaluate(() => window.dispatchEvent(new Event("online")));

for (const locale of ["zh-CN", "en"]) {
  const zh = locale === "zh-CN";
  test.describe(locale + " requests without a receipt", () => {
    test.use({
      locale,
      colorScheme: zh ? "dark" : "light",
      viewport: { width: zh ? 320 : 390, height: 844 },
      hasTouch: true,
      reducedMotion: "reduce",
    });
    test("discloses uncertain usage and recorded requests without implying billing", async ({
      page,
      library,
    }) => {
      const { item } = setup(library);
      Object.assign(item, {
        answer_checkable: false,
        answer_check_blocked: "unknown_usage",
      });
      await enter(page);
      const notice = result(page);
      await expect(button(page)).toHaveCount(0);
      await expect(notice).toContainText(zh ? "用量尚未确定" : "Usage for this check is uncertain");
      await expect(notice).toContainText(zh ? "不表示已扣费" : "doesn’t confirm a charge");
      await expect(notice).not.toContainText("unknown_usage");
      await audit(page);
      item.answer_check_blocked = "duplicate";
      await refreshFit(page).tap();
      await expect(notice).toContainText(zh ? "已有问答核对记录" : "A check was requested");
      await expect(notice).toContainText(zh ? "不能据此判断回答是否正确" : "whether the answer is correct");
      await expect(notice).not.toContainText("duplicate");
      await expect(refreshFit(page)).toBeFocused();
      await expect(button(page)).toHaveCount(0);
      await audit(page);
      Object.assign(item, {
        answer_check_blocked: null,
        answer_check: receipt,
      });
      await refreshFit(page).press("Enter");
      await expect(notice).toContainText(zh ? "模型建议" : "Model suggestion");
      await expect(notice).toBeFocused();
      await expect(refreshFit(page)).toHaveCount(0);
      expect(reads(library)).toEqual([]);
    });
  });
}

test("withdraws a preview and its consent when another session used the check", async ({ page, library }) => {
  const { item } = setup(library);
  await enter(page);
  await previewed(page);
  await modal(page).getByRole("checkbox").press("Space");
  await expect(submit(page)).toBeEnabled();
  Object.assign(item, {
    answer_checkable: false,
    answer_check_blocked: "duplicate",
  });
  await reread(page);
  await expect(modal(page)).toHaveCount(0);
  await expect(button(page)).toHaveCount(0);
  await expect(refreshFit(page)).toBeFocused();
  await expect(result(page)).toContainText("A check was requested");
  Object.assign(item, {
    version_id: "v2",
    answer_checkable: true,
    answer_check_blocked: null,
  });
  await reread(page);
  await previewed(page);
  await expect(modal(page).getByRole("checkbox")).not.toBeChecked();
  await expect(submit(page)).toBeDisabled();
  expect(reads(library).map((r) => r.key)).toEqual([path + "/preview", path + "/preview"]);
});

test("keeps an in-flight check read-only while a reservation appears", async ({ page, library }) => {
  const { item } = setup(library);
  const wait = Promise.withResolvers();
  library.handlers.set(path, async (route) => {
    await wait.promise;
    Object.assign(item, { answer_check: receipt, answer_check_blocked: null });
    await route.fulfill({ json: receipt });
  });
  await enter(page);
  try {
    await allow(page);
    await expect(modal(page)).toContainText("Checking the reply");
    Object.assign(item, {
      answer_checkable: false,
      answer_check_blocked: "unknown_usage",
    });
    await reread(page);
    await expect(modal(page)).toHaveCount(0);
    await expect(button(page)).toHaveCount(0);
    await expect(refreshFit(page)).toBeFocused();
    await expect(result(page)).toContainText("Waiting for this check to finish");
  } finally {
    wait.resolve();
  }
  await expect(result(page)).toContainText("Model suggestion");
  await expect(result(page)).toBeFocused();
  expect(reads(library).map((r) => r.key)).toEqual([path + "/preview", path]);
});

test("keeps the refresh focused after a lost response with no saved suggestion", async ({
  page,
  library,
}) => {
  const { item } = setup(library);
  library.handlers.set(path, (route) => {
    Object.assign(item, {
      answer_checkable: false,
      answer_check_blocked: "duplicate",
    });
    return route.abort();
  });
  await enter(page);
  await allow(page);
  await expect(modal(page).getByRole("alert")).toBeVisible();
  await modal(page).getByRole("button", { name: "Refresh check result" }).press("Enter");
  await expect(result(page)).toContainText("A check was requested");
  await expect(refreshFit(page)).toBeFocused();
  await expect(button(page)).toHaveCount(0);
  await refreshFit(page).press("Enter");
  await expect(refreshFit(page)).toBeFocused();
  expect(reads(library).map((r) => r.key)).toEqual([path + "/preview", path]);
});

test("leaves an active editor untouched when another session blocks the check", async ({ page, library }) => {
  const { item } = setup(library);
  await enter(page);
  await page.getByRole("button", { name: "Edit answer" }).press("Enter");
  const field = modal(page).locator("textarea[name=answer]");
  await field.fill("Local answer");
  Object.assign(item, {
    answer_checkable: false,
    answer_check_blocked: "unknown_usage",
  });
  await reread(page);
  await expect(page.locator(".article [role=status]")).toContainText("Usage for this check is uncertain");
  await expect(field).toBeFocused();
  await expect(field).toHaveValue("Local answer");
  expect(reads(library)).toEqual([]);
});

test("discards a late preview once the current version becomes read-only", async ({ page, library }) => {
  const { item, preview } = setup(library);
  const waiting = Promise.withResolvers();
  const release = Promise.withResolvers();
  library.handlers.set(path + "/preview", async (route) => {
    waiting.resolve();
    await release.promise;
    await route.fulfill({ json: preview });
  });
  await enter(page);
  await button(page).press("Enter");
  await waiting.promise;
  Object.assign(item, { answer_checkable: false, answer_check_blocked: "unknown_usage" });
  const response = page.waitForResponse((reply) => reply.url().endsWith(path + "/preview"));
  try {
    await reread(page);
    await expect(refreshFit(page)).toBeFocused();
    await expect(modal(page)).toHaveCount(0);
  } finally {
    release.resolve();
  }
  await response;
  await refreshFit(page).press("Enter");
  await expect(result(page)).toContainText("Usage for this check is uncertain");
  await expect(button(page)).toHaveCount(0);
  await expect(modal(page)).toHaveCount(0);
  await expect(refreshFit(page)).toBeFocused();
  expect(reads(library).map((r) => r.key)).toEqual([path + "/preview"]);
});
