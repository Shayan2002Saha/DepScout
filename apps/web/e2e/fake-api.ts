import type { Page } from "@playwright/test";

// The App API's answers for the gate (DS-96): a signed-in team admin with runs, a finished run with
// a report and guard decisions, model settings. Shapes follow apps/web/src/api.ts.

const T = "2026-12-29T10:00:00Z";

export const ADMIN = {
  user: { name: "dev-admin", roles: ["admin"], teams: ["dev"], admin_of: ["dev"] },
  csrf_token: "csrf",
  account_url: "https://localhost/auth/realms/depscout/account",
};

const summary = (id: string, pkg: string, version: string | null, state: string,
                 outcome: string | null, owner: string, mine: boolean) => ({
  id, package: pkg, version, compare_to: null, question: null, state, state_reason: null,
  created_at: T, started_at: T, finished_at: state === "running" ? null : T, mine,
  owner_username: owner, outcome,
}); // prettier-ignore

export const RUNS = [
  summary("r1", "litellm", "1.82.8", "succeeded", "avoid", "dev-admin", true),
  summary("r2", "requests", null, "succeeded", "no_blocking_findings", "dev-user", false),
  summary("r3", "urllib3", "1.26.4", "succeeded", "adopt_with_caution", "dev-user", false),
  summary("r4", "django", "3.2", "running", null, "dev-user", false),
  summary("r5", "ctx", "0.2.2", "needs_review", "needs_review", "dev-admin", true),
];

const done = { error: null, started_at: T, finished_at: T, status: "completed" };
export const RUN = {
  ...RUNS[0],
  question: "Is it safe to upgrade to this release?",
  has_report: true,
  model: { provider: "ollama", model: "qwen3.5:4b" },
  steps: [
    { step: 1, node: "assess", tool: "assess_package", ...done },
    { step: 2, node: "execute", tool: "check_provenance", ...done },
    { step: 3, node: "execute", tool: "diff_versions", ...done },
  ],
  guard_decisions: [
    { step: 3, guard: "injection", target: "$.findings[0].code", verdict: "flag", probability: 0.9,
      source: "logprobs", threshold: 0.2, policy_version: "v2", reason: null, created_at: T },
    { step: 2, guard: "claim", target: "claim 2", verdict: "flag", probability: 0.2,
      source: "logprobs", threshold: 0.5, policy_version: "v2", reason: null, created_at: T },
  ],
}; // prettier-ignore

export const REPORT = {
  outcome: "avoid", floor: "avoid", rules_version: "3", model_report_rejected: false,
  created_at: T,
  summary: "Don't install 1.82.8: it ships a .pth file that runs at every Python start.",
  claims: [
    { statement: "No matching release on the project's GitHub.", step: 2,
      source_url: "https://github.com/BerriAI/litellm/releases" },
    { statement: "A new litellm_init.pth runs code at every Python start.", step: 3 },
  ],
}; // prettier-ignore

export const CONFIGS = {
  allowed: true, can_manage: true, providers: ["ollama", "openai"],
  base_urls: ["http://ollama:11434"],
  configs: [
    { id: "c1", label: "Local Ollama", provider: "ollama", model: "qwen3.5:4b",
      base_url: "http://ollama:11434", key_last4: null, created_at: T, test_requested_at: T,
      tested_at: T, test_passed: true, test_detail: "a valid call (1.2 s)" },
    { id: "c2", label: "OpenAI", provider: "openai", model: "gpt-5-mini", base_url: null,
      key_last4: "9712", created_at: T, test_requested_at: null, tested_at: null,
      test_passed: null, test_detail: null },
  ],
}; // prettier-ignore

/** Answer the App API like a signed-in team admin (or signed out). */
export async function fakeApi(page: Page, { signedIn = true } = {}) {
  await page.route("**/app/api/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace(/^\/app/, "");
    const json = (body: unknown, status = 200) => route.fulfill({ status, json: body });
    if (path === "/api/session") return signedIn ? json(ADMIN) : json({ detail: "not signed in" }, 401);
    if (path === "/api/provider-configs") return json(CONFIGS);
    if (path === "/api/runs" && route.request().method() === "POST") return json(RUNS[3], 202);
    if (path === "/api/runs") {
      const pkg = url.searchParams.get("package");
      const member = url.searchParams.get("member");
      return json(RUNS.filter((r) => (!pkg || r.package.includes(pkg))
                                   && (!member || r.owner_username.includes(member))));
    } // prettier-ignore
    if (path === `/api/runs/${RUN.id}/report`) return json(REPORT);
    if (path.startsWith("/api/runs/")) return json(RUN);
    return json({ detail: "not faked" }, 404);
  });
}

export async function useTheme(page: Page, theme: "dark" | "light") {
  await page.addInitScript((t) => window.localStorage.setItem("depscout-theme", t), theme);
}
