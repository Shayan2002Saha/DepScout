import { ArrowRight } from "lucide-react";
import { Link } from "react-router";
import type { RunSummary } from "../../api";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../ui/table";
import { OutcomeBadge, StateBadge, Submitted } from "./labels";

function PackageLink({ run }: { run: RunSummary }) {
  return (
    <Link to={`/runs/${run.id}`} className="font-mono text-sm font-medium text-fg no-underline hover:text-accent hover:underline">
      {run.package}{" "}
      {run.version ? (
        <span className="text-muted">{run.version}</span>
      ) : (
        <span className="font-sans text-xs text-muted">(latest)</span>
      )}
    </Link>
  );
}

function member(run: RunSummary): string | null {
  // Runs from before DS-93 have no recorded username (only a Keycloak ID, which isn't a name).
  return run.mine ? null : (run.owner_username ?? "not recorded");
}

/** The runs: a table from tablet width up, cards at phone width (DS-93). */
export function RunList({ runs, showMember }: { runs: RunSummary[]; showMember: boolean }) {
  return (
    <>
      <div className="hidden sm:block">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Package</TableHead>
              {showMember && <TableHead>Member</TableHead>}
              <TableHead>State</TableHead>
              <TableHead>Outcome</TableHead>
              <TableHead>Submitted</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {runs.map((run) => (
              <TableRow key={run.id} className="transition-colors last:border-0 hover:bg-panel-raised">
                <TableCell>
                  <PackageLink run={run} />
                </TableCell>
                {showMember && (
                  <TableCell className="text-muted">{member(run) ?? <span>you</span>}</TableCell>
                )}
                <TableCell>
                  <StateBadge state={run.state} />
                </TableCell>
                <TableCell>
                  <OutcomeBadge outcome={run.outcome} />
                </TableCell>
                <TableCell>
                  <Submitted iso={run.created_at} />
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      <ul className="m-0 flex list-none flex-col gap-3 p-0 sm:hidden">
        {runs.map((run) => (
          <li key={run.id} className="rounded-xl border border-line bg-panel p-4">
            <div className="flex items-start justify-between gap-3">
              <PackageLink run={run} />
              <ArrowRight className="mt-0.5 h-4 w-4 shrink-0 text-muted" aria-hidden />
            </div>
            {member(run) && <p className="m-0 mt-1 text-xs text-muted">by {member(run)}</p>}
            <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
              <StateBadge state={run.state} />
              <OutcomeBadge outcome={run.outcome} />
              <span className="ml-auto">
                <Submitted iso={run.created_at} />
              </span>
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}
