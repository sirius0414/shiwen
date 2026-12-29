import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, settle, test } from "./fixture.mjs";

const proof = "2".repeat(64);
const path = "/search/revalidate";
const modal = (page) => page.getByRole("dialog");
const query = (page) => modal(page).getByRole("searchbox");
const send = (page) => modal(page).getByRole("button", { name: /^(Search now|确认搜索)$/ });
const entries = (page) => modal(page).locator(".found .list-link");
const rerender = (page) => page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));

function model(library) {
  const settings = library.data["/models"];
  settings.config.embed = "library";
  settings.routes = [
    {
      id: "library",
      kind: "local",
      model: "LocalText",
      operations: ["embed"],
      paid: false,
      ready: true,
      input_micros: 0,
      output_micros: 0,
    },
  ];
  const attempts = [];
  const checks = [];
  const item = library.data["/knowledge"].items[0];
  const proofPage = (rows = [item]) => ({
    items: rows,
    total: rows.length,
    semantic: "active",
    revalidation: proof,
  });
  for (const area of ["knowledge", "questions"]) {
    const key = "/" + area;
    library.handlers.set(key, (route) => {
      const body = route.request().postDataJSON();
      if (!body.semantic) return route.fulfill({ json: library.data[key] });
      attempts.push({ area, ...body });
      return route.fulfill({ json: proofPage(library.data[key].items) });
    });
  }
  library.handlers.set(path, (route) => {
    checks.push(route.request().postDataJSON());
    return route.fulfill({ json: { valid: true } });
  });
  return { attempts, checks, item, proofPage };
}

async function start(page) {
  await openPage(page);
  await page.keyboard.press("Control+k");
  await query(page).fill("orbit");
  await modal(page)
    .getByRole("button", { name: /^(Semantic search|语义搜索)$/ })
    .click();
  await expect(send(page)).toBeEnabled();
}
async function inspect(page) {
  await checkPage(page);
  const scan = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(scan.violations.map(({ id }) => id)).toEqual([]);
}

test("keeps a signed page concealed until the first access check succeeds", async ({ page, library }) => {
  const { attempts, item } = model(library);
  const pending = Promise.withResolvers();
  const release = Promise.withResolvers();
  library.handlers.set(path, async (route) => {
    pending.resolve(route.request().postDataJSON());
    await release.promise;
    await route.fulfill({ json: { valid: true } });
  });
  await start(page);
  await send(page).click();
  try {
    expect(await pending.promise).toEqual({ area: "knowledge", ids: [item.id], revalidation: proof });
    await expect(entries(page)).toHaveCount(0);
    await expect(modal(page)).not.toContainText(item.question);
    await expect(modal(page)).toContainText("Checking access");
  } finally {
    release.resolve();
  }
  await expect(entries(page)).toHaveCount(1);
  expect(attempts).toHaveLength(1);
  await inspect(page);
});

test("a scheduled recheck keeps the focused result and scroll offset without resending", async ({
  page,
  library,
}) => {
  await page.clock.install();
  const { item, attempts, checks } = model(library);
  library.data["/knowledge"].items = Array.from({ length: 40 }, (_, i) => ({
    ...item,
    id: "entry" + i,
    question: "Entry " + i,
  }));
  await start(page);
  await send(page).click();
  await expect(entries(page)).toHaveCount(40);
  const focus = entries(page).nth(21);
  await focus.focus();
  await settle(page);
  const at = () => modal(page).evaluate((node) => node.scrollTop);
  const y = await at();
  expect(y).toBeGreaterThan(0);
  const waiting = Promise.withResolvers();
  const release = Promise.withResolvers();
  library.handlers.set(path, async (route) => {
    waiting.resolve(route.request().postDataJSON());
    await release.promise;
    await route.fulfill({ json: { valid: true } });
  });
  try {
    await page.clock.fastForward(90_500);
    expect(await waiting.promise).toEqual(checks[0]);
    await expect(focus).toBeFocused();
    expect(Math.abs((await at()) - y)).toBeLessThan(2);
  } finally {
    release.resolve();
  }
  await settle(page);
  await expect(focus).toBeFocused();
  expect(Math.abs((await at()) - y)).toBeLessThan(2);
  expect(attempts).toHaveLength(1);
});

