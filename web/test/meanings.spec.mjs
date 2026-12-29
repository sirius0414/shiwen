import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, test } from "./fixture.mjs";

function prepare(library) {
  const gap = library.data["/today"].gaps[0];
  Object.assign(gap, {
    title: "What does light mean here?",
    reason: "Check the meaning in context.",
    possible_explanations: ["lamp", "weight"],
  });
  const candidate = (id, question, text) => {
    const item = structuredClone(library.data["/knowledge/k1"]);
    const version = item.versions[0];
    const sample = version.evidence[0];
    Object.assign(item, { id, question, answer: "Summary only", version_id: "current-" + id });
    Object.assign(version, {
      id: item.version_id,
      question,
      answer: item.answer,
      evidence: [
        { ...sample, role: "user", usage: "question", text: question },
        { ...sample, usage: "condition", text: "Condition only" },
        { ...sample, usage: "support", text },
      ],
    });
    item.versions.unshift({
      ...version,
      id: "older-" + id,
      evidence: [{ ...sample, usage: "support", text: "Earlier version" }],
    });
    library.data["/knowledge/" + id] = item;
    return item;
  };
  const lamp = candidate(
    "lamp",
    "What is visible light?",
    "Visible light is electromagnetic radiation that people can see.",
  );
  const weight = candidate("weight", "How light is the pack?", "This pack weighs one kilogram.");
  return { gap, lamp, weight };
}

function reads(library) {
  return library.requests
    .filter(({ key }) => key.startsWith("/knowledge/"))
    .map(({ method, key }) => method + " " + key);
}

function verifyRequests(library) {
  expect(
    library.requests.filter(
      ({ key, method }) =>
        key.startsWith("/models") ||
        key.startsWith("/gaps/") ||
        (method !== "GET" && !["/knowledge", "/wiki"].includes(key)),
    ),
  ).toEqual([]);
}

async function inspect(page) {
  await checkPage(page);
  const report = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(report.violations.map(({ id, nodes }) => [id, nodes.map((node) => node.target)])).toEqual([]);
}

for (const locale of ["en", "zh-CN"]) {
  test.describe("Independent explanation previews " + locale, () => {
    test.use({
      locale,
      viewport: { width: 390, height: 844 },
      colorScheme: locale === "en" ? "light" : "dark",
      reducedMotion: "reduce",
      hasTouch: true,
    });
    test("loads only the chosen original excerpt and jumps to its version by keyboard", async ({
      page,
      library,
      browserName,
    }) => {
      const { gap, lamp, weight } = prepare(library);
      library.data["/today"].reviews[0].knowledge_id = lamp.id;
      await openPage(page);
      const region = page.locator(".gap-note");
      const [first, second] = [0, 1].map((i) => region.locator(".gap-meaning").nth(i));
      const button = first.locator("button").first();
      await expect(button).toHaveAccessibleName(
        (locale === "en" ? "Possible meaning" : "待核解释") + " 1 · " + gap.title,
      );
      await expect(button).toHaveAccessibleDescription(locale === "en" ? /pending answer/ : /待答题/);
      await expect(button).toHaveAttribute("aria-expanded", "false");
      await expect(region).not.toContainText(lamp.question);
      await button.focus();
      expect(reads(library)).toEqual([]);
      await button.press("Space");
      await expect(first.getByRole("region")).toContainText(lamp.question);
      await expect(first.locator("blockquote")).toHaveText(
        "Visible light is electromagnetic radiation that people can see.",
      );
      await expect(first).not.toContainText(lamp.answer);
      await expect(first).not.toContainText("Condition only");
      await expect(first).not.toContainText("Earlier version");
      await expect(first).toContainText(locale === "en" ? "adds no link" : "不会建立关联");
      await expect(button).toHaveAttribute("aria-expanded", "true");
      await expect(button).toBeFocused();
      await expect(second).not.toContainText(weight.question);
      expect(reads(library)).toEqual(["GET /knowledge/lamp"]);
      await inspect(page);
      await button.press("Enter");
      await expect(first.locator("blockquote")).toHaveCount(0);
      await second.locator("button").first().press("Enter");
      await expect(second).toContainText(weight.question);
      await page.setViewportSize({ width: 320, height: 640 });
      await inspect(page);
      expect(reads(library)).toEqual(["GET /knowledge/lamp", "GET /knowledge/weight"]);
      await second.locator("button").first().focus();
      // WebKit can skip buttons with Tab when full keyboard access is disabled.
      const previous = await page.evaluateHandle(() => document.activeElement);
      await page.keyboard.press("Tab");
      if (
        browserName === "webkit" &&
        !(await second.getByRole("region").evaluate((el) => el.contains(document.activeElement)))
      ) {
        await previous.evaluate((el) => el.focus());
        await page.keyboard.press("Alt+Tab");
      }
      await previous.dispose();
      const see = second.getByRole("button", {
        name: locale === "en" ? /See evidence/ : /查看这条解释的依据/,
      });
      await expect(see).toBeFocused();
      await see.press("Enter");
      const selected = page.locator(".version[open]");
      await expect(selected).toHaveCount(1);
      await expect(selected).toContainText(weight.version_id);
      await expect(selected.locator(":scope > summary")).toBeFocused();
      await expect(page.locator(".reader .article")).toContainText(weight.question);
      expect(reads(library)).toEqual([
        "GET /knowledge/lamp",
        "GET /knowledge/weight",
        "GET /knowledge/weight",
      ]);
      verifyRequests(library);
    });
  });
}

