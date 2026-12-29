import { defineConfig, devices } from "@playwright/test";

// The Phase 5 gate in a real browser (DS-96): axe on every page in both themes and at phone width,
// and keyboard use. The App API is faked per test (e2e/fake-api.ts), so no stack is needed and
// nothing leaves the machine. Run with ./e2e.sh (the pinned Playwright image).
export default defineConfig({
  testDir: "e2e",
  fullyParallel: true,
  forbidOnly: true,
  retries: 0,
  reporter: [["list"]],
  use: { baseURL: "http://127.0.0.1:4174", ...devices["Desktop Chrome"] },
  webServer: {
    command: "npx vite --port 4174 --strictPort --host 127.0.0.1",
    url: "http://127.0.0.1:4174/app/",
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
