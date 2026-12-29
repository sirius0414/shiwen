import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, settle, test } from "./fixture.mjs";

const pair = { from_id: "k1", to_id: "k2", from_version_id: "v1", to_version_id: "v2" };
const request = { ...pair, expected_revision: 3, locale: "en" };
const suggestion = {
  kind: "contrast",
  reason: "Both effects change how the Moon looks.",
  boundary: "One describes orientation. The other describes lighting.",
};

function sample(library) {
  const first = library.data["/knowledge"].items[0];
  const second = {
    ...first,
    id: "k2",
    version_id: "v2",
    question: "What causes lunar phases?",
    answer: "We see different parts of the sunlit side.",
  };
  library.data["/knowledge/k2"] = second;
  library.data["/knowledge"] = {
    items: [first, second, { ...second, id: "k3", scope_id: "other" }],
    total: 3,
  };
  const models = library.data["/models"];
  const route = { id: "selected", model: "Reader", profile: null, kind: "compatible", paid: true };
  Object.assign(models.config, { generate: route.id, daily_calls: 4, allow_paid: true });
  models.routes = [{ ...route, ready: true, operations: ["generate"] }];
  const material = ({ question, answer, scope, conditions, exceptions }) => ({
    question,
    answer,
    scope,
    conditions: [conditions],
    exceptions: [exceptions],
  });
  const preview = {
    preview_id: "c".repeat(64),
    renewal: false,
    route: { ...route, max_cost_micros: 1234, max_output_tokens: 500 },
    payload: { locale: "en", left: material(first), right: material(second) },
    proposal: null,
  };
  const history = [];
  for (const key of ["/relations/preview", "/relations/propose", "/relations"])
    library.handlers.set(key, (route) => {
      history.push([key, route.request().postDataJSON()]);
      const json = key.endsWith("preview")
        ? preview
        : key.endsWith("propose")
          ? { proposal: suggestion }
          : { id: "link" };
      return route.fulfill({ json });
    });
  return { preview, history, second, models };
}
const button = (root, name) => root.getByRole("button", { name, exact: true });
async function editor(page) {
  await openPage(page, "/#knowledge");
  const first = page.locator(".chapter button").last();
  if (!(await first.isVisible())) await page.locator(".topic-link").first().click();
  await first.click();
  const trigger = button(page, /Link entries|补充关联/);
  await trigger.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog");
  const picker = dialog.getByRole("combobox").first();
  await expect(picker.locator("option")).toHaveCount(2);
  await picker.selectOption("k2");
  return dialog;
}
const compare = (root) => button(root, /Compare entries|对照整理/);
const allow = (root) => button(root, /Allow one comparison|允许本次对照/);

test("requires one explicit request, an editable draft and a separate confirmation", async ({
  page,
  library,
}) => {
  const { history, preview } = sample(library);
  const dialog = await editor(page);
  const reason = dialog.locator("[name=reason]");
  await reason.fill("Manual starting point");
  expect(history).toEqual([]);
  await compare(dialog).focus();
  await page.keyboard.press("Enter");
  await expect(allow(dialog)).toBeVisible();
  await expect(dialog).toContainText("Reader");
  await expect(dialog).toContainText("0.001234");
  await expect(dialog).toContainText("500 output tokens");
  await expect(dialog).toContainText("cannot be recalled");
  await dialog.locator("summary").focus();
  await page.keyboard.press("Space");
  expect(JSON.parse(await dialog.locator("pre").innerText())).toEqual(preview.payload);
  expect(history).toEqual([["/relations/preview", request]]);
  await allow(dialog).evaluate((button) => {
    button.click();
    button.click();
  });
  const apply = button(dialog, "Replace draft with suggestion");
  await expect(apply).toBeVisible();
  await expect(reason).toHaveValue("Manual starting point");
  await expect(dialog).toContainText(suggestion.boundary);
  await apply.click();
  await expect(reason).toBeFocused();
  await expect(reason).toHaveValue(suggestion.reason);
  await expect(dialog.locator("[name=boundary]")).toHaveValue(suggestion.boundary);
  await expect(dialog.locator("[name=kind]")).toHaveValue("contrast");
  await expect(dialog).toContainText("practice or grades");
  expect(history).toEqual([
    ["/relations/preview", request],
    ["/relations/propose", { ...request, preview_id: "c".repeat(64) }],
  ]);
  await dialog.locator("[name=kind]").selectOption("analogy");
  await reason.fill("Reviewed by hand");
  await dialog.locator("[name=boundary]").fill("Lighting only");
  await dialog.locator(".lang").click();
  await expect(reason).toHaveValue("Reviewed by hand");
  await button(dialog, "确认并保存关联").click();
  await expect(dialog).toHaveCount(0);
  expect(history.slice(2)).toEqual([
    [
      "/relations",
      {
        ...request,
        proposal_id: "c".repeat(64),
        kind: "analogy",
        reason: "Reviewed by hand",
        boundary: "Lighting only",
      },
    ],
  ]);
  await checkPage(page);
});

