import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { openPage, test } from "./fixture.mjs";

const packet = "Which card remains?";
function targets(library) {
  const first = library.data["/knowledge/k1"];
  const choices = [
    { scope: "unspecified", setup: "Return the blue card." },
    { scope: "unspecified", setup: "Leave the blue card aside." },
    { scope: "Garden", setup: "Use cards showing flowers." },
  ];
  const options = choices.map(({ scope, setup }, i) => {
    const id = "k" + (i + 2);
    const version_id = "v" + (i + 2);
    const option = {
      ...library.data["/knowledge"].items[0],
      id,
      version_id,
      question: packet,
      scope,
      note: "unseen-edit",
      answer: "unseen-answer",
    };
    const user = { ...library.data["/questions/q1"], revision: 3, text: setup + " " + packet };
    const quote = {
      role: "user",
      usage: "question",
      text: packet,
      revision: 3,
      complete: true,
      thread_id: user.thread_id,
      message_id: user.message_id,
      start: setup.length + 1,
      end: user.text.length,
    };
    library.data["/knowledge/" + id] = {
      ...first,
      ...option,
      questions: [user],
      versions: [{ id: version_id, evidence: [quote] }],
    };
    return option;
  });
  const outside = { ...options[1], id: "excluded", scope_id: "another-project", scope: "No access" };
  library.data["/knowledge"] = { items: [first, ...options, outside], total: 5 };
  const writes = [];
  library.handlers.set("/relations", (route) => {
    writes.push(route.request().postDataJSON());
    return route.fulfill({ json: { id: "edge" } });
  });
  const reads = () => library.requests.filter((r) => /^\/knowledge\/k[234]$/.test(r.key));
  return { options, writes, reads };
}
async function picker(page) {
  await openPage(page, "/#knowledge");
  await page.locator(".wiki-tools .segments button").nth(1).click();
  await page.locator(".result-list .question-link").first().click();
  await page.getByRole("button", { name: /^(Link entries|补充关联)$/ }).click();
  const dialog = page.getByRole("dialog");
  const select = dialog.getByRole("combobox").first();
  await expect(select.locator("option")).toHaveCount(4);
  await expect(dialog).not.toContainText("No access");
  return {
    dialog,
    select,
    summary: dialog.locator("summary").filter({ hasText: /核对目标的原提问|Check the original question/ }),
    save: dialog.getByRole("button", { name: /^(保存|Save)$/ }),
  };
}
async function inspect(page, dialog) {
  expect(await dialog.evaluate((e) => e.scrollWidth - e.clientWidth)).toBeLessThanOrEqual(1);
  const report = await new AxeBuilder({ page })
    .include("dialog")
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(report.violations.map((row) => row.id)).toEqual([]);
}
for (const locale of ["en", "zh-CN"]) {
  const zh = locale === "zh-CN";
  test.describe(locale + " duplicate relation targets", () => {
    test.use({
      locale,
      viewport: zh ? { width: 320, height: 700 } : { width: 1440, height: 900 },
      colorScheme: zh ? "dark" : "light",
      hasTouch: true,
    });
    test("identifies a target before linking and checks its bound prompt only on request", async ({
      page,
      library,
    }) => {
      const { writes, reads } = targets(library);
      const { dialog, select, summary, save } = await picker(page);
      const labels = await select.locator("option").allTextContents();
      for (let number = 1; number <= 3; number++)
        expect(labels[number]).toContain(
          (zh ? "列表第 " + number + " 项" : "List item " + number) + " · " + packet,
        );
      expect(labels[3]).toContain("Garden");
      await select.selectOption("k3");
      await expect(summary).toBeVisible();
      await expect(dialog).toContainText(zh ? "首次提问" : "First asked");
      expect(reads()).toHaveLength(0);
      expect(writes).toHaveLength(0);
      await summary.focus();
      await page.keyboard.press("Enter");
      await expect(dialog.locator("blockquote")).toContainText("Leave the blue card aside.");
      await expect(dialog).not.toContainText("unseen-");
      await expect(dialog).not.toContainText("Return the blue card.");
      await inspect(page, dialog);
      await select.selectOption("k2");
      await expect(dialog).not.toContainText("Leave the blue card aside.");
      expect(reads()).toHaveLength(1);
      await summary.tap();
      await expect(dialog.locator("blockquote")).toContainText("Return the blue card.");
      await dialog.locator("[name=reason]").fill("Two observations");
      expect(writes).toHaveLength(0);
      await save.click();
      await expect.poll(() => writes.length).toBe(1);
      expect(writes[0]).toEqual({
        from_id: "k1",
        from_version_id: "v1",
        to_id: "k2",
        to_version_id: "v2",
        kind: "related",
        reason: "Two observations",
        boundary: "",
      });
      expect(
        library.requests.some((r) => r.key === "/relations/preview" || r.key === "/relations/propose"),
      ).toBe(false);
    });
  });
}
test("never links a newer version or displays its prompt on the captured selection", async ({
  page,
  library,
}) => {
  const { writes } = targets(library);
  const { dialog, select, summary, save } = await picker(page);
  await select.selectOption("k3");
  await dialog.locator("[name=reason]").fill("Keep this draft");
  await expect(save).toBeEnabled();
  const detail = library.data["/knowledge/k3"];
  detail.version_id = "updated";
  detail.versions[0].id = "updated";
  await summary.click();
  await expect(dialog.getByRole("alert")).toContainText("An entry has changed");
  await expect(dialog).not.toContainText("Leave the blue card aside.");
  await expect(save).toBeDisabled();
  await expect(dialog.locator("[name=reason]")).toHaveValue("Keep this draft");
  expect(writes).toHaveLength(0);
});
test("refuses an ambiguous or revised prompt without revealing a different turn", async ({
  page,
  library,
}) => {
  const { writes } = targets(library);
  const { dialog, select, summary } = await picker(page);
  const second = library.data["/knowledge/k2"];
  second.questions.push({ ...second.questions[0], id: "another" });
  library.data["/knowledge/k3"].questions[0].revision = 4;
  for (const id of ["k2", "k3"]) {
    await select.selectOption(id);
    await summary.click();
    await expect(dialog).toContainText("No single original question");
    await expect(dialog.locator("blockquote")).toHaveCount(0);
  }
  expect(writes).toHaveLength(0);
});
test("rejects a delayed source after choosing another same-name target", async ({ page, library }) => {
  const { writes } = targets(library);
  const started = Promise.withResolvers(),
    release = Promise.withResolvers();
  library.handlers.set("/knowledge/k2", async (route) => {
    started.resolve();
    await release.promise;
    await route.fulfill({ json: library.data["/knowledge/k2"] }).catch(() => {});
  });
  const { dialog, select, summary, save } = await picker(page);
  try {
    await select.selectOption("k2");
    await dialog.locator("[name=reason]").fill("Old choice");
    await summary.click();
    await started.promise;
    await expect(save).toBeDisabled();
    await select.selectOption("k3");
    await summary.click();
    await expect(dialog.locator("blockquote")).toContainText("Leave the blue card aside.");
  } finally {
    release.resolve();
  }
  await expect(select).toHaveValue("k3");
  await expect(dialog).not.toContainText("Return the blue card.");
  await expect(dialog.locator("[name=reason]")).toHaveValue("");
  expect(writes).toHaveLength(0);
});
