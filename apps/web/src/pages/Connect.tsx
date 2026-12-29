import { Check, Copy, ExternalLink, KeyRound, LogIn, ShieldCheck, Unplug } from "lucide-react";
import { type ReactNode, useState } from "react";
import { useSession } from "../App";
import { Card } from "../components/ui/card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/ui/tabs";
import { cn } from "../lib/utils";

/** The pinned bridge Claude Desktop uses (as in the README). */
const MCP_REMOTE = "mcp-remote@0.15.2";

/** What each permission a client asks for allows, in plain words (PLAN.md, "Tool scopes"). */
const SCOPES: { scope: string; allows: string; tools: string }[] = [
  {
    scope: "registry:read",
    allows: "Read a package's details, release history and where it was built, and check for look-alike names.",
    tools: "get_package_metadata, list_versions, check_provenance, typosquat_check",
  },
  { scope: "vuln:read", allows: "Look up known vulnerabilities.", tools: "osv_lookup" },
  {
    scope: "analysis:static",
    allows: "Download a release to compare it with the last one and scan its code (never installed or run). Verified users and admins only.",
    tools: "diff_versions, static_scan",
  },
  { scope: "assess:run", allows: "Run the full assessment with DepScout's rules.", tools: "assess_package" },
  { scope: "jobs:read", allows: "Follow your own slow checks and read their results.", tools: "get_job_status, get_job_result" },
];

/** Where this DepScout's MCP server is: the same site as its sign-in (the account page's origin). */
export function mcpAddress(accountUrl: string): string {
  try {
    return `${new URL(accountUrl).origin}/mcp`;
  } catch {
    return `${window.location.origin}/mcp`;
  }
}

/** Connect your client (DS-95): DepScout's tools in Claude Code and Claude Desktop, signing in,
 * what each permission allows, and where to take a client's access away. */
export function Connect() {
  const session = useSession();
  const address = mcpAddress(session.account_url);
  const local = /^https:\/\/(localhost|127\.0\.0\.1)(:|\/)/.test(address);
  const desktopConfig = JSON.stringify(
    {
      mcpServers: {
        depscout: {
          command: "npx",
          args: ["-y", MCP_REMOTE, address],
          ...(local ? { env: { NODE_EXTRA_CA_CERTS: "C:\\path\\to\\caddy-root.crt" } } : {}),
        },
      },
    },
    null,
    2,
  );

  return (
    <div className="mx-auto max-w-4xl">
      <p className="m-0 font-mono text-xs tracking-widest text-accent uppercase">Connect</p>
      <h1 className="mt-2 mb-2 text-3xl font-semibold tracking-tight sm:text-4xl">
        Use DepScout from your <span className="headline-gradient">AI client</span>
      </h1>
      <p className="m-0 max-w-2xl text-muted">
        DepScout's tools work in any MCP client, with the same sign-in and limits as this web app.
        Your client signs in as you; DepScout never sees a password.
      </p>

      <Card className="mt-8 p-5 [box-shadow:var(--card-shadow)]">
        <p className="m-0 text-sm font-medium">This DepScout's MCP server</p>
        <div className="mt-2 flex items-center gap-2">
          <code className="min-w-0 flex-1 truncate rounded-lg border border-line bg-bg/50 px-3 py-2 font-mono text-sm">
            {address}
          </code>
          <CopyButton text={address} label="Copy the server address" />
        </div>
      </Card>

      <section aria-labelledby="setup" className="mt-8">
        <h2 id="setup" className="m-0 text-xl font-semibold">Set up your client</h2>
        <Tabs defaultValue="code" className="mt-4">
          <TabsList aria-label="Client">
            <TabsTrigger value="code">Claude Code</TabsTrigger>
            <TabsTrigger value="desktop">Claude Desktop</TabsTrigger>
          </TabsList>

          <TabsContent value="code" className="mt-4">
            <Card className="p-6">
              <ol className="m-0 grid list-none grid-cols-[minmax(0,1fr)] gap-6 p-0">
                <Step n={1} title="Add DepScout">
                  <Code text={`claude mcp add --transport http depscout ${address}`} />
                </Step>
                {local && (
                  <Step n={2} title="Start Claude Code trusting this DepScout's certificate">
                    <Code text={'NODE_EXTRA_CA_CERTS="$PWD/caddy-root.crt" claude'} />
                    <CertificateNote />
                  </Step>
                )}
                <Step n={local ? 3 : 2} title="Sign in">
                  Type <code className="font-mono">/mcp</code>, choose <strong>depscout</strong>, then{" "}
                  <strong>Authenticate</strong>. Your browser opens DepScout's sign-in.
                </Step>
              </ol>
            </Card>
          </TabsContent>

          <TabsContent value="desktop" className="mt-4">
            <Card className="p-6">
              <ol className="m-0 grid list-none grid-cols-[minmax(0,1fr)] gap-6 p-0">
                <Step n={1} title="Open the configuration file">
                  In Claude Desktop: <strong>Settings → Developer → Edit Config</strong>. It opens{" "}
                  <code className="font-mono">claude_desktop_config.json</code>.
                </Step>
                <Step n={2} title="Add DepScout">
                  Add this server (merge it into <code className="font-mono">mcpServers</code> if
                  the file already has some). It needs Node.js: the bridge,{" "}
                  <code className="font-mono">mcp-remote</code>, connects from your computer, so it
                  reaches a DepScout on your own machine or network.
                  <Code text={desktopConfig} />
                  {local && <CertificateNote />}
                </Step>
                <Step n={3} title="Restart and sign in">
                  Quit Claude Desktop fully and open it again. Your browser opens DepScout's sign-in
                  the first time a tool is needed.
                </Step>
              </ol>
            </Card>
          </TabsContent>
        </Tabs>
      </section>

      <section aria-labelledby="signing-in" className="mt-10">
        <h2 id="signing-in" className="m-0 text-xl font-semibold">What signing in looks like</h2>
        <ol className="m-0 mt-4 grid list-none gap-3 p-0 sm:grid-cols-3">
          <Moment icon={<LogIn className="h-4 w-4" aria-hidden />} title="Sign in">
            The browser shows DepScout's sign-in page. Sign in with your DepScout account.
          </Moment>
          <Moment icon={<ShieldCheck className="h-4 w-4" aria-hidden />} title="Approve">
            A page lists what the client asks to do (below). Approve it, and the browser hands the
            client its own access.
          </Moment>
          <Moment icon={<KeyRound className="h-4 w-4" aria-hidden />} title="Use the tools">
            Back in the client, DepScout's tools are ready. Each call is made as you.
          </Moment>
        </ol>
      </section>

      <section aria-labelledby="permissions" className="mt-10">
        <h2 id="permissions" className="m-0 text-xl font-semibold">What each permission allows</h2>
        <p className="m-0 mt-1 text-sm text-muted">
          A client sees, and may call, only the tools your account allows.
        </p>
        <Card className="mt-4 overflow-hidden">
          <dl className="m-0 divide-y divide-line">
            {SCOPES.map((s) => (
              <div key={s.scope} className="grid gap-1 p-4 sm:grid-cols-[11rem_1fr]">
                <dt className="font-mono text-sm text-accent">{s.scope}</dt>
                <dd className="m-0">
                  <span className="text-sm">{s.allows}</span>
                  <span className="mt-1 block font-mono text-xs text-muted">{s.tools}</span>
                </dd>
              </div>
            ))}
          </dl>
        </Card>
      </section>

      <section aria-labelledby="remove" className="mt-10">
        <Card className="grid gap-4 p-6 sm:flex sm:items-start">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-lg bg-accent-soft text-accent">
            <Unplug className="h-5 w-5" aria-hidden />
          </span>
          <div className="min-w-0 flex-1">
            <h2 id="remove" className="m-0 text-base font-semibold">Disconnecting a client</h2>
            <p className="m-0 mt-1 text-sm text-muted">
              Your account page lists each connected client (Claude Desktop's bridge shows as "MCP
              CLI Proxy"). <strong className="text-fg">Remove access</strong> there, and the client
              stops working within five minutes. Signing out of this web app doesn't disconnect
              your clients.
            </p>
          </div>
          <a
            href={session.account_url}
            className="inline-flex items-center gap-1.5 rounded-lg border border-line px-3 py-2 text-sm no-underline hover:border-accent/50"
          >
            Your account page <ExternalLink className="h-3.5 w-3.5" aria-hidden />
          </a>
        </Card>
      </section>
    </div>
  );
}

function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <li className="flex gap-4">
      <span className="grid h-7 w-7 shrink-0 place-items-center rounded-full bg-accent-soft font-mono text-sm text-accent">
        {n}
      </span>
      <div className="min-w-0 flex-1">
        <h3 className="m-0 text-base font-semibold">{title}</h3>
        <div className="mt-1 text-sm text-muted">{children}</div>
      </div>
    </li>
  );
}

