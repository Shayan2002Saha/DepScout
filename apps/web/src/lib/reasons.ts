// Why a run ended the way it did, in plain words. The agent's own reasons are written for the
// logs and for the model ("invalid report: submit_report: claims/2/source_url: …"); people get
// what happened and what it means. The full reason stays in the run's record.

const RULES_ALONE = "so the outcome rests on DepScout's fixed rules alone.";

/** The kind of ending, for deciding what else the page needs to say. */
export type Ending = "report_refused" | "other";

export function ending(reason: string): Ending {
  return /report|claim|source_url|link|cites step|looser than|recommends|unchecked/i.test(reason)
    ? "report_refused"
    : "other";
}

export function friendlyReason(reason: string | null): string | null {
  if (!reason) return null;
  const r = reason.toLowerCase();
  if (r.includes("time budget")) return `It ran out of time, ${RULES_ALONE}`;
  if (r.includes("token budget")) return `It reached its usage limit, ${RULES_ALONE}`;
  if (r.includes("couldn't be reached")) return `The AI model couldn't be reached, ${RULES_ALONE}`;
  if (r.includes("sign-in ended") || r.includes("authorization ended")) {
    return `Your sign-in ended before it finished, ${RULES_ALONE}`;
  }
  if (r.includes("couldn't be queued")) return "It couldn't be started. Submit it again.";
  if (ending(reason) === "report_refused") {
    return `The AI's report didn't pass DepScout's checks, ${RULES_ALONE}`;
  }
  return reason.charAt(0).toUpperCase() + reason.slice(1);
}
