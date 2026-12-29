import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, settle, test } from "./fixture.mjs";

import { knowledgePage, questionPage, listFields, repeatedRows } from "../src/searchRows.ts";

test("keeps internal identifiers, answers and edit drafts out of the projected lists", () => {
  const attrs = {
    scope_id: "gone",
    thread_id: "gone",
    title: "gone",
    version_id: "gone",
    note: "gone",
    evidence: ["gone"],
    answer: "gone",
    conditions: "gone",
    exceptions: "gone",
    search_match: { relation: "related", differences: [], diagnostic: "gone" },
  };
  const knowledge = { ...attrs, id: "k", question: "Same", source: "work", scope_label: "Study" };
  const question = { ...attrs, id: "q", text: "Same", source: "chat", scope_label: "Study" };
  const lists = [
    listFields(knowledge),
    listFields(question),
    knowledgePage({ items: [knowledge], total: 1, extra: "gone" }),
    questionPage({ items: [question], total: 1, extra: "gone" }),
  ];
  for (const entry of lists) {
    const text = JSON.stringify(entry);
    expect(text).not.toContain("gone");
    expect(text).toContain("Study");
  }
});

test("numbers visually equivalent prompts in page order with a nonzero offset", () => {
  const items = [
    { id: "q1", text: " Étude   A" },
    { id: "q2", text: "Study B" },
    { id: "q3", text: "E\u0301tude A " },
    { id: "q4", text: "Étude A" },
  ];
  expect([...repeatedRows(items, 25)]).toEqual([
    ["q1", 26],
    ["q3", 28],
    ["q4", 29],
  ]);
});

const proof = "4".repeat(64);
const consent = (page) => page.getByRole("dialog").getByRole("button", { name: /^(Search now|确认搜索)$/ });
const channels = ["chat", "chat", "work"];
const names = ["Atlas", "زهر" + "A".repeat(77), "Atlas"];

function examples(library) {
  const requests = [];
  const checks = [];
  const model = library.data["/models"];
  model.config.embed = "campus";
  model.routes = [
    {
      id: "campus",
      kind: "local",
      model: "Reader",
      operations: ["embed"],
      paid: false,
      ready: true,
      input_micros: 0,
      output_micros: 0,
    },
  ];
  for (const area of ["knowledge", "questions"]) {
    const key = "/" + area;
    const first = library.data[key].items[0];
    const items = channels.map((source, i) => {
      const id = (area === "questions" ? "q" : "k") + (i + 1);
      const row = {
        ...first,
        id,
        source,
        scope_label: names[i],
        scope_id: "hidden-scope-" + i,
        thread_id: "hidden-thread",
        message_id: "hidden-message",
        title: "hidden-title",
        answer: "hidden-reply",
        conditions: "hidden-premise",
        note: "hidden-edit",
        pending_update: i === 1,
      };
      library.data[key + "/" + id] = { ...library.data[key + "/" + first.id], ...row };
      return row;
    });
    library.data[key] = { items, total: items.length };
    library.handlers.set(key, (route) => {
      const body = route.request().postDataJSON();
      if (!body.semantic) return route.fulfill({ json: library.data[key] });
      requests.push(area);
      return route.fulfill({
        json: { ...library.data[key], total: 731, semantic: "active", revalidation: proof },
      });
    });
  }
  library.handlers.set("/search/revalidate", (route) => {
    checks.push(route.request().postDataJSON());
    return route.fulfill({ json: { valid: true } });
  });
  return { requests, checks };
}
async function visibleLabels(rows, zh, match) {
  await expect(rows).toHaveCount(3);
  for (const [i, channel] of channels.entries()) {
    const row = rows.nth(i);
    const order = match
      ? zh
        ? "匹配结果第 " + (i + 1) + " 项"
        : "Match " + (i + 1)
      : zh
        ? "列表第 " + (i + 1) + " 项"
        : "List item " + (i + 1);
    await expect(row).toHaveAccessibleName(new RegExp(order));
    await expect(row).toHaveAccessibleName(new RegExp(names[i]));
    await expect(row).toHaveAccessibleName(new RegExp(channel === "work" ? "Work" : "Chat"));
    await expect(row).toContainText(zh ? "已有资料" : "Saved records");
    await expect(row).not.toContainText("hidden-");
    const alias = row.locator("bdi").filter({ hasText: names[i] });
    await expect(alias).toHaveAttribute("dir", "auto");
    if (i === 1) expect(await alias.evaluate((node) => getComputedStyle(node).direction)).toBe("rtl");
  }
  await expect(rows.nth(1)).toContainText(zh ? "来源更新中" : "Source update pending");
  expect(new Set(await rows.allTextContents()).size).toBe(3);
}
async function inspect(page) {
  await checkPage(page);
  const report = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(report.violations.map((item) => item.id)).toEqual([]);
}

