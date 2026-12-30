import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, test } from "./fixture.mjs";

async function start(page, library, width = 390) {
  await page.setViewportSize({ width, height: 844 });
  await page.emulateMedia({ colorScheme: width < 800 ? "dark" : "light", reducedMotion: "reduce" });
  await openPage(page, "/#settings");
  if (width < 970) await page.locator(".section-picker select").selectOption("models");
  else await page.locator(".settings nav button").nth(3).click();
  const builder = page.locator(".catalog-builder");
  await expect(builder.locator(":scope > summary")).not.toBeVisible();
  await expect(page.locator("input[name=daily_calls]")).not.toBeVisible();
  await page.locator(".model-advanced > summary").press("Enter");
  await expect(page.locator("input[name=daily_calls]")).toBeVisible();
  const summary = builder.locator(":scope > summary");
  const add = builder.getByRole("button", { name: /添加模型|Add a model/ });
  await expect(add).not.toBeVisible();
  await summary.press("Enter");
  await expect(add).toBeVisible();
  const dialog = page.getByRole("dialog");
  const field = (name) => dialog.locator("[name=" + name + "]");
  const submit = () => dialog.locator("button.primary").press("Enter");
  const fill = async (values) => {
    for (const [name, value] of Object.entries(values)) {
      if (await field(name).evaluate((el) => el.tagName === "SELECT")) await field(name).selectOption(value);
      else await field(name).fill(value);
    }
  };
  const invalid = async (name, value, match) => {
    await field(name).fill(value);
    await submit();
    await expect(dialog.getByRole("alert")).toContainText(match);
    await expect(field(name)).toHaveAttribute("aria-invalid", "true");
    await expect(field(name)).toBeFocused();
  };
  const preview = async () => {
    const raw = builder.locator("pre");
    if (!(await raw.isVisible())) await builder.locator("details > summary").last().press("Enter");
    return JSON.parse(await raw.innerText()).routes;
  };
  const written = () =>
    library.requests.filter(
      ({ method }) => method === "DELETE" || method === "PATCH" || method === "PUT" || method === "POST",
    );
  const baseline = written();
  return {
    builder,
    summary,
    add,
    dialog,
    field,
    submit,
    fill,
    invalid,
    preview,
    noWrites: () => expect(written()).toEqual(baseline),
  };
}

async function verify(page) {
  await checkPage(page);
  const result = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(result.violations.map(({ id }) => id)).toEqual([]);
}

test("builds an editable catalog without touching server settings or retaining drafts", async ({
  page,
  library,
}) => {
  const { builder, summary, add, dialog, submit, fill, preview, noWrites } = await start(page, library);
  await add.press("Enter");
  await fill({ id: "notes", model: "example-notes", purpose: "both", input: "0.000001", output: "9.999999" });
  await dialog.locator(".lang").click();
  await expect(dialog).toContainText("每百万 token 的价格");
  await expect(dialog.locator('input[name="input"]')).toHaveValue("0.000001");
  await verify(page);
  await submit();
  await expect(builder).toContainText("草稿 · 1 / 64 条");
  expect(await preview()).toEqual([
    expect.objectContaining({
      id: "notes",
      kind: "api",
      model: "example-notes",
      operations: ["generate", "verify"],
      input_micros: 1,
      output_micros: 9999999,
    }),
  ]);
  const edit = builder.getByRole("button", { name: "编辑模型 · notes" });
  await edit.press("Enter");
  await fill({ model: "example-candidate" });
  await page.keyboard.press("Escape");
  expect((await preview())[0].model).toEqual("example-notes");
  await edit.press("Enter");
  await fill({ model: "example-updated", output: "10000.000000" });
  await submit();
  await summary.press("Enter");
  await summary.press("Enter");
  const updated = await preview();
  expect(updated[0]).toMatchObject({ model: "example-updated", output_micros: 10000000000 });
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    builder.getByRole("button", { name: "下载 models.local.json" }).press("Enter"),
  ]);
  expect(download.suggestedFilename()).toBe("models.local.json");
  const stream = await download.createReadStream();
  const chunks = [];
  for await (const chunk of stream) chunks.push(chunk);
  expect(JSON.parse(Buffer.concat(chunks).toString())).toEqual({ routes: updated });
  await download.delete();
  await verify(page);
  noWrites();
  await page.locator(".section-picker select").selectOption("appearance");
  await page.locator(".section-picker select").selectOption("models");
  await page.locator(".model-advanced > summary").press("Enter");
  await summary.press("Enter");
  await expect(builder).not.toContainText("example-updated");
  await expect(builder.locator("pre")).toHaveCount(0);
  expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))).not.toContain(
    "example-updated",
  );
  noWrites();
});

