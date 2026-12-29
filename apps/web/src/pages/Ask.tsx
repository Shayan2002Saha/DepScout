import { useMutation, useQuery } from "@tanstack/react-query";
import {
  ArrowRight,
  Bot,
  Clock,
  KeyRound,
  Link2,
  Loader2,
  ServerCrash,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { type FormEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";
import { useSession } from "../App";
import { ApiError, BASE, type RunRequest, api } from "../api";
import { Button } from "../components/ui/button";
import { Card } from "../components/ui/card";
import { Input, Textarea } from "../components/ui/input";
import { MAX_QUESTION, nameProblem, versionProblem } from "../lib/pypi";
import { cn } from "../lib/utils";

/** Examples that fill the form in one click: real releases, nothing installed. */
const EXAMPLES = [
  { name: "requests", version: "", question: "" },
  { name: "urllib3", version: "1.26.4", question: "Is it safe to stay on this version?" },
  { name: "django", version: "3.2", question: "Which release should we move to?" },
];

/** Ask (DS-91): a package, a version (the latest if empty), a question, and the model when admins
 * have added model settings. Mistakes show next to their field; a refusal says why and what to do. */
export function Ask() {
  const session = useSession();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [version, setVersion] = useState("");
  const [question, setQuestion] = useState("");
  const [setting, setSetting] = useState(""); // "": the instance's own model
  const [touched, setTouched] = useState({ name: false, version: false });
  const nameRef = useRef<HTMLInputElement>(null);
  const versionRef = useRef<HTMLInputElement>(null);

  // The instance's model settings, offered only when admins have added some (DS-85).
  const settings = useQuery({ queryKey: ["configs"], queryFn: api.configs });
  const choices = settings.data?.allowed ? settings.data.configs : [];
  const submit = useMutation({
    mutationFn: (run: RunRequest) => api.submit(session.csrf_token, run),
    onSuccess: (run) => navigate(`/runs/${run.id}`),
  });

  const nameError = touched.name ? nameProblem(name) : null;
  const versionError = touched.version ? versionProblem(version) : null;

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    setTouched({ name: true, version: true });
    if (nameProblem(name)) return nameRef.current?.focus();
    if (versionProblem(version)) return versionRef.current?.focus();
    const run: RunRequest = { name: name.trim() };
    if (version.trim()) run.version = version.trim();
    if (question.trim()) run.question = question.trim();
    if (setting) run.provider_config_id = setting;
    submit.mutate(run);
  }

  function fill(example: (typeof EXAMPLES)[number]) {
    setName(example.name);
    setVersion(example.version);
    setQuestion(example.question);
    setTouched({ name: false, version: false });
    submit.reset();
    nameRef.current?.focus();
  }

  return (
    <div className="mx-auto max-w-5xl">
      <p className="m-0 font-mono text-xs tracking-widest text-accent uppercase">New assessment</p>
      <h1 className="mt-2 mb-2 text-3xl font-semibold tracking-tight sm:text-4xl">
        Ask about a <span className="headline-gradient">package</span>
      </h1>
      <p className="m-0 max-w-2xl text-muted">
        DepScout checks the release with its fixed rules first; an AI agent then looks further and
        writes the report. It never reports a looser outcome than the rules.
      </p>

      <div className="mt-8 grid gap-6 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
        <Card className="p-6 [box-shadow:var(--card-shadow)] sm:p-7">
          <form onSubmit={onSubmit} noValidate className="grid gap-5">
            <div className="grid gap-5 sm:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
              <Field label="PyPI package" error={nameError} hint="As on pypi.org, e.g. requests">
                {(props) => (
                  <div className="relative">
                    <span className="pointer-events-none absolute inset-y-0 left-3 flex items-center font-mono text-sm text-muted">
                      pypi/
                    </span>
                    <Input
                      {...props}
                      ref={nameRef}
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                      onBlur={() => setTouched((t) => ({ ...t, name: true }))}
                      required
                      autoComplete="off"
                      spellCheck={false}
                      autoCapitalize="none"
                      placeholder="requests"
                      className="pl-[3.4rem] font-mono"
                    />
                  </div>
                )}
              </Field>
              <Field label="Version" optional error={versionError} hint="Empty: the latest release">
                {(props) => (
                  <Input
                    {...props}
                    ref={versionRef}
                    value={version}
                    onChange={(e) => setVersion(e.target.value)}
                    onBlur={() => setTouched((t) => ({ ...t, version: true }))}
                    autoComplete="off"
                    spellCheck={false}
                    autoCapitalize="none"
                    placeholder="latest"
                    className="font-mono"
                  />
                )}
              </Field>
            </div>

            <Field
              label="Your question"
              optional
              hint="What you want to know, in your own words"
              aside={
                <span className={cn("font-mono", question.length > MAX_QUESTION * 0.9 && "text-caution")}>
                  {question.length}/{MAX_QUESTION}
                </span>
              }
            >
              {(props) => (
                <Textarea
                  {...props}
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  rows={4}
                  maxLength={MAX_QUESTION}
                  placeholder="Is this version safe to use? Which release should we move to?"
                />
              )}
            </Field>

            {choices.length > 0 && (
              <Field label="Model" hint="Set up by your DepScout admins">
                {(props) => (
                  <select
                    {...props}
                    value={setting}
                    onChange={(e) => setSetting(e.target.value)}
                    className="m-0 h-10 w-full rounded-lg border border-line bg-panel px-3 text-sm text-fg focus-visible:border-accent"
                  >
                    <option value="">DepScout's own model</option>
                    {choices.map((c) => (
                      <option key={c.id} value={c.id}>{`${c.label} (${c.model})`}</option>
                    ))}
                  </select>
                )}
              </Field>
            )}

            {submit.error && <Refusal error={submit.error} />}

            <div className="flex flex-wrap items-center gap-4 pt-1">
              <Button type="submit" size="lg" disabled={submit.isPending} className="group shadow-lg shadow-accent/20">
                {submit.isPending ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                    Submitting…
                  </>
                ) : (
                  <>
                    Assess
                    <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-0.5" aria-hidden />
                  </>
                )}
              </Button>
              <span className="flex items-center gap-1.5 text-sm text-muted">
                <Clock className="h-4 w-4" aria-hidden /> Usually a few minutes; you can leave the page.
              </span>
            </div>
          </form>
        </Card>

        <aside className="grid content-start gap-6" aria-label="About an assessment">
          <Card className="p-6">
            <h2 className="m-0 text-base font-semibold">What happens next</h2>
            <ol className="m-0 mt-4 grid list-none gap-4 p-0">
              <NextStep icon={<ShieldCheck className="h-4 w-4" aria-hidden />} title="Rules first">
                Seven checks set the minimum outcome.
              </NextStep>
              <NextStep icon={<Bot className="h-4 w-4" aria-hidden />} title="The agent looks further">
                It calls DepScout's tools as you and answers your question.
              </NextStep>
              <NextStep icon={<Link2 className="h-4 w-4" aria-hidden />} title="Every claim checked">
                Guardrails send back anything its evidence doesn't show.
              </NextStep>
            </ol>
          </Card>
          <Card className="p-6">
            <h2 className="m-0 flex items-center gap-2 text-base font-semibold">
              <Sparkles className="h-4 w-4 text-accent" aria-hidden /> Try one
            </h2>
            <ul className="m-0 mt-4 grid list-none gap-2 p-0">
              {EXAMPLES.map((example) => (
                <li key={example.name}>
                  <button
                    type="button"
                    onClick={() => fill(example)}
                    className="flex w-full items-center gap-2 rounded-lg border border-line bg-bg/40 px-3 py-2 text-left text-sm text-fg transition-colors hover:border-accent/50 hover:bg-accent-soft"
                  >
                    <code className="font-mono text-accent">{example.name}</code>
                    <span className="font-mono text-muted">{example.version || "latest"}</span>
                    <ArrowRight className="ml-auto h-3.5 w-3.5 text-muted" aria-hidden />
                    <span className="sr-only">: fill the form with this example</span>
                  </button>
                </li>
              ))}
            </ul>
          </Card>
        </aside>
      </div>
    </div>
  );
}

