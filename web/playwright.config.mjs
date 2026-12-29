import { defineConfig } from "@playwright/test";
import { tmpdir } from "node:os";
import { join } from "node:path";

export default defineConfig({
  testDir: "test",
  testMatch: "**/*.spec.mjs",
  outputDir: join(tmpdir(), "shiwen-ui-" + process.pid),
  timeout: 45000,
  expect: { timeout: 6000 },
  fullyParallel: true,
  workers: 3,
  reporter: "list",
  use: {
    baseURL: "https://shiwen.invalid",
    viewport: { width: 1440, height: 900 },
    locale: "en",
    serviceWorkers: "block",
    screenshot: "off",
    trace: "off",
    video: "off",
  },
  projects: [
    {
      name: "chromium",
      use: {
        browserName: "chromium",
        launchOptions: process.env.SHIWEN_BROWSER_PATH
          ? { executablePath: process.env.SHIWEN_BROWSER_PATH }
          : {},
      },
    },
    { name: "webkit", use: { browserName: "webkit" } },
    { name: "firefox", use: { browserName: "firefox" } },
  ],
});
