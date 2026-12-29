// The App API, the web app's only server (DS-58, DS-59). Same origin, so the HttpOnly session
// cookie goes along by itself; no token is ever seen here. Changes (POST) carry the CSRF token
// that /app/api/session hands out.

export type Outcome = "avoid" | "adopt_with_caution" | "no_blocking_findings" | "needs_review";

export interface Session {
  user: { name: string; roles: string[]; teams: string[]; admin_of: string[] };
  csrf_token: string;
  account_url: string;
}

export interface RunSummary {
  id: string;
  package: string;
  version: string | null;
  compare_to: string | null;
  question: string | null;
  state: string;
  state_reason: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  mine: boolean;
  owner_username: string | null; // who submitted it (DS-93); null if unknown
  outcome: Outcome | null; // the report's outcome; null while there's no report
}

export type RunScope = "all" | "mine" | "team";

/** The Runs search (DS-93): every part optional; the next page from the last run seen. */
export interface RunFilter {
  scope?: RunScope;
  package?: string;
  member?: string;
  state?: string;
  outcome?: Outcome;
  since?: string; // ISO datetime, inclusive
  until?: string; // ISO datetime, exclusive
  limit?: number;
  before?: string; // the last run's created_at
  before_id?: string; // and its id
}

/** ``/api/runs`` with the filter's set parts as its query string, in a fixed order. */
export function runsPath(filter: RunFilter = {}): string {
  const keys = ["scope", "package", "member", "state", "outcome", "since", "until", "limit",
                "before", "before_id"] as const; // prettier-ignore
  const query = new URLSearchParams();
  for (const key of keys) {
    const value = filter[key];
    if (value !== undefined && value !== "") query.set(key, String(value));
  }
  const text = query.toString();
  return text ? `/api/runs?${text}` : "/api/runs";
}

export interface Step {
  step: number;
  node: string;
  tool: string | null;
  status: string;
  error: string | null;
  started_at: string;
  finished_at: string | null;
}

// A guard decision (DS-79): what was judged (a path in a tool result, or "claim N"), the verdict
// and why. Never the judged text itself.
export interface GuardDecision {
  step: number | null;
  guard: "injection" | "claim" | string;
  target: string;
  verdict: "pass" | "flag" | "inconclusive" | string;
  probability: number | null;
  source: "logprobs" | "stated" | null;
  threshold: number;
  policy_version: string;
  reason: string | null;
  created_at: string;
}

export interface ModelUsed {
  provider: string;
  model: string;
}

export interface RunDetail extends RunSummary {
  model?: ModelUsed | null; // none until the run starts
  steps: Step[];
  guard_decisions?: GuardDecision[];
  has_report: boolean;
}

export interface Claim {
  statement: string;
  step: number;
  source_url?: string | null;
}

export interface Report {
  outcome: Outcome;
  floor: Outcome;
  rules_version: string;
  summary: string;
  claims: Claim[];
  model_report_rejected: boolean;
  created_at: string;
}

export interface SignedOut {
  signed_out: boolean;
  message: string;
  account_url: string;
}

export interface RunRequest {
  name: string;
  version?: string;
  compare_to?: string;
  question?: string;
  provider_config_id?: string; // one of the user's own model settings (DS-83)
}

// Model settings (DS-83, DS-85): the instance's, managed by admins and picked by every user. A key
// goes to the App API once, when an admin adds the setting, and never comes back: only its last
// four characters do, to admins.
export interface ProviderConfig {
  id: string;
  label: string;
  provider: string;
  model: string;
  base_url: string | null;
  key_last4: string | null;
  created_at: string;
  test_requested_at: string | null;
  tested_at: string | null;
  test_passed: boolean | null;
  test_detail: string | null;
}

export interface ConfigList {
  allowed: boolean; // whether this DepScout has model settings at all
  can_manage: boolean; // whether the user is an admin, who adds, tests and removes them
  providers: string[]; // to choose from (admins)
  base_urls: string[]; // to choose from (admins)
  configs: ProviderConfig[]; // for others, only each setting's name, provider and model
}

export const MANAGER_ROLE = "admin"; // the realm role that manages model settings (DS-85)

export interface ConfigRequest {
  label: string;
  provider: string;
  model: string;
  base_url?: string;
  api_key?: string;
}

/** A Test connection still waiting for its answer. */
export function testing(config: ProviderConfig): boolean {
  if (!config.test_requested_at) return false;
  return !config.tested_at || config.tested_at < config.test_requested_at;
}

export const BASE = "/app";
export const timing = { pollMs: 3000 }; // how often an unfinished run is asked about again

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly retryAfter: number | null = null, // seconds, from a refusal's Retry-After
  ) {
    super(message);
  }
}

// FastAPI's answers: {"detail": "..."} or, for a refused field, {"detail": [{"msg": ...}]}.
function describe(status: number, body: unknown): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((d) => (typeof d?.msg === "string" ? d.msg : "invalid input"))
      .join("; ");
  }
  return `the server answered HTTP ${status}`;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    credentials: "same-origin",
    ...init,
    headers: { accept: "application/json", ...init.headers },
  });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const wait = Number(response.headers.get("retry-after"));
    const retryAfter = Number.isFinite(wait) && wait > 0 ? wait : null;
    throw new ApiError(response.status, describe(response.status, body), retryAfter);
  }
  return body as T;
}

function change<T>(path: string, csrf: string, body?: unknown, method = "POST"): Promise<T> {
  return request<T>(path, {
    method,
    headers: { "x-csrf-token": csrf, "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

export const api = {
  session: () => request<Session>("/api/session"),
  runs: (filter?: RunFilter) => request<RunSummary[]>(runsPath(filter)),
  run: (id: string) => request<RunDetail>(`/api/runs/${encodeURIComponent(id)}`),
  report: (id: string) => request<Report>(`/api/runs/${encodeURIComponent(id)}/report`),
  submit: (csrf: string, run: RunRequest) => change<RunSummary>("/api/runs", csrf, run),
  cancel: (csrf: string, id: string) =>
    change<RunSummary>(`/api/runs/${encodeURIComponent(id)}/cancel`, csrf),
  signOut: (csrf: string) => change<SignedOut>("/logout", csrf),
  configs: () => request<ConfigList>("/api/provider-configs"),
  addConfig: (csrf: string, config: ConfigRequest) =>
    change<ProviderConfig>("/api/provider-configs", csrf, config),
  removeConfig: (csrf: string, id: string) =>
    change<null>(`/api/provider-configs/${encodeURIComponent(id)}`, csrf, undefined, "DELETE"),
  testConfig: (csrf: string, id: string) =>
    change<ProviderConfig>(`/api/provider-configs/${encodeURIComponent(id)}/test`, csrf),
};
