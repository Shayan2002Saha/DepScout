import { useInfiniteQuery } from "@tanstack/react-query";
import { Search, X } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useSession } from "../App";
import { type Outcome, type RunFilter, type RunScope, api } from "../api";
import { Field, NativeSelect, Segmented } from "../components/runs/Filters";
import { RunList } from "../components/runs/RunList";
import { OUTCOMES, STATES } from "../components/runs/labels";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";

export const PAGE_SIZE = 20;
const DEBOUNCE_MS = 300;
const TEXT_MAX = 255; // the App API's limit on package and member

const VIEWS: { value: RunScope; label: string }[] = [
  { value: "mine", label: "Mine" },
  { value: "team", label: "Team" },
  { value: "all", label: "All" },
];
// The URL's search parts besides the view: clearing the filters drops these.
const FILTER_KEYS = ["package", "member", "state", "outcome", "from", "to"] as const;

/** Midnight (local time) of a YYYY-MM-DD day, plus some days, as an ISO datetime. */
function dayStart(day: string, plus = 0): string | undefined {
  const date = new Date(`${day}T00:00:00`);
  if (Number.isNaN(date.getTime())) return undefined;
  date.setDate(date.getDate() + plus);
  return date.toISOString();
}

/** A text box whose value reaches the URL a moment after the typing stops. */
function useDebouncedParam(key: string, params: URLSearchParams, setParams: ReturnType<typeof useSearchParams>[1]) {
  const fromUrl = params.get(key) ?? "";
  const [text, setText] = useState(fromUrl);
  useEffect(() => {
    if (text.trim() === fromUrl) return;
    const timer = setTimeout(() => {
      setParams((current) => {
        const next = new URLSearchParams(current);
        if (text.trim()) next.set(key, text.trim());
        else next.delete(key);
        return next;
      }, { replace: true });
    }, DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [text, fromUrl, key, setParams]);
  return [text, setText] as const;
}

export function Runs() {
  const session = useSession();
  const teamAdmin = session.user.admin_of.length > 0;
  const [params, setParams] = useSearchParams();
  const [packageText, setPackageText] = useDebouncedParam("package", params, setParams);
  const [memberText, setMemberText] = useDebouncedParam("member", params, setParams);

  const requested = params.get("view") as RunScope | null;
  const view: RunScope = teamAdmin && requested && VIEWS.some((v) => v.value === requested) ? requested : "all";
  const outcome = OUTCOMES.find((o) => o.value === params.get("outcome"))?.value;
  const state = STATES.find((s) => s.value === params.get("state"))?.value;
  const from = params.get("from") ?? "";
  const to = params.get("to") ?? "";
  const filter: RunFilter = {
    scope: view === "all" ? undefined : view, // "all" is the App API's default
    package: params.get("package") ?? undefined,
    member: teamAdmin ? (params.get("member") ?? undefined) : undefined,
    state,
    outcome: outcome as Outcome | undefined,
    since: from ? dayStart(from) : undefined,
    until: to ? dayStart(to, 1) : undefined, // the whole "to" day
    limit: PAGE_SIZE,
  };
  const filtering = FILTER_KEYS.some((key) => params.get(key));

  const runs = useInfiniteQuery({
    queryKey: ["runs", filter],
    queryFn: ({ pageParam }) => api.runs({ ...filter, ...pageParam }),
    initialPageParam: {} as Pick<RunFilter, "before" | "before_id">,
    getNextPageParam: (last) => {
      const end = last[last.length - 1];
      return last.length < PAGE_SIZE || !end ? undefined : { before: end.created_at, before_id: end.id };
    },
  });
  const rows = runs.data?.pages.flat() ?? [];

  function set(key: string, value: string) {
    setParams((current) => {
      const next = new URLSearchParams(current);
      if (value) next.set(key, value);
      else next.delete(key);
      return next;
    }, { replace: true });
  }

  function clearFilters() {
    setPackageText("");
    setMemberText("");
    setParams((current) => {
      const next = new URLSearchParams(current);
      for (const key of FILTER_KEYS) next.delete(key);
      return next;
    }, { replace: true });
  }

  return (
    <div className="flex flex-col gap-6">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="m-0 mb-2 font-mono text-xs tracking-widest text-accent uppercase">History</p>
          <h1 className="m-0">
            Your <span className="headline-gradient">runs</span>
          </h1>
          <p className="m-0 mt-2 max-w-2xl text-muted">
            {teamAdmin
              ? "Every assessment you've asked for, and your team members' runs. Search by package, member, state or outcome."
              : "Every assessment you've asked for. Search by package, state or outcome, and open one for its report."}
          </p>
        </div>
        {teamAdmin && (
          <Segmented label="Whose runs" options={VIEWS} value={view} onChange={(v) => set("view", v === "all" ? "" : v)} />
        )}
      </header>

      <section
        aria-label="Search runs"
        className="rounded-xl border border-line bg-panel p-4 [box-shadow:var(--card-shadow)] sm:p-5"
      >
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <Field label="Package" htmlFor="runs-package">
            <div className="relative">
              <Search className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-muted" aria-hidden />
              <Input id="runs-package" type="search" value={packageText} maxLength={TEXT_MAX}
                     onChange={(e) => setPackageText(e.target.value)} placeholder="requests"
                     autoComplete="off" spellCheck={false} className="pl-9 font-mono" />
            </div>
          </Field>
          {teamAdmin && (
            <Field label="Member" htmlFor="runs-member">
              <Input id="runs-member" type="search" value={memberText} maxLength={TEXT_MAX}
                     onChange={(e) => setMemberText(e.target.value)} placeholder="a username"
                     autoComplete="off" spellCheck={false} />
            </Field>
          )}
          <Field label="State" htmlFor="runs-state">
            <NativeSelect id="runs-state" value={state ?? ""} onChange={(e) => set("state", e.target.value)}>
              <option value="">Any state</option>
              {STATES.map((s) => (
                <option key={s.value} value={s.value}>{s.label}</option>
              ))}
            </NativeSelect>
          </Field>
          <Field label="Outcome" htmlFor="runs-outcome">
            <NativeSelect id="runs-outcome" value={outcome ?? ""} onChange={(e) => set("outcome", e.target.value)}>
              <option value="">Any outcome</option>
              {OUTCOMES.map((o) => (
                <option key={o.value} value={o.value}>{o.label}</option>
              ))}
            </NativeSelect>
          </Field>
          <Field label="Submitted from" htmlFor="runs-from">
            <Input id="runs-from" type="date" value={from} max={to || undefined}
                   onChange={(e) => set("from", e.target.value)} />
          </Field>
          <Field label="Submitted to" htmlFor="runs-to">
            <Input id="runs-to" type="date" value={to} min={from || undefined}
                   onChange={(e) => set("to", e.target.value)} />
          </Field>
        </div>
        {filtering && (
          <div className="mt-4 flex justify-end">
            <Button variant="ghost" size="sm" onClick={clearFilters}>
              <X className="h-4 w-4" aria-hidden /> Clear filters
            </Button>
          </div>
        )}
      </section>

      <section aria-label="Runs" aria-busy={runs.isFetching}>
        {runs.isPending ? (
          <p className="text-muted" role="status">Loading runs…</p>
        ) : !runs.data ? (
          <p className="error" role="alert">Runs couldn't be loaded: {runs.error?.message}</p>
        ) : rows.length === 0 ? (
          <div className="rounded-xl border border-dashed border-line bg-band px-6 py-12 text-center">
            {filtering ? (
              <>
                <p className="m-0 font-semibold">No runs match</p>
                <p className="m-0 mt-1 text-sm text-muted">Try a shorter search or fewer filters.</p>
                <Button variant="outline" size="sm" className="mt-4" onClick={clearFilters}>
                  Clear filters
                </Button>
              </>
            ) : (
              <>
                <p className="m-0 font-semibold">No runs yet</p>
                <p className="m-0 mt-1 text-sm text-muted">
                  {view === "team" ? "Your team members haven't asked about a package yet." : "Assess a package and it shows up here."}
                </p>
                <Button asChild size="sm" className="mt-4 no-underline">
                  <Link to="/">Ask about a package</Link>
                </Button>
              </>
            )}
          </div>
        ) : (
          <div className="flex flex-col gap-4">
            <div className="rounded-xl border-line bg-panel sm:border sm:px-2 sm:[box-shadow:var(--card-shadow)]">
              <RunList runs={rows} showMember={teamAdmin && view !== "mine"} />
            </div>
            {runs.isError && (
              <p className="error" role="alert">
                {runs.isFetchNextPageError ? "More runs couldn't be loaded" : "Runs couldn't be refreshed"}:{" "}
                {runs.error.message}
              </p>
            )}
            {runs.hasNextPage && (
              <div className="flex justify-center">
                <Button variant="outline" onClick={() => runs.fetchNextPage()} disabled={runs.isFetchingNextPage}>
                  {runs.isFetchingNextPage ? "Loading…" : "Load more"}
                </Button>
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
