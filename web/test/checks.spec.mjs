import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, selectPage, test } from "./fixture.mjs";

const midnight = (day) => Date.parse(day + "T00:00:00+08:00") / 1000;

async function verify(page) {
  await checkPage(page);
  const scan = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(scan.violations.map((item) => [item.id, item.nodes.map((node) => node.target)])).toEqual([]);
}

test("distinguishes completed windows from daily checks awaiting receipts", async ({ page, library }) => {
  const settings = library.data["/settings"];
  const source = settings.coverage[0];
  source.schedule = "incremental";
  source.due_at = settings.server_time;
  source.backfills = ["2024-02-28", "2024-02-29", "2024-03-01", "2024-03-02"].map((day, i) => ({
    day,
    start: midnight(day) + (i === 0 ? 46 : 0),
    stop: midnight(day) + (i === 3 ? 51 : 86400),
    requested_at: settings.server_time,
  }));
  await openPage(page, "/#settings");
  const pending = page.locator(".pending-checks");
  await expect(pending).toContainText("Pending checks · 4 dates");
  await expect(pending).toContainText("Waiting for the device to report back");
  await expect(pending.locator("li:visible")).toHaveCount(2);
  await expect(pending.locator("li").first()).toContainText("00:00:46 until just before 24:00:00");
  await expect(pending.locator("li").nth(1)).toContainText("All day");
  await expect(pending.locator("time").nth(1)).toHaveAttribute("datetime", "2024-02-29");
  await expect(page.locator(".coverage")).toContainText("Last capture");
  await pending.locator("summary").press("Enter");
  await expect(pending.locator("summary")).toBeFocused();
  await expect(pending.locator("li:visible")).toHaveCount(4);
  await expect(pending.locator("li").last()).toContainText("00:00:00 until just before 00:00:51");
  await verify(page);
  source.schedule = "paused";
  await page.locator(".refresh").click();
  await expect(pending).toContainText("Capture is paused");
  await page.setViewportSize({ width: 320, height: 670 });
  await page.locator(".head-tools .lang").click();
  await expect(pending).toContainText("待补查 · 4 个日期");
  await expect(pending).toContainText("采集已暂停");
  await expect(pending).toContainText("2024年2月29日");
  await verify(page);
  source.backfills = source.backfills.slice(0, 1);
  source.schedule = "manual";
  await page.locator(".refresh").click();
  await expect(pending).toContainText("待补查 · 1 个日期");
  await expect(pending.locator("details")).toHaveCount(0);
  await expect(page.locator(".coverage")).toContainText("等待手动同步或导入");
  source.backfills = [];
  await page.locator(".refresh").click();
  await expect(pending).toHaveCount(0);
});

test("preserves the requested Beijing date and only updates the corresponding device", async ({
  page,
  library,
}) => {
  const settings = library.data["/settings"];
  const origin = settings.coverage[0];
  settings.scopes[0].first_at = midnight("2025-01-01");
  settings.coverage.push({ ...origin, device_id: "d2", device_label: "Laptop" });
  const day = "2025-06-09";
  const requests = [];
  library.handlers.set("/scopes/s1/backfill", (route) => {
    requests.push(route.request().postDataJSON());
    origin.backfills = [
      { day, start: midnight(day), stop: midnight(day) + 86400, requested_at: settings.server_time },
    ];
    return route.fulfill({ json: { queued: true } });
  });
  await openPage(page, "/#settings");
  const check = page.getByRole("button", { name: "Check a date again", exact: true });
  await check.press("Enter");
  const modal = page.getByRole("dialog");
  await expect(modal.locator("input[type=date]")).toHaveValue(day);
  await page.keyboard.press("Escape");
  await expect(check).toBeFocused();
  expect(requests).toEqual([]);
  await check.press("Space");
  await modal.getByRole("button", { name: "Request catch-up" }).press("Enter");
  const devices = page.locator(".coverage article");
  await expect(devices.first().locator(".pending-checks")).toContainText("1 date");
  await expect(devices.last().locator(".pending-checks")).toHaveCount(0);
  await expect(devices.first().locator("time")).toHaveAttribute("datetime", day);
  expect(requests).toEqual([{ day }]);
  await verify(page);
});

