import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, test } from "./fixture.mjs";

const entry = "/knowledge/k1";
function setup(library, zh, hidden = false) {
  const item = library.data[entry];
  const before = zh ? "🃏 抽出蓝卡后放回。" : "🃏 Replace the drawn card. ";
  const question = zh ? "下一次抽到蓝卡的概率是多少？" : "What is the chance of drawing a blue card next?";
  const answer = zh ? "五分之三。" : "Three out of five.";
  const edited = zh
    ? "三张蓝卡两张白卡，抽后放回。第二次抽到蓝卡的概率是多少？"
    : "Three cards are blue and two are white. With replacement, what is the chance of blue on draw two?";
  const source = before + question;
  const status = hidden ? "review" : "confirmed";
  Object.assign(item, {
    status,
    eligible: false,
    answer_caution: hidden ? "hidden_setup" : "missing_setup",
    question,
    answer,
  });
  const user = item.questions[0];
  Object.assign(user, { text: source, revision: 2, branch: "main" });
  const version = item.versions[0];
  Object.assign(version, { question, answer, status });
  version.evidence.unshift({
    ...version.evidence[0],
    role: "user",
    usage: "question",
    message_id: user.message_id,
    branch: user.branch,
    revision: user.revision,
    text: question,
    start: Array.from(before).length,
    end: Array.from(source).length,
  });
  return { source, question, edited, item, user, version };
}

async function open(page) {
  await openPage(page, "/#knowledge");
  await page.locator(".wiki-tools .segments button").nth(1).press("Enter");
  await page.locator(".result-list .question-link").first().press("Enter");
  const article = page.locator(".article");
  const trigger = article
    .getByRole("note")
    .getByRole("button", { name: /核对原问并改题|Check source and edit question/ });
  await expect(trigger).toBeVisible();
  const dialog = page.getByRole("dialog");
  const save = dialog.getByRole("button", { name: /保存并确认新题面|Save and confirm question/ });
  return { article, trigger, dialog, save, field: dialog.getByRole("textbox") };
}
const writes = (library) =>
  library.requests.filter(
    (r) => r.method === "PATCH" || r.key.startsWith("/review/") || r.key.includes("answer-check"),
  );

