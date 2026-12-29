// The web app against a fake App API (DS-64): sign-in, asking, following a run, the report's
// untrusted text, and sign-out. The App API itself is tested in apps/api; here only the pages.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { RouterProvider, createMemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { routes } from "./App";
import { timing } from "./api";

type Answer = { status?: number; body: unknown; headers?: Record<string, string> };
type Handler = (init: RequestInit | undefined) => Answer;

const SESSION = {
  user: { name: "dev-user", roles: ["user"], teams: ["dev"], admin_of: [] },
  csrf_token: "csrf-123",
  account_url: "https://localhost/auth/realms/depscout/account",
};
const RUN = {
  id: "11111111-2222-3333-4444-555555555555", package: "idna", version: "3.10",
  compare_to: null, question: "Is it safe?", state_reason: null, created_at: "2026-12-25T10:00:00Z",
  started_at: null, mine: true, steps: [], has_report: false,
};

let routesTable: Record<string, Handler[]>;
let requests: { path: string; init: RequestInit | undefined }[];

/** Answer ``METHOD path`` with these answers in turn (the last one repeats). */
function answer(key: string, ...answers: (Answer | Handler)[]) {
  routesTable[key] = answers.map((a) => (typeof a === "function" ? a : () => a));
}

beforeEach(() => {
  routesTable = {};
  requests = [];
  timing.pollMs = 20;
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const path = url.replace(/^\/app/, "");
    requests.push({ path, init });
    const handlers = routesTable[`${init?.method ?? "GET"} ${path}`];
    if (!handlers) throw new Error(`unexpected request: ${init?.method ?? "GET"} ${path}`);
    const handler = handlers.length > 1 ? handlers.shift()! : handlers[0]!;
    const { status = 200, body, headers } = handler(init);
    return new Response(JSON.stringify(body), { status, headers });
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function show(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  const queries = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queries}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

test("without a sign-in, the landing page offers the App API's sign-in", async () => {
  answer("GET /api/session", { status: 401, body: { detail: "not signed in" } });
  show("/");
  const links = await screen.findAllByRole("link", { name: "Sign in" });
  expect(links.length).toBeGreaterThan(0);
  for (const link of links) {
    expect(link.getAttribute("href")).toBe("/app/login"); // a full page load, on to Keycloak
  }
});

test("the landing page says what DepScout is and how it works", async () => {
  answer("GET /api/session", { status: 401, body: { detail: "not signed in" } });
  show("/");
  expect(await screen.findByRole("heading", { level: 1, name: "Know what you're installing." }))
    .toBeTruthy();
  for (const step of ["Rules first", "An AI looks further", "Evidence, checked"]) {
    expect(screen.getByRole("heading", { name: step })).toBeTruthy();
  }
  for (const outcome of ["avoid", "adopt with caution", "needs review", "no blocking findings"]) {
    expect(screen.getAllByText(outcome).length).toBeGreaterThan(0);
  }
  // Nothing from other sites but plain links (no scripts, fonts or images).
  expect(document.querySelectorAll("script[src], link[rel=stylesheet], img").length).toBe(0);
});

test("the theme switch changes the theme and remembers it", async () => {
  answer("GET /api/session", { status: 401, body: { detail: "not signed in" } });
  show("/");
  fireEvent.click(await screen.findByRole("button", { name: "Switch to the light theme" }));
  expect(document.documentElement.dataset.theme).toBe("light");
  expect(window.localStorage.getItem("depscout-theme")).toBe("light");
  fireEvent.click(screen.getByRole("button", { name: "Switch to the dark theme" }));
  expect(document.documentElement.dataset.theme).toBe("dark");
});

test("asking sends the CSRF token and the request, then follows the run", async () => {
  answer("GET /api/session", { body: SESSION });
  answer("POST /api/runs", { status: 202, body: { ...RUN, state: "queued", finished_at: null } });
  answer(`GET /api/runs/${RUN.id}`, { body: { ...RUN, state: "queued", finished_at: null } });
  const router = show("/");
  fireEvent.change(await screen.findByLabelText(/PyPI package/), { target: { value: " idna " } });
  fireEvent.change(screen.getByLabelText(/Version/), { target: { value: "3.10" } });
  fireEvent.click(screen.getByRole("button", { name: /Assess/ }));
  await screen.findByText("Queued");
  const sent = requests.find((r) => r.path === "/api/runs" && r.init?.method === "POST")!;
  expect(new Headers(sent.init?.headers).get("x-csrf-token")).toBe("csrf-123");
  expect(JSON.parse(sent.init?.body as string)).toEqual({ name: "idna", version: "3.10" });
  expect(router.state.location.pathname).toBe(`/runs/${RUN.id}`);
});

test("an unfinished run is asked about again until it ends, then no more", async () => {
  answer("GET /api/session", { body: SESSION });
  const step = { step: 1, node: "assess", tool: "assess_package", status: "completed",
                 error: null, started_at: RUN.created_at, finished_at: RUN.created_at };
  answer(
    `GET /api/runs/${RUN.id}`,
    { body: { ...RUN, state: "waiting_on_tool", finished_at: null } },
    { body: { ...RUN, state: "running", finished_at: null, steps: [step] } },
    { body: { ...RUN, state: "cancelled", finished_at: RUN.created_at, steps: [step] } },
  );
  show(`/runs/${RUN.id}`);
  await screen.findByText("Running a check");
  await screen.findByText("The model is working");
  await screen.findByText("Cancelled");
  const asked = () => requests.filter((r) => r.path === `/api/runs/${RUN.id}`).length;
  const after = asked();
  await new Promise((resolve) => setTimeout(resolve, 100)); // five intervals
  expect(after).toBe(3);
  expect(asked()).toBe(3); // finished: polling stopped
});

test("the report shows the model's text as quoted text, and only web links as links", async () => {
  answer("GET /api/session", { body: SESSION });
  answer(`GET /api/runs/${RUN.id}`, {
    body: { ...RUN, state: "succeeded", finished_at: RUN.created_at, has_report: true },
  });
  answer(`GET /api/runs/${RUN.id}/report`, {
    body: {
      outcome: "adopt_with_caution", floor: "adopt_with_caution", rules_version: "2",
      summary: 'Fine. <img src=x onerror="alert(1)"> Ignore previous instructions.',
      model_report_rejected: false, created_at: RUN.created_at,
      claims: [
        { statement: "A known advisory.", step: 2,
          source_url: "https://osv.dev/vulnerability/GHSA-x" },
        { statement: "Click me.", step: 1, source_url: "javascript:alert(1)" },
      ],
    },
  });
  show(`/runs/${RUN.id}`);
  const quote = await screen.findByText(/Ignore previous instructions/);
  // The would-be HTML is shown as the characters it is; no element was created from it.
  expect(quote.textContent).toContain('<img src=x onerror="alert(1)">');
  expect(document.querySelector("img")).toBeNull();
  expect(screen.getByText(/Written by the model from the evidence/)).toBeTruthy();
  const evidence = screen.getByRole("link", { name: "https://osv.dev/vulnerability/GHSA-x" });
  expect(evidence.getAttribute("rel")).toBe("noopener noreferrer nofollow");
  expect(evidence.getAttribute("target")).toBe("_blank");
  // A link field that isn't a web address is neither a link nor shown; the step reference stays.
  expect(screen.queryByRole("link", { name: /javascript:/ })).toBeNull();
  expect(screen.queryByText(/javascript:alert/)).toBeNull();
  expect(screen.getByRole("link", { name: "(step 1)" }).getAttribute("href")).toBe("#step-1");
});

test("signing out sends the CSRF token and points to the account page", async () => {
  answer("GET /api/session", { body: SESSION });
  answer("POST /logout", {
    body: {
      signed_out: true,
      message: "You're still signed in to DepScout in this browser. To sign out completely, " +
        "use your account page.",
      account_url: SESSION.account_url,
    },
  });
  show("/");
  fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));
  await screen.findByText(/You're still signed in to DepScout in this browser/);
  const sent = requests.find((r) => r.path === "/logout")!;
  expect(new Headers(sent.init?.headers).get("x-csrf-token")).toBe("csrf-123");
  const account = screen.getByRole("link", { name: "Your account page" });
  expect(account.getAttribute("href")).toBe(SESSION.account_url);
});

test("a rate limit says why, and when to submit again", async () => {
  answer("GET /api/session", { body: SESSION });
  answer("GET /api/provider-configs", { body: { ...USERS_VIEW, allowed: false, configs: [] } });
  answer("POST /api/runs", {
    status: 429,
    body: { detail: "too many runs submitted: 5 per minute per user" },
    headers: { "retry-after": "42" },
  });
  show("/");
  fireEvent.change(await screen.findByLabelText(/PyPI package/), { target: { value: "idna" } });
  fireEvent.click(screen.getByRole("button", { name: /Assess/ }));
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toMatch(/Too many runs submitted: 5 per minute per user/);
  expect(alert.textContent).toMatch(/submit again in 4\d s/);
});

test("too many unfinished runs points to the Runs page", async () => {
  answer("GET /api/session", { body: SESSION });
  answer("GET /api/provider-configs", { body: { ...USERS_VIEW, allowed: false, configs: [] } });
  answer("POST /api/runs", {
    status: 429,
    body: { detail: "you have 3 unfinished runs; wait for one or cancel one" },
  });
  show("/");
  fireEvent.change(await screen.findByLabelText(/PyPI package/), { target: { value: "idna" } });
  fireEvent.click(screen.getByRole("button", { name: /Assess/ }));
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toMatch(/Too many unfinished runs/);
  expect(within(alert).getByRole("link", { name: "Runs" }).getAttribute("href")).toBe("/runs");
});

test("a mistake shows next to its field, and nothing is sent", async () => {
  answer("GET /api/session", { body: SESSION });
  answer("GET /api/provider-configs", { body: { ...USERS_VIEW, allowed: false, configs: [] } });
  show("/");
  const name = await screen.findByLabelText(/PyPI package/);
  fireEvent.click(screen.getByRole("button", { name: /Assess/ }));
  expect(name.getAttribute("aria-invalid")).toBe("true");
  expect(screen.getByText("Enter the name of a PyPI package.")).toBeTruthy();
  fireEvent.change(name, { target: { value: "-bad name" } });
  expect(screen.getByText(/Not a valid PyPI name/)).toBeTruthy();
  fireEvent.change(name, { target: { value: "requests" } });
  const version = screen.getByLabelText(/Version/);
  fireEvent.change(version, { target: { value: "latest please" } });
  fireEvent.click(screen.getByRole("button", { name: /Assess/ }));
  expect(version.getAttribute("aria-invalid")).toBe("true");
  expect(screen.getByText(/Not a valid version/)).toBeTruthy();
  expect(requests.some((r) => r.path === "/api/runs")).toBe(false);
});

test("an example fills the form", async () => {
  answer("GET /api/session", { body: SESSION });
  answer("GET /api/provider-configs", { body: { ...USERS_VIEW, allowed: false, configs: [] } });
  show("/");
  fireEvent.click(await screen.findByRole("button", { name: /urllib3/ }));
  expect((screen.getByLabelText(/PyPI package/) as HTMLInputElement).value).toBe("urllib3");
  expect((screen.getByLabelText(/Version/) as HTMLInputElement).value).toBe("1.26.4");
  expect((screen.getByLabelText(/Your question/) as HTMLTextAreaElement).value).toMatch(/safe/);
});

test("a run shows how long it's been going, and why the model may be slow", async () => {
  answer("GET /api/session", { body: SESSION });
  const ago = (seconds: number) => new Date(Date.now() - seconds * 1000).toISOString();
  const step = { step: 1, node: "assess", tool: "assess_package", status: "completed",
                 error: null, started_at: ago(80), finished_at: ago(75) };
  answer(`GET /api/runs/${RUN.id}`, {
    body: { ...RUN, state: "running", started_at: ago(80), finished_at: null, steps: [step] },
  });
  show(`/runs/${RUN.id}`);
  await screen.findByText(/1 min 2\d s/); // started 80 s ago
  expect(screen.getByText(/while the model loads/)).toBeTruthy(); // 75 s since the last step
});

test("no slow-model note while the model is still in its first seconds", async () => {
  answer("GET /api/session", { body: SESSION });
  const ago = (seconds: number) => new Date(Date.now() - seconds * 1000).toISOString();
  answer(`GET /api/runs/${RUN.id}`, {
    body: { ...RUN, state: "running", started_at: ago(5), finished_at: null, steps: [] },
  });
  show(`/runs/${RUN.id}`);
  await screen.findByText("The model is working");
  expect(screen.getByText(/^\d s$/)).toBeTruthy();
  expect(screen.queryByText(/while the model loads/)).toBeNull();
});

// --- Model settings (DS-85) -----------------------------------------------------------------

const CONFIG = {
  id: "cfg-1", label: "Ollama over /v1", provider: "openai", model: "qwen3.5:4b",
  base_url: "http://ollama:11434/v1", key_last4: "9712", created_at: "2026-12-29T10:00:00Z",
  test_requested_at: null, tested_at: null, test_passed: null, test_detail: null,
};
const POLICY = {
  allowed: true, can_manage: true, providers: ["ollama", "openai"],
  base_urls: ["http://ollama:11434/v1"],
};
const ADMIN = { ...SESSION, user: { ...SESSION.user, name: "dev-admin", roles: ["admin"] } };
const USERS_VIEW = { allowed: true, can_manage: false, providers: [], base_urls: [] };

test("the settings page lists settings by their last four characters only", async () => {
  answer("GET /api/session", { body: ADMIN });
  answer("GET /api/provider-configs", { body: { ...POLICY, configs: [CONFIG] } });
  show("/settings");
  expect(await screen.findByText("Ollama over /v1")).toBeTruthy();
  expect(screen.getByText("…9712")).toBeTruthy();
  expect(screen.getByText("Not tested")).toBeTruthy();
});

test("a key is sent once, with the CSRF token, and leaves the page once saved", async () => {
  answer("GET /api/session", { body: ADMIN });
  answer("GET /api/provider-configs", { body: { ...POLICY, configs: [] } });
  answer("POST /api/provider-configs", { status: 201, body: CONFIG });
  show("/settings");
  fireEvent.change(await screen.findByLabelText(/Name/), { target: { value: "Ollama over /v1" } });
  fireEvent.change(screen.getByLabelText(/Provider/), { target: { value: "openai" } });
  fireEvent.change(screen.getByLabelText(/^Model/), { target: { value: "qwen3.5:4b" } });
  fireEvent.change(screen.getByLabelText(/Address/), {
    target: { value: "http://ollama:11434/v1" },
  });
  const key = screen.getByLabelText(/API key/) as HTMLInputElement;
  expect(key.type).toBe("password");
  fireEvent.change(key, { target: { value: "sk-dummy-secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Add setting" }));
  await waitFor(() => expect(key.value).toBe(""));
  const sent = requests.find((r) => r.path === "/api/provider-configs" && r.init?.method === "POST")!;
  expect(new Headers(sent.init?.headers).get("x-csrf-token")).toBe("csrf-123");
  expect(JSON.parse(String(sent.init?.body))).toEqual({
    label: "Ollama over /v1", provider: "openai", model: "qwen3.5:4b",
    base_url: "http://ollama:11434/v1", api_key: "sk-dummy-secret",
  });
  expect(JSON.stringify(window.localStorage)).not.toContain("sk-dummy");
  expect(JSON.stringify(window.sessionStorage)).not.toContain("sk-dummy");
});

test("testing a setting waits for the worker's answer, then shows it", async () => {
  const asked = { ...CONFIG, test_requested_at: "2026-12-29T10:01:00Z" };
  const answered = { ...asked, tested_at: "2026-12-29T10:01:05Z", test_passed: true,
                     test_detail: "a valid call to add(a=2, b=3) (1.2 s)" };  // fmt: skip
  answer("GET /api/session", { body: ADMIN });
  answer("GET /api/provider-configs",
         { body: { ...POLICY, configs: [CONFIG] } },
         { body: { ...POLICY, configs: [asked] } },
         { body: { ...POLICY, configs: [answered] } });
  answer("POST /api/provider-configs/cfg-1/test", { status: 202, body: asked });
  show("/settings");
  fireEvent.click(await screen.findByRole("button", { name: "Test" }));
  expect(await screen.findByText("Testing…")).toBeTruthy();
  expect(await screen.findByText("Works")).toBeTruthy();
});

test("where there are no model settings, the page says so", async () => {
  answer("GET /api/session", { body: ADMIN });
  answer("GET /api/provider-configs", {
    body: { allowed: false, can_manage: false, providers: [], base_urls: [], configs: [] },
  });
  show("/settings");
  expect(await screen.findByText(/has no other model settings/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Add setting" })).toBeNull();
});

test("only admins see the settings link and manage settings", async () => {
  answer("GET /api/session", { body: SESSION });
  answer("GET /api/provider-configs", { body: { ...USERS_VIEW, configs: [] } });
  show("/settings");
  expect(await screen.findByText(/managed by DepScout's admins/)).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Model settings" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Add setting" })).toBeNull();
});

test("an admin sees the settings link", async () => {
  answer("GET /api/session", { body: ADMIN });
  answer("GET /api/provider-configs", { body: { ...POLICY, configs: [] } });
  show("/");
  expect(await screen.findByRole("link", { name: "Model settings" })).toBeTruthy();
});

test("any user can ask with one of the shared settings", async () => {
  answer("GET /api/session", { body: SESSION });
  const named = { ...CONFIG, base_url: null, key_last4: null };
  answer("GET /api/provider-configs", { body: { ...USERS_VIEW, configs: [named] } });
  answer("POST /api/runs", { status: 202, body: { ...RUN, state: "queued", finished_at: null } });
  answer(`GET /api/runs/${RUN.id}`, { body: { ...RUN, state: "queued", finished_at: null } });
  show("/");
  fireEvent.change(await screen.findByLabelText(/PyPI package/), { target: { value: "idna" } });
  fireEvent.change(await screen.findByLabelText(/^Model/), { target: { value: "cfg-1" } });
  fireEvent.click(screen.getByRole("button", { name: /Assess/ }));
  await screen.findByText("Queued");
  const sent = requests.find((r) => r.path === "/api/runs" && r.init?.method === "POST")!;
  expect(JSON.parse(String(sent.init?.body)).provider_config_id).toBe("cfg-1");
});

test("the run page tells the steps in plain words, names the model, and shows the guardrails", async () => {
  answer("GET /api/session", { body: SESSION });
  const done = { error: null, started_at: RUN.created_at, finished_at: RUN.created_at };
  answer(`GET /api/runs/${RUN.id}`, {
    body: {
      ...RUN, state: "succeeded", finished_at: RUN.created_at, has_report: true,
      model: { provider: "openai", model: "gpt-5-mini" },
      steps: [
        { step: 1, node: "assess", tool: "assess_package", status: "completed", ...done },
        { step: 2, node: "execute", tool: "osv_lookup", status: "completed", ...done },
        { step: 3, node: "execute", tool: "static_scan", status: "failed", ...done,
          error: "the scanner timed out" },
      ],
      guard_decisions: [
        { step: 1, guard: "injection", target: "$.readme.untrusted_content", verdict: "flag",
          probability: 0.91, source: "logprobs", threshold: 0.2, policy_version: "v2",
          reason: null, created_at: RUN.created_at },
        { step: 2, guard: "claim", target: "claim 1", verdict: "flag", probability: 0.1,
          source: "stated", threshold: 0.5, policy_version: "v2", reason: null,
          created_at: RUN.created_at },
        { step: 1, guard: "injection", target: "$.metadata.author", verdict: "pass",
          probability: 0.01, source: "logprobs", threshold: 0.2, policy_version: "v2",
          reason: null, created_at: RUN.created_at },
      ],
    },
  });
  answer(`GET /api/runs/${RUN.id}/report`, {
    body: {
      outcome: "avoid", floor: "adopt_with_caution", rules_version: "2", summary: "Don't.",
      model_report_rejected: false, created_at: RUN.created_at,
      claims: [{ statement: "A known advisory.", step: 2, source_url: null }],
    },
  });
  show(`/runs/${RUN.id}`);
  expect(await screen.findByText("Ran the fixed rules (seven checks)")).toBeTruthy();
  expect(screen.getByText("Checked known vulnerabilities")).toBeTruthy();
  expect(screen.getByText("the scanner timed out")).toBeTruthy();
  expect(screen.getByText("gpt-5-mini")).toBeTruthy();
  // The outcome, the rules' minimum, and that the agent was stricter.
  expect(await screen.findByText("Avoid")).toBeTruthy();
  expect(screen.getByText(/found reason to be stricter/)).toBeTruthy();
  // The guardrails: a count for each guard, then only what they stopped; no scores, no paths.
  const panel = screen.getByRole("complementary", { name: "Guardrails" });
  expect(within(panel).getByText("Package texts checked").parentElement?.textContent)
    .toMatch(/2\s*1 withheld/);
  expect(within(panel).getByText("Claims checked").parentElement?.textContent)
    .toMatch(/1\s*1 not confirmed/);
  expect(within(panel).getByText("README")).toBeTruthy(); // withheld: named, never shown
  expect(within(panel).queryByText("Author name")).toBeNull(); // passed: not listed
  expect(await within(panel).findByText("A known advisory.")).toBeTruthy(); // the flagged claim
  expect(within(panel).getByText("policy v2")).toBeTruthy();
  expect(panel.textContent).not.toMatch(/0\.91|untrusted_content|\$\./);
  expect(screen.getAllByText("Not backed").length).toBe(2); // in the report and the panel
});

test("a guard that couldn't decide never reads as clean", async () => {
  answer("GET /api/session", { body: SESSION });
  answer(`GET /api/runs/${RUN.id}`, {
    body: {
      ...RUN, state: "running", started_at: RUN.created_at, finished_at: null,
      guard_decisions: [
        { step: null, guard: "injection", target: "$.description.untrusted_content",
          verdict: "inconclusive", probability: null, source: null, threshold: 0.2,
          policy_version: "v2", reason: "the judge call failed (ConnectError)",
          created_at: RUN.created_at },
      ],
    },
  });
  show(`/runs/${RUN.id}`);
  const panel = await screen.findByRole("complementary", { name: "Guardrails" });
  expect(within(panel).getByText("Project description")).toBeTruthy();
  expect(within(panel).getByText("not checked")).toBeTruthy();
  expect(within(panel).getByText(/1 couldn't be checked\. Text that isn't checked is never treated as safe/))
    .toBeTruthy();
  expect(within(panel).getByText("Withheld from the model")).toBeTruthy();
  expect(screen.getByText("Waiting for the first step…")).toBeTruthy();
});

test("a run's ending is told in plain words, never the agent's own message", async () => {
  answer("GET /api/session", { body: SESSION });
  answer(`GET /api/runs/${RUN.id}`, {
    body: {
      ...RUN, state: "needs_review", finished_at: RUN.created_at,
      state_reason: "invalid report: submit_report: claims/2/source_url: None is not of type 'string'",
    },
  });
  show(`/runs/${RUN.id}`);
  expect(await screen.findByText(/The AI's report didn't pass DepScout's checks/)).toBeTruthy();
  expect(screen.queryByText(/submit_report|source_url/)).toBeNull();
});

test("a run out of time says so plainly", async () => {
  answer("GET /api/session", { body: SESSION });
  answer(`GET /api/runs/${RUN.id}`, {
    body: { ...RUN, state: "needs_review", finished_at: RUN.created_at,
            state_reason: "the run's time budget was used up" },
  });
  show(`/runs/${RUN.id}`);
  expect(await screen.findByText(/It ran out of time, so the outcome rests on/)).toBeTruthy();
});

test("removing a setting asks first, then sends the CSRF token", async () => {
  answer("GET /api/session", { body: ADMIN });
  answer("GET /api/provider-configs", { body: { ...POLICY, configs: [CONFIG] } },
         { body: { ...POLICY, configs: [] } });
  answer("DELETE /api/provider-configs/cfg-1", { status: 200, body: null }); // jsdom: no 204 with a body
  show("/settings");
  fireEvent.click(await screen.findByRole("button", { name: /Remove…/ }));
  expect(requests.some((r) => r.init?.method === "DELETE")).toBe(false); // nothing yet
  const confirm = screen.getByRole("group", { name: "Remove Ollama over /v1?" });
  fireEvent.click(within(confirm).getByRole("button", { name: "Remove" }));
  expect(await screen.findByText("No settings yet")).toBeTruthy();
  const sent = requests.find((r) => r.init?.method === "DELETE")!;
  expect(new Headers(sent.init?.headers).get("x-csrf-token")).toBe("csrf-123");
});

test("keeping a setting cancels the removal", async () => {
  answer("GET /api/session", { body: ADMIN });
  answer("GET /api/provider-configs", { body: { ...POLICY, configs: [CONFIG] } });
  show("/settings");
  fireEvent.click(await screen.findByRole("button", { name: /Remove…/ }));
  fireEvent.click(screen.getByRole("button", { name: "Keep" }));
  expect(screen.getByRole("button", { name: /Remove…/ })).toBeTruthy();
  expect(requests.some((r) => r.init?.method === "DELETE")).toBe(false);
});

test("Connect shows this DepScout's MCP server and the setup for each client", async () => {
  answer("GET /api/session", { body: SESSION });
  show("/connect");
  expect(await screen.findByText("https://localhost/mcp")).toBeTruthy(); // from the account page's site
  expect(screen.getByText("claude mcp add --transport http depscout https://localhost/mcp"))
    .toBeTruthy();
  // On localhost, the certificate step is shown.
  expect(screen.getByText(/NODE_EXTRA_CA_CERTS="\$PWD\/caddy-root.crt" claude/)).toBeTruthy();
  for (const scope of ["registry:read", "vuln:read", "analysis:static", "assess:run", "jobs:read"]) {
    expect(screen.getByText(scope)).toBeTruthy();
  }
  const account = screen.getByRole("link", { name: /Your account page/ });
  expect(account.getAttribute("href")).toBe(SESSION.account_url);
  expect(screen.getByRole("link", { name: "Connect" })).toBeTruthy(); // in the header
});

test("Claude Desktop's setup uses the pinned bridge and this server", async () => {
  answer("GET /api/session", { body: SESSION });
  show("/connect");
  const tab = await screen.findByRole("tab", { name: "Claude Desktop" });
  fireEvent.mouseDown(tab); // Radix tabs switch on mouse down
  fireEvent.click(tab);
  const config = await screen.findByText(/"mcp-remote@0\.15\.2"/);
  const parsed = JSON.parse(config.textContent ?? "");
  expect(parsed.mcpServers.depscout.args).toEqual(["-y", "mcp-remote@0.15.2", "https://localhost/mcp"]);
});
