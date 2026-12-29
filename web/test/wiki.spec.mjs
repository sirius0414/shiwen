import { expect } from "@playwright/test";
import { checkPage, openPage, test } from "./fixture.mjs";

function catalog(library) {
  const template = library.data["/wiki"].topics[0];
  const state = {
    topics: Array.from({ length: 43 }, (_, index) => ({
      ...template,
      id: "t" + index,
      title: "Station " + String(index).padStart(2, "0"),
    })),
    events: [],
    wait: null,
  };
  library.handlers.set("/wiki", async (route) => {
    const request = route.request();
    expect(request.method()).toBe("POST");
    expect(request.url()).toMatch(/\/api\/wiki\?locale=(en|zh-CN)$/);
    const body = request.postDataJSON();
    state.events.push(body);
    const { topic_id, limit = 20, directory_only, query = "" } = body;
    if (state.wait) await state.wait;
    const scoped = state.topics.filter((topic) => topic.title.toLowerCase().includes(query.toLowerCase()));
    const position = Math.max(
      0,
      scoped.findIndex((topic) => topic.id === topic_id),
    );
    const offset = body.offset ?? Math.floor(position / limit) * limit;
    const items = scoped
      .slice(offset, offset + limit)
      .map(({ id, title, scope_id, updated_at }) => ({ id, title, scope_id, updated_at }));
    const active = topic_id ? state.topics.find((topic) => topic.id === topic_id) : scoped[offset];
    return route.fulfill({
      json: {
        directory: { items, offset, limit, total: scoped.length },
        topics: !directory_only && active ? [active] : [],
        topic_available: topic_id ? !!active : undefined,
        topic_pending_update: topic_id && active ? !!active.pending_update : undefined,
        topic_revision: topic_id ? active?.revision : undefined,
        references: [],
        relations: [],
        gaps: [],
      },
    });
  });
  return state;
}
const headline = (page) => page.locator(".topic>header h2");
const titleInput = (page) => page.locator(".directory-filter input");
const heading = (page) => page.locator(".directory-head h2");
const links = (page) => page.locator(".topic-link");
const pager = (page) => page.locator(".topic-index .pager");
const filter = (page) => page.locator(".directory-filter button.icon");

test("keeps an explicit selection while paging and locates the article in one step", async ({
  page,
  library,
}) => {
  const { events } = catalog(library);
  await openPage(page, "/#knowledge");
  await expect(links(page)).toHaveCount(20);
  const jump = pager(page).locator("[aria-haspopup=dialog]");
  await jump.focus();
  await jump.press("Enter");
  const field = page.locator("dialog [name=page]");
  await expect(field).toBeFocused();
  await field.press("Escape");
  await expect(jump).toBeFocused();
  await jump.press("Enter");
  await field.fill("4");
  await field.press("Enter");
  await expect(field).toBeVisible();
  await field.fill("3");
  await field.press("Enter");
  await expect(heading(page)).toBeFocused();
  await expect(links(page)).toHaveCount(3);
  await links(page).last().press("Enter");
  await expect(headline(page)).toBeFocused();
  await expect(headline(page)).toHaveText("Station 42");
  expect(events.at(-1)).toEqual({ limit: 20, topic_id: "t42" });
  await pager(page).locator("button").first().press("Enter");
  await expect(heading(page)).toBeFocused();
  await expect(pager(page)).toContainText("2 / 3");
  expect(events.at(-1)).toEqual({ topic_id: "t42", directory_only: true, offset: 20, limit: 20 });
  const count = events.length;
  await page.getByRole("button", { name: "Locate current topic" }).press("Enter");
  await expect(page.locator('.topic-link[aria-current="true"]')).toBeFocused();
  await expect(pager(page)).toContainText("3 / 3");
  expect(events).toHaveLength(count);
  await checkPage(page);
});

test("fetches only mobile titles until a reader opens an article, restoring focus on return", async ({
  page,
  library,
}) => {
  const { events } = catalog(library);
  await page.setViewportSize({ width: 390, height: 844 });
  await openPage(page, "/#knowledge");
  expect(events).toEqual([{ directory_only: true, limit: 20 }]);
  await expect(headline(page)).toHaveCount(0);
  await pager(page).locator("button").last().click();
  await expect(heading(page)).toBeFocused();
  await links(page).last().press("Enter");
  await expect(headline(page)).toHaveText("Station 39");
  await expect(headline(page)).toBeFocused();
  await expect(links(page)).toHaveCount(0);
  await page.goBack();
  await expect(links(page).last()).toBeFocused();
  await expect(links(page).last()).toContainText("Station 39");
  await page.goForward();
  await expect(headline(page)).toBeFocused();
  await page.locator(".reader .back").click();
  await expect(links(page).last()).toBeFocused();
  await expect(links(page).last()).toContainText("Station 39");
  expect(events.at(-1)).toEqual({ limit: 20, offset: 20, directory_only: true });
  await checkPage(page);
  await page.setViewportSize({ width: 820, height: 1050 });
  await expect(headline(page)).toHaveText("Station 20");
  await expect(pager(page)).toContainText("2 / 3");
  await checkPage(page);
});

