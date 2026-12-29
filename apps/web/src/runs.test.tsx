// The Runs page (DS-93) against a fake App API: your runs, a team admin's Team view and search,
// the filters in the query string, Load more, and the empty and error states.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { RouterProvider, createMemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { routes } from "./App";

type Answer = { status?: number; body: unknown };
type Handler = (init: RequestInit | undefined) => Answer;

const USER = { name: "dev-user", roles: ["user"], teams: ["dev"], admin_of: [] as string[] };
const SESSION = {
  user: USER,
  csrf_token: "csrf-123",
  account_url: "https://localhost/auth/realms/depscout/account",
};
const ADMIN_SESSION = { ...SESSION, user: { ...USER, name: "lead", admin_of: ["dev"] } };

function run(n: number, extra: Record<string, unknown> = {}) {
  const id = `00000000-0000-0000-0000-${String(n).padStart(12, "0")}`;
  return {
    id, package: `pkg-${n}`, version: "1.0", compare_to: null, question: null, state: "succeeded",
    state_reason: null, created_at: new Date(Date.UTC(2026, 11, 28, 12, 0) - n * 60_000).toISOString(),
    started_at: null, finished_at: null, mine: true, owner_username: "dev-user", outcome: null,
    ...extra,
  };
}

let routesTable: Record<string, Handler[]>;
let requests: { path: string; init: RequestInit | undefined }[];

/** Answer ``METHOD path`` with these answers in turn (the last one repeats). */
function answer(key: string, ...answers: (Answer | Handler)[]) {
  routesTable[key] = answers.map((a) => (typeof a === "function" ? a : () => a));
}

