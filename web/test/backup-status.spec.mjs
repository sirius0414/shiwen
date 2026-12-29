import { expect } from "@playwright/test";
import { AxeBuilder } from "@axe-core/playwright";
import { checkPage, openPage, settle, test } from "./fixture.mjs";

const issues = {
  backup_io: ["可用空间", "free space"],
  backup_cleanup: ["新备份已保存", "new backup was saved"],
  backup_data: ["数据完整可用", "verify the backup data"],
  backup_counts: ["记录数量", "Record counts"],
  backup_keyring: ["凭据库", "credential store"],
  backup_format: ["格式", "format"],
  backup_exists: ["文件已存在", "file already exists"],
  backup_transaction: ["独立访问", "separate connection"],
  backup_invalid: ["文件已损坏", "file may be damaged"],
  backup_relations: ["引用不完整", "incomplete references"],
  backup_too_large: ["大小限制", "size limit"],
  backup_passphrase: ["不符合要求", "meet the requirements"],
  backup_demo: ["样例库", "sample library"],
};

async function openBackup(page, library) {
  const backup = Object.assign(library.data["/settings"].backup, {
    configured: true,
    enabled: true,
    interval_days: 1,
    keep: 4,
    status: "error",
    last_at: 1749456000,
    last_attempt: 1749542400,
    error: "backup_io",
  });
  await openPage(page, "/#settings");
  const picker = page.locator(".section-picker select");
  if (await picker.isVisible()) await picker.selectOption("manage");
  else await page.locator(".settings nav button").nth(5).press("Enter");
  await settle(page);
  const section = page.locator(".backup-help").locator("..");
  return { backup, section, warning: section.getByRole("alert") };
}
for (const locale of ["zh-CN", "en"]) {
  const zh = locale === "zh-CN";
  test.describe(locale + " backup status", () => {
    test.use({
      locale,
      viewport: zh ? { width: 320, height: 700 } : { width: 1440, height: 900 },
      colorScheme: zh ? "dark" : "light",
      reducedMotion: "reduce",
    });
    test("shows specific recovery steps without disclosing internal diagnostics", async ({
      page,
      library,
    }) => {
      const { backup, section, warning } = await openBackup(page, library);
      const refresh = page.locator(".head-tools").getByRole("button", { name: zh ? "刷新" : "Refresh" });
      await expect(warning).toContainText(
        zh ? "备份文件及所在目录的读写权限" : "permissions for the backup file and its folder",
      );
      await expect(section.locator(".chip.warn")).toHaveText(zh ? "出错" : "Error");
      await expect(section).toContainText(zh ? "上次成功备份" : "Last successful backup");
      const audit = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
        .analyze();
      expect(audit.violations.map(({ id }) => id)).toEqual([]);
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth - innerWidth),
      ).toBeLessThanOrEqual(1);
      async function showIssue(code) {
        await expect(refresh).toBeEnabled();
        backup.error = code;
        await Promise.all([page.waitForResponse("**/api/settings"), refresh.press("Enter")]);
        await settle(page);
      }
      for (const [code, words] of Object.entries(issues)) {
        await showIssue(code);
        await expect(warning).toContainText(words[zh ? 0 : 1]);
        await expect(section).not.toContainText(code);
        if (code === "backup_cleanup")
          await expect(section).toContainText(zh ? "清理未完成" : "Cleanup incomplete");
      }
      for (const code of ["unrecognized diagnostic", "constructor", "__proto__", "cancel", null]) {
        await showIssue(code);
        await expect(warning).toContainText(zh ? "无法确定上次备份的结果" : "last backup outcome is unclear");
        if (code) await expect(warning).not.toContainText(code);
      }
      expect(library.requests.filter(({ key }) => key === "/backup")).toEqual([]);
    });
    test("retains the last issue across pause and resume until a successful run", async ({
      page,
      library,
    }) => {
      const { backup, section, warning } = await openBackup(page, library);
      const changes = [];
      library.handlers.set("/backup", (route) => {
        const body = route.request().postDataJSON();
        changes.push(body);
        Object.assign(backup, { enabled: body.enabled, status: body.enabled ? "running" : "paused" });
        return route.fulfill({ json: backup });
      });
      const toggle = section.getByRole("checkbox");
      for (const status of zh ? ["已暂停", "处理中"] : ["Paused", "Running"]) {
        await toggle.press("Space");
        await expect(section).toContainText(status);
        await expect(warning).toContainText(issues.backup_io[zh ? 0 : 1]);
      }
      expect(changes).toEqual([{ enabled: false }, { enabled: true }]);
      Object.assign(backup, { status: "ok", error: null });
      await page
        .locator(".head-tools")
        .getByRole("button", { name: zh ? "刷新" : "Refresh" })
        .press("Enter");
      await expect(warning).toHaveCount(0);
      await expect(section.locator(".chip.warn")).toHaveCount(0);
      await checkPage(page);
    });
  });
}