for (const reason of ["no proof", "invalid proof", "denied", "invalid response"]) {
  test("withholds search results for " + reason, async ({ page, library }) => {
    const { proofPage, item } = model(library);
    let rechecks = 0;
    const results = proofPage();
    if (reason === "no proof") delete results.revalidation;
    if (reason === "invalid proof") results.revalidation = "not a receipt";
    library.handlers.set("/knowledge", (route) => route.fulfill({ json: results }));
    library.handlers.set(path, (route) => {
      rechecks++;
      return route.fulfill({ json: { valid: reason === "invalid response" ? "true" : false } });
    });
    await start(page);
    await send(page).click();
    await expect(modal(page)).toContainText("These results are hidden");
    await expect(entries(page)).toHaveCount(0);
    await expect(modal(page)).not.toContainText(item.question);
    await expect(query(page)).toHaveValue("orbit");
    expect(rechecks).toBe(reason.includes("proof") ? 0 : 1);
  });
}

test("does not issue a readback for an empty search", async ({ page, library }) => {
  const { proofPage, checks } = model(library);
  library.handlers.set("/knowledge", (route) => route.fulfill({ json: proofPage([]) }));
  await start(page);
  await send(page).click();
  await expect(modal(page)).toContainText("No matches found");
  expect(checks).toEqual([]);
});

test("hides results while offline and rechecks only the original page on recovery", async ({
  page,
  library,
}) => {
  const { attempts, checks } = model(library);
  await start(page);
  await send(page).click();
  await expect(entries(page)).toHaveCount(1);
  let allowed = true;
  let fail = true;
  const requests = [];
  library.handlers.set(path, (route) => {
    requests.push(route.request().postDataJSON());
    if (fail) return route.abort();
    return route.fulfill({ json: { valid: allowed } });
  });
  await rerender(page);
  const again = modal(page).getByRole("button", { name: "Recheck access only" });
  await expect(again).toBeEnabled();
  await expect(entries(page)).toHaveCount(0);
  fail = false;
  await again.press("Enter");
  await expect(entries(page)).toHaveCount(1);
  allowed = false;
  await rerender(page);
  await expect(modal(page)).toContainText("These results are hidden");
  await expect(entries(page)).toHaveCount(0);
  await expect(query(page)).toHaveValue("orbit");
  expect(requests).toEqual([checks[0], checks[0], checks[0]]);
  expect(attempts).toHaveLength(1);
  await inspect(page);
});

for (const action of ["edit", "change area", "stop", "switch mode", "close"]) {
  test("a delayed semantic response cannot reopen after " + action, async ({ page, library }) => {
    const { item, proofPage, checks } = model(library);
    const ready = Promise.withResolvers();
    const release = Promise.withResolvers();
    const delivered = Promise.withResolvers();
    let submitted = 0;
    library.handlers.set("/knowledge", async (route) => {
      submitted++;
      if (submitted > 1)
        return route.fulfill({ json: proofPage([{ ...item, question: "Newly selected entry" }]) });
      ready.resolve();
      await release.promise;
      await route.fulfill({ json: proofPage() }).catch(() => {});
      delivered.resolve();
    });
    await start(page);
    await send(page).click();
    await ready.promise;
    try {
      if (action === "edit") {
        await query(page).fill("new");
        await send(page).click();
        await expect(entries(page)).toContainText("Newly selected entry");
      } else if (action === "change area") {
        await modal(page).getByRole("combobox").selectOption("questions");
        await send(page).click();
        await expect(entries(page)).toHaveCount(3);
        expect(checks[0].area).toBe("questions");
      } else if (action === "stop") {
        await modal(page).getByRole("button", { name: "Stop waiting" }).press("Enter");
        await expect(modal(page)).toContainText("Stopped waiting");
        await expect(query(page)).toHaveValue("orbit");
      } else if (action === "switch mode") {
        await modal(page).getByRole("button", { name: "Keyword search" }).click();
        await expect(query(page)).toHaveValue("orbit");
      } else await page.keyboard.press("Escape");
    } finally {
      release.resolve();
    }
    await delivered.promise;
    await settle(page);
    if (action === "edit") {
      await expect(entries(page)).toContainText("Newly selected entry");
      expect(submitted).toBe(2);
    } else if (action === "change area") {
      await expect(entries(page)).toHaveCount(3);
      expect(checks).toHaveLength(1);
    } else {
      await expect(entries(page)).toHaveCount(0);
      expect(checks).toHaveLength(0);
      expect(submitted).toBe(1);
    }
  });
}

