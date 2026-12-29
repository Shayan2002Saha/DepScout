import {
  ArrowRight,
  Bot,
  Check,
  ExternalLink,
  FileSearch,
  KeyRound,
  Link2,
  Loader2,
  PlugZap,
  ShieldAlert,
  ShieldX,
  Eye,
  ScanSearch,
  Fingerprint,
  Copy,
  GitCompare,
  History,
  ShieldCheck,
  TriangleAlert,
  X,
} from "lucide-react";
import type { ReactNode } from "react";
import { Brand, ThemeSwitch } from "../App";
import { BASE } from "../api";
import { ParticleField } from "../components/landing/ParticleField";
import { followMouse, useActiveSection, useReveal, useTicker } from "../components/landing/motion";
import { Badge } from "../components/ui/badge";
import { buttonVariants } from "../components/ui/button";
import { cn } from "../lib/utils";

const REPO = "https://github.com/Shayan2002Saha/DepScout";

/** The public page (DS-90): what DepScout is, how it works, and Sign in. Minimal, with a little
 * motion that stops for reduced-motion users; nothing loaded from other sites. */
export function Landing() {
  return (
    <div className="relative min-h-screen overflow-x-clip">
      <Header />

      <main>
        <Hero />
        <Checks />
        <HowItWorks />
        <Outcomes />
        <Why />
        <CallToAction />
      </main>

      <footer className="border-t border-line">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-2 px-5 py-6 text-sm text-muted">
          <Brand />
          <span>An assessment supports a decision; it doesn't replace one.</span>
          <a href={REPO} className="ml-auto inline-flex items-center gap-1">
            GitHub <ExternalLink className="h-3.5 w-3.5" aria-hidden />
          </a>
        </div>
      </footer>
    </div>
  );
}

function Hero() {
  return (
    <section id="top" className="relative -mt-[70px] pt-[70px]">
      <div className="aurora" aria-hidden="true" />
      <div className="dot-grid" aria-hidden="true" />
      <ParticleField />
      <div className="relative mx-auto grid max-w-6xl items-center gap-14 px-5 pt-20 pb-24 lg:grid-cols-[1.05fr_1fr] lg:pt-28">
        <div className="animate-fade-up">
          <span className="shimmer-pill inline-flex items-center gap-2 rounded-full border border-accent/30 px-3 py-1 text-xs font-medium text-accent">
            <ShieldCheck className="h-3.5 w-3.5" aria-hidden />
            Open source · PyPI · MCP-native
          </span>
          <h1 className="mt-6 text-4xl leading-[1.08] font-semibold tracking-tight sm:text-6xl">
            Know what you're <span className="headline-gradient">installing.</span>
          </h1>
          <p className="mt-6 max-w-xl text-lg leading-relaxed text-muted">
            DepScout checks a PyPI release with fixed rules, then an AI agent looks further and
            writes a report in which every claim links to its evidence, with guardrails that keep
            the AI honest.
          </p>
          <div className="mt-9 flex flex-wrap items-center gap-3">
            <SignInLink size="lg" arrow />
            <a href={REPO} className={cn(buttonVariants({ variant: "outline", size: "lg" }), "bg-bg/50 backdrop-blur")}>
              <GitHubMark />
              Source on GitHub
            </a>
          </div>
        </div>
        <div className="animate-fade-up [animation-delay:150ms]">
          <LiveReport />
        </div>
      </div>
    </section>
  );
}

const CHECKS: { name: string; result: "ok" | "warn" | "fail"; note: string }[] = [
  { name: "Known vulnerabilities", result: "ok", note: "none yet" },
  { name: "Provenance", result: "fail", note: "no matching GitHub release" },
  { name: "What changed", result: "fail", note: "new litellm_init.pth" },
  { name: "Static scan", result: "fail", note: "obfuscated payload" },
];

/** The example report, "running": checks tick in, then the outcome stamps (a real 2026 incident,
 * litellm 1.82.8). Loops; still and complete with reduced motion. */
