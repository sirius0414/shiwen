import { expect } from "@playwright/test";
import { checkPage, openPage, selectPage, test } from "./fixture.mjs";

const editor = "dialog[open]";
const draft = "核对单位和边界。\nObservation — 95% \u{1f52d}";

async function openEntry(page, explicit = true) {
  await openPage(page, "/#knowledge");
  await page.locator(".wiki-tools .segments button").nth(1).press("Enter");
  if (explicit) await page.locator(".result-list .question-link").first().press("Enter");
  const opener = page.getByRole("button", { name: /Edit answer|修正结论/ });
  await opener.press("Enter");
  const field = page.locator(editor + " textarea[name=answer]");
  await field.fill(draft);
  return { opener, field };
}
const refresh = (page) => page.evaluate(() => window.dispatchEvent(new Event("online")));
const frames = (page) =>
  page.evaluate(
    () =>
      new Promise((done) =>
        requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(() => done()))),
      ),
  );

async function visible(page, locator) {
  await frames(page);
  await expect(locator).toBeFocused();
  const proof = await locator.evaluate((el) => {
    const r = el.getBoundingClientRect(),
      dialog = el.closest("dialog")?.getBoundingClientRect(),
      v = visualViewport;
    return {
      above: Math.round(r.top - Math.max(v.offsetTop, dialog?.top ?? 0)),
      below: Math.round(Math.min(v.height + v.offsetTop, dialog?.bottom ?? Infinity) - r.bottom),
      hit: el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)),
    };
  });
  expect(proof.above).toBeGreaterThanOrEqual(1);
  expect(proof.below).toBeGreaterThanOrEqual(1);
  expect(proof.hit).toBe(true);
}
for (const [locale, colorScheme] of [
  ["zh-CN", "dark"],
  ["en", "light"],
]) {
  test.describe("Editor " + locale, () => {
    test.use({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      locale,
      colorScheme,
      reducedMotion: "reduce",
    });
    test("keeps the active line in a native dialog visible across a shrinking viewport", async ({
      page,
      library,
    }) => {
      const { field, opener } = await openEntry(page);
      const resize = (height) => page.setViewportSize({ width: 390, height });
      await resize(349);
      await visible(page, field);
      await resize(844);
      const dialog = page.getByRole("dialog");
      const language = dialog.locator(".lang");
      await language.click();
      await language.click();
      await expect(field).toHaveValue(draft);
      const lines = Array.from({ length: 40 }, (_, i) => "Row " + String(i + 1).padStart(2, "0")).join("\n");
      await field.fill(lines);
      for (const row of [40, 19, 1]) {
        await resize(844);
        await frames(page);
        const endpoint = (row - 1) * 7 + 6;
        await field.evaluate((el, i) => {
          el.setSelectionRange(i, i);
          el.scrollTop = (Math.floor(i / 7) - 3) * parseFloat(getComputedStyle(el).lineHeight);
        }, endpoint);
        await resize(122);
        await visible(page, field);
        const state = await field.evaluate((el, row) => {
          const style = getComputedStyle(el);
          const line = parseFloat(style.lineHeight);
          const y = parseFloat(style.paddingTop) + (row - 1) * line - el.scrollTop;
          return {
            before: y,
            after: el.clientHeight - y - line,
            range: [el.selectionStart, el.selectionEnd],
          };
        }, row);
        expect(state.before).toBeGreaterThanOrEqual(-1);
        expect(state.after).toBeGreaterThanOrEqual(-1);
        expect(state.range).toEqual([endpoint, endpoint]);
      }
      await resize(349);
      await frames(page);
      const oldTop = await dialog.evaluate((el) => el.scrollTop);
      await page.keyboard.insertText("月光");
      await frames(page);
      expect(await dialog.evaluate((el) => el.scrollTop)).toBe(oldTop);
      await resize(844);
      await page.keyboard.press("Escape");
      await expect(opener).toBeFocused();
      await selectPage(page, "today");
      const answer = page.locator(".practice textarea");
      await answer.fill(draft);
      await resize(349);
      await visible(page, answer);
      await resize(844);
      await frames(page);
      await expect(page.locator(".rail nav").first()).toBeVisible();
      await page.keyboard.press("Control+k");
      const search = dialog.locator("input[type=search]");
      await search.fill("moon");
      await resize(349);
      await visible(page, search);
      await page.keyboard.press("Escape");
      await visible(page, answer);
      await expect(answer).toHaveValue(draft);
      expect(library.requests.filter((r) => r.method === "PATCH")).toHaveLength(0);
    });

    test("keeps a visual-only keyboard inset inside the viewport without changing the layout or draft", async ({
      page,
      library,
    }) => {
      const { field } = await openEntry(page);
      const width = await page.evaluate(() => innerWidth);
      for (const [top, height] of [
        [52, 358],
        [119, 252],
        [0, 180],
        [0, 844],
      ]) {
        await page.evaluate(
          ([top, height]) => {
            // Simulate offset-only visual viewport events. The layout viewport stays at full height.
            Object.defineProperties(visualViewport, {
              height: { configurable: true, value: height },
              offsetTop: { configurable: true, value: top },
            });
            visualViewport.dispatchEvent(new Event("resize"));
            visualViewport.dispatchEvent(new Event("scroll"));
          },
          [top, height],
        );
        await visible(page, field);
        await expect(field).toHaveValue(draft);
        expect(await page.evaluate(() => innerWidth)).toBe(width);
      }
      await page.keyboard.press("Escape");
      await checkPage(page);
      expect(library.requests.filter((r) => r.method === "PATCH")).toHaveLength(0);
    });
  });
}

