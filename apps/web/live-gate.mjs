// The Phase 5 gate's two journeys on a running stack (DS-96), signing in for real through Keycloak:
//   1. a first-time user goes from the landing page to a report without reading docs (dev-user);
//   2. a team admin finds that member's run by searching (dev-admin).
// Passwords come from the environment (./live-gate.sh reads them from deploy/compose/.env) and are
// never printed. Screenshots go to the folder given as the first argument. Not part of CI: it needs
// the stack, the local model, and the internet (PyPI, OSV).
import { chromium } from "@playwright/test";

const BASE = process.env.DEPSCOUT_URL ?? "https://localhost/app/";
const OUT = process.argv[2] ?? "/shots";
const RUN_TIMEOUT = 8 * 60_000;

async function signIn(page, user, password) {
  await page.locator("#username").fill(user);
  await page.locator("#password").fill(password);
  await page.keyboard.press("Enter");
}

const browser = await chromium.launch();
const context = (await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 1280, height: 900 } }));
const step = (msg) => console.log(`${new Date().toISOString().slice(11, 19)} ${msg}`);

// 1. A first-time user: the landing page, Sign in, an example, Assess, the report.
// DEPSCOUT_RUN_URL skips it and searches for that run instead (a run already made).
let runUrl = process.env.DEPSCOUT_RUN_URL;
if (!runUrl) {
const user = await context.newPage();
await user.goto(BASE);
await user.getByRole("heading", { level: 1 }).waitFor();
step("landing page shown");
await user.screenshot({ path: `${OUT}/1-landing.png` });
await user.getByRole("link", { name: "Sign in" }).first().click();
await signIn(user, "dev-user", process.env.DEPSCOUT_DEV_USER_PASSWORD);
await user.getByLabel("PyPI package").waitFor();
step("signed in as dev-user; the Ask page");
await user.getByRole("button", { name: /requests/ }).click(); // "Try one": an example fills the form
await user.screenshot({ path: `${OUT}/2-ask.png` });
const started = Date.now();
await user.getByRole("button", { name: /Assess/ }).click();
await user.waitForURL(/\/runs\/[0-9a-f-]+$/);
runUrl = user.url();
step(`submitted; following ${runUrl.split("/").pop()}`);
await user.locator("section[aria-labelledby=report]").getByText("Outcome", { exact: true }).waitFor({ timeout: RUN_TIMEOUT });
step(`report shown after ${Math.round((Date.now() - started) / 1000)} s: ${await user.locator("section[aria-labelledby=report] p").nth(1).textContent()}`);
await user.screenshot({ path: `${OUT}/3-report.png`, fullPage: true });
}

// 2. A team admin finds that run: Runs, Team, member and package search.
const adminContext = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 1280, height: 900 } });
const admin = await adminContext.newPage();
await admin.goto(BASE);
await admin.getByRole("link", { name: "Sign in" }).first().click();
await signIn(admin, "dev-admin", process.env.DEPSCOUT_DEV_ADMIN_PASSWORD);
await admin.getByRole("link", { name: "Runs" }).click();
await admin.getByRole("button", { name: "Team" }).click();
await admin.getByLabel("Member").fill("dev-user");
await admin.getByLabel("Package").fill("requests");
await admin.waitForURL(/member=dev-user.*package=requests|package=requests.*member=dev-user/);
const found = admin
  .locator(`a[href$="${new URL(runUrl).pathname.replace(/^\/app/, "")}"]`)
  .filter({ visible: true }) // the table, not the phone layout's hidden cards
  .first();
await found.waitFor({ timeout: 15_000 });
step(`dev-admin found dev-user's run by searching (${admin.url().split("?")[1]})`);
await admin.screenshot({ path: `${OUT}/4-admin-search.png`, fullPage: true });
await found.click();
await admin.locator("section[aria-labelledby=report]").getByText("Outcome", { exact: true }).waitFor();
step("dev-admin opened it: the same report");
await admin.screenshot({ path: `${OUT}/5-admin-report.png`, fullPage: true });

await browser.close();
console.log("PASS: landing → report as a first-time user; a team admin found the run by searching");
