import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, selectPage, test } from "./fixture.mjs";

async function audit(page) {
  await checkPage(page);
  const scan = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(scan.violations.map(({ id }) => id)).toEqual([]);
}

test("shows local eligibility checks alongside jobs and clears them on refresh", async ({
  page,
  library,
}) => {
  const admin = library.data["/settings"];
  admin.practice_checks = 1234;
  await openPage(page, "/#settings");
  await page.getByRole("button", { name: "Processing jobs" }).press("Enter");
  const panel = page.locator(".options");
  const status = panel.getByRole("status").filter({ hasText: "awaiting checks" });
  await expect(status).toContainText("Earlier questions awaiting checks · 1,234");
  await expect(status).toContainText("locally without calling a model");
  await expect(status).toContainText("Practice is paused for these questions. Past grades are kept.");
  await expect(panel).not.toContainText("No records yet");
  await audit(page);
  const refresh = panel.getByRole("button", { name: "Refresh" });
  admin.jobs.push({
    id: "local",
    kind: "rules",
    state: "done",
    scope_id: "s1",
    attempts: 1,
    reason: "",
    next_at: 0,
    updated_at: 1749456000,
  });
  admin.practice_checks = 1;
  await refresh.press("Enter");
  await expect(status.locator("strong")).toHaveText("Earlier questions awaiting checks · 1");
  await expect(panel.locator(".setting-row")).toHaveCount(1);
  admin.jobs = [];
  admin.practice_checks = 0;
  await refresh.press("Enter");
  await expect(status).toHaveCount(0);
  await expect(panel).toContainText("No records yet");
  delete admin.practice_checks;
  await Promise.all([page.waitForResponse("**/api/settings"), refresh.press("Enter")]);
  await expect(panel).toContainText("No records yet");
  await expect(status).toHaveCount(0);
  expect(library.requests.some(({ key, method }) => key.includes("model") || method !== "GET")).toBe(false);
});

test("keeps unaffected practice available without exposing a background notice", async ({
  page,
  library,
}) => {
  const today = library.data["/today"];
  today.practice_checks = 2;
  await openPage(page);
  const input = page.locator(".practice textarea");
  await input.fill("One possible explanation");
  await expect(page.getByText(/awaiting checks/)).toHaveCount(0);
  await selectPage(page, "review");
  await expect(page.locator(".empty-period")).not.toContainText("awaiting checks");
  await selectPage(page, "today");
  await expect(input).toHaveValue("One possible explanation");
  today.reviews = [];
  await page.reload();
  await expect(page.locator(".cover").getByRole("status")).toContainText("awaiting checks · 2");
  await selectPage(page, "review");
  await expect(page.locator(".empty-period")).not.toContainText("awaiting checks");
  expect(library.requests.some(({ key }) => key === "/settings" || key === "/models")).toBe(false);
});

test.describe("pending checks on a narrow screen", () => {
  test.use({
    locale: "zh-CN",
    colorScheme: "dark",
    reducedMotion: "reduce",
    viewport: { width: 390, height: 844 },
    hasTouch: true,
  });
  test("explains paused questions on the empty desk and report without requesting settings", async ({
    page,
    library,
  }) => {
    const today = library.data["/today"];
    today.reviews = [];
    library.data["/review"].items[0].eligible = false;
    await openPage(page);
    const desk = page.locator(".cover");
    await expect(desk.getByRole("status")).toHaveCount(0);
    today.practice_checks = 3;
    await page.reload();
    const title = "待核对的旧题 · 3";
    await expect(desk.getByRole("status")).toContainText(title);
    await expect(desk).toContainText("相关练习暂停，已有成绩保留");
    await audit(page);
    await selectPage(page, "review");
    const report = page.locator(".empty-period");
    await expect(report.getByRole("status")).toContainText(title);
    await expect(report).toContainText("服务端在本地核对练习资格，不调用模型");
    await audit(page);
    expect(library.requests.some(({ key }) => key === "/settings" || key === "/models")).toBe(false);
    library.data["/settings"].practice_checks = 3;
    await selectPage(page, "settings");
    await page.locator(".section-picker select").selectOption("jobs");
    const panel = page.locator(".options");
    await expect(panel.getByRole("status")).toContainText(title);
    await expect(panel).not.toContainText("暂无记录");
    await audit(page);
    today.practice_checks = 0;
    await page.reload();
    await selectPage(page, "today");
    await expect(desk.getByRole("status")).toHaveCount(0);
    await selectPage(page, "review");
    await expect(report.getByRole("status")).toHaveCount(0);
    expect(library.requests.filter(({ method }) => method !== "GET")).toEqual([]);
  });
});