test("a superseded access check cannot remove a newer allowed page", async ({ page, library }) => {
  const { item, attempts } = model(library);
  const started = Promise.withResolvers();
  const release = Promise.withResolvers();
  let count = 0;
  library.handlers.set(path, async (route) => {
    if (++count === 1) {
      started.resolve();
      await release.promise;
      await route.fulfill({ json: { valid: false } }).catch(() => {});
    } else await route.fulfill({ json: { valid: true } });
  });
  await start(page);
  await send(page).click();
  await started.promise;
  try {
    await query(page).fill("another");
    library.data["/knowledge"].items = [{ ...item, question: "A different entry" }];
    await send(page).click();
    await expect(entries(page)).toContainText("A different entry");
  } finally {
    release.resolve();
  }
  await settle(page);
  await expect(entries(page)).toContainText("A different entry");
  expect(attempts).toHaveLength(2);
});

for (const locale of ["en", "zh-CN"]) {
  const zh = locale === "zh-CN";
  test.describe(locale + " narrow search", () => {
    test.use({
      viewport: { width: zh ? 320 : 390, height: 844 },
      locale,
      colorScheme: zh ? "dark" : "light",
      hasTouch: true,
      reducedMotion: "reduce",
    });
    test("distinguishes entries without showing answers or changing the query on a language switch", async ({
      page,
      library,
    }) => {
      const { item, checks, attempts } = model(library);
      const label = zh ? "匹配结果第 2 项" : "Match 2";
      library.data["/knowledge"].items = [item, { ...item, id: "k2" }];
      library.data["/knowledge"].total = 2;
      await openPage(page);
      await page.locator(".head-tools .search-mobile").tap();
      await expect(modal(page)).toContainText(
        zh ? "关键词搜索不调用模型" : "Keyword searches don’t use a model",
      );
      await query(page).fill("orbit");
      await query(page).press("Enter");
      await expect(entries(page).nth(1)).toHaveAccessibleName(new RegExp(label));
      await expect(modal(page)).not.toContainText(item.answer);
      expect(attempts).toHaveLength(0);
      await modal(page)
        .getByRole("button", { name: zh ? "语义搜索" : "Semantic search" })
        .tap();
      await send(page).tap();
      await expect(entries(page).nth(1)).toHaveAccessibleName(new RegExp(label));
      await expect(modal(page)).not.toContainText(item.conditions);
      await expect(entries(page).first()).toBeInViewport({ ratio: 0.95 });
      await expect(send(page)).toBeFocused();
      await expect(send(page)).toBeInViewport({ ratio: 0.95 });
      await modal(page).locator("summary").first().tap();
      await inspect(page);
      await modal(page).locator(".lang").tap();
      await expect(entries(page).nth(1)).toHaveAccessibleName(zh ? /Match 2/ : /匹配结果第 2 项/);
      await expect(query(page)).toHaveValue("orbit");
      await expect(modal(page).getByRole("combobox")).toHaveValue("knowledge");
      expect(checks).toEqual([{ area: "knowledge", ids: ["k1", "k2"], revalidation: proof }]);
      expect(attempts).toHaveLength(1);
    });
    for (const area of ["questions", "knowledge"]) {
      test("identifies the previous filter while editing " + area, async ({ page, library }) => {
        await openPage(page, "/#" + area);
        if (area === "knowledge") await page.locator(".wiki-tools .segments button").nth(1).tap();
        const field = page.locator(".explorer").getByRole("searchbox").first();
        const draft = page.locator(".explorer small[role=status]").first();
        await field.fill("orbit");
        await expect(draft).toContainText(zh ? "尚未搜索" : "The list still uses");
        await field.press("Enter");
        await expect(draft).toHaveCount(0);
        await expect(page.locator(".result-list .question-link").first()).toBeVisible();
        const count = () => library.requests.filter((entry) => entry.key === "/" + area).length;
        const before = count();
        await field.fill("new query");
        await expect(draft).toContainText("orbit");
        await expect(draft).not.toContainText("new query");
        await field.fill("");
        await expect(draft).toContainText("orbit");
        expect(count()).toBe(before);
        await inspect(page);
        await field.fill("orbit");
        await expect(draft).toHaveCount(0);
      });
    }
  });
}

