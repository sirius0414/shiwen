import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, test } from "./fixture.mjs";

const mark = "internal-feedback-reference";
const when = Date.parse("2025-06-09T12:34:00+08:00") / 1000;
function fixtures(library, newer) {
  const { start, stop } = library.data["/review"].report;
  const example = {
    knowledge_id: "k1",
    version_id: "v1",
    domain: "",
    question: "What makes a lunar eclipse?",
    verified: true,
    eligible: true,
    last_at: when,
    last_precision: "turn",
    question_ids: ["old", "q1"],
    review_ids: [],
    links: [],
    kind: null,
    days: 0,
    reason: "declared",
  };
  const marked = { ...example, ...(newer ? { feedback_id: mark } : {}) };
  const quoted = {
    ...example,
    knowledge_id: "k2",
    version_id: "v2",
    question: "Why does this happen?",
  };
  library.data["/review/insights"] = {
    period: {
      start,
      stop,
      questions: 2,
      introduced: 2,
      revisited: 0,
      verified: 2,
      practiced: 0,
      attempts: 0,
      days: 1,
      practice_days: 0,
      backfilled: 0,
      longest_interval: 0,
      retest: null,
      warnings: [],
      topics: [],
    },
    previous: null,
    months: [],
    open_question: null,
    next: marked,
    difficulties: [marked, quoted],
    difficulty_count: 2,
  };
  library.data["/review/details"] = {
    total: 2,
    items: [marked, quoted].map((row) => ({
      knowledge_id: row.knowledge_id,
      version_id: row.version_id,
      question: row.question,
      message_id: "q1",
      at: when,
      precision: "turn",
      declared: true,
      feedback_id: row.feedback_id,
    })),
  };
}
for (const locale of ["zh-CN", "en"]) {
  const zh = locale === "zh-CN";
  const marked = zh
    ? "你在回顾这次提问时标注了「没理解」"
    : "You marked this question as “Didn’t understand”";
  const quote = zh ? "你在提问中提到" : "You mentioned difficulty";
  const time = zh ? "标注时间" : "Marked at";
  test.describe(locale + " study evidence", () => {
    test.use({
      locale,
      viewport: zh ? { width: 320, height: 700 } : { width: 1440, height: 900 },
      colorScheme: zh ? "dark" : "light",
      reducedMotion: "reduce",
      hasTouch: zh,
    });
    for (const newer of [true, false]) {
      test(
        newer
          ? "distinguishes the time of a learner mark from a question"
          : "reads earlier replies without inventing a learner mark",
        async ({ page, library }) => {
          fixtures(library, newer);
          await openPage(page, "/#review");
          const report = page.locator(".period");
          await report
            .getByText(zh ? "学习历程与下一步" : "Learning history and next step", { exact: true })
            .press("Enter");
          await report.getByText(zh ? "其他练习线索" : "Other evidence", { exact: true }).press("Enter");
          const all = report.getByRole("button", {
            name: /查看有困难依据的知识点|Entries with evidence of difficulty/,
          });
          for (const area of [report, page.getByRole("dialog")]) {
            if (area !== report) {
              await all.press("Enter");
              await expect(area).toContainText(
                zh ? "提问和标注不计入自评" : "Questions and marks do not count as self-ratings",
              );
              await expect(area).not.toContainText(
                zh ? "只比较同一知识版本" : "Compare self-ratings on different dates",
              );
            }
            await expect(area.getByText(quote, { exact: false })).toHaveCount(newer ? 1 : 2);
            await expect(area.getByText(marked, { exact: false })).toHaveCount(newer ? 1 : 0);
            const entry = area.getByRole("button", {
              name: /What makes a lunar eclipse/,
            });
            if (newer) {
              await expect(entry).toContainText(time);
              await expect(entry).toContainText("12:34");
              await expect(entry).not.toContainText(zh ? "约" : "Approx.");
            } else await expect(entry).not.toContainText(time);
            await expect(area.getByRole("button", { name: /Why does this happen/ })).not.toContainText(time);
            await expect(page.locator("body")).not.toContainText(mark);
            await checkPage(page);
          }
          const audit = await new AxeBuilder({ page })
            .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
            .analyze();
          expect(audit.violations.map((v) => v.id)).toEqual([]);
          await page.keyboard.press("Escape");
          await expect(all).toBeFocused();
          await report
            .getByRole("button", {
              name: zh ? "回看提问" : "See question",
              exact: true,
            })
            .first()
            .press("Enter");
          await expect(page.locator(".reader .article")).toBeVisible();
          expect(library.requests.some((r) => r.key === "/questions/q1" && r.method === "GET")).toBe(true);
          expect(
            library.requests.filter((r) => r.key.includes(mark) || r.key.startsWith("/matches/")),
          ).toEqual([]);
        },
      );
    }
  });
}