test("uses a saved suggestion without resending and restores a manual draft without attribution", async ({
  page,
  library,
}) => {
  const { history, preview } = sample(library);
  preview.proposal = suggestion;
  const dialog = await editor(page);
  await dialog.locator("[name=kind]").selectOption("application");
  await dialog.locator("[name=reason]").fill("Original");
  await compare(dialog).click();
  await button(dialog, "Replace draft with suggestion").click();
  await button(dialog, "Restore previous draft").click();
  await expect(dialog.locator("[name=reason]")).toHaveValue("Original");
  await button(dialog, "Save").click();
  await expect(dialog).toHaveCount(0);
  expect(history).toEqual([
    ["/relations/preview", request],
    ["/relations", { ...pair, kind: "application", reason: "Original", boundary: "" }],
  ]);
});

for (const mode of ["demo", "disabled", "insufficient"]) {
  test("leaves manual linking available in " + mode + " mode", async ({ page, library }) => {
    const { history, preview, models } = sample(library);
    if (mode === "demo") library.data["/session"].demo = true;
    if (mode === "disabled") models.config.daily_calls = 0;
    if (mode === "insufficient") preview.proposal = { kind: "insufficient", reason: "", boundary: "" };
    const dialog = await editor(page);
    if (mode !== "demo") await compare(dialog).click();
    const explanation = {
      demo: "sample library",
      disabled: "write the link below",
      insufficient: "evidence doesn’t establish",
    };
    await expect(dialog).toContainText(explanation[mode]);
    await expect(allow(dialog)).toHaveCount(0);
    await expect(button(dialog, "Use suggestion")).toHaveCount(0);
    if (mode === "demo") expect(library.requests.some((r) => r.key === "/models")).toBe(false);
    await dialog.locator("[name=reason]").fill("Related by observation");
    await button(dialog, "Save").click();
    await expect(dialog).toHaveCount(0);
    expect(history.filter(([key]) => key !== "/relations/preview")).toEqual([
      ["/relations", { ...pair, kind: "related", reason: "Related by observation", boundary: "" }],
    ]);
    expect(history.length).toBe(mode === "insufficient" ? 2 : 1);
  });
}

test("invalidates inputs when the recipient or an entry changes", async ({ page, library }) => {
  const { history, preview, second } = sample(library);
  preview.route.model = "Different";
  const dialog = await editor(page);
  await compare(dialog).click();
  await expect(dialog.getByRole("alert")).toContainText("Model settings changed");
  await expect(allow(dialog)).toHaveCount(0);
  preview.route.model = "Reader";
  await button(dialog, "Preview again").click();
  await expect(allow(dialog)).toBeVisible();
  second.version_id = "newer";
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect(dialog.getByRole("alert")).toContainText("entry has changed");
  await expect(allow(dialog)).toHaveCount(0);
  await expect(button(dialog, "Save")).toBeDisabled();
  await page.keyboard.press("Escape");
  await expect(button(page, "Link entries")).toBeFocused();
  expect(history.map(([key]) => key)).toEqual(["/relations/preview", "/relations/preview"]);
});

