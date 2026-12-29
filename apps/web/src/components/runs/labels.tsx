import type { Outcome } from "../../api";
import { Badge, type BadgeProps } from "../ui/badge";

// The Runs page's words and colours for a run's state and its report's outcome (DS-93).
type Tone = NonNullable<BadgeProps["tone"]>;

export const STATES: { value: string; label: string; tone: Tone }[] = [
  { value: "queued", label: "Queued", tone: "accent" },
  { value: "running", label: "Running", tone: "accent" },
  { value: "waiting_on_tool", label: "Running a check", tone: "accent" },
  { value: "guarding", label: "Checking the report", tone: "accent" },
  { value: "succeeded", label: "Finished", tone: "neutral" },
  { value: "needs_review", label: "Needs review", tone: "review" },
  { value: "failed", label: "Failed", tone: "avoid" },
  { value: "cancelled", label: "Cancelled", tone: "neutral" },
];

export const OUTCOMES: { value: Outcome; label: string; tone: Tone }[] = [
  { value: "avoid", label: "Avoid", tone: "avoid" },
  { value: "adopt_with_caution", label: "Adopt with caution", tone: "caution" },
  { value: "no_blocking_findings", label: "No blocking findings", tone: "clear" },
  { value: "needs_review", label: "Needs review", tone: "review" },
];

export function StateBadge({ state }: { state: string }) {
  const known = STATES.find((s) => s.value === state);
  return <Badge tone={known?.tone ?? "neutral"}>{known?.label ?? state}</Badge>;
}

export function OutcomeBadge({ outcome }: { outcome: Outcome | null }) {
  const known = OUTCOMES.find((o) => o.value === outcome);
  if (!known) return <span className="text-xs text-muted">no report</span>;
  return <Badge tone={known.tone}>{known.label}</Badge>;
}

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["week", 7 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
  ["minute", 60],
];

/** "3 hours ago", "yesterday", "just now". */
export function relative(iso: string, now = Date.now()): string {
  const seconds = (new Date(iso).getTime() - now) / 1000;
  const format = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
  for (const [unit, size] of UNITS) {
    if (Math.abs(seconds) >= size) return format.format(Math.round(seconds / size), unit);
  }
  return "just now";
}

/** When a run was submitted: relative, with the exact time on hover. */
export function Submitted({ iso }: { iso: string }) {
  return (
    <time dateTime={iso} title={new Date(iso).toLocaleString()} className="whitespace-nowrap text-muted">
      {relative(iso)}
    </time>
  );
}
