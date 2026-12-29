import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { checkPage, openPage, selectPage, settle, test } from "./fixture.mjs";

const pages = ["today", "questions", "knowledge", "review", "settings"];
async function checkAccessibility(page) {
  const report = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect
    .soft(
      report.violations.map((issue) => ({
        id: issue.id,
        examples: issue.nodes.slice(0, 3).map((node) => [node.target, node.failureSummary]),
      })),
    )
    .toEqual([]);
}
async function snapshot(page, name) {
  if (process.env.SHIWEN_UI_PREVIEW === "1")
    await page.screenshot({ path: join(tmpdir(), name + ".png"), animations: "disabled" });
}
for (const width of [390, 1440])
  for (const locale of ["zh-CN", "en"])
    for (const colorScheme of ["light", "dark"]) {
      test.describe("Workspace " + width + " " + locale + " " + colorScheme, () => {
        test.use({ locale, colorScheme, viewport: { width, height: width === 390 ? 844 : 900 } });
        test("renders the library, source and study views", async ({ page, library, browserName }) => {
          test.setTimeout(120000);
          library.data["/session"].demo = true;
          await openPage(page, "/demo/");
          await expect(page.locator("html")).toHaveAttribute("lang", locale);
          await expect(page.locator("html")).toHaveAttribute("data-theme", colorScheme);
          await expect(page.locator(".practice")).toBeVisible();
          const tree = await page.locator(".workspace").ariaSnapshot();
          expect(tree).toContain('navigation "' + (locale === "en" ? "Main navigation" : "主导航") + '"');
          expect(tree).toContain('textbox "' + (locale === "en" ? "My answer" : "我的回答") + '"');
          expect(tree).toContain('button "' + (locale === "en" ? "Show answer" : "查看答案") + '"');
          expect(tree).not.toContain(library.data["/knowledge"].items[0].answer);
          for (const name of pages) {
            if (name !== "today") await selectPage(page, name);
            await checkPage(page);
            if (browserName === "chromium") {
              await snapshot(page, [name, width, locale, colorScheme].join("-"));
              await checkAccessibility(page);
            }
          }
        });
      });
    }
for (const width of [320, 360, 412, 768, 820, 1024, 1280]) {
  test.describe("Reflow " + width, () => {
    test.use({
      viewport: { width, height: width < 600 ? 720 : 960 },
      hasTouch: true,
      reducedMotion: "reduce",
    });
    test("keeps content and controls in the viewport", async ({ page, library }) => {
      library.data["/session"].demo = true;
      await page.addInitScript(() => {
        const supports = CSS.supports.bind(CSS);
        CSS.supports = (...args) => (String(args[0]).includes("backdrop-filter") ? false : supports(...args));
      });
      await openPage(page);
      await expect(page.locator("html")).toHaveAttribute("data-solid", "true");
      expect(
        await page.locator(".rail").evaluate((element) => getComputedStyle(element).backdropFilter || "none"),
      ).toBe("none");
      for (const name of pages) {
        if (name !== "today") await selectPage(page, name);
        await checkPage(page);
        const targets = await page
          .locator(".rail nav a")
          .evaluateAll((nodes) => nodes.map((node) => [node.offsetWidth, node.offsetHeight]));
        expect(targets.every(([w, h]) => w >= 44 && h >= 44)).toBeTruthy();
      }
      if (await page.locator(".section-picker select").isVisible())
        await page.locator(".section-picker select").selectOption("appearance");
      else await page.locator(".settings nav button").last().click();
      await page.getByLabel("Reduce transparency").check();
      await page.getByLabel("Reduce motion").check();
      await expect(page.locator("html")).toHaveAttribute("data-solid", "true");
      await expect(page.locator("html")).toHaveAttribute("data-still", "true");
      await page.reload();
      await expect(page.locator("html")).toHaveAttribute("data-solid", "true");
    });
  });
}
test.describe("Large text", () => {
  test.use({ viewport: { width: 720, height: 450 } });
  test("reflows with enlarged text and no horizontal page scrolling", async ({
    page,
    library,
    browserName,
  }) => {
    library.data["/session"].demo = true;
    await openPage(page);
    if (browserName === "chromium") {
      const session = await page.context().newCDPSession(page);
      await session.send("Emulation.setPageScaleFactor", { pageScaleFactor: 2 });
      await expect.poll(() => page.evaluate(() => window.visualViewport.scale)).toBe(2);
      await page.locator(".practice textarea").focus();
      await expect(page.locator(".practice textarea")).toBeFocused();
      await session.send("Emulation.setPageScaleFactor", { pageScaleFactor: 1 });
      await session.detach();
    }
    await page.addStyleTag({ content: "html{font-size:200%!important}" });
    for (const name of pages) {
      if (name !== "today") await selectPage(page, name);
      await checkPage(page);
    }
  });
});

for (const width of [390, 1440]) {
  test.describe("Keyboard " + width, () => {
    test.use({ viewport: { width, height: 844 } });
    test("supports quick search and restores focus", async ({ page, library }) => {
      expect(library.data["/today"].reviews.length).toBe(3);
      await openPage(page);
      const draft = page.locator(".practice textarea");
      await draft.focus();
      await page.keyboard.press("Control+k");
      await expect(page.getByRole("searchbox")).toBeFocused();
      await page.getByRole("searchbox").fill("月球");
      await page.keyboard.press("Enter");
      await expect(page.locator(".found").first()).toBeVisible();
      await settle(page);
      await checkPage(page);
      await page.keyboard.press("Escape");
      await expect(draft).toBeFocused();
    });
    test("keeps tab stops visible above the navigation bar", async ({ page, library }) => {
      expect(library.data["/session"].authenticated).toBeTruthy();
      await openPage(page);
      for (let i = 0; i < 25; i++) {
        await page.keyboard.press("Tab");
        const hit = await page.evaluate(async () => {
          await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          const control = document.activeElement;
          if (control === document.body) return null;
          const box = control.getBoundingClientRect();
          const x = Math.max(0, Math.min(innerWidth - 1, box.left + box.width / 2));
          const y = Math.max(0, Math.min(innerHeight - 1, box.top + box.height / 2));
          const top = document.elementFromPoint(x, y);
          return control.contains(top) ? null : [control.tagName, control.className, top?.className];
        });
        expect.soft(hit).toBeNull();
      }
    });
  });
}