function Moment({ icon, title, children }: { icon: ReactNode; title: string; children: ReactNode }) {
  return (
    <li>
      <Card className="h-full p-4">
        <span className="flex items-center gap-2 text-sm font-semibold">
          <span className="text-accent">{icon}</span>
          {title}
        </span>
        <p className="m-0 mt-1 text-sm text-muted">{children}</p>
      </Card>
    </li>
  );
}

/** A command or file to copy, with its copy button. */
function Code({ text }: { text: string }) {
  return (
    <div className="relative mt-2">
      <pre className="m-0 rounded-lg border border-line bg-bg/60 p-3 pr-12 font-mono text-xs break-all whitespace-pre-wrap text-fg">
        <code>{text}</code>
      </pre>
      <div className="absolute top-1.5 right-1.5">
        <CopyButton text={text} label="Copy" />
      </div>
    </div>
  );
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      aria-label={copied ? "Copied" : label}
      title={copied ? "Copied" : label}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        } catch {
          /* no clipboard (an insecure page, or refused): the text stays selectable */
        }
      }}
      className={cn(
        "m-0 grid h-8 w-8 place-items-center rounded-md border border-line bg-panel p-0 text-muted hover:text-fg",
        copied && "text-clear",
      )}
    >
      {copied ? <Check className="h-4 w-4" aria-hidden /> : <Copy className="h-4 w-4" aria-hidden />}
    </button>
  );
}

/** On localhost, Caddy signs its own certificate, which clients have to be told to trust. */
function CertificateNote() {
  return (
    <div className="mt-2 text-xs text-muted">
      This DepScout runs on your machine with its own certificate. Copy it out once, in the
      DepScout folder:
      <Code text="docker compose -f deploy/compose/docker-compose.yml cp proxy:/data/caddy/pki/authorities/local/root.crt ./caddy-root.crt" />
    </div>
  );
}
