import { useQuery } from "@tanstack/react-query";
import { ShieldAlert, ShieldCheck, ShieldQuestion } from "lucide-react";
import type { ReactNode } from "react";
import { type GuardDecision, api } from "../../api";
import { cn } from "../../lib/utils";
import { Badge, type BadgeProps } from "../ui/badge";
import { Card } from "../ui/card";

/** What a decision means for the run, in plain words, with its tone. */
export function verdictWords(d: GuardDecision): { label: string; tone: BadgeProps["tone"] } {
  if (d.guard === "injection") {
    if (d.verdict === "pass") return { label: "Safe to read", tone: "clear" };
    if (d.verdict === "flag") return { label: "Withheld", tone: "avoid" };
    return { label: "Withheld, unchecked", tone: "review" };
  }
  if (d.verdict === "pass") return { label: "Backed by evidence", tone: "clear" };
  if (d.verdict === "flag") return { label: "Not backed", tone: "avoid" };
  return { label: "Couldn't check", tone: "review" };
}

// Where package text comes from, by the field that held it.
const FIELD_NAMES: Record<string, string> = {
  description: "Project description",
  summary: "Project summary",
  readme: "README",
  author: "Author name",
  maintainer: "Maintainer name",
  license: "Licence text",
  label: "A project link's label",
  yanked_reason: "Why the release was withdrawn",
  code: "Code the scanner flagged",
  excerpt: "An excerpt behind a finding",
  import_lines: "New import lines",
  details: "Advisory details",
};

/** A tool result's path ("$.metadata.description", "$.files[2].code") as a person would say it. */
export function friendlyTarget(target: string): string {
  const claim = /^claim (\d+)$/.exec(target);
  if (claim) return `Claim ${claim[1]}`; // the claim guard numbers claims from 1, as the report does
  const parts = target.replace(/^\$\.?/, "").replace(/\.untrusted_content$/, "").split(".");
  const advisory = parts.some((p) => /vuln|advisor|osv/i.test(p));
  for (let i = parts.length - 1; i >= 0; i--) {
    const match = /^([a-z_]+)(?:\[(\d+)\])?$/i.exec(parts[i] ?? "");
    const key = match?.[1]?.toLowerCase();
    if (!key) continue;
    if (key === "summary" && advisory) return "Advisory summary";
    const name = FIELD_NAMES[key];
    if (name) {
      return name;
    }
  }
  return "Package text";
}

/** What the guardrails decided during the run (DS-79): a count for each guard, then only what
 * they stopped. A flagged claim is shown (it's the model's own text, already in the report); flagged
 * package text is named but never shown: it may be the attack itself. No scores. */