test("never assumes a day from an uncertain timestamp, including original evidence", async ({
  page,
  library,
}) => {
  const question = library.data["/questions/q1"];
  const sent_at = midnight("2025-06-10") - 1,
    received_at = sent_at + 2;
  const current = library.data["/questions"].items[0];
  function apply(precision, day) {
    for (const item of [question, current, question.answers[0]])
      Object.assign(item, { sent_at, received_at, precision, day });
  }
  apply("boundary", null);
  await openPage(page, "/#questions");
  const record = page.locator(".reader .article");
  const header = record.locator("header");
  const details = record
    .locator("details")
    .filter({ hasText: /Received|入库时间/ })
    .first();
  const first = page.locator(".result-list .question-link").first();
  await details.locator("summary").first().click();
  await expect(first).toContainText("Day uncertain");
  await expect(header).toContainText("Day uncertain");
  await expect(header).not.toContainText("23:59:59");
  await expect(record.locator(".evidence")).toContainText("Day uncertain");
  await expect(details).not.toContainText("Backfilled");
  for (const precision of ["unknown", "message", "turn"]) {
    apply(precision, null);
    await page.reload();
    await details.locator("summary").first().press("Enter");
    await expect(first).toContainText("Time unknown");
    await expect(header).toContainText("Time unknown");
    await expect(details).not.toContainText("Backfilled");
  }
  apply("turn", "2025-06-09");
  await page.reload();
  await details.locator("summary").first().press("Enter");
  await expect(first).toContainText("Approx.");
  await expect(header).toContainText("Approx.");
  await expect(record.locator(".evidence")).toContainText("Approx.");
  await expect(details).toContainText("Backfilled");
  await page.locator(".head-tools .lang").click();
  await expect(header).toContainText("约 2025年6月9日");
  await expect(details).toContainText("补录");
  await verify(page);
  apply("message", "2025-06-11");
  for (const item of [question, current, question.answers[0]]) item.sent_at = midnight("2025-06-11") + 5;
  await page.reload();
  await details.locator("summary").first().press("Enter");
  await expect(details).not.toContainText("补录");
});

test("uses source precision independently of the last learning event", async ({ page, library }) => {
  const review = library.data["/today"].reviews[0];
  Object.assign(review, { source_precision: "turn", last_precision: null, last_at: review.source_at + 900 });
  const memory = library.data["/review"].items[0];
  memory.last_at = null;
  review.scene = review.domain;
  const knowledge = library.data["/knowledge/k1"];
  knowledge.scene = knowledge.domain;
  Object.assign(knowledge.questions[0], { precision: "turn", day: "2025-06-09" });
  const timeline = library.data["/review/k1"];
  timeline.events[0].precision = "turn";
  await openPage(page);
  const line = page.locator(".practice .source-line").first();
  await expect(line.locator("summary")).toContainText("Approx.");
  await expect(page.locator(".practice .question-heading .meta")).toContainText("天文学");
  await expect(page.locator(".practice .question-heading .meta")).not.toContainText(/天文学.*天文学/);
  await line.locator("summary").press("Enter");
  await expect(line.locator("small").first()).toContainText("Last seen");
  await expect(line.locator("small").first()).not.toContainText("Approx.");
  await expect(page.locator(".yesterday .question-link").first()).not.toContainText("Approx.");
  await selectPage(page, "review");
  await expect(page.locator(".study-report header").first()).toContainText("Time unknown");
  await expect(page.locator(".events")).toContainText("Approx.");
  await page.locator(".head-tools .lang").click();
  await expect(page.locator(".events")).toContainText("约 ");
  await selectPage(page, "knowledge");
  await page.locator(".wiki-tools .segments button").last().click();
  const header = page.locator(".reader .article header");
  await expect(header).toContainText("约 2025年6月9日");
  await expect(header.locator(".meta span")).toHaveCount(1);
  await page.locator(".head-tools .lang").click();
  const meta = header.locator(".record-info > span");
  await expect(meta).toHaveCount(3);
  await expect(meta.nth(1)).toContainText("Last seen");
  expect(
    await meta.evaluateAll((fields) => {
      const boxes = fields.map((f) => f.getBoundingClientRect());
      return boxes
        .slice(1)
        .every((next, i) => next.top >= boxes[i].bottom || next.left - boxes[i].right >= 8);
    }),
  ).toBeTruthy();
  await verify(page);
});