test("a composition commit and a held Enter cannot approve a metered search", async ({ page, library }) => {
  const { attempts } = model(library);
  Object.assign(library.data["/models"].routes[0], {
    kind: "api",
    paid: true,
    input_micros: 1250,
    output_micros: 0,
  });
  await start(page);
  const field = query(page);
  await expect(send(page)).toHaveAccessibleDescription(/library · LocalText.*fees may apply/);
  await field.focus();
  await field.dispatchEvent("compositionstart", { data: "蓝" });
  await page.keyboard.press("Enter");
  await expect(field).toBeFocused();
  await field.dispatchEvent("compositionend", { data: "蓝卡" });
  await field.dispatchEvent("keydown", { key: "Enter", keyCode: 229 });
  await field.dispatchEvent("keydown", { key: "Enter", isComposing: true });
  await expect(field).toBeFocused();
  await page.keyboard.down("Enter");
  await expect(send(page)).toBeFocused();
  await page.keyboard.down("Enter");
  await page.keyboard.down("Enter");
  await page.keyboard.up("Enter");
  await settle(page);
  expect(attempts).toHaveLength(0);
  await page.keyboard.down("Enter");
  await expect(entries(page)).toHaveCount(1);
  await page.keyboard.down("Enter");
  await page.keyboard.up("Enter");
  await settle(page);
  expect(attempts).toHaveLength(1);
});
test("the consent control identifies the recipient and local handling in both languages", async ({
  page,
  library,
}) => {
  const { attempts } = model(library);
  await start(page);
  await expect(send(page)).toHaveAccessibleDescription(/locally.*library · LocalText.*No external model fee/);
  await modal(page).locator(".lang").click();
  await expect(send(page)).toHaveAccessibleDescription(/library · LocalText.*本地处理.*不产生外部模型费用/);
  await query(page).press("Enter");
  await expect(send(page)).toBeFocused();
  await page.keyboard.press("Space");
  await expect(entries(page)).toHaveCount(1);
  expect(attempts).toHaveLength(1);
});
test("keyword search still works with one Enter without model discovery", async ({ page, library }) => {
  const { attempts } = model(library);
  await openPage(page);
  await page.keyboard.press("Control+k");
  await query(page).fill("blue card");
  await query(page).press("Enter");
  await expect(entries(page).first()).toBeVisible();
  expect(attempts).toHaveLength(0);
  expect(library.requests.some((r) => r.key === "/models" || r.key === path)).toBe(false);
});
