import { expect } from "@playwright/test";
import { checkPage, openPage, test } from "./fixture.mjs";

function pair(library, decision) {
  const entry = library.data["/knowledge/k1"];
  const second = {
    ...entry,
    id: "k2",
    version_id: "v2",
    question: "What if the orbit changes?",
    conditions: "Different period",
    versions: [{ ...entry.versions[0], id: "v2", conditions: "Different period" }],
  };
  library.data["/knowledge/k2"] = second;
  return {
    id: "pair",
    current_id: "q2",
    previous_id: "q1",
    sent_at: 1749456000,
    previous_at: 1749455900,
    question: second.question,
    previous_question: entry.question,
    source: "chat",
    previous_source: "chat",
    previous_knowledge_id: entry.id,
    previous_version_id: entry.version_id,
    current_knowledge_id: "k2",
    current_version_id: "v2",
    practice_id: entry.id,
    practice_version_id: "active-v3",
    relation: "same",
    reason: "related",
    decision,
  };
}

test("proposes one next action per reason without automatically grading or showing an answer", async ({
  page,
  library,
}) => {
  const reasons = [
    "forgot",
    "not_understood",
    "application",
    "obsolete",
    "scenario",
    "confirm",
    "procedure",
    "prerequisite",
  ];
  library.data["/today"].matches = [...reasons, null].map((value, i) => ({
    ...pair(library, value),
    id: "pair" + i,
  }));
  await openPage(page);
  const suggestions = page.locator(".again .repeat-help");
  await expect(suggestions).toHaveCount(reasons.length);
  await expect(page.locator(".again")).not.toContainText(library.data["/knowledge/k1"].answer);
  const dialog = page.getByRole("dialog");
  const names = [
    "Try a quick recall",
    "Work through the reasoning",
    "Try an application question",
    "Check version changes",
    "Compare conditions",
    "Check the earlier evidence",
    "Make a quick reference",
    "Look for a prerequisite",
  ];
  for (let i = 0; i < reasons.length; i++) {
    await suggestions.nth(i).getByRole("button", { name: names[i], exact: true }).click();
    await expect(dialog).toBeVisible();
    switch (reasons[i]) {
      case "forgot":
        await expect(dialog.getByRole("combobox")).toHaveValue("recall");
        break;
      case "application":
        await expect(dialog.getByRole("combobox")).toHaveValue("apply");
        break;
      case "procedure":
        await expect(dialog.locator("textarea")).toContainText("Checks and expected results");
        break;
      case "prerequisite":
        await expect(dialog).toContainText("No confirmed prerequisite");
        break;
      case "confirm":
        await expect(dialog).toContainText(library.data["/knowledge/k1"].answer);
        break;
      case "not_understood":
        await expect(dialog.locator(".check-steps li")).toHaveCount(3);
        break;
      default:
        await expect(dialog).toContainText("Different period");
    }
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
  }
  expect(library.requests.some((r) => r.key.startsWith("/review/") || r.method === "PATCH")).toBeFalsy();
  await checkPage(page);
});

test("pins the active practice version on opening even when newer evidence arrives", async ({
  page,
  library,
}) => {
  const match = pair(library, "forgot");
  library.data["/today"].matches = [match];
  const posts = [];
  library.handlers.set("/review/practice", (route) => {
    posts.push(route.request().postDataJSON());
    return route.fulfill({
      status: 409,
      json: { code: posts.length === 1 ? "stale_version" : "review_unavailable" },
    });
  });
  await openPage(page);
  await page.getByRole("button", { name: "Try a quick recall" }).click();
  const modal = page.getByRole("dialog");
  await expect(modal.getByRole("combobox")).toHaveValue("recall");
  match.practice_version_id = "active-v4";
  const refreshed = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/today");
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await refreshed;
  await modal.locator("button.primary").click();
  await expect(modal.getByRole("alert")).toContainText("changed");
  expect(posts).toEqual([{ knowledge_id: "k1", version_id: "active-v3", kind: "recall" }]);
  await expect(modal.getByRole("combobox")).toBeDisabled();
  await modal.getByRole("button", { name: "Close and refresh" }).click();
  await expect(modal).toHaveCount(0);
  await page.getByRole("button", { name: "Try a quick recall" }).click();
  await modal.locator("button.primary").click();
  await expect(modal.getByRole("alert")).toContainText("Practice unavailable");
  await expect(modal.getByRole("button", { name: "Close and refresh" })).toBeVisible();
  await modal.press("Escape");
  await expect(modal).toHaveCount(0);
  expect(posts.at(-1).version_id).toBe("active-v4");
  expect(posts).toHaveLength(2);
});

test("requires user approval to save a reference note and preserves earlier notes", async ({
  page,
  library,
}) => {
  const item = library.data["/knowledge/k1"];
  item.note = "Earlier note";
  const data = library.data["/today"];
  data.matches = [pair(library, "procedure")];
  let change;
  library.handlers.set("/knowledge/k1", (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: item });
    change = route.request().postDataJSON();
    return route.fulfill({ json: { ...item, ...change } });
  });
  await openPage(page);
  await page.locator(".again .repeat-help>button").click();
  const dialog = page.getByRole("dialog");
  const note = dialog.locator("textarea");
  await expect(note).toHaveValue(/^Earlier note/);
  const initial = await note.inputValue();
  expect(change).toBeUndefined();
  await note.fill(initial + "Check your local time.");
  await dialog.getByRole("button", { name: "Save note for reference only" }).click();
  await expect(dialog).toHaveCount(0);
  expect(change).toEqual({
    version_id: "v1",
    preference: "reference",
    note: initial + "Check your local time.",
  });
});

