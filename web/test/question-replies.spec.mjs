import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, test } from "./fixture.mjs";

const later = "The revised answer.";
const earlier = "An earlier reply.";
const tool = "Other tool record.";
const summary = (page) => page.locator(".reader summary").filter({ hasText: /Other replies|其他回复/ });
const current = (page) =>
  page
    .locator(".reader section")
    .filter({ has: page.getByRole("heading", { name: /Replies to this version|当前版本的回复/ }) });

function grouped(library) {
  const detail = library.data["/questions/q1"];
  const [original] = detail.answers;
  detail.revision = 2;
  detail.answers = [{ ...original, revision: 2, text: later }];
  detail.other_answers = [
    { ...original, text: earlier },
    { ...original, id: "e2", message_id: "m3", text: tool, role: "tool", complete: false },
  ];
  return detail;
}

async function view(page) {
  await openPage(page, "/#questions");
  await page.locator(".result-list .question-link").first().click();
  await expect(page.locator(".reader .article")).toBeVisible();
}
async function inspect(page) {
  await checkPage(page);
  const audit = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(audit.violations.map((x) => x.id)).toEqual([]);
}
for (const locale of ["zh-CN", "en"]) {
  const zh = locale === "zh-CN";
  test.describe(locale + " question revisions", () => {
    test.use({
      locale,
      colorScheme: zh ? "dark" : "light",
      hasTouch: true,
      reducedMotion: "reduce",
      viewport: zh ? { width: 320, height: 780 } : { width: 1440, height: 900 },
    });
    test("keeps other replies and tools out of the current answer until explicitly opened", async ({
      page,
      library,
    }) => {
      grouped(library);
      await view(page);
      const reader = page.locator(".reader");
      const toggle = summary(page);
      const help = zh ? /不作为当前回答的依据/ : /excludes them from the evidence/;
      await expect(current(page)).toContainText(later);
      await expect(reader).not.toContainText(earlier);
      await expect(reader).not.toContainText(tool);
      await expect(reader.getByText(help)).toBeVisible();
      await expect(toggle).toHaveAccessibleDescription(help);
      await expect(toggle).toContainText("· 2");
      await inspect(page);
      const reads = library.requests.length;
      await toggle.focus();
      await page.keyboard.press("Enter");
      await expect(toggle).toBeFocused();
      await expect(reader.getByText(earlier)).toBeVisible();
      await expect(reader.getByText(tool)).toBeVisible();
      await expect(current(page)).not.toContainText(earlier);
      await expect(current(page)).not.toContainText(tool);
      const records = toggle.locator("..").locator("blockquote");
      await expect(records).toHaveCount(2);
      await expect(records.last().locator(".meta")).toContainText(zh ? "工具" : "Tool");
      await inspect(page);
      await page.keyboard.press("Tab");
      const source = records.first().locator("summary");
      await expect(source).toBeFocused();
      await source.press("Space");
      await expect(records.first().getByText(zh ? /消息版本 · 1/ : /Message version · 1/)).toBeVisible();
      await toggle.press("Space");
      await expect(reader).not.toContainText(earlier);
      await expect(toggle).toBeFocused();
      expect(library.requests.slice(reads)).toEqual([]);
    });
    test("shows an empty current answer when all available records are historical", async ({
      page,
      library,
    }) => {
      const detail = grouped(library);
      detail.answers = [];
      detail.other_answers.pop();
      await view(page);
      const group = current(page);
      await expect(group).toContainText(zh ? "暂时没有与当前版本对应的回复" : "No replies have been matched");
      await expect(group.locator("blockquote")).toHaveCount(0);
      await expect(summary(page)).toContainText("· 1");
      await summary(page).tap();
      await expect(page.getByText(earlier)).toBeVisible();
      await expect(group).not.toContainText(earlier);
      await summary(page).tap();
      await expect(page.getByText(earlier)).toHaveCount(0);
      await inspect(page);
    });
  });
}

test("preserves neutral evidence wording and the original records on a legacy service", async ({
  page,
  library,
}) => {
  delete library.data["/questions/q1"].edit_revision;
  const answer = library.data["/questions/q1"].answers[0].text;
  await view(page);
  await expect(page.getByRole("heading", { name: "Retained evidence" })).toBeVisible();
  await expect(page.locator(".reader .evidence")).toContainText(answer);
  await expect(current(page)).toHaveCount(0);
  await expect(summary(page)).toHaveCount(0);
});
test("omits the disclosure when neither group has records", async ({ page, library }) => {
  const detail = grouped(library);
  detail.answers = [];
  detail.other_answers = [];
  await view(page);
  await expect(current(page)).toContainText("No replies have been matched");
  await expect(summary(page)).toHaveCount(0);
  await expect(page.locator(".reader")).not.toContainText("for reference only");
});
test("closes an open group on a new prompt revision or completion boundary", async ({ page, library }) => {
  const detail = grouped(library);
  detail.complete = false;
  await view(page);
  for (const next of [
    { revision: 2, complete: true },
    { revision: 3, complete: true },
  ]) {
    await summary(page).click();
    await expect(page.getByText(earlier)).toBeVisible();
    Object.assign(detail, next);
    const answer = "New reply " + next.revision;
    detail.answers[0].text = answer;
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await expect(current(page)).toContainText(answer);
    await expect(page.getByText(earlier)).toHaveCount(0);
    await expect(summary(page).locator("..")).not.toHaveAttribute("open", "");
  }
});
test("shows loading and denied states without carrying a previous prompt's reply into the next record", async ({
  page,
  library,
}) => {
  grouped(library);
  let resume;
  const pending = new Promise((resolve) => {
    resume = resolve;
  });
  library.handlers.set("/questions/q2", async (route) => {
    await pending;
    return route.fulfill({ status: 403, json: { code: "forbidden" } });
  });
  await view(page);
  await summary(page).click();
  const reader = page.locator(".reader");
  await expect(reader.getByText(earlier)).toBeVisible();
  await page.locator(".result-list .question-link").nth(1).click();
  try {
    await expect(reader.getByRole("status")).toHaveText("Loading…");
    await expect(reader).not.toContainText(later);
    await expect(reader).not.toContainText(earlier);
    await expect(reader).not.toContainText("No replies have been matched");
  } finally {
    resume();
  }
  await expect(reader.getByRole("alert")).toContainText("Access denied");
  await expect(reader.locator("blockquote,summary")).toHaveCount(0);
});