for (const locale of ["zh-CN", "en"]) {
  const zh = locale === "zh-CN";
  test.describe(locale + " incomplete question", () => {
    test.use({
      locale,
      colorScheme: zh ? "dark" : "light",
      hasTouch: zh,
      reducedMotion: "reduce",
      viewport: zh ? { width: 320, height: 650 } : { width: 1440, height: 900 },
    });
    test("checks the bound question on demand and submits only the new wording and version", async ({
      page,
      library,
    }) => {
      const { source, question, edited, item } = setup(library, zh);
      const { article, trigger, dialog, save, field } = await open(page);
      const practice = article.getByRole("button", { name: zh ? "开始自测" : "Practice", exact: true });
      await expect(practice).toHaveCount(0);
      const sent = [];
      let reply;
      const wait = new Promise((resolve) => (reply = resolve));
      library.handlers.set(entry, async (route) => {
        if (route.request().method() === "PATCH") {
          sent.push(route.request().postDataJSON());
          Object.assign(item, { question: edited, version_id: "v2", eligible: true, answer_caution: null });
        } else await wait;
        return route.fulfill({ json: item });
      });
      await trigger.press("Enter");
      await expect(dialog).toBeVisible();
      await expect(dialog).not.toContainText(source);
      await expect(save).toBeDisabled();
      reply();
      await expect(dialog.locator("blockquote")).toHaveText(source);
      await expect(field).toHaveValue(question);
      await expect(field).toHaveAccessibleDescription(
        zh ? /详情页会显示「开始自测」/ : /“Practice” appears on the entry/,
      );
      await expect(save).toBeDisabled();
      await page.keyboard.press("Escape");
      await expect(trigger).toBeFocused();
      await trigger.press("Enter");
      await field.fill(edited);
      await expect(save).toBeEnabled();
      const audit = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
        .analyze();
      expect(audit.violations.map((v) => v.id)).toEqual([]);
      expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      expect(writes(library)).toEqual([]);
      await save.press("Enter");
      await expect(dialog).toHaveCount(0);
      await expect(article.locator("h2")).toHaveText(edited);
      await expect(article.locator("h2")).toBeFocused();
      await expect(practice).toBeEnabled();
      expect(sent).toEqual([{ question: edited, version_id: "v1" }]);
      expect(writes(library)).toEqual([{ method: "PATCH", key: entry }]);
      await checkPage(page);
    });
    test("withholds unbound, incomplete, hidden and ambiguous user evidence", async ({ page, library }) => {
      const { item } = setup(library, zh);
      const { trigger, dialog, save, field } = await open(page);
      const clean = structuredClone(item);
      const corruptions = [
        (q) => (q.branch = "alternate"),
        (q) => q.revision++,
        (q) => (q.scope_id = "s2"),
        (q) => (q.source = "chat"),
        (q) => (q.knowledge_ids = []),
        (q) => delete q.knowledge_ids,
        (q) => (q.pending_update = true),
        (q) => (q.complete = false),
        (q) => (q.text += "【已隐藏】"),
        (q, e) => (q.thread_id = e.thread_id = "[redacted]"),
        (q, e) => e.end++,
        (q, e) => e.start--,
        (q, e, v) => (v.historical = true),
        (q, e, v) => v.evidence.push({ ...e }),
        (q, e, v, i) => i.questions.push({ ...q, id: "second" }),
      ];
      for (const change of corruptions) {
        Object.assign(item, structuredClone(clean));
        change(item.questions[0], item.versions[0].evidence[0], item.versions[0], item);
        await trigger.press("Enter");
        await expect(dialog.getByRole("alert")).toContainText(
          zh ? "无法核实完整原问" : "could not be verified",
        );
        await expect(dialog.locator("blockquote")).toHaveCount(0);
        await expect(field).toHaveCount(0);
        await expect(save).toBeDisabled();
        await page.keyboard.press("Escape");
      }
      expect(writes(library)).toEqual([]);
    });
    test("blocks a copied lead-in and stops on an expired source", async ({ page, library }) => {
      const { source, edited, item } = setup(library, zh, true);
      const { trigger, dialog, save, field } = await open(page);
      library.handlers.set(entry, (route) =>
        route.request().method() === "PATCH"
          ? route.fulfill({ status: 409, json: { code: "stale_evidence" } })
          : route.fulfill({ json: item }),
      );
      await trigger.press("Enter");
      for (const text of [source, edited + " [redacted]"]) {
        await field.fill(text);
        await expect(save).toBeDisabled();
      }
      await field.fill(edited);
      await save.press("Enter");
      await expect(dialog.getByRole("alert")).toContainText(
        zh ? "无法核实完整原问" : "could not be verified",
      );
      await expect(dialog.locator("blockquote")).toHaveCount(0);
      await expect(save).toBeDisabled();
      expect(writes(library)).toHaveLength(1);
    });
    test("keeps a typed draft through disconnects and blocks edits to a changed record", async ({
      page,
      library,
    }) => {
      const { item, edited } = setup(library, zh);
      const { trigger, dialog, save, field } = await open(page);
      let attempt = 0;
      let reply;
      const wait = new Promise((resolve) => (reply = resolve));
      library.handlers.set(entry, async (route) => {
        if (route.request().method() !== "PATCH") {
          if (attempt === 1) await wait;
          return route.fulfill({ json: item });
        }
        attempt++;
        if (attempt === 1) return route.abort();
        if (attempt === 2) return route.fulfill({ status: 503, json: { code: "raw service detail" } });
        item.version_id = "v2";
        return route.fulfill({ status: 409, json: { code: "stale_version" } });
      });
      await trigger.press("Enter");
      await field.fill(edited);
      await save.press("Enter");
      const recheck = dialog.getByRole("button", { name: /重新核对记录|Recheck record/ });
      await expect(recheck).toBeVisible();
      await expect(save).toBeDisabled();
      // Catch even a one-render window where Enter could submit the old record.
      const watch = await save.evaluateHandle((button) => {
        const changes = [];
        const observer = new MutationObserver((records) => changes.push(...records));
        observer.observe(button, { attributes: true, attributeFilter: ["disabled"] });
        return { changes, observer };
      });
      try {
        await recheck.press("Enter");
        await expect(dialog.getByRole("status")).toBeVisible();
        await expect(field).toHaveValue(edited);
        await expect(save).toBeDisabled();
        await expect(dialog.locator("blockquote")).toHaveCount(0);
        expect(await watch.evaluate(({ changes }) => changes.length)).toBe(0);
        expect(writes(library)).toHaveLength(1);
      } finally {
        await watch.evaluate(({ observer }) => observer.disconnect());
        await watch.dispose();
        reply();
      }
      await expect(save).toBeEnabled();
      await save.press("Enter");
      await expect(dialog.getByRole("alert")).toContainText(zh ? "无法完成此操作" : "complete this action");
      await expect(dialog).not.toContainText("raw service detail");
      await save.press("Enter");
      await expect(dialog.getByRole("alert")).toContainText(zh ? "原记录已变更" : "original record changed");
      await expect(dialog.locator("blockquote")).toHaveCount(0);
      await expect(save).toBeDisabled();
      expect(writes(library)).toHaveLength(3);
    });
    test("drops the editor when the server withdraws the record", async ({ page, library }) => {
      const { source, edited } = setup(library, zh);
      const { trigger, dialog, field, save } = await open(page);
      await trigger.press("Enter");
      await field.fill(edited);
      library.handlers.set(entry, (route) => route.fulfill({ status: 404, json: { code: "not_found" } }));
      await save.press("Enter");
      await expect(dialog).toHaveCount(0);
      await expect(page.locator(".reader").getByRole("alert")).toBeVisible();
      await expect(page.locator(".reader")).not.toContainText(source);
      await expect(page.locator(".reader")).not.toContainText(edited);
      expect(writes(library)).toHaveLength(1);
    });
  });
}
