// Playwright checks of the built static replay (REL-75): `npm run build:replay`, then `npm run e2e:replay`. The
// server is the local static server with the generated _headers applied (scripts/serve-replay.mjs).
import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./tests/replay",
  testMatch: "**/*.spec.ts",
  workers: 1,
  reporter: "list",
  use: { baseURL: "http://127.0.0.1:4173", trace: "retain-on-failure" },
  webServer: {
    command: "node scripts/serve-replay.mjs",
    url: "http://127.0.0.1:4173/",
    reuseExistingServer: true,
    timeout: 30_000,
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
