import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { openPage, selectPage, checkPage, test } from "./fixture.mjs";

const btn = (page, name) => page.getByRole("button", { name, exact: true });
const pageA11y = async (page) => {
  const scan = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(scan.violations.map((v) => [v.id, v.nodes.map((n) => n.target)])).toEqual([]);
  await checkPage(page);
};
const first = "Think about the units.";
const second = "Use the same order of magnitude.";
const alternative = "A timeout of 30000 milliseconds.";
const answer = "A timeout of 30 seconds.";
function steps(library) {
  const item = library.data["/today"].reviews[0];
  Object.assign(item, {
    has_hint2: true,
    hint2: null,
    hint2_at: null,
    equivalents: [],
    prompt: "What timeout applies?",
  });
  const actions = [];
  library.handlers.set("/review/" + item.id, (route) => {
    const { action, version } = route.request().postDataJSON();
    expect(version).toBe(item.version);
    actions.push(action);
    if (action === "hint") Object.assign(item, { hint: first, hint_at: item.offered_at + 20 });
    if (action === "hint2") Object.assign(item, { hint2: second, hint2_at: item.offered_at + 30 });
    if (action === "reveal")
      Object.assign(item, { answer, equivalents: [alternative], revealed_at: item.offered_at + 42 });
    return route.fulfill({ json: item });
  });
  return { item, actions };
}

for (const [kind, locale, width] of [
  ["recall", "en", 1440],
  ["apply", "zh-CN", 390],
]) {
  test.describe(kind + " gradual hints", () => {
    test.use({ locale, viewport: { width, height: 844 }, colorScheme: width < 600 ? "dark" : "light" });
    test("shows a second clue only on request and keeps equivalent wording behind the answer", async ({
      page,
      library,
    }) => {
      const { item, actions } = steps(library);
      item.kind = kind;
      const zh = locale === "zh-CN";
      const hints = page.locator(".study-hints");
      const next = btn(page, zh ? "再给一点提示" : "Show another hint");
      await openPage(page);
      await expect(hints).toHaveCount(0);
      await expect(next).toHaveCount(0);
      await btn(page, zh ? "看提示" : "Show hint").press("Enter");
      await expect(hints.locator("h3").first()).toBeFocused();
      await expect(hints).toContainText(first);
      await expect(hints).not.toContainText(second);
      await expect(next).toBeEnabled();
      await pageA11y(page);
      await next.press("Space");
      await expect(hints.locator("h3").last()).toBeFocused();
      await expect(hints).toContainText(second);
      await expect(next).toHaveCount(0);
      await expect(page.locator(".practice")).not.toContainText("30000");
      await expect(page.locator(".practice")).not.toContainText(answer);
      await expect(page.locator(".grade-choices")).toHaveCount(0);
      await page.reload();
      await expect(hints).toContainText(second);
      await expect(page.locator(".equivalent-wording")).toHaveCount(0);
      await page.locator(".practice-actions .primary").click();
      await expect(page.locator(".answer h3")).toBeFocused();
      await expect(page.locator(".equivalent-wording")).toContainText(alternative);
      await expect(page.locator(".grade-choices")).toBeVisible();
      expect(item.grade).toBeNull();
      expect(actions).toEqual(["hint", "hint2", "reveal"]);
      await pageA11y(page);
    });
  });
}

test("describes an explicit abbreviation independently of a time conversion", async ({ page, library }) => {
  const { item } = steps(library);
  const phrase = "Structured Query Language (SQL).";
  library.handlers.set("/review/r1/reflect", (route) =>
    route.fulfill({
      json: {
        review: { ...item, hint: first, hint_at: item.offered_at + 6 },
        state: "equivalent",
        matched: [],
        equivalent: [phrase],
        check: [],
        follow_up: "What does the abbreviation mean?",
      },
    }),
  );
  await openPage(page);
  await page.locator(".practice textarea").fill("SQL (Structured Query Language).");
  await btn(page, "Compare with evidence").click();
  await expect(page.locator(".comparison h3").first()).toHaveText("Equivalent wording to check");
  await expect(page.locator(".comparison")).toContainText(phrase);
  await expect(page.locator(".grade-choices")).toHaveCount(0);
});
test("retains a single hint when an older exercise has no optional guidance", async ({ page, library }) => {
  const { item, actions } = steps(library);
  delete item.has_hint2;
  await openPage(page);
  await btn(page, "Show hint").click();
  await expect(page.locator(".study-hints")).toContainText(first);
  await expect(btn(page, "Show another hint")).toHaveCount(0);
  expect(actions).toEqual(["hint"]);
});

test("an answer being updated is labelled across topics, questions and knowledge without enabling practice", async ({
  page,
  library,
}) => {
  const topic = library.data["/wiki"].topics[0];
  const source = library.data["/questions/q1"];
  const detail = library.data["/knowledge/k1"];
  const entry = library.data["/knowledge"].items[0];
  topic.practice_ids = [entry.id];
  for (const item of [
    entry,
    detail,
    topic,
    topic.entries[0],
    source,
    source.parts[0],
    library.data["/questions"].items[0],
  ])
    item.pending_update = true;
  await openPage(page, "/#knowledge");
  const pending = "Source update pending";
  await expect(page.locator(".topic-link")).toContainText(pending);
  await expect(page.locator(".topic-byline")).toContainText(pending);
  await expect(page.locator(".chapter")).toContainText(pending);
  await expect(page.locator(".chapter")).not.toContainText(entry.answer);
  await expect(page.locator(".topic-practice")).toHaveCount(0);
  await btn(page, "All entries").click();
  await expect(page.locator(".result-list .question-link")).toContainText(pending);
  const body = page.locator(".article");
  await expect(body.getByRole("status")).toContainText(pending);
  await expect(btn(body, "Practice")).toHaveCount(0);
  await expect(body.getByText("Confirmed", { exact: true })).toHaveCount(0);
  await expect(body.locator(".fact").first()).not.toBeVisible();
  await body.locator("summary").filter({ hasText: "View the previous answer" }).click();
  await expect(body.locator(".fact").first()).toBeVisible();
  await pageA11y(page);
  await selectPage(page, "questions");
  await expect(page.locator(".article .list-link").first()).toContainText(pending);
  await page.locator(".head-tools .lang").click();
  await expect(page.locator(".article .list-link").first()).toContainText("来源更新中");
});

test("source update warnings clear after a successful recheck", async ({ page, library }) => {
  const item = library.data["/knowledge/k1"];
  item.pending_update = true;
  await openPage(page, "/#knowledge");
  await btn(page, "All entries").click();
  await expect(page.locator(".article [role=status]")).toBeVisible();
  item.pending_update = false;
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect(page.locator(".article .eyebrow")).toHaveText("Confirmed");
  await expect(btn(page, "Practice")).toBeVisible();
});