beforeEach(() => {
  routesTable = {};
  requests = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const path = url.replace(/^\/app/, "");
    requests.push({ path, init });
    const handlers = routesTable[`${init?.method ?? "GET"} ${path}`];
    if (!handlers) throw new Error(`unexpected request: ${init?.method ?? "GET"} ${path}`);
    const handler = handlers.length > 1 ? handlers.shift()! : handlers[0]!;
    const { status = 200, body } = handler(init);
    return new Response(JSON.stringify(body), { status });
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

const runPaths = () => requests.filter((r) => r.path.startsWith("/api/runs")).map((r) => r.path);

test("a user who administers no team sees their own runs, and no Team view or member search", async () => {
  answer("GET /api/session", { body: SESSION });
  answer("GET /api/runs?limit=20", {
    body: [run(1, { outcome: "avoid", version: null }), run(2, { state: "running" })],
  });
  show("/runs");
  expect(await screen.findByRole("heading", { level: 1, name: "Your runs" })).toBeTruthy();
  const links = await screen.findAllByRole("link", { name: /pkg-1/ });
  expect(links[0]!.getAttribute("href")).toBe(`/runs/${run(1).id}`);
  expect(screen.getAllByText("Avoid").length).toBeGreaterThan(0);
  expect(screen.getAllByText("no report").length).toBeGreaterThan(0);
  expect(screen.getAllByText("Running").length).toBeGreaterThan(0);
  expect(screen.queryByRole("group", { name: "Whose runs" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Team" })).toBeNull();
  expect(screen.queryByLabelText("Member")).toBeNull();
  expect(runPaths()).toEqual(["/api/runs?limit=20"]);
});

test("a team admin switches to Team and searches by member and package", async () => {
  answer("GET /api/session", { body: ADMIN_SESSION });
  answer("GET /api/runs?limit=20", { body: [run(1)] });
  answer("GET /api/runs?scope=team&limit=20", {
    body: [run(2, { mine: false, owner_username: "alice" })],
  });
  answer("GET /api/runs?scope=team&member=ali&limit=20", {
    body: [run(2, { mine: false, owner_username: "alice" })],
  });
  answer("GET /api/runs?scope=team&package=idna&member=ali&limit=20", {
    body: [run(3, { package: "idna", mine: false, owner_username: "alice" })],
  });
  const router = show("/runs");
  await screen.findAllByRole("link", { name: /pkg-1/ });

  fireEvent.click(screen.getByRole("button", { name: "Team" }));
  expect(screen.getByRole("button", { name: "Team" }).getAttribute("aria-pressed")).toBe("true");
  expect((await screen.findAllByText("alice")).length).toBeGreaterThan(0);

  fireEvent.change(screen.getByLabelText("Member"), { target: { value: "ali" } });
  await waitFor(() => expect(runPaths()).toContain("/api/runs?scope=team&member=ali&limit=20"));
  fireEvent.change(screen.getByLabelText("Package"), { target: { value: "idna" } });
  await screen.findAllByRole("link", { name: /idna/ });
  expect(runPaths()).toContain("/api/runs?scope=team&package=idna&member=ali&limit=20");
  // Debounced: no request for a half-typed value, and the search is in the page's address.
  expect(runPaths().some((p) => p.includes("member=a&"))).toBe(false);
  expect(router.state.location.search).toBe("?view=team&member=ali&package=idna");
});

test("the state and outcome filters are sent, and the URL keeps them", async () => {
  answer("GET /api/session", { body: SESSION });
  answer("GET /api/runs?limit=20", { body: [run(1)] });
  answer("GET /api/runs?state=needs_review&limit=20", { body: [run(1)] });
  answer("GET /api/runs?state=needs_review&outcome=adopt_with_caution&limit=20", {
    body: [run(4, { state: "needs_review", outcome: "adopt_with_caution" })],
  });
  const router = show("/runs");
  await screen.findAllByRole("link", { name: /pkg-1/ });
  fireEvent.change(screen.getByLabelText("State"), { target: { value: "needs_review" } });
  fireEvent.change(screen.getByLabelText("Outcome"), { target: { value: "adopt_with_caution" } });
  await screen.findAllByRole("link", { name: /pkg-4/ });
  expect(runPaths()).toContain("/api/runs?state=needs_review&outcome=adopt_with_caution&limit=20");
  expect(router.state.location.search).toBe("?state=needs_review&outcome=adopt_with_caution");
});

test("filters in the address are used on load, the date range included", async () => {
  answer("GET /api/session", { body: SESSION });
  const since = new Date("2026-12-01T00:00:00").toISOString();
  const until = new Date("2026-12-11T00:00:00").toISOString(); // the whole of the 10th
  const query = new URLSearchParams({ package: "req", since, until, limit: "20" });
  answer(`GET /api/runs?${query}`, { body: [run(5, { package: "requests" })] });
  show("/runs?package=req&from=2026-12-01&to=2026-12-10");
  await screen.findAllByRole("link", { name: /requests/ });
  expect((screen.getByLabelText("Package") as HTMLInputElement).value).toBe("req");
  expect((screen.getByLabelText("Submitted from") as HTMLInputElement).value).toBe("2026-12-01");
});

test("Load more asks for the page after the last run seen", async () => {
  answer("GET /api/session", { body: SESSION });
  const first = Array.from({ length: 20 }, (_, i) => run(i + 1));
  const last = first[19]!;
  answer("GET /api/runs?limit=20", { body: first });
  const next = new URLSearchParams({ limit: "20", before: last.created_at, before_id: last.id });
  answer(`GET /api/runs?${next}`, { body: [run(21)] });
  show("/runs");
  await screen.findAllByRole("link", { name: /pkg-20/ });
  fireEvent.click(screen.getByRole("button", { name: "Load more" }));
  await screen.findAllByRole("link", { name: /pkg-21/ });
  expect(runPaths()).toContain(`/api/runs?${next}`);
  // A short page is the last one.
  await waitFor(() => expect(screen.queryByRole("button", { name: "Load more" })).toBeNull());
});

test("no runs at all offers Ask; no matches offers to clear the filters", async () => {
  answer("GET /api/session", { body: SESSION });
  answer("GET /api/runs?limit=20", { body: [] });
  answer("GET /api/runs?outcome=avoid&limit=20", { body: [] });
  const router = show("/runs?outcome=avoid");
  expect(await screen.findByText("No runs match")).toBeTruthy();
  const region = screen.getByRole("region", { name: "Runs" });
  fireEvent.click(within(region).getByRole("button", { name: "Clear filters" }));
  expect(await screen.findByText("No runs yet")).toBeTruthy();
  expect(router.state.location.search).toBe("");
  expect(screen.getByRole("link", { name: "Ask about a package" }).getAttribute("href")).toBe("/");
});

test("an error from the App API is shown as an alert", async () => {
  answer("GET /api/session", { body: ADMIN_SESSION });
  answer("GET /api/runs?scope=team&limit=20", {
    status: 403, body: { detail: "you don't administer a team" },
  });
  show("/runs?view=team");
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toMatch(/you don't administer a team/);
});