test("keeps long titles, page controls and the title filter usable with enlarged text", async ({
  page,
  library,
}) => {
  const state = catalog(library);
  const title = "Section" + "E".repeat(82);
  state.topics[0].title = title;
  await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
  await page.setViewportSize({ width: 390, height: 844 });
  await openPage(page, "/#knowledge");
  await page.addStyleTag({ content: "html{font-size:200%!important}" });
  await filter(page).click();
  await expect(titleInput(page)).toBeFocused();
  await checkPage(page);
  await pager(page).locator("[aria-haspopup=dialog]").press("Enter");
  await expect(page.locator("dialog input")).toBeFocused();
  await checkPage(page);
  await page.keyboard.press("Escape");
  await links(page).first().press("Enter");
  await expect(headline(page)).toHaveText(title);
  await expect(headline(page)).toBeFocused();
  await checkPage(page);
});

test("separates private title filtering from full-text search and keeps translated controls", async ({
  page,
  library,
}) => {
  catalog(library);
  await openPage(page, "/#knowledge");
  await links(page).first().click();
  await expect(headline(page)).toBeFocused();
  await filter(page).click();
  const input = titleInput(page);
  await expect(input).toBeFocused();
  await input.fill("Station 30");
  await input.press("Enter");
  await expect(heading(page)).toBeFocused();
  await expect(links(page)).toHaveCount(1);
  await expect(headline(page)).toHaveText("Station 00");
  await expect(page.locator(".wiki-tools input")).toHaveValue("");
  await page.locator(".head-tools .lang").click();
  await expect(input).toHaveAccessibleName("按专题名查找");
  await expect(input).toHaveValue("Station 30");
  await links(page).first().press("Enter");
  await expect(headline(page)).toHaveText("Station 30");
  await expect(headline(page)).toBeFocused();
  await input.fill("private title");
  await input.press("Enter");
  await expect(heading(page)).toBeFocused();
  await expect(links(page)).toHaveCount(0);
  await expect(page.locator(".topic-index")).toContainText("没有此名称的专题");
  await expect(headline(page)).toHaveText("Station 30");
  const stored = await page.evaluate(() =>
    JSON.stringify([location.href, history.state, localStorage, sessionStorage]),
  );
  expect(stored).not.toMatch(/Station|private title|t30/);
  await filter(page).click();
  await expect(heading(page)).toBeFocused();
  await expect(links(page)).toHaveCount(20);
  await checkPage(page);
});

test("does not move focus away from a new search while the preceding request finishes", async ({
  page,
  library,
}) => {
  const state = catalog(library);
  await openPage(page, "/#knowledge");
  await filter(page).click();
  const input = titleInput(page);
  await expect(input).toBeFocused();
  let resume;
  state.wait = new Promise((resolve) => (resume = resolve));
  await input.fill("Station 01");
  await input.press("Enter");
  await expect(page.locator(".topic-index")).toHaveAttribute("aria-busy", "true");
  await input.fill("Station 02");
  resume();
  await expect(links(page)).toHaveCount(1);
  await page.evaluate(
    () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))),
  );
  await expect(input).toBeFocused();
  await expect(input).toHaveValue("Station 02");
  await input.press("Enter");
  await expect(heading(page)).toBeFocused();
  await expect(links(page).first()).toContainText("Station 02");
});

test("refreshes a pinned article when its source enters the queue before a new version exists", async ({
  page,
  library,
}) => {
  const state = catalog(library);
  await openPage(page, "/#knowledge");
  await links(page).first().click();
  await expect(headline(page)).toBeFocused();
  const active = state.topics[0];
  const entry = active.entries[0];
  await expect(page.locator(".chapter")).toContainText(entry.answer);
  const before = state.events.length;
  active.pending_update = true;
  entry.pending_update = true;
  await pager(page).locator("button").last().click();
  await expect(page.locator(".chapter")).toContainText("Source update pending");
  await expect(page.locator(".chapter")).not.toContainText(entry.answer);
  expect(state.events).toHaveLength(before + 2);
});
for (const revoked of [true, false]) {
  test(
    revoked
      ? "clears a withdrawn article on the next independent directory read"
      : "refreshes a changed article once when its directory revision advances",
    async ({ page, library }) => {
      const state = catalog(library);
      await openPage(page, "/#knowledge");
      await links(page).first().click();
      await expect(headline(page)).toBeFocused();
      const before = state.events.length;
      if (revoked) state.topics.shift();
      else state.topics[0] = { ...state.topics[0], title: "Updated observation", revision: "2" };
      await pager(page).locator("button").last().click();
      if (revoked) {
        await expect(page.locator(".reader")).toContainText("This topic has changed or is unavailable.");
        await expect(page.locator("body")).not.toContainText("Station 00");
        await expect(page.locator(".chapter")).toHaveCount(0);
      } else {
        await expect(headline(page)).toHaveText("Updated observation");
        await expect(page.locator("body")).not.toContainText("Station 00");
      }
      expect(state.events).toHaveLength(before + 2);
      expect(state.events.at(-1)).toEqual({ limit: 20, topic_id: "t0" });
      await checkPage(page);
    },
  );
}