test("keeps pairing invitations out of capture readiness and paired counts on mobile", async ({
  page,
  library,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ colorScheme: "dark" });
  const data = library.data["/settings"];
  const device = data.devices[0];
  const stamp = midnight("2025-06-10");
  data.server_time = stamp;
  data.coverage = [];
  const expired = {
    ...device,
    id: "expired",
    label: "Laptop",
    state: "expired",
    last_seen: null,
    expires_at: stamp - 1,
  };
  data.devices = [
    { ...device, id: "future", label: "Tablet", state: "pending", last_seen: null, expires_at: stamp + 580 },
    expired,
    { ...device, id: "gone", label: "Travel", state: "revoked", enabled: false, expires_at: null },
    { ...device, id: "lookup", label: "Archive", state: "paired", permissions: ["lookup"], expires_at: null },
  ];
  library.handlers.set("/devices/expired", (route) => {
    expect(route.request().method()).toBe("DELETE");
    Object.assign(expired, { state: "revoked", enabled: false, expires_at: null });
    return route.fulfill({ json: { ok: true } });
  });
  await openPage(page, "/#settings");
  const guide = page.locator(".setup-steps");
  await expect(guide).toContainText("Pairing is pending");
  await expect(guide).not.toContainText("has sync access");
  await page.getByRole("button", { name: "Manage capture devices" }).click();
  const panel = page.locator(".options");
  const row = (name) => panel.locator(".setting-row").filter({ hasText: name });
  await expect(panel).toContainText("Paired devices · 1");
  await expect(row("Tablet").locator(".chip")).toHaveText("Pairing pending");
  await expect(row("Tablet")).toContainText("00:09:40");
  await expect(row("Laptop").locator(".chip")).toHaveText("Invitation expired");
  await expect(row("Laptop")).toContainText("23:59:59");
  for (const label of ["Laptop", "Tablet"]) {
    await expect(row(label)).toContainText("Beijing time");
    await expect(row(label)).not.toContainText("Last active");
    await expect(row(label)).not.toContainText("No activity");
  }
  await expect(row("Travel").locator(".chip")).toHaveText("Revoked");
  await expect(row("Travel").getByRole("button")).toHaveCount(0);
  await expect(row("Archive").locator(".chip")).toHaveText("Paired");
  await expect(row("Archive")).toContainText("Last active");
  await verify(page);
  await page.locator(".head-tools .lang").click();
  await page.setViewportSize({ width: 320, height: 660 });
  await expect(panel).toContainText("已配对设备 · 1 台");
  await expect(row("Laptop")).toContainText("邀请已过期");
  await expect(row("Laptop")).toContainText("2025年6月9日");
  await expect(row("Tablet")).toContainText("2025年6月10日");
  await verify(page);
  const button = row("Laptop").getByRole("button", { name: "撤销邀请" });
  await button.focus();
  await button.press("Enter");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("已收录的记录仍保留");
  await verify(page);
  await page.keyboard.press("Escape");
  await expect(button).toBeFocused();
  await button.press("Enter");
  await dialog.locator("button.danger").click();
  await expect(row("Laptop").locator(".chip")).toHaveText("已撤销");
  await expect(row("Laptop").getByRole("button")).toHaveCount(0);
  await expect(panel).toContainText("已配对设备 · 1 台");
  expect(library.requests.filter(({ method }) => method === "DELETE")).toHaveLength(1);
});

test("checks the server deadline and removes an expired one-time code from the open dialog", async ({
  page,
  library,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.clock.install();
  const data = library.data["/settings"];
  data.coverage = [];
  const [blank] = data.devices;
  data.devices = [];
  const expires_at = data.server_time + 35;
  library.handlers.set("/devices", (route) => {
    const label = route.request().postDataJSON().label;
    data.devices.push({ ...blank, label, state: "pending", last_seen: null, expires_at });
    return route.fulfill({ json: { device_id: blank.id, code: "sample", expires_at } });
  });
  await openPage(page, "/#settings");
  await page.getByRole("button", { name: "Manage capture devices" }).click();
  await page.getByRole("button", { name: "Pair device" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.locator("input[name=label]").fill("Observatory");
  await dialog.locator("input[name=scope]").check();
  await dialog.locator("input[value=sync]").check();
  await dialog.locator("button.primary").click();
  await expect(dialog.locator(".pair-code")).toHaveCount(1);
  await expect(page.locator(".setting-row .chip")).toHaveText("Pairing pending");
  data.server_time = expires_at;
  data.devices[0].state = "expired";
  await page.clock.fastForward(36_000);
  await expect(dialog.locator(".pair-code")).toHaveCount(0);
  await expect(dialog.getByRole("status")).toContainText("Invitation expired");
  await page.keyboard.press("Escape");
  await page.locator(".section-picker select").selectOption("sources");
  await expect(page.locator(".setup-steps")).toContainText("invitation expired");
  await verify(page);
});

test("older devices need activity before they count as paired", async ({ page, library }) => {
  const data = library.data["/settings"];
  data.coverage = [];
  const legacy = data.devices[0];
  data.devices.push(
    { ...legacy, id: "unused", label: "Notebook", last_seen: null },
    { ...legacy, id: "old", label: "Old desk", enabled: false },
  );
  await openPage(page, "/#settings");
  await page.locator(".settings nav button").nth(1).click();
  await expect(page.locator(".options")).toContainText("Paired devices · 1");
  await expect(page.locator(".setting-row .chip")).toHaveText(["Paired", "Not paired", "Revoked"]);
  data.devices[0].enabled = false;
  await page.locator(".refresh").click();
  await expect(page.locator(".options")).toContainText("Paired devices · 0");
  await page.locator(".settings nav button").first().click();
  await expect(page.locator(".setup-steps")).toContainText("Create a pairing code");
  await verify(page);
});