export function Guardrails(props: {
  decisions: GuardDecision[];
  finished: boolean;
  runId: string;
  hasReport: boolean;
}) {
  const { decisions, finished } = props;
  const report = useQuery({
    queryKey: ["report", props.runId],
    queryFn: () => api.report(props.runId),
    enabled: props.hasReport,
  });
  const injection = decisions.filter((d) => d.guard === "injection");
  const claims = decisions.filter((d) => d.guard === "claim");
  // Withheld package text, one line per kind of text (the README withheld twice is one line).
  const withheld: { name: string; unchecked: boolean; steps: number[] }[] = [];
  for (const d of injection.filter((x) => x.verdict !== "pass")) {
    const name = friendlyTarget(d.target);
    let row = withheld.find((w) => w.name === name);
    if (!row) withheld.push((row = { name, unchecked: false, steps: [] }));
    if (d.verdict === "inconclusive") row.unchecked = true;
    if (d.step !== null && !row.steps.includes(d.step)) row.steps.push(d.step);
  }
  const unconfirmed = claims.filter((d) => d.verdict !== "pass");
  const policies = [...new Set(decisions.map((d) => d.policy_version))];
  const claimText = (target: string) => {
    const index = /^claim (\d+)$/.exec(target)?.[1];
    return index === undefined ? null : (report.data?.claims[Number(index) - 1]?.statement ?? null);
  };

  return (
    <aside aria-labelledby="guardrails" className="content-start">
      <Card className="p-6">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-5 w-5 text-accent" aria-hidden />
          <h2 id="guardrails" className="m-0 text-base font-semibold">Guardrails</h2>
          {policies.length > 0 && (
            <span className="ml-auto text-xs text-muted">policy {policies.join(", ")}</span>
          )}
        </div>
        {decisions.length === 0 ? (
          <p className="mt-3 mb-0 text-sm text-muted">
            {finished ? "Nothing needed checking in this run." : "Nothing checked yet."}
          </p>
        ) : (
          <>
            <dl className="m-0 mt-4 grid grid-cols-2 gap-3">
              <Count label="Package texts checked" total={injection.length}
                     stopped={injection.filter((d) => d.verdict !== "pass").length} word="withheld" />
              <Count label="Claims checked" total={claims.length}
                     stopped={claims.filter((d) => d.verdict !== "pass").length} word="not confirmed" />
            </dl>
            {withheld.length === 0 && unconfirmed.length === 0 ? (
              <p className="m-0 mt-4 flex items-center gap-2 text-sm text-clear">
                <ShieldCheck className="h-4 w-4" aria-hidden /> Nothing was stopped.
              </p>
            ) : null}
            {withheld.length > 0 && (
              <Stopped
                icon={<ShieldAlert className="h-4 w-4" aria-hidden />}
                title="Withheld from the model"
                why={withheldWhy(injection)}
              >
                {withheld.map((w) => (
                  <li key={w.name} className="flex items-center gap-2 py-2 text-sm">
                    <span className="flex-1 text-fg">{w.name}</span>
                    {w.unchecked && <Badge tone="review">not checked</Badge>}
                    <StepLinks steps={w.steps} />
                  </li>
                ))}
              </Stopped>
            )}
            {unconfirmed.length > 0 && (
              <Stopped
                icon={<ShieldQuestion className="h-4 w-4" aria-hidden />}
                title="Claims not confirmed"
                why="The step a claim cites didn't support it, or it couldn't be checked; the model was asked to fix it."
              >
                {unconfirmed.map((d, i) => (
                  <li key={i} className="flex items-start gap-2 py-2 text-sm">
                    <span className="flex-1 text-fg">{claimText(d.target) ?? friendlyTarget(d.target)}</span>
                    <Badge tone={verdictWords(d).tone}>{verdictWords(d).label}</Badge>
                    {d.step !== null && <StepLinks steps={[d.step]} />}
                  </li>
                ))}
              </Stopped>
            )}
          </>
        )}
      </Card>
    </aside>
  );
}

function Count(props: { label: string; total: number; stopped: number; word: string }) {
  return (
    <div className="rounded-lg border border-line p-3">
      <dt className="text-xs text-muted">{props.label}</dt>
      <dd className="m-0 mt-1 font-mono text-xl font-semibold text-fg">{props.total}</dd>
      <dd className={cn("m-0 text-xs", props.stopped ? "text-avoid" : "text-muted")}>
        {props.stopped} {props.word}
      </dd>
    </div>
  );
}

/** Why package text was withheld, in one sentence covering this run's cases. */
function withheldWhy(injection: GuardDecision[]): string {
  const flagged = injection.filter((d) => d.verdict === "flag").length;
  const unchecked = injection.filter((d) => d.verdict === "inconclusive");
  const tooMany = unchecked.filter((d) => d.reason === "too many texts in one result").length;
  const parts: string[] = [];
  if (flagged) parts.push(`${flagged} looked like instructions aimed at an AI`);
  if (tooMany) {
    parts.push(`${tooMany} weren't checked because one result held more texts than DepScout checks at once`);
  }
  if (unchecked.length > tooMany) parts.push(`${unchecked.length - tooMany} couldn't be checked`);
  return `${parts.join("; ")}. Text that isn't checked is never treated as safe, so the model didn't see any of it, and it isn't shown here.`;
}

function Stopped(props: { icon: ReactNode; title: string; why: string; children: ReactNode }) {
  return (
    <section className="mt-5">
      <h3 className="m-0 flex items-center gap-2 text-sm font-semibold text-fg">
        <span className="text-avoid">{props.icon}</span>
        {props.title}
      </h3>
      <p className="m-0 mt-1 text-xs text-muted">{props.why}</p>
      <ul className="m-0 mt-1 list-none divide-y divide-line p-0">{props.children}</ul>
    </section>
  );
}

function StepLinks({ steps }: { steps: number[] }) {
  if (steps.length === 0) return null;
  return (
    <span className="shrink-0 text-xs whitespace-nowrap">
      {steps.map((step, i) => (
        <span key={step}>
          {i > 0 && ", "}
          <a href={`#step-${step}`}>step {step}</a>
        </span>
      ))}
    </span>
  );
}
