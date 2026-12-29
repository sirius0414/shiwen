import { expect } from "@playwright/test";
import { checkPage, openPage, test } from "./fixture.mjs";

function recording(library, entries) {
  const bodies = [];
  library.handlers.set("/review/details", (route) => {
    const body = route.request().postDataJSON();
    bodies.push(body);
    return route.fulfill({ json: entries(body) });
  });
  return bodies;
}

test("lets a first-time reader inspect ungraded attempts without creating a grade", async ({
  page,
  library,
}) => {
  const report = library.data["/review"].report;
  const requests = recording(library, () => ({
    total: 1,
    items: [
      {
        knowledge_id: "k1",
        review_id: "r1",
        version_id: "v1",
        question: "A new question",
        at: 1749456000,
        kind: "recall",
        grade: null,
      },
    ],
  }));
  await page.setViewportSize({ width: 390, height: 844 });
  await openPage(page, "/#review");
  await expect(page.locator(".period-stats")).toHaveCount(0);
  const trigger = page.locator(".period").getByRole("button", { name: "Ungraded · 1", exact: true });
  await trigger.press("Space");
  const modal = page.getByRole("dialog");
  await expect(modal).toContainText("A new question");
  await expect(modal).toContainText("listed by offer date");
  expect(requests).toEqual([
    { metric: "unanswered", start: report.start, stop: report.stop, offset: 0, limit: 12 },
  ]);
  await page.keyboard.press("Escape");
  await expect(trigger).toBeFocused();
  await page.locator(".head-tools .lang").click();
  await page.locator(".period").getByRole("button", { name: "未自评 · 1", exact: true }).click();
  await expect(modal).toContainText("按出题日期列出仍未自评的练习");
  expect(
    library.requests
      .filter((r) => r.key.startsWith("/review/") && r.method === "POST")
      .every((r) => r.key === "/review/details"),
  ).toBeTruthy();
  await checkPage(page);
});

test("checks each daily count only on request, using Beijing calendar dates", async ({ page, library }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const today = library.data["/today"];
  Object.assign(today.stats, {
    messages: 6,
    questions: 4,
    context: 1,
    requests: 1,
    knowledge: 2,
    repeated: 2,
    backfilled: 1,
  });
  const requests = recording(library, () => ({
    total: 1,
    items: [{ message_id: "q1", at: 1749456000, question: "A field note" }],
  }));
  await openPage(page);
  expect(requests).toHaveLength(0);
  const links = page.locator(".daily-summary button");
  const dialog = page.getByRole("dialog");
  const fields = ["messages", "questions", "requests", "context", "revisited", "introduced", "received"];
  await expect(links).toHaveCount(fields.length);
  for (const [index, metric] of fields.entries()) {
    const trigger = links.nth(index);
    await trigger.click();
    await expect(dialog.getByRole("button", { name: /A field note/ })).toBeVisible();
    expect(requests[index]).toEqual({
      metric,
      start: Date.parse("2025-06-09T00:00:00+08:00") / 1000,
      stop: Date.parse("2025-06-10T00:00:00+08:00") / 1000,
      limit: 12,
      offset: 0,
    });
    await page.keyboard.press("Escape");
    await expect(trigger).toBeFocused();
  }
  await links.nth(1).click();
  await dialog.locator("button.list-link").click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator(".article")).toContainText(library.data["/questions/q1"].text);
  await checkPage(page);
});