test("does not treat a missing or empty list as a new suggestion", async ({ page, library }) => {
  const note = page.locator(".gap-note");
  await openPage(page);
  await expect(note.getByRole("button", { name: "Open knowledge and sources" })).toBeVisible();
  await expect(note.locator(".gap-meanings")).toHaveCount(0);
  library.data["/today"].gaps[0].possible_explanations = [];
  library.data["/today"].gaps[0].reason = "No match";
  await page.locator(".refresh").click();
  await expect(note).toContainText("No match");
  await expect(note.locator(".gap-meanings")).toHaveCount(0);
  expect(reads(library)).toEqual([]);
  verifyRequests(library);
});

test("clears a withdrawn preview and does not re-request on a refresh", async ({ page, library }) => {
  const { gap, lamp } = prepare(library);
  gap.possible_explanations = [lamp.id];
  await openPage(page);
  const note = page.locator(".gap-note");
  const button = note.getByRole("button", { name: /Possible meaning/ });
  await button.press("Enter");
  await expect(note).toContainText(lamp.question);
  library.handlers.set("/knowledge/lamp", (route) =>
    route.fulfill({ status: 403, json: { code: "scope_denied" } }),
  );
  await page.locator(".refresh").click();
  await expect(note).not.toContainText(lamp.question);
  await expect(button).toHaveAttribute("aria-expanded", "false");
  expect(reads(library)).toHaveLength(1);
  await button.press("Space");
  await expect(note.getByRole("alert")).toContainText("entry changed");
  await expect(note).not.toContainText(lamp.question);
  await expect(note.locator("blockquote")).toHaveCount(0);
  await expect(note.getByRole("button", { name: /See evidence/ })).toHaveCount(0);
  gap.possible_explanations = [];
  await page.locator(".refresh").click();
  await expect(button).toHaveCount(0);
  expect(reads(library)).toHaveLength(2);
  verifyRequests(library);
});

