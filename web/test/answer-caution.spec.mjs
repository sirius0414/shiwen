import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, test } from "./fixture.mjs";

const clues = [
  ["direction", "reverse the direction", "方向可能与提问相反"],
  ["object", "different subject or scope", "对象或适用范围"],
  ["property", "different property or quantity", "其他属性或数值"],
  ["language", "share no clear terms", "共同术语"],
  ["circumstance", "process or reason", "过程或原因"],
  ["unlinked", "addresses the original question", "回应了原问题"],
  ["partial", "too little evidence", "还不足以安排练习"],
  ["missing_setup", "Earlier context may affect the answer", "当前版本未保留全部必要条件"],
  ["hidden_setup", "Automatic practice is paused", "已暂停自动练习"],
];

async function inspect(page) {
  await checkPage(page);
  const audit = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(audit.violations.map(({ id }) => id)).toEqual([]);
}

async function detail(page) {
  await openPage(page, "/#knowledge");
  await expect(page.getByRole("note")).toHaveCount(0);
  await page.locator(".wiki-tools .segments button").nth(1).press("Enter");
  await page.locator(".result-list .question-link").first().press("Enter");
  await expect(page.locator(".article h2")).toBeVisible();
  return page.locator(".article");
}

for (const locale of ["en", "zh-CN"]) {
  const zh = locale === "zh-CN";
  test.describe(locale + " answer checks", () => {
    test.use({
      locale,
      viewport: zh ? { width: 390, height: 844 } : { width: 1440, height: 900 },
      colorScheme: zh ? "dark" : "light",
      hasTouch: zh,
      reducedMotion: "reduce",
    });
    test("calls attention to a mismatched numerical premise while preserving both numbers", async ({
      page,
      library,
    }) => {
      const item = library.data["/knowledge/k1"];
      const question = zh
        ? "当间隔为 15 秒时，如何显示提醒？"
        : "If the interval is 15 seconds, how do alerts work?";
      const answer = zh
        ? "当间隔为 30 秒时，提醒会显示在屏幕上。"
        : "If the interval is 30 seconds, the reminder appears on the display.";
      Object.assign(item, {
        question,
        answer,
        status: "review",
        eligible: false,
        answer_caution: "circumstance",
      });
      Object.assign(item.versions[0], { question, answer, status: "review" });
      item.versions[0].evidence[0].text = answer;
      const article = await detail(page);
      await expect(article.locator("h2")).toHaveText(question);
      await expect(article.locator(".fact").first()).toContainText(answer);
      const note = article.getByRole("note");
      await expect(note).toContainText(
        zh ? "适用条件和相关数值是否一致" : "conditions and any quantities match",
      );
      await expect(note).toContainText(zh ? "过程或原因" : "process or reason");
      await expect(article.getByRole("button", { name: zh ? "核对结论" : "Check answer" })).toBeEnabled();
      await inspect(page);
    });
    test("keeps the current answer note separate from reasons and historical evidence", async ({
      page,
      library,
    }) => {
      const item = library.data["/knowledge/k1"];
      const question = zh ? "如何从东岸前往西岸？" : "How do I go from the garden to the pier?";
      const answer = zh ? "从西岸前往东岸可乘渡船。" : "Go from the pier to the garden along the stream.";
      const reason = zh ? "渡船每小时一班。" : "The path follows the stream.";
      Object.assign(item, {
        question,
        answer,
        reason,
        status: "review",
        eligible: false,
        answer_caution: "direction",
      });
      Object.assign(item.versions[0], { question, answer, reason, status: "review" });
      item.versions[0].evidence[0].text = answer;
      item.versions.push({ ...item.versions[0], id: "before", historical: true, status: "stale" });
      const article = await detail(page);
      const notice = article.getByRole("note");
      await expect(notice).toContainText(zh ? "请核对当前版本的出处" : "Check the source for this version");
      await expect(notice).toContainText(clues[0][zh ? 2 : 1]);
      await expect(notice).not.toContainText(reason);
      await expect(article.locator(".fact").first()).toContainText(reason);
      for (const section of await article.locator(".version").all()) {
        await section.locator(":scope > summary").press("Enter");
        await expect(section.locator("blockquote")).toContainText(answer);
        await expect(section.getByRole("note")).toHaveCount(0);
      }
      await inspect(page);
      const refresh = page.locator(".head-tools").getByRole("button", { name: zh ? "刷新" : "Refresh" });
      for (const [code, en, cn] of clues.slice(1)) {
        item.status = code === "missing_setup" ? "confirmed" : "review";
        item.answer_caution = code;
        await refresh.press("Enter");
        await expect(notice).toContainText(zh ? cn : en);
        if (code === "missing_setup") {
          await expect(article.locator("p.eyebrow").first()).toHaveText(zh ? "已核对" : "Confirmed");
          await expect(article.getByRole("button", { name: /请模型核对问答|Check answer fit/ })).toHaveCount(
            0,
          );
        }
      }
      for (const [i, value] of [null, "unknown_reason", "constructor", undefined].entries()) {
        item.answer_caution = value;
        item.note = "Read " + i;
        await refresh.press("Enter");
        await expect(article).toContainText(item.note);
        await expect(notice).toHaveCount(0);
        await expect(article).not.toContainText("unknown_reason");
      }
      expect(
        library.requests.some(
          (r) => r.key.includes("model") || ["PATCH", "PUT", "DELETE"].includes(r.method),
        ),
      ).toBe(false);
    });

    test("allows an explicit decision and removes the note when the server clears it", async ({
      page,
      library,
    }) => {
      const item = library.data["/knowledge/k1"];
      Object.assign(item, { status: "review", eligible: false, answer_caution: "object" });
      const sent = [];
      library.handlers.set("/knowledge/k1", (route) => {
        if (route.request().method() === "PATCH") {
          sent.push(route.request().postDataJSON());
          Object.assign(item, { status: "confirmed", answer_caution: null });
        }
        return route.fulfill({ json: item });
      });
      const article = await detail(page);
      await expect(article.getByRole("note")).toHaveCount(1);
      await article.getByRole("button", { name: zh ? "核对结论" : "Check answer" }).press("Enter");
      const dialog = page.getByRole("dialog");
      await expect(dialog.getByRole("note")).toHaveCount(0);
      await dialog.getByRole("radio", { name: zh ? "确认这个版本" : "Confirm this version" }).check();
      expect(sent).toEqual([]);
      await dialog.getByRole("button", { name: zh ? "保存" : "Save", exact: true }).press("Enter");
      await expect(dialog).toHaveCount(0);
      await expect(article.getByRole("note")).toHaveCount(0);
      await expect(article.locator(".eyebrow")).toContainText(zh ? "已核对" : "Confirmed");
      expect(sent).toEqual([{ version_id: "v1", status: "confirmed" }]);
    });
  });
}