for (const locale of ["zh-CN", "en"]) {
  const zh = locale === "zh-CN";
  test.describe(locale + " matching titles", () => {
    test.use({
      viewport: zh ? { width: 320, height: 780 } : { width: 1440, height: 900 },
      locale,
      colorScheme: zh ? "dark" : "light",
      hasTouch: true,
      reducedMotion: "reduce",
    });
    for (const area of ["questions", "knowledge"]) {
      test(
        "identifies the selected " + area + " record independently of time and title",
        async ({ page, library }) => {
          examples(library);
          await openPage(page, "/#" + area);
          if (area === "knowledge") await page.locator(".wiki-tools .segments button").nth(1).tap();
          const rows = page.locator(".result-list .question-link");
          await visibleLabels(rows, zh, false);
          await inspect(page);
          await rows.nth(1).tap();
          await expect(page.locator(".reader .article header")).toContainText(
            zh ? "列表第 2 项" : "List item 2",
          );
        },
      );
      test(
        "uses source labels in " + area + " lookup and reports only this returned page",
        async ({ page, library }) => {
          const { requests, checks } = examples(library);
          await openPage(page);
          await page.keyboard.press("Control+k");
          const dialog = page.getByRole("dialog");
          const input = dialog.getByRole("searchbox");
          await input.fill("moon");
          await input.press("Enter");
          const group = dialog.locator(".found").nth(area === "knowledge" ? 0 : 1);
          await visibleLabels(group.locator(".list-link"), zh, true);
          await dialog.getByRole("button", { name: zh ? "语义搜索" : "Semantic search" }).click();
          await dialog.getByRole("combobox").selectOption(area);
          await input.press("Enter");
          await expect(consent(page)).toBeFocused();
          await consent(page).press("Enter");
          await visibleLabels(dialog.locator(".found .list-link"), zh, true);
          const rows = dialog.locator(".found");
          await expect(rows.locator("h3")).toContainText(
            zh ? "本次返回 3 项" : "Returned in this search · 3",
          );
          await expect(rows).not.toContainText("731");
          await expect(rows).toContainText(zh ? "只返回了部分" : "a subset");
          await inspect(page);
          await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
          await expect.poll(() => checks.length).toBe(2);
          await settle(page);
          await visibleLabels(rows.locator(".list-link"), zh, true);
          expect(requests).toEqual([area]);
          expect(checks[1]).toEqual({
            area,
            ids: library.data["/" + area].items.map((item) => item.id),
            revalidation: proof,
          });
        },
      );
    }
  });
}

test("distinguishes older question rows without source metadata or visible internal keys", async ({
  page,
  library,
}) => {
  examples(library);
  const rows = library.data["/questions"].items;
  for (const item of rows) {
    delete item.scope_label;
    delete item.source;
  }
  rows[2].scope_label = rows[2].scope_id;
  await openPage(page);
  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog");
  const input = dialog.getByRole("searchbox");
  await input.fill("moon");
  await dialog.getByRole("button", { name: "Semantic search" }).click();
  await dialog.getByRole("combobox").selectOption("questions");
  await consent(page).click();
  const list = dialog.locator(".list-link");
  await expect(list).toHaveCount(3);
  for (const i of [0, 1, 2]) {
    await expect(list.nth(i)).toHaveAccessibleName(new RegExp("Match " + (i + 1)));
    await expect(list.nth(i)).not.toContainText("hidden-");
  }
});
