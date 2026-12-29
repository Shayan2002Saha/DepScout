<p align="center">
  <img src="docs/media/logo.svg" width="110" alt="DepScout logo: a package under a magnifying glass with a check">
</p>

<h1 align="center">DepScout</h1>

<p align="center">
  <b>MCP-native due diligence for PyPI packages.</b><br>
  Know what you're installing: an evidence-backed outcome, with every finding linked to the tool
  result behind it.
</p>

<p align="center">
  <a href="https://github.com/Shayan2002Saha/DepScout/actions/workflows/ci.yml"><img src="https://github.com/Shayan2002Saha/DepScout/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/Shayan2002Saha/DepScout/releases"><img src="https://img.shields.io/github/v/release/Shayan2002Saha/DepScout?color=22d3ee" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-8b5cf6" alt="MIT licence"></a>
  <img src="https://img.shields.io/badge/python-3.12-3776ab" alt="Python 3.12">
  <a href="https://modelcontextprotocol.io"><img src="https://img.shields.io/badge/MCP-native-0e7490" alt="MCP-native"></a>
  <img src="https://img.shields.io/badge/ecosystem-PyPI-006dad" alt="PyPI">
</p>

<p align="center">
  <a href="#use-it-from-your-mcp-client">Quick start</a> ·
  <a href="#the-mcp-tools">Tools</a> ·
  <a href="#running-the-stack-docker-compose">Self-host</a> ·
  <a href="docs/media/demo.mp4">Demo with narration</a> ·
  <a href="docs/EXPLANATION.md">How it works</a> ·
  <a href="docs/PLAN.md">Design</a>
</p>

<p align="center">
  <a href="docs/media/demo.mp4"><img src="docs/media/demo.gif" width="760" alt="DepScout's demo: jinja2 2.11.2 assessed as adopt with caution with every claim backed by evidence; litellm 1.82.8 assessed as avoid; the latest requests with no blocking findings; a team admin finding a member's run; connecting Claude"></a>
  <br>
  <sub>Highlights, silent. <a href="docs/media/demo.mp4"><b>▶ The full demo</b></a> (2 minutes, with narration).</sub>
</p>