test("keeps rejected and uncertain responses out of the form without automatic retries", async ({
  page,
  library,
}) => {
  const { history } = sample(library);
  let attempts = 0;
  library.handlers.set("/relations/propose", (route) => {
    attempts++;
    if (attempts === 1) return route.abort();
    return route.fulfill({ json: { proposal: { ...suggestion, kind: "unsupported" } } });
  });
  const dialog = await editor(page);
  await compare(dialog).click();
  await allow(dialog).click();
  await expect(dialog.getByRole("alert")).toContainText("won’t resend automatically");
  await expect(allow(dialog)).toHaveCount(0);
  await button(dialog, "Preview again").click();
  await expect(allow(dialog)).toBeVisible();
  expect(attempts).toBe(1);
  await allow(dialog).click();
  await expect(dialog.getByRole("alert")).toContainText("validation");
  await expect(dialog.locator("[name=reason]")).toHaveValue("");
  await expect(button(dialog, "Save")).toBeDisabled();
  expect(attempts).toBe(2);
  expect(history.map(([key]) => key)).toEqual(["/relations/preview", "/relations/preview"]);
});

test("hides obsolete explanations and reviews the latest versions in the original direction", async ({
  page,
  library,
}) => {
  const { history } = sample(library);
  const link = {
    id: "relation",
    from_id: "k2",
    to_id: "k1",
    from_version_id: "v2",
    to_version_id: "v1",
    revision: "a".repeat(64),
    kind: "contrast",
    reason: "Obsolete",
    boundary: "Obsolete",
    confirmed: true,
    review: { origin: "model", needs_review: true, from_version_id: "old", to_version_id: "v1" },
  };
  library.data["/wiki"].relations = [link];
  await openPage(page, "/#knowledge");
  const row = page.locator(".linked");
  await expect(row).not.toContainText("Obsolete");
  await expect(row).toContainText("evidence changed");
  await button(row, "Review link again").click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.locator("[name=kind]")).toBeDisabled();
  await expect(dialog).not.toContainText("Obsolete");
  await expect(dialog).toContainText("What causes lunar phases?");
  await expect(compare(dialog)).toHaveCount(0);
  await dialog.locator("[name=reason]").fill("Current");
  await button(dialog, "Save").click();
  await expect(dialog).toHaveCount(0);
  expect(history).toEqual([
    [
      "/relations",
      {
        from_id: "k2",
        to_id: "k1",
        from_version_id: "v2",
        to_version_id: "v1",
        expected_link: link.revision,
        kind: "contrast",
        reason: "Current",
        boundary: "",
      },
    ],
  ]);
});

test.describe("narrow dark Chinese comparison", () => {
  test.use({
    viewport: { width: 320, height: 720 },
    hasTouch: true,
    colorScheme: "dark",
    locale: "zh-CN",
    reducedMotion: "reduce",
  });
  test("shows exact text without markup and cancels without sending", async ({
    page,
    library,
    browserName,
  }) => {
    const { preview, history } = sample(library);
    preview.payload.locale = "zh-CN";
    preview.payload.left.answer = "<b>Plain</b>" + "x".repeat(450);
    const dialog = await editor(page);
    await compare(dialog).click();
    await expect(allow(dialog)).toBeVisible();
    await settle(page);
    await expect(dialog.locator(".compare-data")).toContainText("<b>Plain</b>");
    await expect(dialog.locator(".compare-data .prose b")).toHaveCount(0);
    await dialog.locator("summary").click();
    await expect(dialog.locator("pre")).toBeVisible();
    expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await checkPage(page);
    if (browserName === "chromium") {
      const result = await new AxeBuilder({ page })
        .include("dialog")
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
        .analyze();
      expect(result.violations.map((issue) => issue.id)).toEqual([]);
    }
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    expect(history).toEqual([["/relations/preview", { ...request, locale: "zh-CN" }]]);
  });
});

test("keeps a manual draft when model use alone is denied", async ({ page, library }) => {
  const { history } = sample(library);
  library.handlers.set("/relations/preview", (r) =>
    r.fulfill({ status: 403, json: { code: "authorization" } }),
  );
  const dialog = await editor(page);
  const reason = dialog.locator("[name=reason]");
  await reason.fill("By hand");
  await compare(dialog).click();
  await expect(dialog.getByRole("alert")).toContainText("isn’t authorized");
  await expect(reason).toHaveValue("By hand");
  await expect(allow(dialog)).toHaveCount(0);
  await button(dialog, "Save").click();
  await expect(dialog).toHaveCount(0);
  expect(history).toEqual([["/relations", { ...pair, kind: "related", reason: "By hand", boundary: "" }]]);
});