test("does not display a late or superseded excerpt", async ({ page, library }) => {
  const { gap, lamp } = prepare(library);
  const text = "Some context " + "🪐".repeat(185) + "end";
  lamp.versions[1].evidence[2].text = text;
  let finish;
  const pause = new Promise((release) => {
    finish = release;
  });
  library.handlers.set("/knowledge/lamp", async (route) => {
    await pause;
    return route.fulfill({ json: lamp }).catch(() => {});
  });
  await openPage(page);
  const note = page.locator(".gap-note");
  const button = note.locator(".gap-meaning > button").first();
  await button.press("Enter");
  await expect.poll(() => reads(library)).toHaveLength(1);
  await button.press("Enter");
  finish();
  await expect(note).not.toContainText(lamp.question);
  await button.press("Enter");
  await expect(note.locator("blockquote")).toHaveText(Array.from(text).slice(0, 180).join("") + "…");
  await button.press("Enter");
  lamp.pending_update = true;
  await button.press("Enter");
  await expect(note).toContainText("Source update pending");
  await expect(note.locator("blockquote")).toHaveCount(0);
  await button.press("Enter");
  lamp.pending_update = false;
  lamp.versions[1].historical = true;
  await button.press("Enter");
  await expect(note).toContainText("entry changed");
  await expect(note.locator("blockquote")).toHaveCount(0);
  await expect(note).not.toContainText(lamp.question);
  expect(gap.possible_explanations).toHaveLength(2);
  verifyRequests(library);
});

test("clears the first excerpt before checking access to another candidate", async ({ page, library }) => {
  const { lamp, weight } = prepare(library);
  const { reviews } = library.data["/today"];
  reviews[0].knowledge_id = lamp.id;
  reviews.push({ ...reviews[0], id: "r2", knowledge_id: weight.id });
  library.handlers.set("/knowledge/weight", (route) =>
    route.fulfill({ status: 404, json: { code: "not_found" } }),
  );
  await openPage(page);
  const note = page.locator(".gap-note");
  const controls = note.locator(".gap-meaning > button");
  await expect(note.getByText("Opening this may reveal a pending answer.")).toHaveCount(1);
  await controls.first().press("Enter");
  await expect(note).toContainText(lamp.question);
  await controls.last().press("Enter");
  await expect(note.getByRole("alert")).toContainText("entry changed");
  await expect(note).not.toContainText(lamp.question);
  await expect(note.locator("blockquote")).toHaveCount(0);
  await expect(controls.first()).toHaveAttribute("aria-expanded", "false");
  verifyRequests(library);
});

test("keeps the wiki source and each same-name explanation separate", async ({ page, library }) => {
  const { gap, lamp } = prepare(library);
  library.data["/wiki"].gaps = [gap];
  await openPage(page, "/#knowledge");
  const note = page.locator(".topic .gap-note");
  await expect(note).toBeVisible();
  expect(reads(library)).toEqual([]);
  await note.locator(".gap-meaning > button").first().press("Enter");
  await expect(note).toContainText(lamp.question);
  await inspect(page);
  await note.getByRole("button", { name: "Open knowledge and sources" }).press("Enter");
  await expect(page.locator(".reader .article")).toContainText(library.data["/knowledge/k1"].question);
  expect(reads(library)).toEqual(["GET /knowledge/lamp", "GET /knowledge/k1"]);
  verifyRequests(library);
});

test("the study report waits for the individual disclosure", async ({ page, library }) => {
  const { gap, weight } = prepare(library);
  const report = library.data["/review"].report;
  library.data["/review/insights"] = {
    period: {
      start: report.start,
      stop: report.stop,
      questions: 1,
      introduced: 1,
      revisited: 0,
      verified: 0,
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
    open_question: gap,
    next: null,
    difficulties: [],
    difficulty_count: 0,
  };
  await openPage(page, "/#review");
  await page.getByText("Learning history and next step", { exact: true }).press("Enter");
  await page.getByText("One open question", { exact: true }).press("Enter");
  const note = page.locator(".period .gap-note");
  await expect(note).toBeVisible();
  expect(reads(library)).toEqual([]);
  await note.locator(".gap-meaning > button").last().press("Enter");
  await expect(note).toContainText(weight.question);
  expect(reads(library)).toEqual(["GET /knowledge/weight"]);
  verifyRequests(library);
});