DepScout is an open-source, self-hostable investigator for PyPI packages. Its checks are
[MCP](https://modelcontextprotocol.io) tools, so Claude Code, Claude Desktop or any MCP client can
check a package before installing it. They combine registry metadata, vulnerability data,
release-provenance signals, version diffs and static analysis into one outcome:

| Outcome | Meaning |
| --- | --- |
| `avoid` | Evidence of malicious behaviour or another blocking condition |
| `adopt_with_caution` | Meaningful risks or unresolved concerns |
| `no_blocking_findings` | The completed checks found nothing blocking (not a safety guarantee) |
| `needs_review` | An essential check failed or the result is inconclusive |

> **Status: v1.0.0, complete.** Five phases, each ending on a gate: the tools, the remote MCP
> server, the agent and its web app, guardrails, and the UI (reports in [docs/](#documentation)).

## Why

Supply-chain attacks increasingly ship malicious versions of *legitimate* packages, as in the
LiteLLM PyPI compromise of March 2026. A vulnerability database reports nothing in the first hours;
signals like "this release has no matching tag or CI run" or "this version adds a `.pth` file that
runs on every Python startup" do. DepScout collects those signals.

## The MCP tools

| Area | Tools | Permission |
| --- | --- | --- |
| Registry | `get_package_metadata`, `list_versions`, `check_provenance` | `registry:read` |
| Names | `typosquat_check` (look-alikes of popular packages) | `registry:read` |
| Vulnerabilities | `osv_lookup` (OSV.dev, including malicious-package reports) | `vuln:read` |
| Analysis | `diff_versions`\*, `static_scan`\* (GuardDog, with no network) | `analysis:static` |
| Assessment | `assess_package`\*: runs the checks and applies fixed outcome rules, no LLM | `assess:run` |
| Jobs | `get_job_status`, `get_job_result` | `jobs:read` |

\* Slow tools: they return a job at once, which the client follows with `get_job_status` and reads
with `get_job_result`. The `assess-dependency` prompt asks the model to assess a release and cite
its evidence.

Part of `assess_package`'s report for pillow 2.2.1, a release from 2013:

```json
{
  "name": "pillow", "version": "2.2.1", "compared_with": "2.2.0",
  "outcome": {
    "outcome": "avoid",
    "rationale": "Avoid: Critical: GHSA-8g5g-8vmr-9782: known vulnerability affecting pillow 2.2.1 (and 10 more like it). 2 less severe reasons also apply."
  },
  "reasons": [
    { "rule": "critical_finding", "outcome": "avoid", "explanation": "Critical: GHSA-8g5g-8vmr-9782: known vulnerability affecting pillow 2.2.1 (and 10 more like it)" },
    { "rule": "risk_finding", "outcome": "adopt_with_caution", "explanation": "Detects steganography decode followed by code execution (1 place, e.g. Pillow-2.2.1.data/scripts/pildriver.py:210)" }
  ]
}
```

Every finding links to its evidence, such as
`{"source": "https://osv.dev/vulnerability/GHSA-8g5g-8vmr-9782", "observation": "OSV.dev lists GHSA-8g5g-8vmr-9782 as affecting pillow 2.2.1"}`.

Downloaded packages are inspected as data, never installed or executed. Untrusted text from a
package (its README, descriptions, code) comes back labelled as `untrusted_content` and capped in
length, so a client's model can tell it from DepScout's own findings.

## Use it from your MCP client

DepScout runs two ways: **locally**, as an stdio server your client starts (single user, no login),
or **remotely**, as a multi-user server with logins, permissions, a job queue and an AI agent
(below). Ask the client in plain words, such as "Use DepScout to assess pillow 2.2.1": it calls
`assess_package`, follows the job, and reads the report.

### Locally (stdio)

You need [uv](https://docs.astral.sh/uv/) and Git; uv installs Python 3.12 itself. Tested on Linux
(Ubuntu 24.04), including Windows through WSL 2.

```bash
git clone https://github.com/Shayan2002Saha/DepScout.git
cd DepScout
uv sync --locked                                # DepScout and its dependencies (hash-locked)
uv sync --locked --project tools/scanners       # GuardDog, for static_scan (recommended)
```

**Claude Code:**

```bash
claude mcp add depscout -e DEPSCOUT_GUARDDOG=/path/to/DepScout/tools/scanners/.venv/bin/guarddog \
  -- uv --directory /path/to/DepScout run depscout-mcp
```

**Claude Desktop:** open **Settings → Developer → Edit Config**, add DepScout under `mcpServers`
(absolute paths), then quit Claude Desktop fully and reopen it.

```json
{
  "mcpServers": {
    "depscout": {
      "command": "uv",
      "args": ["--directory", "/path/to/DepScout", "run", "depscout-mcp"],
      "env": { "DEPSCOUT_GUARDDOG": "/path/to/DepScout/tools/scanners/.venv/bin/guarddog" }
    }
  }
}
```

On Windows with DepScout inside WSL, start it through `wsl.exe` (replace the distribution and
paths with yours):

```json
{
  "mcpServers": {
    "depscout": {
      "command": "wsl.exe",
      "args": [
        "-d", "Ubuntu-24.04", "--cd", "/home/you/DepScout", "--",
        "env", "DEPSCOUT_GUARDDOG=/home/you/DepScout/tools/scanners/.venv/bin/guarddog",
        "/home/you/.local/bin/uv", "run", "depscout-mcp"
      ]
    }
  }
}
```

The same file works with the MCP Inspector:
`npx @modelcontextprotocol/inspector@2.9.0 --config <file> --server depscout`.

### Remotely (the server, with logins)

Run the stack (next section), then connect. The server requires a login: a client that connects
without one is pointed to Keycloak, registers itself, and opens your browser at the sign-in page;
sign in and approve the permissions it asks for. On `localhost`, each client and your browser need
to trust the stack's own certificate first (see [The certificate](#the-certificate)).

- **Claude Code:** `claude mcp add --transport http depscout https://localhost/mcp`, start Claude
  Code with `NODE_EXTRA_CA_CERTS` pointing at the certificate, then `/mcp` and *Authenticate*.
- **Claude Desktop,** through the `mcp-remote` bridge (its built-in connectors connect from
  Anthropic's cloud, which can't reach a server on your machine or company network):

  ```json
  "depscout": {
    "command": "npx",
    "args": ["-y", "mcp-remote@0.15.2", "https://localhost/mcp"],
    "env": { "NODE_EXTRA_CA_CERTS": "C:\\Users\\you\\depscout\\caddy-root.crt" }
  }
  ```

- **MCP Inspector:** `NODE_EXTRA_CA_CERTS="$PWD/caddy-root.crt" npx @modelcontextprotocol/inspector`,
  then Streamable HTTP, `https://localhost/mcp`, and the OAuth flow.

The web app's **Connect** page shows the same setup for your instance, ready to copy.

Each login sees, and may call, only the tools its role allows: the `user` role gets 8 of the 10
(not `diff_versions` or `static_scan`, which need the `verified` or `admin` role). Every call is
made as you. A job is visible only to the person who started it and the admins of their teams.
Each person has rate limits (per tool per minute, all tools per hour, and 5 unfinished jobs); a call
over a limit is refused with how long to wait. Slow checks run as jobs on separate workers, and
GuardDog runs in a scanner with no network at all.

## Running the stack (Docker Compose)

The remote, multi-user setup runs as containers. You need Docker with Compose. Compose uses
DepScout's published images (`ghcr.io/shayan2002saha/depscout-*`, at `DEPSCOUT_VERSION` in `.env`,
`latest` by default); add `--build` to build them from source instead.

| File | Runs |
| --- | --- |
| `deploy/compose/docker-compose.yml` | **The MCP stack:** a Caddy proxy (the one public entry point, with HTTPS), Keycloak (logins), Redis (the job queue), two copies of the MCP server, a worker for the slow checks, and a scanner that runs GuardDog with no network |
| `deploy/compose/docker-compose.app.yml` | The MCP stack (it includes the file above) **plus the agent and the web app:** agent workers that run assessments with a model (Ollama with `qwen3.5:4b` by default, 3.3 GB, downloaded on the first start), calling DepScout's tools as the user, with guardrails; Postgres for the runs; the web app and its backend (the App API), under `/app` |

```bash
uv run depscout-setup                                          # once: creates deploy/compose/.env
docker compose -f deploy/compose/docker-compose.yml up -d      # the MCP stack
docker compose -f deploy/compose/docker-compose.app.yml up -d  # or: with the agent and the web app
docker compose -f deploy/compose/docker-compose.app.yml down   # stop (add -v to delete all data)
```

`depscout-setup` generates every internal password and secret into `deploy/compose/.env`, readable
only by you, and never changes a value that is already set. Back that file up, and never commit it
(git ignores it). Both Compose files are the same project (`depscout`), so you can switch between
them and keep your data (going back to the MCP stack alone needs `--remove-orphans`).

**With an NVIDIA GPU**, add `-f deploy/compose/docker-compose.gpu.yml` after the app file, and
Ollama runs the model on the GPU (it needs the NVIDIA driver and Container Toolkit; on WSL the
driver comes from Windows). Without it the model runs on the CPU: several times slower.

| Address | What |
| --- | --- |
| `https://localhost/mcp` | The MCP server |
| `https://localhost/app/` | The web app (with the app file) |
| `https://localhost/auth` | Keycloak: logins, and the admin console (user `admin`, password `KEYCLOAK_ADMIN_PASSWORD` in `.env`) |
| `https://localhost/auth/realms/depscout/account` | Your account: connected apps (Claude Desktop shows as "MCP CLI Proxy") with **Remove access**, sign-out, password |

Three test accounts are created on the first start, with their passwords in `.env`: `dev-user`
(role `user`, a member of team `dev`), `dev-admin` (role `admin`, an admin of team `dev`) and
`dev-outsider` (role `user`, in no team). Teams are Keycloak groups.

### The certificate

On `localhost`, Caddy signs its own certificate with a local certificate authority, which your
browser and tools don't know yet. Copy its root certificate out and give it to the client you use:

```bash
docker compose -f deploy/compose/docker-compose.yml cp \
  proxy:/data/caddy/pki/authorities/local/root.crt ./caddy-root.crt
curl --cacert caddy-root.crt https://localhost/health        # curl
export NODE_EXTRA_CA_CERTS="$PWD/caddy-root.crt"              # Node tools (Claude Code, mcp-remote)
export SSL_CERT_FILE="$PWD/caddy-root.crt"                    # Python tools
```

On Windows, for your browser, double-click the `.crt` file, choose *Install Certificate*, *Current
User*, and *Trusted Root Certification Authorities*. That root can sign a certificate for any site,
so keep it on your machine. On a server with a real domain, set `DEPSCOUT_PUBLIC_HOST` in `.env`
(its DNS pointing at the server, ports 80 and 443 open) and Caddy gets a Let's Encrypt certificate
by itself (see [EXPLANATION §5.6](docs/EXPLANATION.md#56-the-local-compose-stack-ds-34)).

### Signing out and disconnecting clients

Signing out ends your browser session only: MCP clients hold their own *offline* logins, which keep
working for up to 8 hours without use (24 hours at most). To disconnect a client, use **Remove
access** on the account page; it stops working once its current access token expires (5 minutes at
most). Registrations unused for 7 days (`DEPSCOUT_UNUSED_APP_DAYS`) are deleted automatically (see
[EXPLANATION §5.17](docs/EXPLANATION.md#517-signing-out-connected-apps-and-the-account-page-ds-51)).

## The agent and its guardrails

With the app file, an **AI agent** answers a question about a release: it runs `assess_package`
first, calls DepScout's other tools **as the user**, over MCP, and writes a report whose every claim
cites the step behind it.

- **The rules set the floor.** The fixed rules' outcome is the minimum; the AI can only be stricter
  ([ADR-0005](docs/adr/0005-outcome-floor.md)). A release or name that doesn't exist ends the run on
  the rules alone.
- **Guardrails,** judged by the run's own model in a separate prompt
  ([ADR-0007](docs/adr/0007-phase4-guardrails.md)): package text that looks like instructions to an
  AI is withheld before the model sees it, and each claim is checked against the step it cites. A
  tool call must name the run's own package, and a link found only in package text can't be cited,
  whatever any model says. Every decision is stored with the run.
- **Models:** a local Ollama by default. Admins (role `admin`) can add others, with an API key if
  needed, on the **Model settings** page; every user can pick one. Keys are stored encrypted and
  never shown again. Off unless `DEPSCOUT_LLM_ALLOW_USER_KEYS=true`; only the providers in
  `DEPSCOUT_LLM_ALLOWED_PROVIDERS` and the addresses in `DEPSCOUT_LLM_ALLOWED_BASE_URLS` are
  allowed ([EXPLANATION §7.11](docs/EXPLANATION.md#711-admin-managed-model-settings-and-test-connection-ds-85)).

## The web app

The web app (`https://localhost/app/`) is one more client of the same tools and the agent, for
people who'd rather click than type. It talks only to its own backend, so no token or key ever
reaches the browser, and its Content-Security-Policy allows nothing from other sites.

- **Ask:** a package, a version (the latest if empty), your question and, if admins added some, the
  model.
- **The run page:** the steps live, in plain words; the report with its outcome, the rules' minimum,
  each claim with its evidence and its check; what the guardrails stopped.
- **Runs:** your runs, searchable by package, state, outcome and date; team admins also find their
  members' runs.
- **Model settings** (admins) and **Connect** (the MCP setup above, for your instance).

![The run page: the outcome, the AI's report with each claim's evidence, the guardrails and the
steps](docs/media/run-page.png)

## Settings

The MCP server's own settings (the Compose stack sets them for you):

| Variable | Purpose |
| --- | --- |
| `DEPSCOUT_GUARDDOG` | Path to the GuardDog program. Without it, `static_scan` is skipped and assessments end in `needs_review`. |
| `GITHUB_TOKEN` | Optional, read-only. Raises GitHub's rate limit for the Git-tag check. The server's own token: never taken from, or passed to, a client. |
| `DEPSCOUT_LOG_LEVEL` | Log level (default `INFO`). Logs go to stderr; stdout carries the MCP protocol. |
| `DEPSCOUT_AUTH_ISSUER` | HTTP mode: the Keycloak realm's public address, as it appears in tokens. Required unless `DEPSCOUT_AUTH=off`. |
| `DEPSCOUT_PUBLIC_URL` | HTTP mode: the address clients use to reach the server (such as `https://localhost`). |
| `DEPSCOUT_AUTH_JWKS_URL` | HTTP mode: where to fetch Keycloak's public keys (default: the issuer's). |
| `DEPSCOUT_AUTH_AUDIENCE` | HTTP mode: the audience tokens must name (default `depscout-mcp`). |
| `DEPSCOUT_AUTH` | `off` runs HTTP mode without a login, for trying it on your own machine only. |
| `DEPSCOUT_REDIS_URL` | HTTP mode: queue slow checks on this Redis for `depscout-worker` processes; without it, jobs run in the server's memory. |
| `DEPSCOUT_REDIS_CA` | The authority that signed Redis's TLS certificate, if it isn't a public one. |
| `DEPSCOUT_HTTP_HOST` / `DEPSCOUT_HTTP_PORT` | HTTP mode: address and port to listen on (default `127.0.0.1:8000`). |
| `DEPSCOUT_HTTP_ALLOWED_HOSTS` | HTTP mode: host names clients may use besides localhost, such as the proxy's public name. |
| `DEPSCOUT_LIMIT_QUICK_PER_MINUTE` | Calls per minute per user to each quick tool (default `60`). |
| `DEPSCOUT_LIMIT_JOBS_PER_MINUTE` | Calls per minute per user to each tool that starts a job (default `10`). |
| `DEPSCOUT_LIMIT_POLLS_PER_MINUTE` | Calls per minute per user to `get_job_status` and `get_job_result` each (default `120`). |
| `DEPSCOUT_LIMIT_PER_HOUR` | Calls per hour per user to all tools together (default `600`). |
| `DEPSCOUT_LIMIT_ACTIVE_JOBS` | Unfinished jobs per user at once (default `5`). |
| `DEPSCOUT_SCAN_DIR` | Hand GuardDog scans to a separate `depscout-scanner` through this shared folder (set in the Compose stack, where the scanner has no network). |
| `DEPSCOUT_WORKER_CONCURRENCY` / `DEPSCOUT_SCANNER_CONCURRENCY` | Jobs or scans run at once (default `2`). |
| `DEPSCOUT_RELEASE_CACHE` | A folder where downloaded release files are kept for reuse, checked against PyPI's SHA-256 each time. |
| `DEPSCOUT_RELEASE_CACHE_SIZE` | The release cache's size limit (default `2g` with a cache folder, else `500m`). |

The stack's own settings (container limits, the model and Ollama, the agent's budgets, per-user run
limits) are explained in `deploy/compose/.env.example`. After updating DepScout, run
`uv run depscout-setup` again (it adds new settings with their defaults and never changes yours),
then `up -d` again with the file you use, and restart Redis if `deploy/compose/redis/acl-rules.txt`
changed, Keycloak if its theme folder was replaced, or the proxy if a file in
`deploy/compose/routes/` changed: each reads those files only when it starts.

## Development

```bash
DEPSCOUT_GUARDDOG=tools/scanners/.venv/bin/guarddog uv run pytest
```

The job-queue tests need a Redis they may wipe, and the database tests a Postgres; both are skipped
without one:

```bash
docker run -d --rm --name depscout-test-redis -p 127.0.0.1:6390:6379 redis:8.10.1-alpine
docker run -d --rm --name depscout-test-postgres -p 127.0.0.1:5433:5432 -e POSTGRES_PASSWORD=test postgres:18.6-alpine
DEPSCOUT_TEST_REDIS_URL=redis://127.0.0.1:6390/0 \
DEPSCOUT_TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:5433/postgres uv run pytest
```

(`eval "$(scripts/start_test_redis_tls.sh)"` adds a TLS Redis for the TLS test.) CI never talks to
a model; `DEPSCOUT_TEST_OLLAMA_URL` turns on the one test that asks a real one, and
`uv run depscout-llm-probe` checks a model by hand.

**The web app** (`apps/web`, React with Vite): no Node to install; `apps/web/npm.sh` runs npm in the
same pinned image as the build and CI (`ci`, `test`, `run check`, `run build`). `apps/web/e2e.sh`
runs the accessibility and keyboard checks in a real browser (as CI does), and
`apps/web/live-gate.sh` walks the two user journeys on a running stack.

**Checking a stack:** `uv run python scripts/check_remote_stack.py --ca caddy-root.crt` signs in as
the test accounts and checks a running stack end to end (tools per login, jobs, rate limits, the
scanner's isolation, the web app, a run on an agent worker), printing PASS or FAIL per check and
never a secret. `--gate` also kills an agent worker mid-run and checks that another resumes it.
`scripts/eval_agent.py` measures the agent on the labelled set's real packages.

**The MCP server by hand:** `uv run depscout-mcp` (stdio), or
`DEPSCOUT_AUTH=off uv run depscout-mcp --http` for Streamable HTTP on your own machine without a
login.

## Limitations

- **PyPI only.** npm and other ecosystems are out of scope.
- **`no_blocking_findings` is not a safety guarantee.** It means the checks that ran found nothing
  blocking. New attacks can use techniques none of the checks recognise.
- **No sandbox.** Packages are read as data, never installed or run, so behaviour that only shows
  at runtime isn't observed.
- **Malicious code that looks like ordinary code isn't caught until an advisory is published**:
  for example, reading environment variables and sending them out, as the 2022 ctx takeover did.
- **Typosquats of short names** (under 8 characters, such as `urlib3`) get only low confidence and
  don't change the outcome: by name alone, many honest projects look the same.
- **One release at a time.** Dependencies are not assessed (no dependency-tree check).
- **Advisories arrive late.** OSV may list nothing for hours after a malicious upload; the diff,
  static scan and provenance checks exist for that window.
- **First releases always get `needs_review`,** because there is no earlier release to compare with.
- **Local mode keeps jobs in memory** and has no login (per the MCP spec). The Compose stack keeps
  jobs in Redis.
- **Provenance is trusted from PyPI.** Attestations are read as PyPI verified them, not re-verified
  cryptographically.
- **The guardrails judge with the run's own model,** and only `qwen3.5:4b` has been measured; the
  fixed rules (the outcome floor, the package rule, the link rule) hold whatever any model says.
  MCP clients other than DepScout's agent get labelled, capped `untrusted_content`, not guardrail
  scoring.
- **The claim check can reject a harmless but embellished claim;** after two refusals the run ends
  as `needs_review` on the rules' own reasons.
- **The published images are for amd64,** and native Windows isn't supported (run DepScout in WSL).

## Documentation

- [Design plan](docs/PLAN.md): architecture, roadmap and rationale
- [How it works](docs/EXPLANATION.md): what was built and why, section by section
- Reports, one per phase: [1 feasibility](docs/phase1-feasibility.md), [2 remote MCP](docs/phase2-report.md),
  [3 the agent and web app](docs/phase3-report.md), [4 guardrails](docs/phase4-report.md),
  [5 the UI and the release](docs/phase5-report.md)
- [Architecture decisions](docs/adr/): one short record per decision

## Data sources

- Popular-package list for `typosquat_check`: "top-pypi-packages" by Hugo van Kemenade and
  contributors, release 2026.10.1, https://doi.org/10.5281/zenodo.23082845, licensed
  CC-BY-4.0. DepScout redistributes only the project names, normalized, in download order.

## License

[MIT](LICENSE).