for (const code of ["unknown_usage", "duplicate"]) {
  test(
    "warns about a possible earlier charge for " + code + " without retrying",
    async ({ page, library }) => {
      sample(library);
      let attempts = 0;
      library.handlers.set("/relations/propose", (r) => {
        attempts++;
        return r.fulfill({ status: 400, json: { code } });
      });
      const dialog = await editor(page);
      await compare(dialog).click();
      await allow(dialog).click();
      await expect(dialog.getByRole("alert")).toContainText("may have incurred a charge");
      await expect(allow(dialog)).toHaveCount(0);
      await expect(button(dialog, "Preview again")).toHaveCount(0);
      await dialog.locator("[name=reason]").fill("By hand");
      await button(dialog, "Save").click();
      await expect(dialog).toHaveCount(0);
      expect(attempts).toBe(1);
    },
  );
}

test("requires fresh permission when a cached comparison expires", async ({ page, library }) => {
  const { history, preview } = sample(library);
  preview.renewal = true;
  preview.preview_id = "d".repeat(64);
  const dialog = await editor(page);
  await compare(dialog).click();
  await expect(dialog.getByRole("status")).toContainText("another charge");
  await expect(allow(dialog)).toHaveCount(0);
  expect(history).toEqual([["/relations/preview", request]]);
  await button(dialog, "Allow another comparison").click();
  await expect(button(dialog, "Use suggestion")).toBeVisible();
  expect(history.at(-1)).toEqual(["/relations/propose", { ...request, preview_id: preview.preview_id }]);
  await page.keyboard.press("Escape");
  expect(history).toHaveLength(2);
});

test("prevents repeating a stale save and restores the earlier draft", async ({ page, library }) => {
  const { preview } = sample(library);
  preview.proposal = suggestion;
  let saves = 0;
  library.handlers.set("/relations", (r) => {
    saves++;
    return r.fulfill({ status: 409, json: { code: "stale_preview" } });
  });
  const dialog = await editor(page);
  const reason = dialog.locator("[name=reason]");
  await reason.fill("Existing draft");
  await compare(dialog).click();
  await button(dialog, "Replace draft with suggestion").click();
  const save = button(dialog, "Confirm and save link");
  await save.click();
  await expect(dialog.getByRole("alert")).toContainText("out of date");
  await expect(save).toBeDisabled();
  await button(dialog, "Restore previous draft").click();
  await expect(reason).toHaveValue("Existing draft");
  await expect(dialog.getByRole("alert")).toHaveCount(0);
  await page.keyboard.press("Escape");
  expect(saves).toBe(1);
});

test("shows the selected subscription profile and credit warning without promising an output cap", async ({
  page,
  library,
}) => {
  const { history, preview, models } = sample(library);
  const plan = { kind: "plan", paid: false, profile: "Observer" };
  Object.assign(models.routes[0], plan);
  Object.assign(preview.route, plan);
  models.config.allow_plan = true;
  const dialog = await editor(page);
  await compare(dialog).click();
  await expect(allow(dialog)).toBeVisible();
  await expect(dialog).toContainText("Observer · Reader");
  await expect(dialog).toContainText("credits");
  await expect(dialog).not.toContainText("output tokens");
  await expect(dialog).not.toContainText("USD");
  await page.keyboard.press("Escape");
  expect(history).toEqual([["/relations/preview", request]]);
});

const initial = {
  id: "linked",
  ...pair,
  confirmed: true,
  revision: "1".repeat(64),
  kind: "related",
  reason: "Shared orbit",
  boundary: "",
};
const concurrent = {
  kind: "related",
  hidden: false,
  revision: "2".repeat(64),
  reason: "Other device",
  boundary: "Only at night",
};
const changed = (route, current) => route.fulfill({ status: 409, json: { code: "link_changed", current } });