type FieldProps = { id: string; "aria-describedby": string; "aria-invalid": boolean | undefined };

/** A labelled field with its hint, its mistake (announced) and an optional note on the right. */
function Field(props: {
  label: string;
  optional?: boolean;
  hint?: string;
  error?: string | null;
  aside?: ReactNode;
  children: (props: FieldProps) => ReactNode;
}) {
  const id = useId();
  const described = `${id}-help`;
  return (
    <div className="grid gap-1.5">
      <div className="flex items-baseline gap-2">
        <label htmlFor={id} className="text-sm font-medium text-fg">
          {props.label}
          {props.optional && <span className="ml-1.5 font-normal text-muted">(optional)</span>}
        </label>
        {props.aside && <span className="ml-auto text-xs text-muted">{props.aside}</span>}
      </div>
      {props.children({ id, "aria-describedby": described, "aria-invalid": props.error ? true : undefined })}
      <p id={described} className={cn("m-0 text-xs", props.error ? "text-avoid" : "text-muted")} aria-live="polite">
        {props.error ?? props.hint}
      </p>
    </div>
  );
}

function NextStep(props: { icon: ReactNode; title: string; children: ReactNode }) {
  return (
    <li className="flex gap-3">
      <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-accent-soft text-accent">{props.icon}</span>
      <div>
        <div className="text-sm font-medium">{props.title}</div>
        <div className="text-sm text-muted">{props.children}</div>
      </div>
    </li>
  );
}

