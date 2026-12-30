import { randomUUID } from "node:crypto";
import { expect } from "@playwright/test";
import { checkPage, openPage, selectPage, settle, test } from "./fixture.mjs";

const actions = (library, key) => library.requests.filter((r) => r.key === key && r.method === "POST");
const chooseSection = async (page, section) => {
  const picker = page.locator(".section-picker select");
  if (await picker.isVisible()) await picker.selectOption(section);
  else
    await page
      .locator(".settings nav button")
      .nth(["sources", "devices", "schedule", "models", "jobs", "manage", "appearance"].indexOf(section))
      .click();
  await settle(page);
};

for (const width of [390, 820, 1440]) {
  test.describe("Welcome " + width, () => {
    test.use({ viewport: { width, height: 900 }, hasTouch: width !== 1440 });
    test("lets new readers try sample data without credentials", async ({ page, library }) => {
      library.data["/session"].authenticated = false;
      library.data["/session"].setup = true;
      library.data["/session"].code_required = true;
      await openPage(page);
      await page.locator("input[name=code]").click();
      await expect(page.locator("input[name=code]")).toBeFocused();
      library.data["/session"] = {
        authenticated: true,
        demo: true,
        has_demo: true,
        setup: false,
        code_required: false,
      };
      await page.locator('a[href="/demo/"]').click();
      await expect(page.locator(".practice")).toBeVisible();
      await expect(page.locator(".sample-label")).toBeVisible();
      expect(actions(library, "/setup")).toHaveLength(0);
    });
  });
}
test("checks password confirmation and rejects invalid setup codes without leaking input", async ({
  page,
  library,
}) => {
  Object.assign(library.data["/session"], { authenticated: false, setup: true, code_required: true });
  library.handlers.set("/setup", (route) => route.fulfill({ status: 403, json: { code: "invalid_setup" } }));
  await openPage(page);
  const password = randomUUID();
  await page.locator("input[name=code]").fill(randomUUID());
  await page.locator("#password").fill(password);
  await page.locator("input[name=confirm]").fill(randomUUID());
  await page.locator(".signin form button.primary").click();
  await expect(page.getByRole("alert")).toContainText("match");
  expect(actions(library, "/setup")).toHaveLength(0);
  await page.locator("input[name=confirm]").fill(password);
  await page.locator(".signin form button.primary").click();
  await expect(page.getByRole("alert")).toContainText("Invalid setup code");
  expect(actions(library, "/setup")).toHaveLength(1);
  expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain(password);
});
test("retains drafts across language changes and grades only through explicit keyboard input", async ({
  page,
  library,
}) => {
  const day = library.data["/today"];
  const source = day.reviews[0];
  const key = "/review/" + source.id;
  const requests = [];
  library.handlers.set(key, async (route) => {
    const message = route.request().postDataJSON();
    requests.push(message);
    source.version += 1;
    if (message.action === "reveal") source.revealed_at = 1749456090;
    if (message.action === "independent") source.grade = "independent";
    return route.fulfill({ json: { ...source, answer: "Synchronous rotation." } });
  });
  await openPage(page);
  const draft = page.locator(".practice textarea");
  await draft.fill("Orbit · 轨道");
  await page.locator(".head-tools .lang").click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-CN");
  await expect(draft).toHaveValue("Orbit · 轨道");
  await expect(page.locator(".practice")).toHaveAttribute("data-review-id", source.id);
  await page.locator(".head-tools .lang").click();
  await expect(draft).toHaveValue("Orbit · 轨道");
  await expect(page.locator(".answer")).toHaveCount(0);
  await expect(page.locator(".grade-choices")).toHaveCount(0);
  expect(requests).toHaveLength(0);
  expect(library.requests.filter((r) => r.key === "/today")).toHaveLength(1);
  await page.getByRole("button", { name: "Show answer" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.locator(".answer")).toContainText("Synchronous rotation");
  await expect(page.locator(".grade-choices")).toBeVisible();
  await expect(page.locator(".answer h3")).toBeFocused();
  await page.getByRole("button", { name: "Recalled without a hint", exact: true }).focus();
  await page.keyboard.press("Space");
  await expect(page.locator(".result")).toContainText("Saved");
  await page.locator(".head-tools .lang").click();
  await expect(page.locator(".result")).toContainText("已保存");
  expect(requests.map((request) => request.action)).toEqual(["reveal", "independent"]);
  expect(JSON.stringify(requests)).not.toContain("Orbit");
  expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain("Orbit");
});

test("requires confirmation after viewing a hint", async ({ page, library }) => {
  const source = library.data["/today"].reviews[0];
  const key = "/review/" + source.id;
  const sent = [];
  library.handlers.set(key, (route) => {
    const body = route.request().postDataJSON();
    sent.push(body);
    if (body.action === "hint") source.hint_at = 1749456090;
    if (body.action === "reveal") source.revealed_at = 1749456100;
    const current = { ...source, hint: "Spin.", answer: source.revealed_at ? "Tidal locking." : null };
    if (body.action === "independent" && !body.confirm)
      return route.fulfill({ status: 409, json: { code: "hint_used", current } });
    if (body.action === "independent") current.grade = source.grade = "independent";
    return route.fulfill({ json: current });
  });
  await openPage(page);
  await page.getByRole("button", { name: "Show hint" }).click();
  await expect(page.locator(".practice .notice")).toContainText("Spin");
  await page.getByRole("button", { name: "Show answer" }).click();
  await page.getByRole("button", { name: "Recalled without a hint", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("opened a hint");
  expect(source.grade).toBeNull();
  await page.getByRole("button", { name: "Record without a hint" }).click();
  await expect(page.locator(".result")).toContainText("Saved");
  expect(sent.filter((item) => item.confirm)).toHaveLength(1);
});
test("retains the proposed grade locally until a conflicting grade is confirmed", async ({
  page,
  library,
}) => {
  const source = library.data["/today"].reviews[0];
  source.answer = "Spin.";
  source.revealed_at = 1749456090;
  const updated = { ...source, version: 9, grade: "assisted" };
  const key = "/review/" + source.id;
  let confirmed;
  library.handlers.set(key, (route) => {
    const body = route.request().postDataJSON();
    if (!body.confirm)
      return route.fulfill({ status: 409, json: { code: "grade_conflict", current: updated } });
    confirmed = body;
    source.version = 10;
    source.grade = body.action;
    return route.fulfill({ json: source });
  });
  await openPage(page);
  await page.getByRole("button", { name: "Couldn’t recall", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("elsewhere");
  expect(confirmed).toBeUndefined();
  await page.getByRole("button", { name: /Change to/ }).click();
  await expect(page.locator(".result")).toContainText("Saved");
  expect(confirmed).toEqual({ version: 9, confirm: true, action: "miss" });
});

test("abandons stale keyword results and carries one draft between search modes without sending", async ({
  page,
  library,
}) => {
  await openPage(page);
  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog");
  const field = dialog.getByRole("searchbox");
  const modes = dialog.locator(".segments button");
  const results = dialog.locator(".list-link");
  await field.fill("Moon");
  await field.press("Enter");
  await expect(results).toHaveCount(4);
  await field.fill("");
  await expect(results).toHaveCount(0);
  await field.fill("Find archived examples");
  await expect(results).toHaveCount(0);
  await modes.last().click();
  await expect(field).toHaveValue("Find archived examples");
  await field.fill("Orbital period");
  await modes.first().click();
  await expect(field).toHaveValue("Orbital period");
  await expect(results).toHaveCount(0);
  await modes.last().click();
  await expect(field).toHaveValue("Orbital period");
  expect(actions(library, "/knowledge")).toHaveLength(1);
  expect(actions(library, "/questions")).toHaveLength(1);
  expect(
    await page.evaluate(() => JSON.stringify([localStorage, sessionStorage, history.state, location.href])),
  ).not.toContain("Orbital period");
});
test("ignores a keyword response that arrives after the draft changes", async ({ page, library }) => {
  let release;
  const held = new Promise((resolve) => {
    release = resolve;
  });
  library.handlers.set("/knowledge", async (route) => {
    await held;
    return route.fulfill({ json: library.data["/knowledge"] });
  });
  await openPage(page);
  await page.keyboard.press("Control+k");
  const search = page.getByRole("searchbox");
  await search.fill("Temporary search");
  await search.press("Enter");
  await expect.poll(() => actions(library, "/knowledge").length).toBe(1);
  await search.fill("Revised search");
  release();
  await settle(page);
  await expect(search).toHaveValue("Revised search");
  await expect(page.getByRole("dialog").locator(".list-link")).toHaveCount(0);
  expect(actions(library, "/knowledge")).toHaveLength(1);
});
test("offers read-only backup help for portable and Python installations", async ({ page, library }) => {
  await openPage(page, "/#settings");
  await chooseSection(page, "manage");
  const help = page.locator(".backup-help");
  await help.locator("summary").press("Enter");
  await expect(help.locator("code")).toHaveText([
    "./shiwen backup --help",
    ".\\shiwen.exe backup --help",
    "python -m shiwen.backup --help",
  ]);
  await expect(help).toContainText("leave your data unchanged");
  await page.locator(".head-tools .lang").click();
  await expect(help).toContainText("只显示帮助");
  expect(actions(library, "/backup")).toHaveLength(0);
});
test("only sends semantic queries after consent and checks the selected model revision", async ({
  page,
  library,
}) => {
  const settings = library.data["/models"];
  settings.config.embed = "local";
  settings.routes = [
    {
      id: "local",
      kind: "local",
      model: "LocalText",
      operations: ["embed"],
      ready: true,
      paid: false,
      input_micros: 0,
      output_micros: 0,
    },
  ];
  const bodies = [];
  library.handlers.set("/knowledge", (route) => {
    bodies.push(route.request().postDataJSON());
    return route.fulfill({
      json: { ...library.data["/knowledge"], semantic: "unavailable", revalidation: "d".repeat(64) },
    });
  });
  library.handlers.set("/search/revalidate", (route) => route.fulfill({ json: { valid: true } }));
  await openPage(page);
  await page.keyboard.press("Control+k");
  await page.getByRole("searchbox").fill("trajectory");
  await page.getByRole("button", { name: "Semantic search" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("LocalText");
  expect(bodies).toHaveLength(0);
  await page.getByRole("button", { name: "Search now" }).click();
  await expect(dialog).toContainText("Vector search unavailable");
  expect(bodies).toHaveLength(1);
  expect(bodies[0]).toEqual({
    query: "trajectory",
    semantic: true,
    expected_revision: settings.revision,
    limit: 100,
  });
  await page.keyboard.press("Escape");
  expect(page.url()).not.toContain("trajectory");
  expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain("trajectory");
});

test("does not enable model processing implicitly when a source is created", async ({ page, library }) => {
  let saved;
  library.handlers.set("/scopes", (route) => {
    saved = route.request().postDataJSON();
    return route.fulfill({ json: { ...saved, id: "s2" } });
  });
  await openPage(page, "/#settings");
  await page.getByRole("button", { name: "Add source" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.locator("input[name=label]").fill("Sky notes");
  for (const name of ["account", "workspace", "project"])
    await dialog.locator("input[name=" + name + "]").fill(name + "Alias");
  await dialog.locator("input[name=personal]").check();
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(dialog).toHaveCount(0);
  expect(saved).toMatchObject({ personal: true, allow_model: false, lookup: false, retention: "summary" });
  expect(actions(library, "/models")).toHaveLength(0);
});
test("guards settings edits against stale model configurations", async ({ page, library }) => {
  let attempt;
  library.handlers.set("/models", (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: library.data["/models"] });
    attempt = route.request().postDataJSON();
    return route.fulfill({ status: 409, json: { code: "stale_config" } });
  });
  await openPage(page, "/#settings");
  await chooseSection(page, "models");
  await page.locator(".model-advanced > summary").press("Enter");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toContainText("Model settings changed");
  expect(attempt).toMatchObject({
    expected_revision: 3,
    allow_paid: false,
    allow_plan: false,
    background: false,
    daily_calls: 0,
  });
});
for (const locale of ["zh-CN", "en"]) {
  test.describe("Connection and authorization " + locale, () => {
    test.use({ locale });
    test("reports failures, recovers and returns to sign-in on expiry", async ({ page, library }) => {
      await openPage(page);
      library.handlers.set("/today", (route) => route.abort("failed"));
      await page.locator(".refresh").click();
      await expect(page.getByRole("alert")).toContainText(locale === "en" ? "Can’t reach" : "无法连接");
      await expect(page.locator(".live")).toBeEmpty();
      library.handlers.delete("/today");
      await page.getByRole("alert").locator("button").click();
      await expect(page.locator(".practice")).toBeVisible();
      library.handlers.set("/questions/q1", (route) =>
        route.fulfill({ status: 403, json: { code: "scope_denied" } }),
      );
      await selectPage(page, "questions");
      await expect(page.getByRole("alert")).toContainText(locale === "en" ? "restricted" : "权限不足");
      library.handlers.set("/today", (route) =>
        route.fulfill({ status: 401, json: { code: "unauthorized" } }),
      );
      await page.locator(".refresh").click();
      await expect(page.locator(".signin")).toBeVisible();
      await expect(page.getByRole("alert")).toContainText(locale === "en" ? "expired" : "过期");
      await expect(page.locator(".workspace")).toHaveCount(0);
    });
    test("shows an empty library and an understandable zero-result state", async ({ page, library }) => {
      Object.assign(library.data["/today"], { reviews: [], coverage: [], highlights: [], gaps: [] });
      library.data["/knowledge"] = { items: [], total: 0 };
      library.data["/questions"] = { items: [], total: 0 };
      await openPage(page);
      await expect(page.locator(".cover")).toBeVisible();
      await page.keyboard.press("Control+k");
      await page.getByRole("searchbox").fill("eclipse");
      await page.keyboard.press("Enter");
      await expect(page.getByRole("dialog")).toContainText(locale === "en" ? "No matches" : "没有找到");
      await checkPage(page);
    });
  });
}
