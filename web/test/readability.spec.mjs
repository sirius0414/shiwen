import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, selectPage, test } from "./fixture.mjs";

function archive(library, kind = "chat") {
  const settings = library.data["/settings"];
  settings.scopes[0].kind = kind;
  Object.assign(settings.coverage[0], {
    kind,
    status: "partial",
    reason: "incomplete_window",
    complete: false,
    schedule: "manual",
    gaps: [{ start: 1749456000, stop: 1749456060 }],
    backfills: [{ day: "2025-06-09", start: 1749456000, stop: 1749456060, requested_at: 1749456070 }],
  });
  for (const q of library.data["/questions"].items) q.source = kind;
  library.data["/questions/q1"].source = kind;
  library.data["/today"].reviews[0].source = kind;
  return settings;
}
async function audit(page) {
  await checkPage(page);
  const scan = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(scan.violations.map((issue) => issue.id)).toEqual([]);
}

for (const [reason, english, chinese] of [
  ["codex_incomplete", "Received questions are kept", "已收到的提问会保留"],
  ["codex_partial", "Check Questions for received messages", "可在提问记录查看已收到的内容"],
]) {
  test("explains incomplete Codex coverage in both languages for " + reason, async ({ page, library }) => {
    const data = archive(library, "codex");
    Object.assign(data.coverage[0], { reason, last_success: null });
    await openPage(page);
    await selectPage(page, "settings");
    const coverage = page.locator(".coverage article").first();
    await expect(coverage).toContainText("No complete scan yet");
    await expect(coverage).toContainText(english);
    await expect(coverage).not.toContainText(reason);
    await page.locator(".head-tools .lang").press("Enter");
    await expect(coverage).toContainText("尚无完整检查记录");
    await expect(coverage).toContainText(chinese);
    await expect(coverage).not.toContainText(reason);
    await checkPage(page);
    expect(library.requests.some((r) => r.key.includes("/backfill"))).toBe(false);
  });
}