test("rejects duplicate IDs and removes only the selected draft route", async ({ page, library }) => {
  const { builder, add, dialog, submit, fill, invalid, preview, noWrites } = await start(page, library, 1440);
  await add.press("Enter");
  await fill({ kind: "plan", id: "notes", profile: "", model: "example-plan" });
  await expect(
    dialog.locator("input[name=input],input[name=output],input[name=max_output_tokens],option[value=embed]"),
  ).toHaveCount(0);
  await invalid("profile", "bad id", "Start with a letter");
  await fill({ profile: "" });
  await submit();
  await add.press("Enter");
  await fill({ kind: "local", model_dir: "models/mini" });
  await invalid("id", "notes", "already in the draft");
  await fill({ id: "index" });
  await submit();
  const [plan, vector] = await preview();
  expect(plan).toMatchObject({ profile: "default", operations: ["generate"] });
  expect(plan).not.toHaveProperty("input_micros");
  expect(vector).toMatchObject({ kind: "local", auth: "none", dimensions: 384, operations: ["embed"] });
  await builder.getByRole("button", { name: "Remove from draft · notes" }).press("Enter");
  await dialog.locator(".danger").press("Enter");
  await expect(add).toBeFocused();
  expect(await preview()).toEqual([vector]);
  await expect(builder).not.toContainText("login notes");
  noWrites();
});

test("blocks unsafe URLs, credential-like material and invalid rates before download", async ({
  page,
  library,
}) => {
  const { builder, add, dialog, field, submit, fill, invalid, preview, noWrites } = await start(
    page,
    library,
  );
  await add.press("Enter");
  await fill({ kind: "compatible", model: "example-model", input: "0", output: "0" });
  await invalid("id", "-wrong", "1–64");
  await invalid("id", "x".repeat(65), "1–64");
  await invalid("id", ["sk", "example"].join("-"), "credential");
  await fill({ id: "primary" });
  await invalid("model", "https://gateway.invalid", "model ID");
  await fill({ model: "example-model" });
  const url = "https://gateway.invalid/v1";
  for (const value of [
    "http://gateway.invalid/v1",
    url + "/",
    url + "?a=b",
    url + "#part",
    url + "/../a",
    "https://label@gateway.invalid/v1",
    "https://gateway.invalid:0/v1",
    url + "%2Ftest",
  ])
    await invalid("base_url", value, "base URL");
  await fill({ base_url: url, auth: "none" });
  for (const value of ["0.0000001", "1e3", "10000.000001", "-1", "2,45"])
    await invalid("input", value, "six decimal places");
  await fill({ input: ".25" });
  const advanced = dialog.locator("details summary");
  await advanced.press("Enter");
  await fill({ max_input_bytes: "255" });
  await advanced.press("Enter");
  await submit();
  await expect(field("max_input_bytes")).toBeFocused();
  await fill({ max_input_bytes: "1000000" });
  await invalid("max_output_tokens", "65537", "65,536");
  await fill({ max_output_tokens: "32", format: "json_object" });
  await verify(page);
  await submit();
  expect((await preview())[0]).toMatchObject({
    auth: "none",
    base_url: url,
    input_micros: 250000,
    output_micros: 0,
    max_input_bytes: 1000000,
    max_output_tokens: 32,
    format: "json_object",
  });
  await expect(builder).not.toContainText("set-key primary");
  noWrites();
});

test("isolates offline directories from network and parent paths", async ({ page, library }) => {
  const { builder, add, dialog, submit, fill, invalid, preview, noWrites } = await start(page, library, 320);
  await add.press("Enter");
  await fill({ kind: "local", id: "mini" });
  await expect(dialog).toContainText("384 dimensions");
  await expect(
    dialog.locator("input[name=base_url],input[name=profile],input[name=input],input[name=dimensions]"),
  ).toHaveCount(0);
  for (const value of [
    "../escape",
    "m/../path",
    "m\\..\\path",
    "https://gateway.invalid",
    "//example/share",
    "m/./path",
    "m//path",
    "m/.",
    "m/NUL",
    "m#part",
  ])
    await invalid("model_dir", value, "relative folder");
  await fill({ model_dir: "models\\向量" });
  await verify(page);
  await submit();
  const [local] = await preview();
  expect(local.model_dir).toBe("models/向量");
  expect(local).not.toHaveProperty("input_micros");
  expect(local).not.toHaveProperty("base_url");
  await expect(builder).not.toContainText("set-key");
  await verify(page);
  noWrites();
});

test("resets stale gateway fields and validates dedicated API embeddings", async ({ page, library }) => {
  const { builder, add, dialog, field, submit, fill, invalid, preview, noWrites } = await start(
    page,
    library,
    820,
  );
  await add.press("Enter");
  await fill({
    kind: "compatible",
    id: "encoder",
    base_url: "https://gateway.invalid/v1",
    model: "example",
    input: "3",
    output: "1",
  });
  await fill({ kind: "api", purpose: "embed" });
  await expect(field("input")).toHaveValue("");
  await expect(field("output")).toHaveValue("");
  await expect(field("model")).toHaveValue("");
  await expect(field("id")).toHaveValue("encoder");
  await expect(
    dialog.locator("input[name=max_output_tokens],select[name=format],input[name=base_url]"),
  ).toHaveCount(0);
  await fill({ model: "example-embed", input: "0", output: "0" });
  await invalid("dimensions", "8193", "8,192");
  await fill({ dimensions: "8192" });
  await invalid("input", "0", "greater than 0");
  await fill({ input: "2.45" });
  await submit();
  const [route] = await preview();
  expect(route).toMatchObject({
    operations: ["embed"],
    dimensions: 8192,
    input_micros: 2450000,
    output_micros: 0,
  });
  expect(route).not.toHaveProperty("base_url");
  await expect(builder).toContainText("set-key encoder");
  noWrites();
});