function LiveReport() {
  const tick = useTicker(CHECKS.length + 4, 900);
  const done = Math.min(tick, CHECKS.length);
  const finished = tick >= CHECKS.length;
  return (
    <div
      className="gradient-border relative overflow-hidden rounded-2xl [box-shadow:var(--card-shadow)] animate-float"
      role="img"
      aria-label="An example run: litellm 1.82.8 is assessed and the outcome is avoid"
    >
      <div className="flex items-center gap-2 border-b border-line px-5 py-3.5 font-mono text-sm">
        <span className="h-2.5 w-2.5 rounded-full bg-avoid/70" aria-hidden />
        <span className="h-2.5 w-2.5 rounded-full bg-caution/70" aria-hidden />
        <span className="h-2.5 w-2.5 rounded-full bg-clear/70" aria-hidden />
        <span className="ml-3 text-muted">assess</span>
        <span>litellm</span>
        <span className="text-muted">1.82.8</span>
      </div>
      <div className="relative px-5 py-4">
        {!finished && (
          <div className="animate-scan pointer-events-none absolute inset-x-0 top-0 h-16 bg-gradient-to-b from-transparent via-accent/10 to-transparent" aria-hidden />
        )}
        <ul className="m-0 list-none space-y-2.5 p-0 text-sm">
          {CHECKS.map((check, i) => (
            <li key={check.name} className="flex items-center gap-3">
              <CheckIcon state={i < done ? check.result : i === done ? "running" : "waiting"} />
              <span className={cn(i <= done ? "text-fg" : "text-muted/60")}>{check.name}</span>
              <span className={cn("ml-auto font-mono text-xs", i < done ? "text-muted" : "text-transparent")}>
                {check.note}
              </span>
            </li>
          ))}
        </ul>
      </div>
      <div className="flex items-center gap-3 border-t border-line px-5 py-4">
        <span className="text-sm text-muted">Outcome</span>
        <span
          className={cn(
            "transition-all duration-500",
            finished ? "scale-100 opacity-100" : "scale-75 opacity-0",
          )}
        >
          <Badge tone="avoid" className="font-mono text-sm">avoid</Badge>
        </span>
        <span className="ml-auto flex items-center gap-1.5 text-xs text-muted">
          <Link2 className="h-3.5 w-3.5 text-accent" aria-hidden />3 claims, each with its evidence
        </span>
      </div>
    </div>
  );
}

function CheckIcon({ state }: { state: "ok" | "warn" | "fail" | "running" | "waiting" }) {
  const box = "grid h-5 w-5 shrink-0 place-items-center rounded-full";
  if (state === "running") return <Loader2 className="h-5 w-5 animate-spin text-accent" aria-hidden />;
  if (state === "waiting") return <span className={cn(box, "border border-line")} aria-hidden />;
  if (state === "ok")
    return <span className={cn(box, "bg-clear/15 text-clear")} aria-hidden><Check className="h-3 w-3" /></span>;
  if (state === "warn")
    return <span className={cn(box, "bg-caution/15 text-caution")} aria-hidden><TriangleAlert className="h-3 w-3" /></span>;
  return <span className={cn(box, "bg-avoid/15 text-avoid")} aria-hidden><X className="h-3 w-3" /></span>;
}

const TOOLS: { tool: string; what: string; icon: ReactNode }[] = [
  { tool: "osv", what: "Known vulnerabilities and malware reports", icon: <ShieldAlert className="h-4 w-4" aria-hidden /> },
  { tool: "provenance", what: "Who built it, from which repository", icon: <Fingerprint className="h-4 w-4" aria-hidden /> },
  { tool: "typosquat", what: "Names that imitate popular packages", icon: <Copy className="h-4 w-4" aria-hidden /> },
  { tool: "diff", what: "What changed since the last release", icon: <GitCompare className="h-4 w-4" aria-hidden /> },
  { tool: "versions", what: "Deviations from the release history", icon: <History className="h-4 w-4" aria-hidden /> },
  { tool: "metadata", what: "Maintainers, links and project health", icon: <FileSearch className="h-4 w-4" aria-hidden /> },
  { tool: "static_scan", what: "Suspicious code, scanned with no network", icon: <ScanSearch className="h-4 w-4" aria-hidden /> },
];

