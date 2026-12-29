import { expect } from "@playwright/test";
import { checkPage, openPage, selectPage, settle, test } from "./fixture.mjs";

test("distinguishes answers in separate contexts and edits a repeated question only once", async ({
  page,
  library,
}) => {
  const source = library.data["/questions/q1"];
  const part = source.parts[0];
  source.parts = [
    { ...part, scope: "unspecified" },
    { ...part, id: "second", knowledge_id: "k2", scope: "Northern hemisphere" },
  ];
  await openPage(page, "/#questions");
  const choices = page.locator(".article button.list-link");
  await expect(choices).toHaveCount(2);
  await expect(choices.first()).toContainText("Scope · Not specified");
  await expect(choices.last()).toContainText("Northern hemisphere");
  await page.getByRole("button", { name: "Edit subquestions" }).click();
  await expect(page.locator("textarea[name=parts]")).toHaveValue(part.question);
  await page.keyboard.press("Escape");
  await page.locator(".head-tools .lang").click();
  await expect(choices.first()).toContainText("适用范围 · 未注明");
});
test("distinguishes older answers in a conflict and explains what splitting preserves", async ({
  page,
  library,
}) => {
  const item = library.data["/knowledge/k1"];
  item.status = "conflict";
  item.versions.push({
    ...item.versions[0],
    id: "old",
    historical: true,
    answer: "An earlier observation.",
    status: "stale",
  });
  await openPage(page, "/#knowledge");
  await page.locator(".chapter button").last().click();
  const versions = page.locator(".version");
  await expect(versions.first()).not.toContainText("The source changed");
  await expect(versions.last()).toContainText("The source changed");
  await expect(versions.last().getByRole("button", { name: "Use this version" })).toBeEnabled();
  await versions.last().getByRole("button", { name: "Split by scope" }).click();
  await expect(page.getByRole("dialog")).toContainText("The old answer stays out of practice");
  await page.getByRole("dialog").locator(".lang").click();
  await expect(page.getByRole("dialog")).toContainText("拆出的旧答复不参与练习");
});
test("renames a topic, checks changes and undoes the same revision", async ({ page, library }) => {
  const wiki = library.data["/wiki"];
  const topic = wiki.topics[0];
  const original = topic.title;
  const destination = "Observations";
  const emitted = [];
  library.handlers.set("/wiki/changes", (route) => {
    emitted.push(route.request().postDataJSON());
    topic.title = destination;
    topic.revision = "2";
    topic.manual = true;
    topic.changes = [{ kind: "rename", at: 1749456090, count: 1 }];
    wiki.undo = [{ id: "change1", scope_id: "s1", kind: "rename", revision: "2", at: 1749456090 }];
    return route.fulfill({ json: { topic_id: "t1" } });
  });
  library.handlers.set("/wiki/changes/change1/undo", (route) => {
    emitted.push(route.request().postDataJSON());
    topic.title = original;
    topic.revision = "3";
    wiki.undo = [];
    return route.fulfill({ json: { ok: true } });
  });
  await openPage(page, "/#knowledge");
  await page.getByRole("button", { name: "Organize topic" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Topic title").fill(destination);
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(page.locator(".topic>header>h2")).toHaveText(destination);
  await page.locator(".topic-history summary").click();
  await expect(page.locator(".topic-history")).toContainText("Topic renamed");
  await page.getByRole("button", { name: "Undo last edit" }).click();
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await dialog.getByRole("button", { name: "Undo last edit" }).click();
  await expect(page.locator(".topic>header>h2")).toHaveText(original);
  expect(emitted).toEqual([
    { scope_id: "s1", topic_id: "t1", title: destination, kind: "rename", revision: "1" },
    { scope_id: "s1", revision: "2" },
  ]);
});
test("shows shared entries across topics without duplicating sources", async ({ page, library }) => {
  const wiki = library.data["/wiki"];
  const first = wiki.topics[0];
  wiki.topics.push({ ...first, id: "t2", title: "Other observations" });
  await openPage(page, "/#knowledge");
  await expect(page.locator(".topic-references")).toContainText("Also in");
  await page.locator(".topic-references button").click();
  await expect(page.locator(".topic>header>h2")).toHaveText("Other observations");
  await page.locator(".chapter button").last().click();
  await expect(page.locator(".article h2")).toHaveText(first.entries[0].question);
  await page.goBack();
  await expect(page.locator(".topic>header>h2")).toHaveText("Other observations");
});
test("sends the frozen revision if another device updates the answer after the last read", async ({
  page,
  library,
}) => {
  const key = "/knowledge/k1";
  const item = library.data[key];
  let sent;
  library.handlers.set(key, (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: item });
    sent = route.request().postDataJSON();
    return route.fulfill({ status: 409, json: { code: "stale_version" } });
  });
  await openPage(page, "/#knowledge");
  await page.locator(".chapter button").last().click();
  await page.getByRole("button", { name: "Edit answer" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.locator('[name="answer"]').fill("Edited locally");
  const read = page.waitForResponse(
    (response) => new URL(response.url()).pathname === "/api" + key && response.request().method() === "GET",
  );
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await read;
  item.version_id = "v2";
  item.answer = "Another revision.";
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(page.locator(".article>.fact")).toContainText(item.answer);
  await expect(dialog.getByRole("alert")).toContainText("changed");
  await expect(dialog.locator('[name="answer"]')).toHaveValue("Edited locally");
  expect(sent).toMatchObject({ version_id: "v1", answer: "Edited locally" });
});
test("requires a fresh removal preview when another device changes the source", async ({ page, library }) => {
  let submits = 0;
  const preview = {
    summary: "Sample note",
    token: "first",
    messages: 7,
    evidence: 2,
    knowledge: 1,
    versions: 1,
    reviews: 2,
    relations: 0,
    indexes: 2,
    days: 1,
    jobs: 2,
    preserved: 0,
    mirrors: 1,
    disabled_mirrors: 1,
    separations: 2,
    detached_separations: 3,
  };
  library.data["/removal/preview"] = preview;
  library.handlers.set("/removal", (route) => {
    submits++;
    preview.token = "newer";
    return route.fulfill({ status: 409, json: { code: "stale_preview" } });
  });
  await openPage(page, "/#questions");
  await page.locator(".reader button.red").click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("disabled sources");
  await expect(dialog).toContainText("Split records to remove · 2");
  await expect(dialog).toContainText("after losing the old link · 3");
  await dialog.locator("button.danger").click();
  await expect(dialog.getByRole("alert")).toContainText("changed");
  await expect(dialog.locator("button.danger")).toBeDisabled();
  await dialog.getByRole("button", { name: "Retry" }).click();
  await expect(dialog.locator("button.danger")).toBeEnabled();
  await dialog.getByRole("button", { name: "Cancel" }).click();
  expect(submits).toBe(1);
});
test("blocks partial exports for both supported formats", async ({ page, library }) => {
  const exports = [];
  page.on("download", () => exports.push(true));
  library.handlers.set("/export", (route) =>
    route.fulfill({
      body: route.request().url().includes("json") ? '{"complete":false}' : "## Incomplete export\n",
    }),
  );
  await openPage(page, "/#settings");
  await page.getByRole("button", { name: "Data management" }).click();
  for (const format of ["JSON", "Markdown"]) {
    await page.getByRole("button", { name: "Download " + format }).click();
    await expect(page.getByRole("alert")).toContainText("Export interrupted");
  }
  expect(exports).toHaveLength(0);
});
test("distinguishes editable categories from manually assigned labels", async ({ page, library }) => {
  const detail = library.data["/questions/q1"];
  Object.assign(detail, { domain: "计算机", scene: "实践", manual_scene: true });
  await openPage(page, "/#questions");
  await expect(page.locator(".article header")).toContainText("Computing");
  await expect(page.locator(".article header")).toContainText("实践");
  await page.locator(".head-tools .lang").click();
  await expect(page.locator(".article header")).toContainText("计算机");
  await expect(page.locator(".article header")).toContainText("实践");
  await checkPage(page);
});
function preparePreview(library) {
  const settings = library.data["/models"];
  settings.config.generate = "chosen";
  settings.config.daily_calls = 5;
  settings.config.allow_plan = true;
  settings.routes = [
    {
      id: "chosen",
      kind: "plan",
      profile: "Demo",
      model: "Model",
      display_name: "Reader",
      operations: ["generate"],
      ready: true,
      paid: false,
      input_micros: null,
      output_micros: null,
    },
  ];
  const sent = [];
  library.data["/questions/q1/preview"] = {
    preview_id: "p1",
    page: 1,
    pages: 1,
    payload: { parts: [{ ref: "A", text: "Extracted text" }] },
    verify: null,
    verify_limit: 0,
  };
  library.handlers.set("/questions/q1/process", (route) => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ json: { queued: true } });
  });
  return sent;
}