test("an interrupted save and failed background read retain only an in-memory draft and never replay a write", async ({
  page,
  library,
}) => {
  const { field } = await openEntry(page, false);
  const dialog = page.getByRole("dialog");
  const save = dialog.locator("button.primary");
  const key = "/knowledge/k1";
  const submitted = [];
  library.handlers.set(key, async (route) => {
    if (route.request().method() === "PATCH") submitted.push(route.request().postDataJSON());
    await route.abort("failed");
  });
  await save.click();
  await expect(dialog.getByRole("alert")).toContainText("Connection lost");
  library.handlers.set("/knowledge", (r) => r.abort("failed"));
  await refresh(page);
  await expect(page.locator(".result-list [role=alert]")).toHaveCount(1);
  await expect(field).toHaveValue(draft);
  await expect(save).toBeDisabled();
  library.handlers.clear();
  await dialog.getByRole("button", { name: "Recheck record" }).press("Enter");
  await expect(save).toBeEnabled();
  await expect(field).toHaveValue(draft);
  await dialog.locator(".lang").click();
  await expect(field).toHaveValue(draft);
  expect(
    await page.evaluate(() => JSON.stringify([localStorage, sessionStorage, history.state])),
  ).not.toContain("Observation");
  expect(submitted).toHaveLength(1);
  expect(submitted[0].answer).toBe(draft);
  await page.keyboard.press("Escape");
  await refresh(page);
  await expect(page.locator(".article")).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

for (const status of [403, 404]) {
  test("clears an entry draft on loss of access " + status, async ({ page, library }) => {
    await openEntry(page);
    const key = "/knowledge/k1";
    library.handlers.set(key, (r) =>
      r.fulfill({ status, json: { code: status === 403 ? "scope_denied" : "not_found" } }),
    );
    await refresh(page);
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.locator(".article")).toHaveCount(0);
    library.handlers.clear();
    await refresh(page);
    await expect(page.locator(".article")).toBeVisible();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await page.getByRole("button", { name: "Edit answer" }).click();
    await expect(page.locator("textarea[name=answer]")).toHaveValue(library.data[key].answer);
  });
}
test("keeps changed versions readable while preventing a stale submission", async ({ page, library }) => {
  const { field } = await openEntry(page);
  library.data["/knowledge/k1"].version_id = "v9";
  await refresh(page);
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("alert")).toContainText("Copy any text");
  await expect(dialog.locator("button.primary")).toBeDisabled();
  await expect(field).toHaveValue(draft);
  await dialog.locator("form").evaluate((form) => form.requestSubmit());
  expect(library.requests.filter((r) => r.method === "PATCH")).toHaveLength(0);
});
test("keeps an unsaved split through a network loss and prevents it from replacing changed question parts", async ({
  page,
  library,
}) => {
  await openPage(page, "/#questions");
  await page.getByRole("button", { name: "Edit subquestions" }).click();
  const dialog = page.getByRole("dialog");
  const field = dialog.locator("textarea[name=parts]");
  await field.fill(draft);
  const key = "/questions/q1";
  library.handlers.set(key, (r) => r.abort("failed"));
  await refresh(page);
  await expect(dialog.getByRole("alert")).toContainText("Connection lost");
  await expect(field).toHaveValue(draft);
  library.data[key].parts[0].question = "Which side?";
  library.handlers.clear();
  await refresh(page);
  await expect(dialog.getByRole("alert")).toContainText("Copy any text");
  await expect(field).toHaveValue(draft);
  await expect(dialog.locator("button.primary")).toBeDisabled();
  expect(library.requests.some((r) => r.method === "PATCH")).toBe(false);
});

