import { useQuery } from "@tanstack/react-query";
import { CircleAlert, Eye, Loader2, ShieldCheck, ShieldX, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import { type GuardDecision, type Outcome, api } from "../api";
import { verdictWords } from "../components/run/Guardrails";
import { Badge } from "../components/ui/badge";
import { Card } from "../components/ui/card";
import { safeHttpUrl } from "../links";
import { cn } from "../lib/utils";

type Tone = "avoid" | "caution" | "clear" | "review";

const OUTCOMES: Record<Outcome, { label: string; note: string; tone: Tone; icon: ReactNode }> = {
  avoid: {
    label: "Avoid",
    note: "Don't use this release.",
    tone: "avoid",
    icon: <ShieldX className="h-6 w-6" aria-hidden />,
  },
  adopt_with_caution: {
    label: "Adopt with caution",
    note: "Usable, with findings to weigh first.",
    tone: "caution",
    icon: <TriangleAlert className="h-6 w-6" aria-hidden />,
  },
  no_blocking_findings: {
    label: "No blocking findings",
    note: "The checks that completed found nothing blocking. This is not a safety guarantee.",
    tone: "clear",
    icon: <ShieldCheck className="h-6 w-6" aria-hidden />,
  },
  needs_review: {
    label: "Needs review",
    note: "A person should look: an essential check didn't complete, or the evidence is unclear.",
    tone: "review",
    icon: <Eye className="h-6 w-6" aria-hidden />,
  },
};

const PANEL: Record<Tone, string> = {
  avoid: "border-avoid/40 bg-avoid/10 text-avoid",
  caution: "border-caution/40 bg-caution/10 text-caution",
  clear: "border-clear/40 bg-clear/10 text-clear",
  review: "border-review/40 bg-review/10 text-review",
};

/** The run's report: the outcome and the rules' minimum, then the model's text and claims, each
 * with the step behind it and the claim guard's verdict. */
export function Report({ runId, decisions = [] }: { runId: string; decisions?: GuardDecision[] }) {
  const report = useQuery({ queryKey: ["report", runId], queryFn: () => api.report(runId) });
  if (report.isPending) {
    return (
      <p className="flex items-center gap-2 text-muted">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> Loading the report…
      </p>
    );
  }
  if (report.error) {
    return (
      <p role="alert" className="error">
        {report.error.message}
      </p>
    );
  }
  const r = report.data;
  const outcome = OUTCOMES[r.outcome];
  const floor = OUTCOMES[r.floor];
  const stricter = r.outcome !== r.floor;
  const claimCheck = (index: number) =>
    decisions.find((d) => d.guard === "claim" && d.target === `claim ${index}`);

  return (
    <section aria-labelledby="report" className="grid gap-4">
      <h2 id="report" className="sr-only">Report</h2>
      <div className={cn("flex gap-4 rounded-2xl border p-5", PANEL[outcome?.tone ?? "review"])}>
        <span className="mt-0.5">{outcome?.icon}</span>
        <div className="min-w-0">
          <p className="m-0 text-xs font-medium tracking-widest uppercase opacity-80">Outcome</p>
          <p className="m-0 mt-1 text-2xl font-semibold">{outcome?.label ?? r.outcome}</p>
          <p className="m-0 mt-1 text-sm text-fg">{outcome?.note}</p>
          <p className="m-0 mt-3 text-sm text-muted">
            DepScout's fixed rules (version <span className="font-mono">{r.rules_version}</span>) set
            the minimum: <strong className="text-fg">{floor?.label ?? r.floor}</strong>.{" "}
            {stricter
              ? "The agent found reason to be stricter."
              : "The report can be stricter, never looser."}
          </p>
        </div>
      </div>

      {r.model_report_rejected && (
        <div role="note" className="flex gap-3 rounded-xl border border-caution/40 bg-caution/10 p-4 text-sm">
          <CircleAlert className="mt-0.5 h-5 w-5 shrink-0 text-caution" aria-hidden />
          <p className="m-0 text-fg">
            The model's report didn't pass DepScout's checks twice (a claim its evidence didn't
            show, a link not in the cited step, or an outcome below the rules), so this rests on the
            rules alone.
          </p>
        </div>
      )}

      {/* Written by the model from tool results that include package authors' own text, so
          it's shown as a quotation, as plain text only, never as HTML. */}
      <Card className="p-6">
        <figure className="m-0">
          <figcaption className="text-xs text-muted">
            Written by the model from the evidence; check the links.
          </figcaption>
          <blockquote className="m-0 mt-3 border-l-2 border-accent/50 pl-4">
            <p className="m-0 leading-relaxed whitespace-pre-wrap">{r.summary}</p>
          </blockquote>
          {r.claims.length > 0 && (
            <ol className="m-0 mt-5 grid list-none gap-3 p-0">
              {r.claims.map((claim, index) => {
                const link = safeHttpUrl(claim.source_url);
                const check = claimCheck(index);
                const verdict = check ? verdictWords(check) : null;
                return (
                  <li key={index} className="rounded-lg border border-line bg-bg/40 p-3 text-sm">
                    <div className="flex gap-2">
                      <span className="font-mono text-xs text-muted">{index + 1}.</span>
                      <span className="min-w-0 flex-1">{claim.statement}</span>
                      {verdict && <Badge tone={verdict.tone} className="self-start">{verdict.label}</Badge>}
                    </div>
                    <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 pl-5 text-xs">
                      <a className="font-mono" href={`#step-${claim.step}`}>
                        (step {claim.step})
                      </a>
                      {/* Only a real web address is shown; anything else the model put there
                          (a finding's title, a javascript: link) is left out (DS-71). The step
                          reference still leads to the evidence. */}
                      {link && (
                        <a href={link} target="_blank" rel="noopener noreferrer nofollow"
                           className="break-all">
                          {link}
                        </a>
                      )}
                    </div>
                  </li>
                );
              })}
            </ol>
          )}
        </figure>
      </Card>
    </section>
  );
}