test("shows impact before separation and confirms an independent undo", async ({ page, library }) => {
  const data = library.data["/questions/q1"];
  const match = pair(library, "wrong");
  data.matches = [match];
  const info = {
    part_id: "part1",
    knowledge_id: "k1",
    question: "Earlier observation",
    answer: "Near the horizon",
    scope: "Evening",
    detached_question: "Different observer",
    detached_answer: "Before sunrise",
    detached: "current",
    remaining: 2,
    grades: 1,
    pending: 3,
    token: "preview",
  };
  const preview = { choices: [info], applied: [] };
  const submitted = [];
  library.data["/matches/pair/separation/preview"] = preview;
  library.handlers.set("/matches/pair/separation", (route) => {
    submitted.push(route.request().postDataJSON());
    match.separated = true;
    preview.choices = [];
    preview.applied = [
      { id: "edit1", scope: "Morning", knowledge_id: "k2", original_id: "k1", can_undo: true },
    ];
    return route.fulfill({ json: preview.applied[0] });
  });
  library.handlers.set("/separations/edit1/undo", (route) => {
    submitted.push(route.request().postDataJSON());
    match.separated = false;
    preview.choices = [info];
    preview.applied = [];
    return route.fulfill({ json: { knowledge_id: "k1" } });
  });
  await openPage(page, "/#questions");
  await page.locator(".article .question-link").first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Preview splitting this entry" }).click();
  await expect(dialog).toContainText("Different observer");
  await expect(dialog).toContainText("Past grades and pending questions stay");
  await expect(dialog.locator(".counts dd")).toHaveText(["2", "1", "3"]);
  expect(submitted).toHaveLength(0);
  await dialog.locator("input[name=scope]").fill("Morning");
  await dialog.getByRole("button", { name: "Create a separate entry" }).click();
  await expect(dialog).toContainText("Morning");
  expect(submitted).toEqual([{ part_id: "part1", scope: "Morning", token: "preview" }]);
  await dialog.getByRole("button", { name: "Undo split" }).click();
  expect(submitted).toHaveLength(1);
  await dialog.getByRole("button", { name: "Confirm return to original entry" }).click();
  await expect(dialog).toContainText("Different observer");
  expect(submitted).toHaveLength(2);
  expect(match.decision).toBe("wrong");
  await checkPage(page);
});
test("expires a split preview after another device changes the entry and hides unavailable records", async ({
  page,
  library,
}) => {
  const match = pair(library, "scenario");
  library.data["/questions/q1"].matches = [match];
  const preview = {
    choices: [
      {
        part_id: "part1",
        knowledge_id: "k1",
        question: "Earlier observation",
        answer: "Near the horizon",
        scope: "Evening",
        detached_question: "Another observer",
        detached_answer: "Before sunrise",
        detached: "current",
        remaining: 2,
        grades: 1,
        pending: 3,
        token: "old",
      },
    ],
    applied: [],
  };
  library.data["/matches/pair/separation/preview"] = preview;
  library.handlers.set("/matches/pair/separation", (route) => {
    preview.choices = [];
    preview.applied = [
      { id: "edit1", scope: "Morning", knowledge_id: "k2", original_id: null, can_undo: false },
    ];
    return route.fulfill({ status: 409, json: { code: "stale_preview" } });
  });
  await openPage(page, "/#questions");
  await page.locator(".article .question-link").first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Preview splitting this entry" }).click();
  await dialog.locator("input[name=scope]").fill("Morning");
  const submit = dialog.getByRole("button", { name: "Create a separate entry" });
  await submit.click();
  await expect(dialog.getByRole("alert")).toContainText("preview expired");
  await expect(submit).toBeDisabled();
  await dialog.getByRole("button", { name: "Retry" }).click();
  await expect(dialog).toContainText("original entry is unavailable");
  await expect(dialog.getByRole("button", { name: "Open original entry" })).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "Undo split" })).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "Check the separate entry" })).toBeVisible();
  expect(library.requests.filter((r) => r.key.endsWith("/separation"))).toHaveLength(1);
  await checkPage(page);
});
test("uses explicit intent while withholding stale prerequisite links", async ({ page, library }) => {
  const entry = library.data["/knowledge/k1"];
  entry.relations = [
    {
      id: "edge",
      kind: "prerequisite",
      from_id: "k1",
      to_id: "k2",
      from_version_id: "v1",
      to_version_id: "v2",
      revision: "a".repeat(64),
      to_question: "Old prerequisite",
      confirmed: true,
      cycle: false,
      reason: "Previous link",
      review: { origin: "owner", from_version_id: "old", to_version_id: "v2", needs_review: true },
    },
  ];
  library.data["/today"].matches = [{ ...pair(library, "prerequisite"), reason: "needs_review" }];
  await openPage(page);
  await page.getByRole("button", { name: "Look for a prerequisite" }).click();
  const sheet = page.getByRole("dialog");
  await expect(sheet).toContainText("No confirmed prerequisite");
  await expect(sheet).not.toContainText("Old prerequisite");
  await checkPage(page);
});