test("keeps a manual draft and requires an explicit decision for each newer revision", async ({
  page,
  library,
}) => {
  sample(library);
  const saved = [];
  const newer = { ...concurrent, hidden: true, revision: "3".repeat(64), reason: "", boundary: "" };
  library.handlers.set("/relations", (route) => {
    saved.push(route.request().postDataJSON());
    if (saved.length === 1) return changed(route, concurrent);
    if (saved.length === 2) return changed(route, newer);
    return route.fulfill({ json: { id: initial.id } });
  });
  const dialog = await editor(page);
  const reason = dialog.locator("[name=reason]");
  await reason.fill("A draft");
  await button(dialog, "Save").click();
  const conflict = dialog.getByRole("alert");
  await expect(conflict).toContainText(concurrent.reason);
  await expect(conflict).toContainText(concurrent.boundary);
  await expect(conflict).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(reason).toHaveValue("A draft");
  await expect(button(dialog, "Save")).toHaveCount(0);
  await reason.fill("A revised draft");
  expect(saved).toHaveLength(1);
  await button(dialog, "Replace with my draft").click();
  await expect(conflict).toContainText("This link is hidden");
  await expect(conflict).not.toContainText(concurrent.reason);
  await expect(conflict).toBeFocused();
  expect(saved).toHaveLength(2);
  await button(dialog, "Restore and save my draft").click();
  await expect(dialog).toHaveCount(0);
  const original = { ...pair, kind: initial.kind, reason: "A draft", boundary: "" };
  expect(saved).toEqual([
    original,
    { ...original, reason: "A revised draft", expected_link: concurrent.revision },
    { ...original, reason: "A revised draft", expected_link: newer.revision },
  ]);
});

test("keeps valid proposal attribution for explicit restoration but rejects a stale proposal", async ({
  page,
  library,
}) => {
  const { preview } = sample(library);
  preview.proposal = suggestion;
  const saved = [];
  library.handlers.set("/relations", (route) => {
    saved.push(route.request().postDataJSON());
    if (saved.length === 1)
      return changed(route, { ...concurrent, kind: suggestion.kind, hidden: true, reason: "", boundary: "" });
    return route.fulfill({ status: 409, json: { code: "stale_preview" } });
  });
  const dialog = await editor(page);
  await dialog.locator("[name=reason]").fill("My original");
  await compare(dialog).click();
  await button(dialog, "Replace draft with suggestion").click();
  await button(dialog, "Confirm and save link").click();
  await expect(dialog.getByRole("alert")).toContainText("is hidden");
  const restore = button(dialog, "Restore and save my draft");
  await restore.click();
  await expect(dialog.getByRole("alert")).toContainText("out of date");
  await expect(restore).toHaveCount(0);
  expect(saved).toEqual([
    { ...request, ...suggestion, proposal_id: preview.preview_id },
    { ...request, ...suggestion, proposal_id: preview.preview_id, expected_link: concurrent.revision },
  ]);
  await button(dialog, "Restore previous draft").click();
  await expect(dialog.locator("[name=reason]")).toHaveValue("My original");
  await expect(dialog.getByRole("alert")).toHaveCount(0);
  await expect(button(dialog, "Save")).toBeEnabled();
});

test("refuses to overwrite an unverified current relation", async ({ page, library }) => {
  sample(library);
  library.handlers.set("/relations", (route) => changed(route, { ...concurrent, revision: "unknown" }));
  const dialog = await editor(page);
  await dialog.locator("[name=reason]").fill("Preserve this");
  await button(dialog, "Save").click();
  await expect(dialog.getByRole("alert")).toContainText("couldn’t be verified");
  await expect(button(dialog, "Replace with my draft")).toHaveCount(0);
  await button(dialog, "Discard draft").click();
  await expect(dialog).toHaveCount(0);
  expect(library.requests.filter((r) => r.key === "/relations")).toHaveLength(1);
});

test("refreshes a changed automatic link without applying a stale inference", async ({ page, library }) => {
  const link = { ...initial, confirmed: false };
  const wiki = library.data["/wiki"];
  wiki.relations = [link];
  const sent = [];
  library.handlers.set("/relations", (route) => {
    sent.push(route.request().postDataJSON());
    wiki.relations = [{ ...initial, ...concurrent }];
    return changed(route, concurrent);
  });
  await openPage(page, "/#knowledge");
  const row = page.locator(".linked");
  await button(row, "Confirm link").click();
  await expect(row.getByRole("alert")).toContainText("Other device");
  await expect(button(row, "Confirm link")).toHaveCount(0);
  await expect(button(row, "Replace with my draft")).toHaveCount(0);
  await button(row, "Refresh and review link").click();
  await expect(row.getByRole("alert")).toHaveCount(0);
  await expect(row).toContainText("Other device");
  expect(sent).toEqual([
    { ...pair, kind: link.kind, reason: link.reason, boundary: "", expected_link: link.revision },
  ]);
});

