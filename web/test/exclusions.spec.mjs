import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, test } from "./fixture.mjs";

const first = "5ac86b175bcd441698a119da361807ad";
const second = "5ac86b175bcd441698a119da361807af";
const modal = (page) => page.getByRole("dialog");
const receipt = (page) => modal(page).locator(".exclusion");
const check = async (page) => {
  const result = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(result.violations.map((item) => [item.id, item.nodes.map((row) => row.target)])).toEqual([]);
  await checkPage(page);
};

function prepare(library, ids = [first]) {
  const data = library.data["/settings"];
  const source = data.scopes[0];
  const rows = ids.map((id, i) => ({
    id,
    created_at: 1749456040,
    scope_label: source.label,
    kind: i ? "part" : "claim",
  }));
  library.data["/removal/preview"] = {
    summary: "An old example.",
    token: "active",
    messages: 4,
    evidence: 1,
    knowledge: 1,
    versions: 1,
    reviews: 1,
    relations: 0,
    indexes: 3,
    days: 1,
    jobs: 2,
    preserved: 0,
    mirrors: 2,
    disabled_mirrors: 1,
    separations: 0,
    detached_separations: 0,
  };
  library.handlers.set("/removal", (route) => {
    const { exclude } = route.request().postDataJSON();
    if (exclude)
      data.exclusions = rows.map(({ id, kind, created_at }) => ({
        id,
        kind,
        created_at,
        scope_id: source.id,
        thread_id: "Hidden thread",
        knowledge_key: "Hidden value",
      }));
    return route.fulfill({ json: { ok: true, receipts: exclude ? rows : [] } });
  });
  return data;
}

test("displays only the receipt after removal and reviews the exact full ID before lifting it", async ({
  page,
  library,
}) => {
  const data = prepare(library, [first, second]);
  let removed = null;
  library.handlers.set("/exclusions/" + second, (route) => {
    expect(route.request().method()).toBe("DELETE");
    removed = second;
    data.exclusions = data.exclusions.filter((record) => record.id !== second);
    return route.fulfill({ json: { ok: true } });
  });
  await openPage(page, "/#questions");
  await page.locator(".reader button.red").click();
  await expect(modal(page)).toContainText("previously matched versions");
  const exclusion = modal(page).getByRole("checkbox");
  await expect(exclusion).toHaveAccessibleDescription(
    /already collected, including replies, extracted knowledge and related review history/,
  );
  await exclusion.press("Space");
  await expect(exclusion).not.toBeChecked();
  await expect(modal(page)).not.toContainText("already collected");
  await exclusion.press("Space");
  await modal(page).locator("button.danger").click();
  await expect(receipt(page)).toHaveCount(2);
  await expect(modal(page)).not.toContainText("An old example.");
  await expect(modal(page)).toContainText(data.scopes[0].label);
  await expect(receipt(page).first()).toContainText("Individual answer");
  await expect(receipt(page).last()).toContainText("Subquestion");
  await expect(receipt(page).last().locator("summary")).toContainText(second.slice(0, 12) + "…");
  await expect(receipt(page).last().locator(".code")).not.toBeVisible();
  await receipt(page).last().locator("summary").press("Enter");
  await expect(receipt(page).last().locator(".code")).toHaveText(second);
  await check(page);
  await modal(page).getByRole("button", { name: "View exclusions" }).press("Enter");
  await expect(page.getByRole("heading", { name: "Excluded records" })).toBeFocused();
  const list = page.locator(".options .exclusions");
  await expect(list).not.toContainText("Hidden");
  await expect(list.locator("li")).toHaveCount(2);
  const remove = list.getByRole("button").last();
  await expect(remove).toHaveAccessibleDescription(/Subquestion/);
  await remove.press("Enter");
  await expect(receipt(page).locator(".code")).toBeVisible();
  await expect(receipt(page).locator(".code")).toHaveText(second);
  await expect(modal(page)).not.toContainText("Hidden");
  await check(page);
  await page.keyboard.press("Escape");
  await expect(remove).toBeFocused();
  expect(removed).toBeNull();
  await remove.press("Space");
  await modal(page).getByRole("button", { name: "Confirm", exact: true }).press("Enter");
  await expect(list.locator("li")).toHaveCount(1);
  expect(removed).toBe(second);
  expect(
    await page.evaluate(() => JSON.stringify([history.state, location.href, localStorage, sessionStorage])),
  ).not.toContain(first.slice(0, 12));
});

test("does not offer an exclusion receipt when the owner specifically declines one", async ({
  page,
  library,
}) => {
  const data = prepare(library);
  await openPage(page, "/#questions");
  await page.locator(".reader button.red").click();
  await modal(page).getByRole("checkbox").uncheck();
  await modal(page).locator("button.danger").click();
  await expect(modal(page)).toHaveCount(0);
  expect(data.exclusions).toHaveLength(0);
  await expect(page.locator(".live")).toContainText("Deleted");
});

test.describe("historical exclusions", () => {
  test.use({ locale: "zh-CN", colorScheme: "dark", viewport: { width: 390, height: 844 } });
  test("shows missing dates and disabled sources without exposing archived content", async ({
    page,
    library,
  }) => {
    const data = prepare(library);
    data.scopes[0].enabled = false;
    data.exclusions = [
      {
        id: first,
        kind: "unknown",
        scope_id: data.scopes[0].id,
        created_at: null,
        thread_id: "Hidden value",
      },
    ];
    await openPage(page, "/#settings");
    await page.locator(".section-picker select").selectOption("manage");
    const card = page.locator(".exclusions .exclusion");
    await expect(card).toContainText("旧版知识排除");
    await expect(card).toContainText("时间待确认");
    await expect(card).not.toContainText("Hidden value");
    await expect(card.getByRole("button")).toHaveCount(0);
    await card.locator("summary").press("Enter");
    await expect(card.locator(".code")).toHaveText(first);
    await check(page);
  });
});