/** Why the App API refused the run, and what to do about it. */
function Refusal({ error }: { error: Error }) {
  const status = error instanceof ApiError ? error.status : 0;
  const retryAfter = error instanceof ApiError ? error.retryAfter : null;
  const remaining = useCountdown(retryAfter);
  let icon = <ServerCrash className="h-5 w-5" aria-hidden />;
  let title = "The run wasn't submitted";
  let next: ReactNode = null;
  if (status === 429 && retryAfter) {
    icon = <Clock className="h-5 w-5" aria-hidden />;
    title = "Too many runs in a short time";
    next = remaining > 0 ? `You can submit again in ${remaining} s.` : "You can submit again now.";
  } else if (status === 429) {
    icon = <Clock className="h-5 w-5" aria-hidden />;
    title = "Too many unfinished runs";
    next = (
      <>
        Wait for one to finish, or cancel one on the <Link to="/runs">Runs</Link> page.
      </>
    );
  } else if (status === 401) {
    icon = <KeyRound className="h-5 w-5" aria-hidden />;
    title = "Your sign-in has ended";
    next = <a href={`${BASE}/login`}>Sign in again</a>;
  } else if (status === 503) {
    title = "A service DepScout needs is unavailable";
    next = "Try again in a minute.";
  }
  return (
    <div role="alert" className="flex gap-3 rounded-xl border border-avoid/30 bg-avoid/10 p-4 text-sm">
      <span className="mt-0.5 text-avoid">{icon}</span>
      <div>
        <div className="font-medium text-fg">{title}</div>
        <div className="text-muted">{capitalise(error.message)}.</div>
        {next && <div className="mt-1 text-fg">{next}</div>}
      </div>
    </div>
  );
}

/** Seconds left of a wait, counting down once a second. */
function useCountdown(seconds: number | null): number {
  const [left, setLeft] = useState(seconds ?? 0);
  useEffect(() => {
    setLeft(seconds ?? 0);
    if (!seconds) return;
    const timer = setInterval(() => setLeft((s) => Math.max(0, s - 1)), 1000);
    return () => clearInterval(timer);
  }, [seconds]);
  return left;
}

function capitalise(text: string): string {
  const trimmed = text.replace(/\.$/, "");
  return trimmed.charAt(0).toUpperCase() + trimmed.slice(1);
}
