import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, test } from "./fixture.mjs";

function sample(library) {
  const models = library.data["/models"];
  models.config.generate = "reader";
  models.config.daily_calls = 30;
  models.routes = [
    { id: "reader", model: "reader", kind: "compatible", ready: true, operations: ["generate"] },
  ];
  const usage = {
    ...models.usage,
    reading: 1,
    supplements: 0,
    synthesis: 1,
    input_tokens: 500,
    output_tokens: 75,
    calls: 2,
  };
  const group = {
    id: "one",
    position: 1,
    window: 1,
    bucket: "concept",
    label: "Sky",
    pages: 1,
    messages: 2,
    protected: 0,
    intact: 1,
    context_only: 0,
    excerpts: 0,
    turns: 1,
    state: "done",
    totals: { draft: 1 },
    review: "",
    input_bound: 500,
    reservation: 0,
  };
  const batch = {
    id: "first",
    mode: "sample",
    material: "stored",
    state: "complete",
    preview_id: "original",
    repeatable: true,
    groups: [group],
    usage,
    window: { first: 1, last: 1, index: 1, total: 1 },
    skipped: {},
    held: {},
    requested: 1,
    available: 1,
  };
  library.data["/distillation"] = { sources: [], batch };
  return { batch, group, usage };
}
for (const locale of ["zh-CN", "en"]) {
  const zh = locale === "zh-CN";
  test.describe(locale + " extraction comparison", () => {
    test.use({
      locale,
      viewport: zh ? { width: 320, height: 720 } : { width: 1440, height: 900 },
      colorScheme: zh ? "dark" : "light",
      reducedMotion: "reduce",
    });
    test("reads full lessons and finds secondary notes without making a model request", async ({
      page,
      library,
    }) => {
      const { batch, group, usage } = sample(library);
      batch.organized = true;
      group.totals = { draft: 2, reference: 1 };
      const lessons = ["concept", "method", "reference"].map((form, i) => ({
        form,
        group: group.id,
        combined: i === 0 ? 2 : 1,
        title: ["Seasonal variation", "Tracking cloud cover", "Recorder labels"][i],
        question: "How do observations change?",
        claims: [
          {
            kind: "answer",
            text: ["Sunlight changes across the year.", "Record observations daily.", "The dial is amber."][
              i
            ],
          },
        ],
      }));
      library.handlers.set("/distillation/shelf", (route) => {
        expect(route.request().postDataJSON()).toEqual({ batch: batch.id, window: 1 });
        return route.fulfill({ json: lessons });
      });
      library.data["/distillation/group"] = {
        decisions: ["intact"],
        parts: [],
        old: [],
        protected: [],
        usage,
        pages: [],
        approvals: {},
        report: {
          changes: [],
          diagnostics: [],
          issues: [],
          items: lessons.map((l) => ({
            ...l,
            status: l.form === "reference" ? "reference" : "draft",
            via: "draft",
            focus: l.title,
            refs: [],
            need: [],
            reason: "Fixture",
            claims: l.claims.map((c) => ({ ...c, evidence: [], basis: "assistant" })),
          })),
        },
      };
      await openPage(page, "/#settings/distillation");
      const shelf = page.getByRole("region", { name: zh ? "本批提炼结果" : "Reading list" });
      await expect(shelf.getByText("Seasonal variation")).toBeVisible();
      await expect(shelf.getByText("Tracking cloud cover")).toBeVisible();
      await expect(shelf.getByText("Recorder labels")).toBeHidden();
      const search = shelf.getByRole("searchbox");
      await search.fill("Amber");
      await expect(shelf.getByText("Recorder labels")).toBeVisible();
      await expect(shelf.getByText("Seasonal variation")).toHaveCount(0);
      await search.fill("");
      await shelf.locator("summary").filter({ hasText: "Seasonal variation" }).press("Enter");
      await expect(shelf.getByText("Sunlight changes across the year.")).toBeVisible();
      await expect(
        shelf.getByText(zh ? "由 2 个相关问题整理" : "Grouped from 2 related items"),
      ).toBeVisible();
      await checkPage(page);
      const audit = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
        .analyze();
      expect(audit.violations.map((v) => v.id)).toEqual([]);
      await shelf.getByRole("button").press("Enter");
      await expect(page.getByRole("dialog")).toContainText("The dial is amber.");
      await page.keyboard.press("Escape");
      await expect(shelf.getByRole("button")).toBeFocused();
      expect(library.requests.filter((r) => r.key.startsWith("/distillation/")).map((r) => r.key)).toEqual([
        "/distillation/shelf",
        "/distillation/group",
      ]);
    });
    test("prepares an identical sample without approving model requests", async ({ page, library }) => {
      const { batch, group, usage } = sample(library);
      library.handlers.set("/distillation/repeat", (route) => {
        expect(route.request().postDataJSON()).toEqual({ batch: "first", preview_id: "original" });
        return route.fulfill({
          json: {
            ...batch,
            id: "second",
            repeatable: false,
            state: "preview",
            previous_usage: usage,
            usage: { ...usage, calls: 0, input_tokens: 0, output_tokens: 0 },
            groups: [{ ...group, state: "queued", previous_totals: group.totals, totals: {} }],
          },
        });
      });
      await openPage(page, "/#settings/distillation");
      const repeat = page.getByRole("button", { name: zh ? "用同一批对话复跑" : "Repeat this sample" });
      await repeat.press("Enter");
      await page.keyboard.press("Escape");
      await expect(page.getByRole("dialog")).toHaveCount(0);
      await repeat.press("Enter");
      await page.getByRole("button", { name: zh ? "准备复跑预览" : "Prepare preview" }).press("Enter");
      await expect(page.locator(".trial-comparison")).toContainText("575");
      await expect(repeat).toHaveCount(0);
      expect(library.requests.filter((r) => r.key.startsWith("/distillation/")).map((r) => r.key)).toEqual([
        "/distillation/repeat",
      ]);
      await checkPage(page);
    });
    test("shows draft counts, evidence and field-level failures for both runs", async ({ page, library }) => {
      const { batch, group, usage } = sample(library);
      batch.previous_usage = usage;
      batch.repeatable = false;
      group.previous_totals = { draft: 0 };
      const old = {
        status: "record",
        via: "read",
        reason: "An observation.",
        focus: "Daylight",
        refs: ["r2.1"],
        need: [],
      };
      const report = { items: [old], changes: [], issues: [] };
      library.data["/distillation/group"] = {
        decisions: ["intact"],
        parts: [],
        pages: [],
        approvals: {},
        old: [],
        usage,
        previous: { report, review: "missing", usage, parts: null },
        report: {
          ...report,
          items: [{ ...old, status: "draft", title: "Orbital periods" }],
          diagnostics: [
            {
              stage: "draft",
              packet: "c1",
              field: "claims.1.evidence.1.quote",
              cause: "missing_quote",
              outcome: "held",
            },
          ],
        },
      };
      await openPage(page, "/#settings/distillation");
      await expect(page.locator(".trial-comparison")).toContainText(zh ? "本次试跑" : "Current trial");
      await page.locator(".trial-item").press("Enter");
      const dialog = page.getByRole("dialog");
      await expect(dialog).toContainText("claims.1.evidence.1.quote");
      await expect(dialog).toContainText(zh ? "找不到这句引文" : "quote was not found");
      await dialog
        .locator("summary")
        .filter({ hasText: zh ? "上次试跑" : "Previous trial" })
        .press("Enter");
      await expect(dialog.getByText("Daylight", { exact: true })).toBeVisible();
      await expect(dialog.getByText("Orbital periods")).toBeVisible();
      const audit = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
        .analyze();
      expect(audit.violations.map((v) => v.id)).toEqual([]);
      await checkPage(page);
      await page.keyboard.press("Escape");
      await expect(page.getByRole("dialog")).toHaveCount(0);
    });
    test("requires provider confirmation and preserves limits for one timeout retry", async ({
      page,
      library,
    }) => {
      const { batch, group, usage } = sample(library);
      Object.assign(batch, {
        state: "paused",
        max_calls: 12,
        max_cost: 0,
        repeatable: false,
        reason: "unknown_usage",
        blocked_group: group.id,
        timeout_retry: {
          position: 1,
          stage: "draft",
          started_at: 1700000000,
          elapsed_ms: 30014,
          confirmation: "proof",
        },
      });
      group.state = "queued";
      group.totals = {};
      usage.uncertain = 1;
      const starts = [];
      library.handlers.set("/distillation/start", (route) => {
        starts.push(route.request().postDataJSON());
        return route.fulfill({
          json: { batch: { ...batch, state: "active", timeout_retry: null, cursor: 3 }, run: "run" },
        });
      });
      library.handlers.set("/distillation/next", (route) =>
        route.fulfill({
          json: {
            ...batch,
            state: "complete",
            reason: "",
            blocked_group: null,
            timeout_retry: null,
            usage: { ...usage, calls: 3 },
            groups: [{ ...group, state: "done", totals: { draft: 1 } }],
          },
        }),
      );
      await openPage(page, "/#settings/distillation");
      const review = page.getByRole("button", { name: zh ? "核对超时请求" : "Review timed-out request" });
      await review.press("Enter");
      const dialog = page.getByRole("dialog");
      await expect(dialog).toContainText(zh ? "可能重复计费" : "may incur charges");
      await expect(dialog.getByRole("spinbutton")).toHaveValue("12");
      await expect(dialog.getByRole("spinbutton")).toHaveAttribute("readonly", "");
      await dialog.getByRole("checkbox").last().check();
      const submit = dialog.getByRole("button", { name: zh ? "补发一次并继续" : "Resend once and resume" });
      await submit.press("Enter");
      await expect(dialog).toBeVisible();
      expect(starts).toHaveLength(0);
      await dialog.getByRole("checkbox").first().press("Space");
      const audit = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
        .analyze();
      expect(audit.violations.map((v) => v.id)).toEqual([]);
      await checkPage(page);
      await submit.press("Enter");
      await expect(dialog).toHaveCount(0);
      await expect(page.getByText(zh ? "本次试跑已结束" : "Trial finished", { exact: true })).toBeVisible();
      expect(starts).toEqual([
        {
          batch: "first",
          preview_id: "original",
          material: "stored",
          restored_turns: 0,
          approvals: [],
          max_calls: 12,
          max_cost_micros: 0,
          confirmed_timeout: "proof",
        },
      ]);
      await expect(review).toHaveCount(0);
      await expect(page.locator(".trial-summary")).toContainText(
        zh ? "有 1 次调用的用量待核实" : "Calls with unconfirmed usage",
      );
    });
  });
}
