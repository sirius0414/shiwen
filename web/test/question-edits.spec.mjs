import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { openPage, test } from "./fixture.mjs";

const path = "/questions/q1";
const version = "a".repeat(64);
const replacement = "b".repeat(64);
const patchCount = (library) => library.requests.filter((r) => r.method === "PATCH" && r.key === path).length;
const refresh = (page) => page.evaluate(() => window.dispatchEvent(new Event("online")));
const classify = /Edit classification|修改分类/;
const split = /Edit subquestions|编辑子问题/;
const draft = "How bright is the moon?";
async function openEditor(page, name = split) {
  await openPage(page, "/#questions");
  await page.locator(".result-list .question-link").first().click();
  await page.getByRole("button", { name }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  return dialog;
}
async function inspect(page) {
  const report = await new AxeBuilder({ page })
    .include("dialog")
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(report.violations.map((i) => i.id)).toEqual([]);
  expect(
    await page.getByRole("dialog").evaluate((el) => el.scrollWidth - el.clientWidth),
  ).toBeLessThanOrEqual(1);
}
for (const locale of ["zh-CN", "en"]) {
  const zh = locale === "zh-CN";
  test.describe(locale + " question edit version", () => {
    test.use({
      locale,
      viewport: zh ? { width: 320, height: 780 } : { width: 1440, height: 900 },
      colorScheme: zh ? "dark" : "light",
      reducedMotion: "reduce",
    });
    test("sends only changed fields and the originally opened version", async ({ page, library }) => {
      const edits = [];
      library.handlers.set(path, (r) => {
        if (r.request().method() === "PATCH") edits.push(r.request().postDataJSON());
        return r.fulfill({ json: library.data[path] });
      });
      const dialog = await openEditor(page, zh ? classify : split);
      await expect(dialog).not.toContainText(version);
      if (zh) await dialog.locator("input[name=scene]").fill("望远镜观测");
      else await dialog.locator("textarea").fill("   " + draft + "\n\n");
      await dialog.locator("button.primary").press("Enter");
      await expect(dialog).toHaveCount(0);
      expect(edits).toEqual([
        { ...(zh ? { scene: "望远镜观测" } : { parts: [draft] }), expected_revision: version },
      ]);
    });
    test("keeps old services readable and requires a new editor after a server upgrade", async ({
      page,
      library,
    }) => {
      delete library.data[path].edit_revision;
      const dialog = await openEditor(page, zh ? split : classify);
      await expect(dialog.getByRole("alert")).toContainText(zh ? "升级服务端" : "Update the server");
      const field = dialog.locator(zh ? "textarea" : "input[name=scene]");
      await expect(field).toHaveJSProperty("readOnly", true);
      await expect(dialog.locator("button.primary")).toBeDisabled();
      await inspect(page);
      await dialog.locator("form").evaluate((f) => f.requestSubmit());
      expect(patchCount(library)).toBe(0);
      library.data[path].edit_revision = replacement;
      await refresh(page);
      await expect(dialog.getByRole("alert")).toContainText(zh ? "复制" : "Copy any text");
      await expect(dialog.locator("button.primary")).toBeDisabled();
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: zh ? split : classify }).click();
      await expect(field).toBeEditable();
      await expect(dialog.locator("button.primary")).toBeEnabled();
      expect(patchCount(library)).toBe(0);
    });
  });
}

test("does not send invalid, non-string or truncated versions", async ({ page, library }) => {
  const detail = library.data[path];
  for (const marker of [null, "A".repeat(64), "a".repeat(63), "0".repeat(65), [version]]) {
    detail.edit_revision = marker;
    const dialog = await openEditor(page);
    await expect(dialog.getByRole("alert")).toContainText("Update the server");
    await dialog.locator("form").evaluate((f) => f.requestSubmit());
    await expect(dialog.locator("button.primary")).toBeDisabled();
    await page.keyboard.press("Escape");
    await page.goto("/#today");
  }
  expect(patchCount(library)).toBe(0);
});

test("keeps a split draft after a rejected write without replaying it against the latest version", async ({
  page,
  library,
}) => {
  const detail = library.data[path],
    submitted = [];
  library.handlers.set(path, (route) => {
    if (route.request().method() === "PATCH") {
      submitted.push(route.request().postDataJSON());
      detail.edit_revision = replacement;
      return route.fulfill({ status: 409, json: { code: "stale_version" } });
    }
    return route.fulfill({ json: detail });
  });
  const dialog = await openEditor(page);
  const field = dialog.locator("textarea");
  await field.fill(draft);
  const retry = page.waitForResponse((r) => r.request().method() === "GET" && r.url().endsWith(path));
  await dialog.locator("button.primary").click();
  await retry;
  await expect(dialog.getByRole("alert")).toContainText("Copy any text");
  await expect(field).toHaveValue(draft);
  await expect(dialog.locator("button.primary")).toBeDisabled();
  await dialog.locator("form").evaluate((f) => f.requestSubmit());
  await inspect(page);
  expect(submitted).toEqual([{ parts: [draft], expected_revision: version }]);
});

test("a silent revision change blocks saving even when all visible text is unchanged", async ({
  page,
  library,
}) => {
  const dialog = await openEditor(page, classify);
  const field = dialog.locator("input[name=scene]");
  await field.fill("Observation");
  library.data[path].edit_revision = replacement;
  await refresh(page);
  await expect(dialog.getByRole("alert")).toContainText("Copy any text");
  await expect(field).toHaveValue("Observation");
  await expect(dialog.locator("button.primary")).toBeDisabled();
  await dialog.locator("form").evaluate((f) => f.requestSubmit());
  expect(patchCount(library)).toBe(0);
});

test("rechecks in progress block submission and restore the draft only for the same version", async ({
  page,
  library,
}) => {
  const dialog = await openEditor(page);
  const field = dialog.locator("textarea");
  await field.fill(draft);
  let release;
  const delayed = new Promise((done) => {
    release = done;
  });
  library.handlers.set(path, async (route) => {
    if (route.request().method() === "GET") await delayed;
    return route.fulfill({ json: library.data[path] });
  });
  await refresh(page);
  try {
    await expect(dialog.locator("button.primary")).toBeDisabled();
    await dialog.locator("form").evaluate((f) => f.requestSubmit());
  } finally {
    release();
  }
  await expect(dialog.locator("button.primary")).toBeEnabled();
  await expect(field).toHaveValue(draft);
  expect(patchCount(library)).toBe(0);
});

test("a question changing from partial to complete also blocks a stale draft", async ({ page, library }) => {
  library.data[path].complete = false;
  const dialog = await openEditor(page);
  await dialog.locator("textarea").fill(draft);
  library.data[path].complete = true;
  await refresh(page);
  await expect(dialog.getByRole("alert")).toContainText("Copy any text");
  await expect(dialog.locator("button.primary")).toBeDisabled();
  expect(patchCount(library)).toBe(0);
});