test("does not offer a date check or count pairing as a history reader for a saved Chat source", async ({
  page,
  library,
}) => {
  const data = archive(library);
  await openPage(page);
  const coverage = page.locator(".coverage");
  await expect(coverage).toContainText("No history reader");
  await expect(coverage.locator("details")).toHaveCount(0);
  await expect(coverage).not.toContainText("Partially read");
  await expect(page.locator(".practice textarea")).toBeVisible();
  await selectPage(page, "settings");
  await expect(page.locator(".guide")).toHaveAttribute("open", "");
  await expect(page.locator(".guide")).not.toContainText("Bind a project");
  await expect(page.locator(".guide")).toContainText("Preview the data");
  await expect(page.locator(".guide")).toContainText("export ZIP or conversation JSON");
  await expect(page.locator(".welcome-outcome")).toContainText("Visible entries");
  await expect(coverage).toContainText("cannot run");
  await expect(page.locator(".pending-checks")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Check a date again" })).toHaveCount(0);
  const add = page.getByRole("button", { name: "Add a snapshot source" });
  await add.press("Enter");
  await expect(page.locator("dialog select").first()).toHaveValue("snapshot");
  await expect(page.getByRole("dialog")).toContainText("confirm to import");
  await page.locator("dialog .lang").click();
  await expect(page.getByRole("dialog")).toContainText("导出 ZIP 或会话 JSON");
  await expect(page.getByRole("dialog")).toContainText("不计入自动同步覆盖");
  await page.locator("dialog .lang").click();
  await page.keyboard.press("Escape");
  await expect(add).toBeFocused();
  await page.getByRole("button", { name: "Manage source" }).press("Enter");
  const dialog = page.getByRole("dialog");
  await expect(dialog.locator(".permission-preview")).toContainText("cannot fetch new conversations");
  await expect(dialog.locator("[name=enabled]")).toBeChecked();
  await dialog.locator("[name=enabled]").uncheck();
  await page.keyboard.press("Escape");
  expect(data.scopes[0].enabled).toBe(true);
  await audit(page);
  expect(library.requests.filter((r) => r.key.startsWith("/devices") || r.key.startsWith("/scopes"))).toEqual(
    [],
  );
});

test("keeps denied and paused states visible, and checks only eligible sources in mixed libraries", async ({
  page,
  library,
}) => {
  const data = archive(library, "work");
  const template = data.scopes[0],
    row = data.coverage[0];
  data.scopes.push({ ...template, id: "s2", kind: "codex", label: "Lab" });
  data.coverage.push({
    ...row,
    scope_id: "s2",
    label: "Lab",
    kind: "codex",
    status: "partial",
    backfills: [],
  });
  row.status = "denied";
  await openPage(page);
  const coverage = page.locator(".coverage article");
  await expect(coverage.first()).toContainText("Access denied");
  await expect(coverage.last()).toContainText("Partially read");
  await expect(coverage.last().locator("details")).toHaveCount(1);
  row.status = "paused";
  await selectPage(page, "settings");
  await expect(coverage.first()).toContainText("Paused");
  await expect(page.locator(".setting-row").first()).not.toContainText("Check a date again");
  await expect(page.locator(".setting-row").last()).toContainText("Check a date again");
  await expect(page.locator(".guide")).not.toContainText("A paired device has sync access");
  await page.locator(".settings nav button").nth(1).click();
  await page.getByRole("button", { name: "Pair device" }).click();
  const upload = page.locator("input[name=permission][value=sync]");
  const first = page.locator("dialog input[name=scope]").first();
  const last = page.locator("dialog input[name=scope]").last();
  await first.check();
  await expect(upload).toBeDisabled();
  await expect(page.locator("input[value=lookup]")).toBeEnabled();
  await expect(page.locator("input[value=review]")).toBeEnabled();
  await last.check();
  await upload.check();
  await last.uncheck();
  await expect(upload).toBeDisabled();
  await expect(upload).not.toBeChecked();
  await last.check();
  await expect(upload).not.toBeChecked();
  await audit(page);
});

test("explains why a previously offered recheck cannot be submitted when capabilities change", async ({
  page,
  library,
}) => {
  library.handlers.set("/scopes/s1/backfill", (r) =>
    r.fulfill({ status: 409, json: { code: "source_unavailable" } }),
  );
  await openPage(page, "/#settings");
  await page.getByRole("button", { name: "Check a date again" }).click();
  await page.getByRole("button", { name: "Request catch-up" }).click();
  await expect(page.getByRole("alert")).toContainText("Import a snapshot");
  await page.locator("dialog .lang").click();
  await expect(page.getByRole("alert")).toContainText("无法按日补查");
  expect(library.requests.filter((r) => r.key.endsWith("/backfill"))).toHaveLength(1);
});

test.describe("saved Work material on a narrow screen", () => {
  test.use({ locale: "zh-CN", colorScheme: "dark", viewport: { width: 390, height: 844 }, hasTouch: true });
  test("finds prior material without implying new collection and opens the old question", async ({
    page,
    library,
  }) => {
    const data = archive(library, "work");
    Object.assign(data.coverage[0], {
      status: "unsupported",
      schedule: "unavailable",
      reason: "no_history_provider",
    });
    await openPage(page);
    await expect(page.locator(".coverage")).toContainText("无历史读取接口");
    await page.keyboard.press("Control+k");
    const dialog = page.getByRole("dialog");
    await dialog.locator('input[type="search"]').fill("月球");
    await page.keyboard.press("Enter");
    const row = dialog.locator(".found").last().locator(".list-link").first();
    await expect(row).toContainText("Work · 已有资料");
    await row.press("Enter");
    await expect(page.locator(".article")).toContainText("只检索已收录");
    await selectPage(page, "questions");
    await page.getByRole("button", { name: "筛选" }).click();
    await page.locator(".filters select").first().selectOption("work");
    await expect(page.locator(".filters")).toContainText("无法读取新对话");
    await page.locator(".head-tools .lang").click();
    await expect(page.locator(".filters")).toContainText("Search covers saved records");
    await expect(page.locator(".filters select").first()).toHaveValue("work");
    await audit(page);
    expect(library.requests.some((r) => r.key.startsWith("/models") || r.key.includes("/backfill"))).toBe(
      false,
    );
  });
});