test("requires preview confirmation before sending a model job", async ({ page, library }) => {
  const sent = preparePreview(library);
  await openPage(page, "/#questions");
  await page.getByRole("button", { name: "Process with a model" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Extracted text");
  await expect(dialog).toContainText("Demo · Reader");
  expect(sent).toEqual([]);
  await dialog.locator("button.primary").click();
  await expect(dialog).toHaveCount(0);
  expect(sent).toEqual([{ operation: "generate", expected_revision: 3, preview_id: "p1" }]);
});
test("shows the total consecutive line count beside one copy before sending", async ({ page, library }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
  const sent = preparePreview(library);
  const { payload } = library.data["/questions/q1/preview"];
  const sentence = "Give the seal time to dry.";
  payload.sources = [
    { ref: "s1", role: "assistant", text: "Spread a thin layer." },
    { ref: "s2", role: "assistant", text: sentence, repetitions: 4 },
    { ref: "s3", role: "assistant", text: "Check the seal.", repetitions: 1200 },
  ];
  await openPage(page, "/#questions");
  await page.locator(".result-list .question-link").first().click();
  await page.getByRole("button", { name: "Process with a model" }).press("Enter");
  const dialog = page.getByRole("dialog");
  const source = dialog.locator("small").filter({ hasText: "s2 ·" });
  await expect(source).toContainText("4 consecutive lines");
  await expect(source).toContainText("Only one copy and the line count will be sent");
  await expect(dialog.locator("small").filter({ hasText: "s1 ·" })).not.toContainText("consecutive");
  await expect(dialog.locator(".prose").filter({ hasText: sentence })).toHaveCount(1);
  await dialog.locator("summary").filter({ hasText: "Show remaining excerpts" }).press("Enter");
  await expect(dialog.getByText(/1,200 consecutive lines/)).toBeVisible();
  await dialog.locator(".lang").press("Space");
  await expect(source).toContainText("连续出现 4 次");
  await expect(source).toContainText("只发送一份，并附上总行数");
  await dialog.locator("summary").filter({ hasText: "查看本组完整资料字段" }).press("Enter");
  expect(JSON.parse(await dialog.locator("pre").innerText())).toEqual(payload);
  expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  expect(sent).toEqual([]);
  await dialog.locator("button.primary").press("Enter");
  await expect(dialog).toHaveCount(0);
  expect(sent).toEqual([{ operation: "generate", expected_revision: 3, preview_id: "p1" }]);
  await checkPage(page);
});

test("keeps long technical text inert and readable in a narrow layout", async ({ page, library }) => {
  await page.setViewportSize({ width: 320, height: 650 });
  const long = "文档".repeat(120) + "\n" + "t".repeat(520);
  const inert = "<b>Plain text</b>";
  library.data["/questions/q1"].text = inert + long;
  library.data["/knowledge/k1"].answer = long;
  library.data["/today"].reviews[0].prompt = long;
  await openPage(page);
  await checkPage(page);
  await selectPage(page, "questions");
  await page.locator(".question-link").first().click();
  await expect(page.locator(".article>.prose")).toContainText(inert);
  await expect(page.locator(".article>.prose b")).toHaveCount(0);
  await settle(page);
  await checkPage(page);
  await selectPage(page, "knowledge");
  await page.locator(".topic-link").first().click();
  await page.locator(".chapter button").last().click();
  await expect(page.locator(".fact")).toContainText(long);
  await checkPage(page);
});
test.describe("Touch keyboard", () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });
  test("keeps the draft editable when the visible height shrinks", async ({ page, library }) => {
    expect(library.data["/today"].reviews.length).toBeGreaterThan(0);
    await openPage(page);
    const area = page.locator(".practice textarea");
    await area.fill("Orbit");
    await page.setViewportSize({ width: 390, height: 390 });
    await area.scrollIntoViewIfNeeded();
    await expect(area).toBeFocused();
    await expect(area).toBeInViewport();
    await expect(page.locator(".rail")).toBeHidden();
    await page.setViewportSize({ width: 390, height: 844 });
    await area.blur();
    await expect(page.locator(".rail")).toBeVisible();
    await expect(area).toHaveValue("Orbit");
  });
});