test("keeps count scopes distinct and opens individual attempts from a summary", async ({
  page,
  library,
}) => {
  const memory = library.data["/review"];
  const { start, stop } = memory.report;
  Object.assign(memory.report, {
    practiced: 8,
    repeated: 5,
    improved: 2,
    unverified: 3,
    needs_help: 0,
    attempts: 16,
    days: 3,
  });
  const timeline = library.data["/review/k1"];
  timeline.events.push({ at: 1749456020, kind: "independent", review_id: "r1", version_id: "v1" });
  const requests = recording(library, ({ metric }) => ({
    total: 1,
    items: [
      metric === "attempts"
        ? {
            knowledge_id: "k1",
            review_id: "r1",
            version_id: "v1",
            question: "Previous exercise",
            at: 1749456020,
            grade: "independent",
            kind: "recall",
          }
        : {
            knowledge_id: "k1",
            version_id: "v1",
            question: "Related knowledge",
            at: 1749456000,
            attempts: 1,
          },
    ],
  }));
  await openPage(page, "/#review");
  const dialog = page.getByRole("dialog");
  await expect(page.locator(".period-stats dd")).toHaveText(["8", "5", "2", "3", "0"]);
  await expect(page.locator(".period-stats dd button")).toHaveCount(4);
  await page.locator(".period-stats dd button").nth(2).click();
  await expect(dialog).toContainText("Related knowledge");
  expect(requests[0]).toMatchObject({ metric: "improved", start, stop });
  await dialog.locator("summary").click();
  await expect(dialog).toContainText("Previous exercise");
  expect(requests[1]).toMatchObject({ metric: "attempts", knowledge_id: "k1", start, stop });
  await dialog.getByRole("button", { name: /Previous exercise/ }).click();
  await expect(page.locator(".events details[open] summary").first()).toBeFocused();
  await expect(page.locator(".review-snapshot")).toContainText("v1");
  await checkPage(page);
});

test("retains the true domain when switching the language before opening a metric", async ({
  page,
  library,
}) => {
  const data = library.data["/review"];
  data.domains[0].domain = "计算机";
  const requests = recording(library, () => ({
    total: 1,
    items: [{ knowledge_id: "k1", version_id: "v1", question: "A field note", at: 1749456000 }],
  }));
  await openPage(page, "/#review");
  await page.locator(".period summary").filter({ hasText: "By domain" }).click();
  const open = page.locator(".domain-stat").first().locator(".row button").first();
  await expect(open).toContainText("Not tested");
  await page.locator(".head-tools .lang").click();
  await expect(open).toContainText("待自测");
  await open.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("A field note");
  expect(requests[0]).toMatchObject({ metric: "untested", domain: "计算机" });
  await dialog.locator("button.list-link").click();
  const version = page.locator(".version[open]").first();
  await expect(version.locator("summary").first()).toBeFocused();
  await expect(version.locator("summary").first()).toContainText("依据版本");
  await expect(version).not.toContainText("练习所用版本");
  await checkPage(page);
});
test("separates observed practice from earlier estimates and requests the matching calibration interval", async ({
  page,
  library,
}) => {
  const { report } = library.data["/review"];
  const sample = { kind: "explain", hinted: true, same_day: false };
  Object.assign(report, {
    attempts: 3,
    practiced: 1,
    days: 3,
    outcomes: [{ ...sample, samples: 3, independent: 1, assisted: 1, miss: 1, observed: 1 / 3 }],
    calibration: [
      {
        ...sample,
        model: "schedule-v2",
        samples: 1,
        independent: 0,
        lower: 0.7,
        upper: 0.8,
        expected: 0.73,
        observed: 0,
      },
    ],
  });
  const requests = recording(library, ({ sample }) => ({
    total: 1,
    items: [
      {
        ...sample,
        knowledge_id: "k1",
        version_id: "v1",
        review_id: "r1",
        question: "Review detail",
        at: 1749456000,
        grade: "assisted",
        predicted: sample.model ? 0.73 : null,
      },
    ],
  }));
  await openPage(page, "/#review");
  for (const [label, extra] of [
    ["Recorded self-ratings", {}],
    ["Estimates and outcomes", { model: "schedule-v2", bucket: 7 }],
  ]) {
    const block = page.locator(".period>details").filter({ hasText: label }).first();
    await block.locator("summary").first().click();
    const trigger = block.locator(".metric-link").first();
    await trigger.click();
    const sheet = page.getByRole("dialog");
    await expect(sheet).toContainText("Review detail");
    expect(requests.at(-1)).toMatchObject({ metric: "attempts", sample: { ...sample, ...extra } });
    if (!extra.model) {
      expect(requests.at(-1).sample.bucket).toBeUndefined();
      await expect(sheet).toContainText("Current count");
    } else {
      await expect(sheet).toContainText("73%");
    }
    await page.keyboard.press("Escape");
    await expect(trigger).toBeFocused();
  }
  await checkPage(page);
});