/** The seven checks every release goes through, drifting past (paused on hover; still and wrapped
 * with reduced motion). The second copy only makes the loop seamless, so it's hidden from readers. */
function Checks() {
  const chips = (hidden: boolean) =>
    TOOLS.map((t) => (
      <li
        key={`${t.tool}${hidden ? "-copy" : ""}`}
        aria-hidden={hidden || undefined}
        className={cn(
          "flex shrink-0 items-center gap-3 rounded-full border border-line bg-panel py-2 pr-5 pl-2 text-sm",
          hidden && "motion-reduce:hidden",
        )}
      >
        <span className="grid h-7 w-7 place-items-center rounded-full bg-accent-soft text-accent">{t.icon}</span>
        <code className="font-mono text-accent">{t.tool}</code>
        <span className="text-muted">{t.what}</span>
      </li>
    ));
  return (
    <section aria-labelledby="checks" className="border-y border-line/70 bg-band py-8">
      <h2 id="checks" className="m-0 mb-5 text-center font-mono text-xs font-normal tracking-widest text-muted uppercase">
        Seven checks on every release
      </h2>
      <div className="marquee-mask overflow-hidden">
        <ul className="marquee-track animate-marquee m-0 flex w-max list-none gap-3 p-0 motion-reduce:w-auto motion-reduce:flex-wrap motion-reduce:justify-center">
          {chips(false)}
          {chips(true)}
        </ul>
      </div>
    </section>
  );
}

const SECTIONS = [
  ["how", "How it works"],
  ["outcomes", "Outcomes"],
  ["why", "Why DepScout"],
] as const;

/** A floating glass bar; the link for the section in view is highlighted. */
function Header() {
  const active = useActiveSection(SECTIONS.map(([id]) => id));
  return (
    <header className="sticky top-0 z-40 px-3 pt-3">
      <div className="mx-auto flex max-w-6xl items-center gap-3 rounded-2xl border border-line/70 bg-panel/60 px-4 py-2.5 shadow-lg shadow-black/10 backdrop-blur-xl">
        <a href="#top" className="text-fg no-underline" aria-label="DepScout, back to the top">
          <Brand />
        </a>
        <nav aria-label="Page" className="mx-auto hidden md:block">
          <ul className="m-0 flex list-none items-center gap-1 rounded-full border border-line/70 bg-bg/40 p-1">
            {SECTIONS.map(([id, label]) => (
              <li key={id}>
                <a
                  href={`#${id}`}
                  aria-current={active === id ? "location" : undefined}
                  className={cn(
                    "block rounded-full px-4 py-1.5 text-sm font-medium no-underline transition-colors",
                    active === id ? "bg-accent-soft text-fg" : "text-muted hover:bg-accent-soft/60 hover:text-fg",
                  )}
                >
                  {label}
                </a>
              </li>
            ))}
          </ul>
        </nav>
        <div className="ml-auto flex items-center gap-1.5 md:ml-0">
          <a href={REPO} aria-label="DepScout on GitHub" className={cn(buttonVariants({ variant: "ghost", size: "icon" }), "text-muted hover:text-fg")}>
            <GitHubMark />
          </a>
          <ThemeSwitch />
          <SignInLink size="sm" />
        </div>
      </div>
    </header>
  );
}

function SectionHead({ id, eyebrow, title, children }: { id: string; eyebrow: string; title: string; children?: ReactNode }) {
  return (
    <div className="max-w-3xl">
      <p className="m-0 font-mono text-xs tracking-widest text-accent uppercase">{eyebrow}</p>
      <h2 id={id} className="mt-3 mb-0 text-3xl font-semibold tracking-tight sm:text-4xl">{title}</h2>
      {children && <p className="mt-4 mb-0 text-muted">{children}</p>}
    </div>
  );
}

