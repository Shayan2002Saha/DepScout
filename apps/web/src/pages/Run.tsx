import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Check, Circle, Cpu, Loader2, MinusCircle, User, X } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { Link, useParams } from "react-router";
import { useSession } from "../App";
import { type RunDetail, type Step, api, timing } from "../api";
import { Guardrails } from "../components/run/Guardrails";
import { Badge, type BadgeProps } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card } from "../components/ui/card";
import { ending, friendlyReason } from "../lib/reasons";
import { cn } from "../lib/utils";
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

const STATE_TONES: Record<string, BadgeProps["tone"]> = {
  queued: "neutral",
  running: "accent",
  waiting_on_tool: "accent",
  guarding: "accent",
  succeeded: "clear",
  failed: "avoid",
  needs_review: "review",
  cancelled: "neutral",
};

/** A run's state as a badge; a live dot while it's unfinished. */
export function State({ state }: { state: string }) {
  const live = ["queued", "running", "waiting_on_tool", "guarding"].includes(state);
  return (
    <Badge tone={STATE_TONES[state] ?? "neutral"} className="gap-1.5">
      {live && (
        <span className="relative flex h-2 w-2" aria-hidden>
          <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-current opacity-60 motion-reduce:animate-none" />
          <span className="relative inline-flex h-2 w-2 rounded-full bg-current" />
        </span>
      )}
      {STATE_LABELS[state] ?? state}
    </Badge>
  );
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

/** What each tool does, in plain words: [while running, once done]. */
const TOOL_WORDS: Record<string, [string, string]> = {
  assess_package: ["Running the fixed rules…", "Ran the fixed rules (seven checks)"],
  get_package_metadata: ["Reading the project's details…", "Read the project's details"],
  list_versions: ["Looking at the release history…", "Looked at the release history"],
  check_provenance: ["Checking where the release was built…", "Checked where the release was built"],
  osv_lookup: ["Checking known vulnerabilities…", "Checked known vulnerabilities"],
  typosquat_check: ["Checking for look-alike names…", "Checked for look-alike names"],
  diff_versions: ["Comparing with the previous release…", "Compared with the previous release"],
  static_scan: ["Scanning the code, with no network…", "Scanned the code, with no network"],
  get_job_status: ["Waiting for a check to finish…", "Waited for a check to finish"],
  get_job_result: ["Collecting a check's result…", "Collected a check's result"],
};

const NODE_WORDS: Record<string, [string, string]> = {
  input_guard: ["Checking the question…", "Checked the question"],
  assess: ["Running the fixed rules…", "Ran the fixed rules"],
  plan: ["Planning the next checks…", "Planned the next checks"],
  execute: ["Running a check…", "Ran a check"],
  synthesize: ["Writing the report…", "Wrote the report"],
  output_guard: ["Checking the report against its evidence…", "Checked the report against its evidence"],
};

function stepWords(step: Step): string {
  const words = (step.tool && TOOL_WORDS[step.tool]) || NODE_WORDS[step.node];
  const done = step.status !== "running" && step.status !== "pending";
  if (words) return done ? words[1] : words[0];
  return step.tool ?? step.node;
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
      <span className="font-mono text-sm text-muted">{duration(total)}</span>
      {run.state === "running" && quiet > QUIET_SECONDS && (
        <p className="m-0 w-full text-sm text-muted">
          The first run after a quiet spell can take a minute or two while the model loads.
        </p>
      )}
    </>
  );
}

