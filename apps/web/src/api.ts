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

export interface RunDetail extends RunSummary {
  steps: Step[];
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
}

export const BASE = "/app";
export const timing = { pollMs: 3000 }; // how often an unfinished run is asked about again

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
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
  if (!response.ok) throw new ApiError(response.status, describe(response.status, body));
  return body as T;
}

function change<T>(path: string, csrf: string, body?: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "x-csrf-token": csrf, "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

export const api = {
  session: () => request<Session>("/api/session"),
  runs: () => request<RunSummary[]>("/api/runs"),
  run: (id: string) => request<RunDetail>(`/api/runs/${encodeURIComponent(id)}`),
  report: (id: string) => request<Report>(`/api/runs/${encodeURIComponent(id)}/report`),
  submit: (csrf: string, run: RunRequest) => change<RunSummary>("/api/runs", csrf, run),
  cancel: (csrf: string, id: string) =>
    change<RunSummary>(`/api/runs/${encodeURIComponent(id)}/cancel`, csrf),
  signOut: (csrf: string) => change<SignedOut>("/logout", csrf),
};