function HowItWorks() {
  const ref = useReveal<HTMLDivElement>();
  return (
    <section aria-labelledby="how" className="mx-auto max-w-6xl scroll-mt-20 px-5 py-24">
      <SectionHead id="how" eyebrow="How it works" title="Rules first. Then the AI. Then the checks.">
        The rules decide how bad it can be at least; the AI adds judgement on top; the guardrails make
        sure it only says what the evidence shows.
      </SectionHead>
      <div ref={ref} className="reveal relative mt-14">
        <div className="absolute top-6 right-[16%] left-[16%] hidden h-px bg-gradient-to-r from-accent/0 via-accent/50 to-accent/0 md:block" aria-hidden />
        <ol className="relative grid list-none gap-5 p-0 md:grid-cols-3">
          <Step n={1} icon={<ShieldCheck className="h-5 w-5" aria-hidden />} title="Rules first">
            Known vulnerabilities and malware reports, provenance, look-alike names, what changed since
            the last release, and a static scan. They set the minimum outcome, which nothing after
            them can loosen.
          </Step>
          <Step n={2} icon={<Bot className="h-5 w-5" aria-hidden />} title="An AI looks further">
            An agent takes your question, calls DepScout's own tools as you, and writes the report:
            which releases are safe to move to, what a finding means, what to watch.
          </Step>
          <Step n={3} icon={<Link2 className="h-5 w-5" aria-hidden />} title="Evidence, checked">
            Every claim cites the step behind it and links to its source. Guardrails withhold
            instructions planted in package text and send back claims the evidence doesn't support.
          </Step>
        </ol>
      </div>
    </section>
  );
}

function Step(props: { n: number; icon: ReactNode; title: string; children: ReactNode }) {
  return (
    <li className="spotlight rounded-2xl border border-line bg-panel p-6 [box-shadow:var(--card-shadow)]" onMouseMove={followMouse}>
      <div className="flex items-center gap-3">
        <span className="relative grid h-12 w-12 place-items-center rounded-xl bg-accent-soft text-accent ring-1 ring-accent/25">
          {props.icon}
        </span>
        <span className="font-mono text-xs text-muted">STEP 0{props.n}</span>
      </div>
      <h3 className="mt-5 mb-2 text-lg font-semibold">{props.title}</h3>
      <p className="m-0 text-sm leading-relaxed text-muted">{props.children}</p>
    </li>
  );
}

function Outcomes() {
  const ref = useReveal<HTMLDListElement>();
  return (
    <section aria-labelledby="outcomes" className="relative scroll-mt-20 border-y border-line/70 bg-band">
      <div className="mx-auto max-w-6xl px-5 py-24">
        <SectionHead id="outcomes" eyebrow="Outcomes" title="Four answers, never vaguer">
          A failed or skipped check is never reported as "nothing found".
        </SectionHead>
        <dl ref={ref} className="reveal mt-12 grid gap-5 sm:grid-cols-2 lg:grid-cols-4">
          <Outcome tone="avoid" name="avoid">Evidence of malicious behaviour, or a release that shouldn't be used at all.</Outcome>
          <Outcome tone="caution" name="adopt with caution">Real risks, such as known vulnerabilities a newer release fixes.</Outcome>
          <Outcome tone="review" name="needs review">A check failed or was skipped, or the evidence conflicts: never reported as clean.</Outcome>
          <Outcome tone="clear" name="no blocking findings">The checks that ran found nothing blocking. Not a safety guarantee.</Outcome>
        </dl>
      </div>
    </section>
  );
}

const TONE: Record<string, { icon: ReactNode; chip: string }> = {
  avoid: { icon: <ShieldX className="h-5 w-5" aria-hidden />, chip: "bg-avoid/10 text-avoid ring-avoid/20" },
  caution: { icon: <TriangleAlert className="h-5 w-5" aria-hidden />, chip: "bg-caution/10 text-caution ring-caution/20" },
  review: { icon: <Eye className="h-5 w-5" aria-hidden />, chip: "bg-review/10 text-review ring-review/20" },
  clear: { icon: <ShieldCheck className="h-5 w-5" aria-hidden />, chip: "bg-clear/10 text-clear ring-clear/20" },
};

