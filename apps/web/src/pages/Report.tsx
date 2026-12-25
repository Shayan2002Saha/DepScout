import { useQuery } from "@tanstack/react-query";
import { type Outcome, api } from "../api";
import { safeHttpUrl } from "../links";

const OUTCOMES: Record<Outcome, { label: string; note: string }> = {
  avoid: { label: "Avoid", note: "Don't use this release." },
  adopt_with_caution: {
    label: "Adopt with caution",
    note: "Usable, with findings to weigh first.",
  },
  no_blocking_findings: {
    label: "No blocking findings",
    note: "The checks that completed found nothing blocking. This is not a safety guarantee.",
  },
  needs_review: {
    label: "Needs review",
    note: "A person should look: an essential check didn't complete, or the evidence is unclear.",
  },
};

export function Report({ runId }: { runId: string }) {
  const report = useQuery({ queryKey: ["report", runId], queryFn: () => api.report(runId) });
  if (report.isPending) return <p>Loading the report…</p>;
  if (report.error) return <p className="error">{report.error.message}</p>;
  const r = report.data;
  const outcome = OUTCOMES[r.outcome];
  return (
    <section className="report" aria-label="Report">
      <h2>Report</h2>
      <p className={`outcome outcome-${r.outcome}`}>
        <strong>{outcome?.label ?? r.outcome}</strong>
        <span>{outcome?.note}</span>
      </p>
      <p className="muted">
        DepScout's fixed rules (version {r.rules_version}) set the minimum:{" "}
        <strong>{OUTCOMES[r.floor]?.label ?? r.floor}</strong>. The report can be stricter, never
        looser.
      </p>
      {r.model_report_rejected && (
        <p className="warning">
          The model's report didn't pass DepScout's checks, so this rests on the rules alone.
        </p>
      )}

      {/* Written by the model from tool results that include package authors' own text, so
          it's shown as a quotation, as plain text only, never as HTML. */}
      <figure className="model-text">
        <figcaption>Written by the model from the evidence; check the links.</figcaption>
        <blockquote>
          <p>{r.summary}</p>
          {r.claims.length > 0 && (
            <ul className="claims">
              {r.claims.map((claim, index) => {
                const link = safeHttpUrl(claim.source_url);
                return (
                  <li key={index}>
                    {claim.statement}{" "}
                    <a className="step-ref" href={`#step-${claim.step}`}>
                      (step {claim.step})
                    </a>
                    {/* Only a real web address is shown; anything else the model put there
                        (a finding's title, a javascript: link) is left out (DS-71). The step
                        reference above still leads to the evidence. */}
                    {link && (
                      <>
                        {" "}
                        <a href={link} target="_blank" rel="noopener noreferrer nofollow"
                           className="evidence">
                          {link}
                        </a>
                      </>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </blockquote>
      </figure>
    </section>
  );
}