/** A run (DS-92): its live timeline, the report, and what the guardrails decided. */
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

  if (run.isPending) {
    return (
      <p className="flex items-center gap-2 text-muted">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> Loading…
      </p>
    );
  }
  if (run.error) {
    return (
      <p role="alert" className="error">
        {run.error.message}
      </p>
    );
  }
  const r = run.data;
  const finished = Boolean(r.finished_at);
  const decisions = r.guard_decisions ?? [];
  return (
    <div className="mx-auto max-w-5xl">
      <Link to="/runs" className="inline-flex items-center gap-1 text-sm text-muted no-underline hover:text-fg">
        <ArrowLeft className="h-4 w-4" aria-hidden /> Runs
      </Link>

      <header className="mt-4">
        <p className="m-0 font-mono text-xs tracking-widest text-accent uppercase">Assessment</p>
        <h1 className="mt-2 mb-0 flex flex-wrap items-baseline gap-x-3 font-mono text-3xl font-semibold tracking-tight">
          {r.package}
          <span className="text-xl font-normal text-muted">{r.version ?? "(latest)"}</span>
        </h1>
        {r.question && (
          <p className="mt-3 mb-0 max-w-3xl border-l-2 border-accent/50 pl-3 text-muted italic">
            “{r.question}”
          </p>
        )}
        <div className="mt-4 flex flex-wrap items-center gap-x-3 gap-y-2">
          <State state={r.state} />
          {!finished && <Progress run={r} />}
          {/* The report says it itself when its AI part was refused; otherwise, why in plain words. */}
          {r.state_reason && !(r.has_report && ending(r.state_reason) === "report_refused") && (
            <span className="text-sm text-muted">{friendlyReason(r.state_reason)}</span>
          )}
          {r.model && (
            <span className="inline-flex items-center gap-1.5 text-sm text-muted">
              <Cpu className="h-4 w-4" aria-hidden />
              <span className="font-mono">{r.model.model}</span>
              <span>({r.model.provider})</span>
            </span>
          )}
          {!r.mine && r.owner_username && (
            <span className="inline-flex items-center gap-1.5 text-sm text-muted">
              <User className="h-4 w-4" aria-hidden /> {r.owner_username}
            </span>
          )}
          {!finished && r.mine && (
            <Button variant="outline" size="sm" className="ml-auto" onClick={() => cancel.mutate()}
                    disabled={cancel.isPending}>
              Cancel
            </Button>
          )}
        </div>
        {cancel.error && (
          <p role="alert" className="error">
            {cancel.error.message}
          </p>
        )}
      </header>

      <div className="mt-8 grid gap-6 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <div className="grid content-start gap-6">
          {r.has_report && <Report runId={id} decisions={decisions} />}
          <Card className="p-6">
            <h2 className="m-0 text-base font-semibold">Steps</h2>
            <Timeline run={r} finished={finished} />
          </Card>
        </div>
        <Guardrails decisions={decisions} finished={finished} runId={id} hasReport={r.has_report} />
      </div>
    </div>
  );
}

function Timeline({ run, finished }: { run: RunDetail; finished: boolean }) {
  if (run.steps.length === 0) {
    return (
      <p className="mt-3 mb-0 text-sm text-muted">
        {finished ? "No tool was called." : "Waiting for the first step…"}
      </p>
    );
  }
  return (
    <ol className="relative m-0 mt-4 list-none p-0" aria-live="polite">
      {run.steps.map((s, i) => (
        <TimelineItem key={`${s.step}-${s.tool}-${i}`} id={`step-${s.step}`} icon={<StepIcon status={s.status} />}
                      last={i === run.steps.length - 1 && finished}>
          <div className="flex flex-wrap items-baseline gap-x-2">
            <span className="text-sm text-fg">{stepWords(s)}</span>
            {s.tool && <code className="font-mono text-xs text-muted">{s.tool}</code>}
            <span className="ml-auto font-mono text-xs text-muted">step {s.step}</span>
          </div>
          {s.error && <p className="m-0 mt-1 text-sm text-avoid">{s.error}</p>}
        </TimelineItem>
      ))}
      {!finished && (
        <TimelineItem icon={<Loader2 className="h-4 w-4 animate-spin text-accent" aria-hidden />} last>
          <span className="text-sm text-muted">Working…</span>
        </TimelineItem>
      )}
    </ol>
  );
}

function TimelineItem(props: { id?: string; icon: ReactNode; last?: boolean; children: ReactNode }) {
  return (
    <li id={props.id} className="relative flex scroll-mt-24 gap-3 pb-4 last:pb-0">
      {!props.last && <span className="absolute top-6 bottom-0 left-[11px] w-px bg-line" aria-hidden />}
      <span className="relative grid h-6 w-6 shrink-0 place-items-center rounded-full border border-line bg-panel">
        {props.icon}
      </span>
      <div className="min-w-0 flex-1 pt-0.5">{props.children}</div>
    </li>
  );
}

function StepIcon({ status }: { status: string }) {
  const label = <span className="sr-only">{status}</span>;
  if (status === "completed")
    return <span className="text-clear"><Check className="h-3.5 w-3.5" aria-hidden />{label}</span>;
  if (status === "failed")
    return <span className="text-avoid"><X className="h-3.5 w-3.5" aria-hidden />{label}</span>;
  if (status === "running" || status === "pending")
    return <span className="text-accent"><Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />{label}</span>;
  if (status === "skipped")
    return <span className="text-muted"><MinusCircle className="h-3.5 w-3.5" aria-hidden />{label}</span>;
  return <span className={cn("text-muted")}><Circle className="h-3 w-3" aria-hidden />{label}</span>;
}