for (const locale of ["zh-CN", "en"]) {
  const zh = locale === "zh-CN";
  test.describe(locale + " entries with matching titles", () => {
    test.use({
      locale,
      colorScheme: zh ? "dark" : "light",
      viewport: { width: zh ? 320 : 390, height: 844 },
      hasTouch: true,
      reducedMotion: "reduce",
    });
    test("distinguishes matching entries by list position without revealing their answers", async ({
      page,
      library,
    }) => {
      const title = zh ? "第二次抽中蓝卡的概率是多少？" : "What is the probability of drawing blue next?";
      const cases = zh
        ? [
            ["放回第一张蓝卡。", "概率为五分之三。"],
            ["把第一张蓝卡放在一旁。", "概率为二分之一。"],
          ]
        : [
            ["Put the blue card back.", "Three fifths."],
            ["Set the blue card aside.", "One half."],
          ];
      const base = library.data["/knowledge/k1"];
      const items = cases.map(([conditions, answer], i) => {
        const version = {
          question: title,
          scope: "unspecified",
          conditions,
          answer,
          exceptions: "",
          status: "review",
        };
        const entry = {
          ...library.data["/knowledge"].items[0],
          ...version,
          id: "k" + (i + 1),
          version_id: "v" + (i + 1),
          eligible: false,
        };
        library.data["/knowledge/" + entry.id] = {
          ...entry,
          versions: [{ ...base.versions[0], ...version, id: entry.version_id, evidence: [] }],
          questions: [],
          relations: [],
        };
        return entry;
      });
      library.data["/knowledge"] = { items, total: 2 };
      await openPage(page, "/#knowledge");
      await page.locator(".wiki-tools .segments button").nth(1).tap();
      const results = page.locator(".result-list");
      const label = (n) => (zh ? "列表第 " + n + " 项" : "List item " + n);
      const rows = results.locator(".question-link");
      await expect(rows).toHaveCount(2);
      for (const [i, entry] of items.entries()) {
        await expect(rows.nth(i)).toHaveAccessibleName(new RegExp(label(i + 1)));
        await expect(rows.nth(i)).toContainText(zh ? "首次提问" : "First asked");
        await expect(results).not.toContainText(entry.conditions);
        await expect(results).not.toContainText(entry.answer);
      }
      await inspect(page);
      for (const i of [1, 0]) {
        await rows.nth(i).tap();
        const article = page.locator(".article");
        await expect(article.locator("header")).toContainText(label(i + 1));
        await expect(article.locator("h2")).toHaveText(title);
        await expect(article.locator(".fact").first()).toContainText(items[i].conditions);
        await expect(article.locator(".fact").first()).toContainText(items[i].answer);
        await expect(article).not.toContainText(items[1 - i].answer);
        await inspect(page);
        await page.locator(".reader .back").tap();
      }
      expect(
        library.requests.filter((r) => r.key.includes("/answer-check") || r.key.startsWith("/review")),
      ).toEqual([]);
    });
  });
}