function Outcome(props: { tone: "avoid" | "caution" | "review" | "clear"; name: string; children: ReactNode }) {
  const tone = TONE[props.tone]!;
  return (
    <div className="spotlight rounded-2xl border border-line bg-panel p-6 [box-shadow:var(--card-shadow)]" onMouseMove={followMouse}>
      <dt>
        <span className={cn("grid h-10 w-10 place-items-center rounded-xl ring-1", tone.chip)}>{tone.icon}</span>
        <Badge tone={props.tone} className="mt-5 font-mono">{props.name}</Badge>
      </dt>
      <dd className="m-0 mt-3 text-sm leading-relaxed text-muted">{props.children}</dd>
    </div>
  );
}

function Why() {
  const ref = useReveal<HTMLDivElement>();
  return (
    <section aria-labelledby="why" className="mx-auto max-w-6xl scroll-mt-20 px-5 py-24">
      <SectionHead id="why" eyebrow="Why DepScout" title="Built like a security tool, not a chatbot" />
      <div ref={ref} className="reveal mt-12 grid gap-5 md:grid-cols-3">
        <Feature className="md:col-span-2" icon={<PlugZap className="h-5 w-5" aria-hidden />} title="MCP-native">
          The same tools in Claude Desktop, Claude Code or any MCP client, with the same login, scopes
          and rate limits as the web app. The web app is just one more client.
        </Feature>
        <Feature icon={<KeyRound className="h-5 w-5" aria-hidden />} title="Runs as you">
          Every tool call is made with your own token. API keys for other models are stored encrypted
          and never shown again.
        </Feature>
        <Feature icon={<ShieldAlert className="h-5 w-5" aria-hidden />} title="Hostile by default">
          Package files are read as data, never installed or run; the static scanner has no network at
          all.
        </Feature>
        <Feature className="md:col-span-2" icon={<FileSearch className="h-5 w-5" aria-hidden />} title="Open, measured, explained">
          Every rule, guardrail and threshold is in the repository, with the measurements and the
          reasons behind them, including what didn't work.
        </Feature>
      </div>
    </section>
  );
}

function Feature(props: { icon: ReactNode; title: string; children: ReactNode; className?: string }) {
  return (
    <div className={cn("spotlight rounded-2xl border border-line bg-panel p-7 [box-shadow:var(--card-shadow)]", props.className)} onMouseMove={followMouse}>
      <span className="grid h-10 w-10 place-items-center rounded-lg bg-accent-soft text-accent">{props.icon}</span>
      <h3 className="mt-5 mb-2 text-lg font-semibold">{props.title}</h3>
      <p className="m-0 text-sm leading-relaxed text-muted">{props.children}</p>
    </div>
  );
}

function CallToAction() {
  const ref = useReveal<HTMLDivElement>();
  return (
    <section className="mx-auto max-w-6xl px-5 pb-24">
      <div ref={ref} className="reveal gradient-border relative overflow-hidden rounded-3xl px-8 py-14 text-center">
        <div className="aurora opacity-70" aria-hidden="true" />
        <div className="relative">
          <h2 className="m-0 text-3xl font-semibold tracking-tight sm:text-4xl">
            Check your next dependency <span className="headline-gradient">before it ships.</span>
          </h2>
          <p className="mx-auto mt-4 mb-8 max-w-xl text-muted">
            Sign in, name a package, and get an assessment whose every claim you can check yourself.
          </p>
          <SignInLink size="lg" arrow />
        </div>
      </div>
    </section>
  );
}

/** GitHub's mark (lucide has no brand icons). */
function GitHubMark() {
  return (
    <svg viewBox="0 0 16 16" className="h-4 w-4" fill="currentColor" aria-hidden="true">
      <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z" />
    </svg>
  );
}

function SignInLink({ size, arrow }: { size: "sm" | "lg"; arrow?: boolean }) {
  // A full page load: the App API sends the browser on to Keycloak, which always asks for the
  // password.
  return (
    <a href={`${BASE}/login`} className={cn(buttonVariants({ size }), "group shadow-lg shadow-accent/20")}>
      Sign in
      {arrow && <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-0.5" aria-hidden />}
    </a>
  );
}
