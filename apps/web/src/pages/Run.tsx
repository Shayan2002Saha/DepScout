import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useParams } from "react-router";
import { useSession } from "../App";
import { type RunDetail, api, timing } from "../api";
import { Report } from "./Report";

const STATE_LABELS: Record<string, string> = {
  queued: "Queued",
  running: "The model is working",
  waiting_on_tool: "Running a check",
  guarding: "Checking the report",
  succeeded: "Finished",
  failed: "Failed",
  needs_review: "Finished: needs review",
  cancelled: "Cancelled",
};

export function State({ state }: { state: string }) {
  return <span className={`state state-${state}`}>{STATE_LABELS[state] ?? state}</span>;
}

export function when(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString() : "";
}

// After this long with the model working and no new step, a note says why it may be slow.
export const QUIET_SECONDS = 30;

export function duration(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`;
}

/** The time now, once a second, while the component is shown. */
function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

/** How long an unfinished run has gone on, and since its last step finished. */
function Progress({ run }: { run: RunDetail }) {
  const now = useNow();
  const since = (iso: string) => (now - new Date(iso).getTime()) / 1000;
  const total = since(run.started_at ?? run.created_at);
  const lastDone = run.steps.reduce<string | null>(
    (latest, s) => (s.finished_at && (!latest || s.finished_at > latest) ? s.finished_at : latest),
    null,
  );
  const quiet = since(lastDone ?? run.started_at ?? run.created_at);
  return (
    <>
      <span className="muted"> · {duration(total)}</span>
      {run.state === "running" && quiet > QUIET_SECONDS && (
        <span className="hint">
          The first run after a quiet spell can take a minute or two while the model loads.
        </span>
      )}
    </>
  );
}

export function Run() {
  const { id = "" } = useParams();
  const session = useSession();
  const queries = useQueryClient();
  const run = useQuery({
    queryKey: ["run", id],
    queryFn: () => api.run(id),
    // Asked again every few seconds until the run ends (PLAN: the web app polls).
    refetchInterval: (query) => (query.state.data?.finished_at ? false : timing.pollMs),
  });
  const cancel = useMutation({
    mutationFn: () => api.cancel(session.csrf_token, id),
    onSuccess: () => queries.invalidateQueries({ queryKey: ["run", id] }),
  });

  if (run.isPending) return <p>Loading…</p>;
  if (run.error) return <p className="error">{run.error.message}</p>;
  const r = run.data;
  const finished = Boolean(r.finished_at);
  return (
    <>
      <h1>
        {r.package} {r.version ?? "(latest)"}
      </h1>
      {r.question && <p className="question">“{r.question}”</p>}
      <p>
        <State state={r.state} />
        {!finished && <Progress run={r} />}
        {r.state_reason && <span className="muted"> · {r.state_reason}</span>}
        {!finished && r.mine && (
          <button type="button" className="secondary" onClick={() => cancel.mutate()}
                  disabled={cancel.isPending}>
            Cancel
          </button>
        )}
      </p>
      {cancel.error && <p className="error">{cancel.error.message}</p>}

      <h2>Steps</h2>
      {r.steps.length === 0 ? (
        <p className="muted">{finished ? "No tool was called." : "Waiting for the first step…"}</p>
      ) : (
        <ol className="steps">
          {r.steps.map((s) => (
            <li key={`${s.step}-${s.tool}`} id={`step-${s.step}`}>
              <span className="step-no">Step {s.step}</span> <code>{s.tool}</code>{" "}
              <span className={`status status-${s.status}`}>{s.status}</span>
              {s.error && <span className="muted"> · {s.error}</span>}
            </li>
          ))}
        </ol>
      )}

      {r.has_report && <Report runId={id} />}
    </>
  );
}