test("requires separate approval to send only the missing questions from a partial job", async ({
  page,
  library,
}) => {
  const settings = library.data["/models"];
  Object.assign(settings.config, { generate: "chosen", daily_calls: 5, allow_plan: true });
  settings.routes = [
    {
      id: "chosen",
      kind: "plan",
      profile: "Demo",
      model: "Model",
      display_name: "Reader",
      operations: ["generate"],
      ready: true,
      paid: false,
      input_micros: null,
      output_micros: null,
    },
  ];
  const sent = [];
  library.data["/questions/q1/preview"] = {
    preview_id: "missing",
    page: 1,
    pages: 1,
    payload: { parts: [{ ref: "B", text: "Remaining question" }] },
    supplement: { retained: 2, missing: 1 },
    verify: null,
    verify_limit: 0,
  };
  library.handlers.set("/questions/q1/process", (route) => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ json: { queued: true } });
  });
  await openPage(page, "/#questions");
  const open = page.getByRole("button", { name: "Process with a model" });
  await open.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Remaining question");
  await expect(dialog).toContainText("Proposals from the last run (2)");
  await expect(dialog).toContainText("additional requests");
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  expect(sent).toEqual([]);
  await open.click();
  await dialog.getByRole("button", { name: "Submit missing questions only (1)" }).click();
  await expect(dialog).toHaveCount(0);
  expect(sent).toEqual([{ operation: "generate", expected_revision: 3, preview_id: "missing" }]);
  await checkPage(page);
});