test("restores the selected exercise after a disconnected refresh and forgets a withdrawn draft", async ({
  page,
  library,
}) => {
  await openPage(page);
  const card = page.locator(".practice"),
    field = card.locator("textarea");
  const second = page.locator(".agenda-item").nth(1);
  await second.press("Enter");
  const id = await card.getAttribute("data-review-id");
  await field.fill(draft);
  library.handlers.set("/today", (r) => r.abort("failed"));
  await refresh(page);
  await expect(card).toHaveCount(0);
  library.handlers.clear();
  await refresh(page);
  await expect(card).toHaveAttribute("data-review-id", id);
  await expect(field).toHaveValue(draft);
  const day = library.data["/today"];
  const prior = day.reviews;
  day.reviews = prior.filter((r) => r.id !== id);
  await refresh(page);
  await expect(card).not.toHaveAttribute("data-review-id", id);
  await expect(field).toHaveValue("");
  day.reviews = prior;
  await refresh(page);
  await expect(page.locator(".agenda-item")).toHaveCount(prior.length);
  await second.press("Enter");
  await expect(field).toHaveValue("");
  expect(library.requests.some((r) => r.method === "POST" && r.key.startsWith("/review/"))).toBe(false);
});

test("a write rejected by a newer version is never replayed during a recheck", async ({ page, library }) => {
  const { field } = await openEntry(page);
  const dialog = page.getByRole("dialog"),
    key = "/knowledge/k1";
  const source = library.data[key];
  let writes = 0;
  library.handlers.set(key, (r) => {
    if (r.request().method() === "GET")
      return r.fulfill({ json: { ...source, version_id: "v3", answer: "A revised observation" } });
    writes++;
    return r.fulfill({ status: 409, json: { code: "stale_version" } });
  });
  await dialog.locator("button.primary").click();
  await expect(dialog.getByRole("alert")).toContainText("Copy any text");
  await expect(field).toHaveValue(draft);
  await expect(dialog.locator(".primary")).toBeDisabled();
  await page.keyboard.press("Escape");
  await expect(page.locator(".article")).toContainText("A revised observation");
  expect(writes).toBe(1);
});

test("the knowledge editor never reopens after its source is removed during a save", async ({
  page,
  library,
}) => {
  await openEntry(page);
  const key = "/knowledge/k1";
  library.handlers.set(key, (r) => r.fulfill({ status: 404, json: { code: "not_found" } }));
  await page.getByRole("dialog").locator("button.primary").click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.locator(".article")).toHaveCount(0);
  library.handlers.clear();
  await refresh(page);
  await expect(page.locator(".article")).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText(draft);
});