test("requires fresh confirmation before hiding a newer link", async ({ page, library }) => {
  const wiki = library.data["/wiki"];
  wiki.relations = [initial];
  const revisions = [];
  library.handlers.set("/relations/" + initial.id, (route) => {
    const req = route.request();
    revisions.push([req.method(), new URL(req.url()).searchParams.get("expected_link")]);
    if (revisions.length === 1) return changed(route, concurrent);
    wiki.relations = [];
    return route.fulfill({ json: { ok: true } });
  });
  await openPage(page, "/#knowledge");
  const row = page.locator(".linked");
  await button(row, "Unlink").click();
  const dialog = page.getByRole("dialog");
  await button(dialog, "Unlink").click();
  await expect(dialog.getByRole("alert")).toContainText(concurrent.reason);
  await expect(dialog).not.toContainText(initial.reason);
  await page.keyboard.press("Enter");
  expect(revisions).toEqual([["DELETE", initial.revision]]);
  await button(dialog, "Remove latest link").click();
  await expect(dialog).toHaveCount(0);
  await expect(row).toHaveCount(0);
  expect(revisions).toEqual([
    ["DELETE", initial.revision],
    ["DELETE", concurrent.revision],
  ]);
});

test("blocks a new link to an entry that needs review", async ({ page, library }) => {
  const { second, history } = sample(library);
  second.status = "review";
  const dialog = await editor(page);
  await expect(dialog.getByRole("alert")).toContainText("An entry has changed");
  await expect(compare(dialog)).toHaveCount(0);
  await dialog.locator("[name=reason]").fill("Not confirmed");
  await expect(button(dialog, "Save")).toBeDisabled();
  expect(history).toEqual([]);
});

test("never overrides a change to one of the two source entries", async ({ page, library }) => {
  sample(library);
  library.handlers.set("/relations", (route) =>
    route.fulfill({ status: 409, json: { code: "stale_version" } }),
  );
  const dialog = await editor(page);
  await dialog.locator("[name=reason]").fill("Draft");
  await button(dialog, "Save").click();
  await expect(dialog.getByRole("alert")).toContainText("An entry has changed");
  await expect(button(dialog, "Save")).toBeDisabled();
  await expect(button(dialog, "Replace with my draft")).toHaveCount(0);
  await expect(compare(dialog)).toHaveCount(0);
  await expect(dialog.locator("[name=reason]")).toHaveValue("Draft");
});

test.describe("conflicts in a narrow Chinese editor", () => {
  test.use({
    viewport: { width: 320, height: 720 },
    hasTouch: true,
    colorScheme: "dark",
    locale: "zh-CN",
    reducedMotion: "reduce",
  });
  test("lets the owner discard the draft without overwriting the other device", async ({ page, library }) => {
    sample(library);
    library.handlers.set("/relations", (route) =>
      changed(route, { ...concurrent, reason: "来自另一台设备的说明", boundary: "<a href='#'>".repeat(16) }),
    );
    const dialog = await editor(page);
    await dialog.locator("[name=reason]").fill("我的草稿");
    await button(dialog, "保存").click();
    await expect(dialog.getByRole("alert")).toContainText("来自另一台设备的说明");
    await expect(dialog.getByRole("alert").locator("a")).toHaveCount(0);
    await expect(button(dialog, "确认用草稿覆盖")).toBeEnabled();
    expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    const axe = await new AxeBuilder({ page })
      .include("dialog")
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
      .analyze();
    expect(axe.violations.map((item) => item.id)).toEqual([]);
    await button(dialog, "放弃草稿").click();
    await expect(dialog).toHaveCount(0);
    expect(library.requests.filter((r) => r.key === "/relations")).toHaveLength(1);
  });
});
