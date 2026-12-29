import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { fakeApi, useTheme } from "./fake-api";

// The Phase 5 gate (DS-96), in a real browser so colour contrast is measured.

const PAGES = [
  { name: "landing", path: "/app/", signedIn: false, ready: "Know what you" },
  { name: "Ask", path: "/app/", signedIn: true, ready: "Ask about a" },
  { name: "Runs", path: "/app/runs", signedIn: true, ready: "Your" },
  { name: "run", path: "/app/runs/r1", signedIn: true, ready: "Guardrails" },
  { name: "model settings", path: "/app/settings", signedIn: true, ready: "Model" },
  { name: "Connect", path: "/app/connect", signedIn: true, ready: "Use DepScout from your" },
];
const WIDTHS = [
  { name: "desktop", width: 1280, height: 900 },
  { name: "phone", width: 390, height: 844 },
];

for (const theme of ["dark", "light"] as const) {
  for (const size of WIDTHS) {
    for (const p of PAGES) {
      test(`axe: ${p.name}, ${theme}, ${size.name}`, async ({ page }) => {
        await page.setViewportSize({ width: size.width, height: size.height });
        await page.emulateMedia({ reducedMotion: "reduce" }); // nothing mid-animation
        await useTheme(page, theme);
        await fakeApi(page, { signedIn: p.signedIn });
        await page.goto(p.path);
        await expect(page.getByText(p.ready).first()).toBeVisible();
        const results = await new AxeBuilder({ page })
          .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
          .analyze();
        const serious = results.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
        const summary = serious.map((v) => `${v.id}: ${v.help} (${v.nodes.map((n) => n.target.join(" ")).slice(0, 3).join("; ")})`);
        expect(summary, summary.join("\n")).toEqual([]);
        // Nothing wider than the screen at phone width.
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
        expect(overflow).toBeLessThanOrEqual(0);
      });
    }
  }
}

test("keyboard: the landing page's Sign in is reached by Tab and shows its focus", async ({ page }) => {
  await fakeApi(page, { signedIn: false });
  await page.goto("/app/");
  await expect(page.getByText("Know what you").first()).toBeVisible();
  let found = false;
  for (let i = 0; i < 15 && !found; i++) {
    await page.keyboard.press("Tab");
    found = await page.evaluate(() => document.activeElement?.textContent?.trim() === "Sign in");
  }
  expect(found).toBe(true);
  const outline = await page.evaluate(() => getComputedStyle(document.activeElement!).outlineStyle);
  expect(outline).not.toBe("none");
});

test("keyboard: asking about a package needs no mouse", async ({ page }) => {
  await fakeApi(page);
  await page.goto("/app/");
  await page.getByLabel("PyPI package").focus();
  await page.keyboard.type("requests");
  await page.keyboard.press("Enter"); // submits the form
  await expect(page).toHaveURL(/\/app\/runs\/r4$/);
});

test("keyboard: a team admin finds a member's run by searching", async ({ page }) => {
  await fakeApi(page);
  await page.goto("/app/runs");
  await page.getByRole("button", { name: "Team" }).focus();
  await page.keyboard.press("Enter");
  await page.getByLabel("Member").focus();
  await page.keyboard.type("dev-user");
  await page.getByLabel("Package").focus();
  await page.keyboard.type("urllib3");
  await expect(page).toHaveURL(/member=dev-user/);
  await expect(page.getByRole("link", { name: /urllib3/ }).first()).toBeVisible();
  await expect(page.getByRole("link", { name: /requests/ })).toHaveCount(0);
});
