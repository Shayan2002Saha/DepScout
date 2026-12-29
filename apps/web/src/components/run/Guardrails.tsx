import { ShieldAlert, ShieldCheck, ShieldQuestion } from "lucide-react";
import type { GuardDecision } from "../../api";
import { Badge, type BadgeProps } from "../ui/badge";
import { Card } from "../ui/card";

/** What a decision means for the run, in plain words, with its tone. */
export function verdictWords(d: GuardDecision): { label: string; tone: BadgeProps["tone"] } {
  if (d.guard === "injection") {
    if (d.verdict === "pass") return { label: "shown to the model", tone: "clear" };
    if (d.verdict === "flag") return { label: "withheld", tone: "avoid" };
    return { label: "withheld, not scored", tone: "review" };
  }
  if (d.verdict === "pass") return { label: "supported", tone: "clear" };
  if (d.verdict === "flag") return { label: "not supported", tone: "avoid" };
  return { label: "undecided", tone: "review" };
}

function score(d: GuardDecision): string {
  if (d.probability === null) return d.reason ?? "no score";
  const from = d.source === "logprobs" ? "from log-probabilities" : "as the model stated it";
  const rule = d.guard === "injection" ? `withheld at ${d.threshold} or more` : `rejected below ${d.threshold}`;
  return `score ${d.probability.toFixed(2)} ${from}; ${rule}`;
}

/** The guard decisions made during the run (DS-79, Phase 4 made visible): never the judged text,
 * only what was judged (a path in a tool result, or a claim), the verdict and why. */
export function Guardrails({ decisions, finished }: { decisions: GuardDecision[]; finished: boolean }) {
  const injection = decisions.filter((d) => d.guard === "injection");
  const claims = decisions.filter((d) => d.guard === "claim");
  const withheld = injection.filter((d) => d.verdict !== "pass").length;
  const unsupported = claims.filter((d) => d.verdict === "flag").length;
  const undecided = claims.filter((d) => d.verdict === "inconclusive").length;
  const policies = [...new Set(decisions.map((d) => d.policy_version))];

  return (
    <aside aria-labelledby="guardrails" className="content-start">
      <Card className="p-6">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-5 w-5 text-accent" aria-hidden />
          <h2 id="guardrails" className="m-0 text-base font-semibold">Guardrails</h2>
          {policies.length > 0 && (
            <span className="ml-auto font-mono text-xs text-muted">policy {policies.join(", ")}</span>
          )}
        </div>
        <p className="mt-2 mb-0 text-sm text-muted">
          Package text is judged before the model sees it; each claim is judged against the step it
          cites. Only the verdicts are shown here, never the text judged.
        </p>

        {decisions.length === 0 ? (
          <p className="mt-4 mb-0 text-sm text-muted">
            {finished ? "No guard decisions were needed in this run." : "None yet."}
          </p>
        ) : (
          <>
            <dl className="mt-5 grid grid-cols-2 gap-3">
              <Tally icon={<ShieldAlert className="h-4 w-4" aria-hidden />} label="Package text withheld"
                     value={`${withheld} of ${injection.length}`} alert={withheld > 0} />
              <Tally icon={<ShieldQuestion className="h-4 w-4" aria-hidden />} label="Claims not supported"
                     value={`${unsupported} of ${claims.length}`} alert={unsupported > 0}
                     note={undecided ? `${undecided} undecided` : undefined} />
            </dl>
            <ul className="m-0 mt-5 grid list-none gap-3 p-0">
              {decisions.map((d, i) => {
                const verdict = verdictWords(d);
                return (
                  <li key={i} className="rounded-lg border border-line bg-bg/40 p-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-medium">
                        {d.guard === "injection" ? "Instructions to an AI?" : "Claim supported?"}
                      </span>
                      <Badge tone={verdict.tone} className="ml-auto">{verdict.label}</Badge>
                    </div>
                    <div className="mt-1 flex flex-wrap gap-x-2 font-mono text-xs text-muted">
                      <span className="break-all">{target(d)}</span>
                      {d.step !== null && (
                        <a href={`#step-${d.step}`} className="text-accent">step {d.step}</a>
                      )}
                    </div>
                    <p className="m-0 mt-1 text-xs text-muted">{score(d)}</p>
                  </li>
                );
              })}
            </ul>
          </>
        )}
      </Card>
    </aside>
  );
}

/** "claim 0" reads as "claim 1", as the report numbers its claims; paths stay as they are. */
function target(d: GuardDecision): string {
  const claim = /^claim (\d+)$/.exec(d.target);
  return claim ? `claim ${Number(claim[1]) + 1}` : d.target;
}

function Tally(props: { icon: React.ReactNode; label: string; value: string; alert: boolean; note?: string }) {
  return (
    <div className="rounded-lg border border-line p-3">
      <dt className="flex items-center gap-1.5 text-xs text-muted">{props.icon}{props.label}</dt>
      <dd className={`m-0 mt-1 font-mono text-lg font-semibold ${props.alert ? "text-avoid" : "text-fg"}`}>
        {props.value}
      </dd>
      {props.note && <dd className="m-0 text-xs text-review">{props.note}</dd>}
    </div>
  );
}
