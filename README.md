# DepScout

**Is it safe to adopt this open-source package or version?** DepScout answers that with evidence.

DepScout is an open-source, self-hostable investigator for PyPI packages. It combines registry
metadata, vulnerability data, release-provenance signals, version diffs and static analysis into
one outcome, with every finding linked to the tool result behind it:

| Outcome | Meaning |
| --- | --- |
| `avoid` | Evidence of malicious behaviour or another blocking condition |
| `adopt_with_caution` | Meaningful risks or unresolved concerns |
| `no_blocking_findings` | The completed checks found nothing blocking (not a safety guarantee) |
| `needs_review` | An essential check failed or the result is inconclusive |

Everything is exposed over [MCP](https://modelcontextprotocol.io), so Claude Desktop, Cursor,
Claude Code or any MCP client can check a package before installing it.

> **Status:** Phases 1 to 3 are complete: the tools ([Phase 1
> report](docs/phase1-feasibility.md)), the remote MCP server ([Phase 2 report](docs/phase2-report.md))
> and the agent and web app ([Phase 3 report](docs/phase3-report.md)). Nothing is released yet, and
> interfaces may change.

## Why

Supply-chain attacks increasingly ship malicious versions of *legitimate* packages, as in the
LiteLLM PyPI compromise of March 2026. A vulnerability database reports nothing in the first hours;
signals like "this release has no matching tag or CI run" or "this version adds a `.pth` file that
runs on every Python startup" do. DepScout collects those signals.

## Tools

| Area | Tools |
| --- | --- |
| Registry | `get_package_metadata`, `list_versions`, `check_provenance`, `diff_versions`* |
| Vulnerabilities | `osv_lookup` (OSV.dev, including malicious-package reports) |
| Analysis | `typosquat_check`, `static_scan`* (GuardDog) |
| Assessment | `assess_package`*: runs the checks and applies fixed outcome rules, no LLM |
| Jobs | `get_job_status`, `get_job_result` |

\* Slow tools: they return a job at once, which the client follows with `get_job_status` and
reads with `get_job_result`.

Downloaded packages are inspected as data and never installed or executed. Sandboxed installs,
multi-user OAuth, the web app and the bring-your-own-LLM agent come in later phases.

## Getting started

You need [uv](https://docs.astral.sh/uv/) and Git. uv installs Python 3.12 itself. DepScout is
tested on Linux (Ubuntu 24.04), including Windows through WSL 2. macOS should work but is
untested; native Windows isn't supported yet (see [Limitations](#limitations)).

```bash
git clone https://github.com/Shayan2002Saha/DepScout.git
cd DepScout
uv sync --locked                                # DepScout and its dependencies (hash-locked)
uv sync --locked --project tools/scanners       # GuardDog, for static_scan (recommended)
```

Check that everything works:

```bash
DEPSCOUT_GUARDDOG=tools/scanners/.venv/bin/guarddog uv run pytest
```

The job-queue tests need a Redis they may wipe, and are skipped without one. To run them too, start
a throwaway Redis, and for the TLS test a TLS Redis:

```bash
docker run -d --rm --name depscout-test-redis -p 127.0.0.1:6390:6379 redis:8.10.1-alpine
eval "$(scripts/start_test_redis_tls.sh)"
DEPSCOUT_TEST_REDIS_URL=redis://127.0.0.1:6390/0 uv run pytest
```

The database tests need a Postgres they may create databases on, and are skipped without one:

```bash
docker run -d --rm --name depscout-test-postgres -p 127.0.0.1:5433:5432 -e POSTGRES_PASSWORD=test postgres:18.6-alpine
DEPSCOUT_TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:5433/postgres uv run pytest
```

One test asks a real model to make a tool call, and runs only when given an Ollama address
(`DEPSCOUT_TEST_OLLAMA_URL=http://127.0.0.1:11434`); CI never talks to a model. To check a model
yourself, `uv run depscout-llm-probe` asks it for one valid tool call and prints the result as
JSON (settings `DEPSCOUT_LLM_*`; EXPLANATION §6.8).

**Trying the agent by hand:** `depscout-agent` runs one assessment against a running stack and
prints the report as JSON. It needs a token for a user with DepScout's scopes, in the environment
(never on the command line), and a model it can reach. The stack's Ollama has no published port, so
run it in the agent container, which reaches both the model and the MCP server. From the repository
root, with the app stack running:

```bash
# A 5-minute token for the test account dev-user (passwords are read from deploy/compose/.env).
export DEPSCOUT_MCP_TOKEN=$(SSL_CERT_FILE=caddy-root.crt uv run python -c "import asyncio, sys; sys.path.insert(0, 'scripts'); import check_remote_stack as c; print(asyncio.run(c.token(c.read_env(), 'dev-user')))")
docker compose -f deploy/compose/docker-compose.app.yml exec -T \
  -e DEPSCOUT_MCP_TOKEN -e DEPSCOUT_MCP_URL=http://mcp-server:8000/mcp \
  agent depscout-agent urllib3 --version 1.26.5 --question "Which version should I use?"
```

`caddy-root.crt` is the stack's own certificate authority (see "Checking a stack" below). Use
`'dev-admin'` for a user who may also call `static_scan` and `diff_versions`.

In the stack, the agent workers run assessments for the web app instead (EXPLANATION §6.10).

**Working on the web app** (`apps/web`, React with Vite; EXPLANATION §6.12): no Node to install.
`apps/web/npm.sh` runs npm in the same pinned Node image as the Docker build and CI:

```bash
apps/web/npm.sh ci            # install exactly what package-lock.json says
apps/web/npm.sh test          # the tests
apps/web/npm.sh run build     # type-check and build into apps/web/dist
```

Start the MCP server over stdio (an MCP client normally starts it for you):

```bash
uv run depscout-mcp
```

Or over Streamable HTTP, for remote use. HTTP mode requires a login through Keycloak (the
Compose stack below sets it up), and refuses to start without its settings. To try it on your own
machine without a login:

```bash
DEPSCOUT_AUTH=off uv run depscout-mcp --http    # http://127.0.0.1:8000/mcp, health check at /health
```

### Settings

| Variable | Purpose |
| --- | --- |
| `DEPSCOUT_GUARDDOG` | Path to the GuardDog program. Without it, `static_scan` is skipped and assessments end in `needs_review`. |
| `GITHUB_TOKEN` | Optional, read-only. Raises GitHub's rate limit for the Git-tag check. It's the server's own token: never taken from, or passed to, a client. |
| `DEPSCOUT_LOG_LEVEL` | Log level (default `INFO`). Logs go to stderr; stdout carries the MCP protocol. |
| `DEPSCOUT_AUTH_ISSUER` | HTTP mode: the Keycloak realm's public address, as it appears in tokens (such as `https://localhost/auth/realms/depscout`). Required unless `DEPSCOUT_AUTH=off`. |
| `DEPSCOUT_PUBLIC_URL` | HTTP mode: the address clients use to reach the server (such as `https://localhost`). |
| `DEPSCOUT_AUTH_JWKS_URL` | HTTP mode: where to fetch Keycloak's public keys (default: the issuer's). |
| `DEPSCOUT_AUTH_AUDIENCE` | HTTP mode: the audience tokens must name (default `depscout-mcp`). |
| `DEPSCOUT_AUTH` | `off` runs HTTP mode without a login, for trying it on your own machine only. |
| `DEPSCOUT_REDIS_URL` | HTTP mode: queue slow checks on this Redis for `depscout-worker` processes (`redis://` or `rediss://`); without it, jobs run in the server's memory. |
| `DEPSCOUT_REDIS_CA` | The authority that signed Redis's TLS certificate, if it isn't a public one. |
| `DEPSCOUT_HTTP_HOST` | HTTP mode: address to listen on (default `127.0.0.1`; `0.0.0.0` in a container). |
| `DEPSCOUT_HTTP_PORT` | HTTP mode: port (default `8000`). |
| `DEPSCOUT_HTTP_ALLOWED_HOSTS` | HTTP mode: comma-separated host names clients may use besides localhost, such as the proxy's public name. Other names are refused. |
| `DEPSCOUT_LIMIT_QUICK_PER_MINUTE` | HTTP mode with a login: calls per minute per user to each quick lookup tool (default `60`). |
| `DEPSCOUT_LIMIT_JOBS_PER_MINUTE` | HTTP mode with a login: calls per minute per user to each tool that starts a job (default `10`). |
| `DEPSCOUT_LIMIT_POLLS_PER_MINUTE` | HTTP mode with a login: calls per minute per user to `get_job_status` and `get_job_result` each (default `120`). |
| `DEPSCOUT_LIMIT_PER_HOUR` | HTTP mode with a login: calls per hour per user to all tools together (default `600`). |
| `DEPSCOUT_LIMIT_ACTIVE_JOBS` | HTTP mode with a login: unfinished jobs per user at once (default `5`). |
| `DEPSCOUT_SCAN_DIR` | Hand GuardDog scans to a separate `depscout-scanner` through this shared folder, instead of running GuardDog here (set in the Compose stack, where the scanner has no network). |
| `DEPSCOUT_WORKER_CONCURRENCY` | `depscout-worker`: jobs run at once (default `2`). |
| `DEPSCOUT_SCANNER_CONCURRENCY` | `depscout-scanner`: scans run at once (default `2`). |
| `DEPSCOUT_RELEASE_CACHE` | A folder where downloaded release files are kept for reuse, checked against PyPI's SHA-256 each time. Without it, a temporary folder is used and removed when the process stops. |
| `DEPSCOUT_RELEASE_CACHE_SIZE` | The release cache's size limit (default `2g` with `DEPSCOUT_RELEASE_CACHE`, else `500m`); the least recently used files go first. |

### Claude Code

```bash
claude mcp add depscout -e DEPSCOUT_GUARDDOG=/path/to/DepScout/tools/scanners/.venv/bin/guarddog \
  -- uv --directory /path/to/DepScout run depscout-mcp
```

### Claude Desktop

Open **Settings → Developer → Edit Config** and add DepScout under `mcpServers` (use absolute paths),
then quit Claude Desktop fully and reopen it.

Linux or macOS:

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

Windows, with DepScout inside WSL (replace the distribution name and paths with yours):

```json
{
  "mcpServers": {
    "depscout": {
      "command": "wsl.exe",
      "args": [
        "-d", "Ubuntu-24.04",
        "--cd", "/home/you/DepScout",
        "--",
        "env", "DEPSCOUT_GUARDDOG=/home/you/DepScout/tools/scanners/.venv/bin/guarddog",
        "/home/you/.local/bin/uv", "run", "depscout-mcp"
      ]
    }
  }
}
```

The same `mcpServers` file works with the MCP Inspector:
`npx @modelcontextprotocol/inspector@2.9.0 --config <file> --server depscout`.

### Using it

Ask the client in plain words ("Use DepScout to assess pillow 2.2.1"), or use the
`assess-dependency` prompt, which also asks the model to cite its evidence. Behind the scenes the
model calls `assess_package`, polls `get_job_status` until the job has finished, and reads the
report with `get_job_result`.

### Example output

Part of the report for pillow 2.2.1, a release from 2013 (live data, 21 October 2026):

```json
{
  "name": "pillow",
  "version": "2.2.1",
  "compared_with": "2.2.0",
  "outcome": {
    "outcome": "avoid",
    "rationale": "Avoid: Critical: GHSA-8g5g-8vmr-9782: known vulnerability affecting pillow 2.2.1 (and 10 more like it). 2 less severe reasons also apply."
  },
  "reasons": [
    { "rule": "critical_finding", "outcome": "avoid",
      "explanation": "Critical: GHSA-8g5g-8vmr-9782: known vulnerability affecting pillow 2.2.1 (and 10 more like it)" },
    { "rule": "risk_finding", "outcome": "adopt_with_caution",
      "explanation": "GHSA-58r4-6rv3-gfh8: known vulnerability affecting pillow 2.2.1 (and 54 more like it)" },
    { "rule": "risk_finding", "outcome": "adopt_with_caution",
      "explanation": "Detects steganography decode followed by code execution (1 place, e.g. Pillow-2.2.1.data/scripts/pildriver.py:210)" }
  ]
}
```

Every finding links to its evidence, for example
`{"source": "https://osv.dev/vulnerability/GHSA-8g5g-8vmr-9782", "observation": "OSV.dev lists GHSA-8g5g-8vmr-9782 as affecting pillow 2.2.1"}`.
The report also lists every finding with how it was weighed, and each check's result.

## Running the remote stack (Docker Compose)

The remote, multi-user setup runs as containers, from one of two Compose files. You need Docker
with Compose.

| File | Runs |
| --- | --- |
| `deploy/compose/docker-compose.yml` | **The MCP stack:** a Caddy proxy (the one public entry point, with HTTPS), Keycloak (logins), Redis (the job queue), two copies of the MCP server over HTTP, a worker that runs the slow checks, and a scanner that runs GuardDog with no network at all |
| `deploy/compose/docker-compose.app.yml` | The MCP stack (it includes the file above) **plus the web app and the agent** (Phase 3): the web app (its pages, `web`, and its backend, the App API, both under `/app`), Postgres (assessment runs), Ollama (the local model, `qwen3.5:4b`, downloaded once on the first start: 3.3 GB) and the agent workers (`agent`: they run the web app's assessments with the model, calling DepScout's tools as the user, with guardrails judged by the same model: Phase 4); a one-off `migrate` service brings the database up to date before the App API starts |

```bash
uv run depscout-setup                                                  # once: creates deploy/compose/.env
docker compose -f deploy/compose/docker-compose.yml up -d --build      # the MCP stack only
docker compose -f deploy/compose/docker-compose.app.yml up -d --build  # or: the MCP stack + the web app
docker compose -f deploy/compose/docker-compose.app.yml down           # stop (add -v to delete all data)
```

Both files are the same Compose project (`depscout`), so you can switch between them and keep your
data; going from the web app back to the MCP stack alone needs `--remove-orphans` to stop the web
app's containers. Use the file you started with for later commands (the app file reaches every
service).

`depscout-setup` generates every internal password and secret into `deploy/compose/.env`,
readable only by you. It never changes a value that is already set, so it's safe to run again.
Back that file up, and never commit it (git ignores it).

**With an NVIDIA GPU**, add `-f deploy/compose/docker-compose.gpu.yml` after the app file in the `up`
command, and Ollama runs the model on the GPU. That needs the NVIDIA driver and NVIDIA's Container Toolkit in
Docker (on WSL, the driver comes from Windows and the toolkit is installed inside WSL); without
them Docker refuses to start Ollama ("failed to discover GPU vendor"). Leave the file out and the
model runs on the CPU: several times slower, and using up to `DEPSCOUT_OLLAMA_MEMORY` of memory.

**Email in development:** start with `--profile mail` and Keycloak's emails (password resets,
invitations, once they're turned on) land in Mailpit, at `http://127.0.0.1:8025`, reachable from
this machine only. Nothing is sent out.

Every DepScout container has CPU, memory, process and temporary-space limits, set in `.env`
(`DEPSCOUT_SERVER_*`, `DEPSCOUT_WORKER_*`, `DEPSCOUT_SCANNER_*`, `DEPSCOUT_SCAN_SPACE`,
`DEPSCOUT_POSTGRES_*`, `DEPSCOUT_OLLAMA_*`, `DEPSCOUT_API_*`, and per-user runs:
`DEPSCOUT_LIMIT_ACTIVE_RUNS`, `DEPSCOUT_LIMIT_RUNS_PER_MINUTE`; see
[EXPLANATION §5.14](docs/EXPLANATION.md#514-isolating-the-worker-and-the-scanner-ds-43)). To change
`DEPSCOUT_SCAN_SPACE`, run `docker compose down` first: Docker keeps a volume's options until the
volume is removed.
The worker also keeps downloaded release files on disk for reuse (`DEPSCOUT_RELEASE_CACHE_SIZE`,
default 2 GB; see [EXPLANATION §5.15](docs/EXPLANATION.md#515-caching-release-files-ds-44)).

**The model and the agent** (the model's and Ollama's settings are explained in
`deploy/compose/.env.example`; the agent's take their defaults from `docker-compose.app.yml` and can
be set in `.env` too):
`DEPSCOUT_LLM_MODEL` (default `qwen3.5:4b`) and `DEPSCOUT_LLM_CONTEXT` (16384 tokens);
`DEPSCOUT_OLLAMA_PARALLEL`, how many requests Ollama answers at once (default 1);
`DEPSCOUT_OLLAMA_KEEP_ALIVE`, how long the model stays loaded after the last run (default 30
minutes; reloading takes a minute or two); `DEPSCOUT_AGENT_CONCURRENCY`, runs at once per agent
worker (default: the same as `DEPSCOUT_OLLAMA_PARALLEL`); and each run's budgets,
`DEPSCOUT_AGENT_RUN_SECONDS` (900, per try; a run has at most 3 tries) and
`DEPSCOUT_AGENT_TOKEN_BUDGET` (200,000 model tokens). A killed worker's run is taken over when
arq's claim on it lapses: after the time budget plus `DEPSCOUT_AGENT_ARQ_GRACE` (120 s) plus
10 s, about 17 minutes by default
([EXPLANATION §6.14](docs/EXPLANATION.md#614-the-phase-3-gate-ds-65)).

**Guardrails** (Phase 4) need no extra service: the agent's own model judges, in a separate prompt,
whether package text holds instructions aimed at an AI (withheld if so) and whether each claim in a
report is supported by the step it cites (sent back if not); every decision is stored with the run.
A tool call must name the run's own package, and a link found only in package text can't be cited
([EXPLANATION §7](docs/EXPLANATION.md#7-guardrails-phase-4)).

**Model settings** (Phase 4): admins (role `admin`) can add other models, with an API key if one is
needed, on the web app's **Model settings** page; every user can then pick one when asking about a
package. Keys are stored encrypted and never shown again (only their last four characters, to
admins). Off unless `DEPSCOUT_LLM_ALLOW_USER_KEYS=true` in `.env`; the providers allowed are
`DEPSCOUT_LLM_ALLOWED_PROVIDERS` (`ollama`, and `openai` for OpenAI's API or any server speaking
it), and the only addresses a setting may use are `DEPSCOUT_LLM_ALLOWED_BASE_URLS` (by default the
instance's own Ollama), so nobody can point the agent at a service inside the stack.
`depscout-setup` generates the master key that encrypts the keys (`DEPSCOUT_SECRETS_MASTER_KEY`)
([EXPLANATION §7.9](docs/EXPLANATION.md#79-users-own-model-settings-and-api-keys-ds-83) and
[§7.11](docs/EXPLANATION.md#711-admin-managed-model-settings-and-test-connection-ds-85)).

| Address | What |
| --- | --- |
| `https://localhost/mcp` | The MCP server |
| `https://localhost/auth` | Keycloak: logins, and the admin console (user `admin`, password `KEYCLOAK_ADMIN_PASSWORD` in `.env`) |
| `https://localhost/app/` | The web app (with `docker-compose.app.yml`): sign in (always asks for the password), ask about a package, follow the run, read the report; admins also manage the model settings |
| `https://localhost/auth/realms/depscout/account` | Your DepScout account: connected apps (Claude Desktop shows as "MCP CLI Proxy"), with **Remove access** for each; sign-out; password |

Three test accounts are created on the first start, with their passwords in `.env`: `dev-user`
(role `user`, a member of team `dev`), `dev-admin` (role `admin`, an admin of team `dev`) and
`dev-outsider` (role `user`, in no team). Teams are Keycloak groups: a job is visible to the person
who started it and the admins of their teams.

**The certificate.** On `localhost`, Caddy signs its own certificate with a local certificate
authority, which your browser and tools don't know yet. Copy its root certificate out and give it
to the client you use:

```bash
docker compose -f deploy/compose/docker-compose.yml cp \
  proxy:/data/caddy/pki/authorities/local/root.crt ./caddy-root.crt
curl --cacert caddy-root.crt https://localhost/health        # curl
export NODE_EXTRA_CA_CERTS="$PWD/caddy-root.crt"              # Node tools (MCP Inspector)
export SSL_CERT_FILE="$PWD/caddy-root.crt"                    # Python tools
```

That root can sign a certificate for any site, so keep it on your machine. On a server with a real
domain, set `DEPSCOUT_PUBLIC_HOST` in `.env` to that name (its DNS pointing at the server, ports 80
and 443 open), and Caddy gets a Let's Encrypt certificate by itself: nothing to trust by hand. See
[EXPLANATION §5.6](docs/EXPLANATION.md#56-the-local-compose-stack-ds-34) for IP addresses,
company networks and internal names.

### Connecting a client

The server requires a login. A client that connects without one is pointed to Keycloak, registers
itself, and opens your browser at Keycloak's login page; log in as `dev-user` or `dev-admin` and
approve. Each client needs to trust Caddy's root certificate (above), and so does your browser,
which shows the login page: otherwise it warns "Not secure". On Windows, double-click the `.crt`
file, choose *Install Certificate*, *Current User*, and *Trusted Root Certification Authorities*.

- **MCP Inspector:** `NODE_EXTRA_CA_CERTS="$PWD/caddy-root.crt" npx @modelcontextprotocol/inspector`,
  then Streamable HTTP, `https://localhost/mcp`, and the OAuth flow.
- **Claude Code:** `claude mcp add --transport http depscout-remote https://localhost/mcp`, start
  Claude Code with `NODE_EXTRA_CA_CERTS` set, then `/mcp` and *Authenticate*.
- **Claude Desktop,** through the `mcp-remote` bridge (its built-in connectors connect from
  Anthropic's cloud, which can't reach a server on your machine or company network):

  ```json
  "depscout": {
    "command": "npx",
    "args": ["-y", "mcp-remote@0.15.2", "https://localhost/mcp"],
    "env": { "NODE_EXTRA_CA_CERTS": "C:\\Users\\you\\depscout\\caddy-root.crt" }
  }
  ```

Each login sees, and may call, only the tools its role allows: `dev-user` gets 8 of the 10 (not
`diff_versions` or `static_scan`, which need the `verified` or `admin` role), `dev-admin` all 10.
Slow checks run as jobs on the worker, and GuardDog runs in a separate scanner with no network at
all; jobs live in Redis, so any server copy answers for any job, and a restart loses none. A job is visible only to the person who started it
and the admins of their teams. If Redis is down, the quick tools keep working and the job tools say
the queue is unavailable; the server reconnects by itself. A job no worker takes up within 15
minutes (at first, or after its worker died) fails with that reason; results are kept for an hour.
Each person has rate limits (per tool per minute, all tools per hour, and 5 unfinished jobs); a
call over a limit is refused with how long to wait.

**Checking a stack.** `uv run python scripts/check_remote_stack.py --ca caddy-root.crt` logs in as
the test accounts and checks the running stack end to end: which tools each login sees and may
call, logins refused without a DepScout token, an assessment through the worker and the scanner,
who can see a job, rate limits, both server copies answering, the scanner's isolation, the account
page and the consent page; with the app stack, also the web app's sign-in and runs, and a run
going from the web app to a report on an agent worker. It prints PASS or FAIL per check and never a
secret; it needs the internet, so it isn't part of CI. Add `--gate` for Phase 3's gate (DS-65): it
scales the agent to two workers, kills the one running an assessment mid-run (`docker kill`), and
checks that the other resumes it with no tool call repeated. It takes a few minutes, and puts the
agent back to one worker afterwards.

**Measuring the agent.** `uv run python scripts/eval_agent.py --label <name> --ca caddy-root.crt`
runs the agent with the stack's local model on the labelled set's real packages and a few
real-world questions (13 runs, about 15 minutes), as dev-user, and prints each run's outcome
against the rules' floor, steps, time, tokens, rejected reports, tool-call repairs and any
recommended release no step checked (EXPLANATION §6.15).

**Signing out and disconnecting apps.** Signing out (on the account page, or Keycloak's logout page)
ends your browser session only: MCP clients such as Claude Desktop and the Inspector hold their own
*offline* logins, which keep working for up to 8 hours without use (24 hours at most). To disconnect
an app, use **Remove access** on the account page; it stops working once its current access token
expires (5 minutes at most). "Not in use" there only means the app has no browser session, not that
it is disconnected. Logging in through an MCP client doesn't keep your browser signed in, so the
account page asks for your password; when a client's login doesn't ask for one, the browser was
already signed in, and the consent page's link shows as whom. Apps register themselves with Keycloak, sometimes more than
once; registrations unused for 7 days (`DEPSCOUT_UNUSED_APP_DAYS`) are deleted automatically. See
[EXPLANATION §5.17](docs/EXPLANATION.md#517-signing-out-connected-apps-and-the-account-page-ds-51).

After updating DepScout, run `uv run depscout-setup` again: it adds settings that are new in
`.env.example`, with their defaults, and never changes values you've set. Then run `up -d --build`
again with the file (or files) you use, and restart:

- **Redis**, if `deploy/compose/redis/acl-rules.txt` changed: Redis reads its access rules only when
  it starts (`docker compose -f deploy/compose/docker-compose.yml restart redis`);
- **Keycloak**, if its theme folder was replaced rather than edited (for example by switching to a
  branch without it and back): the theme is mounted from your working directory, and a running
  Keycloak keeps the folder it started with, quietly falling back to its default theme
  (`docker compose -f deploy/compose/docker-compose.yml restart keycloak`);
- **the proxy**, if a file in `deploy/compose/routes/` was added or changed: Caddy reads its route
  files only when it starts (`docker compose -f deploy/compose/docker-compose.yml restart proxy`).

## Limitations

- **PyPI only.** npm and other ecosystems are out of scope.
- **`no_blocking_findings` is not a safety guarantee.** It means the checks that ran found nothing
  blocking. New attacks can use techniques none of the checks recognise.
- **No sandbox.** Packages are read as data, never installed or run, so behaviour that only shows
  at runtime isn't observed.
- **Malicious code that looks like ordinary code isn't caught until an advisory is published**:
  for example, reading environment variables and sending them out, as the 2022 ctx takeover did.
- **Typosquats of short names** (under 8 characters, such as `urlib3` for `urllib3`) get only low
  confidence and don't change the outcome: by name alone, many honest projects look the same.
- **One release at a time.** Dependencies are not assessed (no dependency-tree check yet).
- **Advisories arrive late.** OSV may list nothing for hours after a malicious upload; the diff,
  static scan and provenance checks exist for that window.
- **First releases always get `needs_review`,** because there is no earlier release to compare with.
- **Local mode keeps jobs in memory.** The stdio server (and HTTP mode without
  `DEPSCOUT_REDIS_URL`) loses its jobs on restart, and has no login (per the MCP spec), so its
  jobs have no owner. The Compose stack keeps jobs in Redis.
- **Provenance is trusted from PyPI.** Attestations are read as PyPI verified them, not re-verified
  cryptographically.
- **The guardrails judge with the run's own model,** and only `qwen3.5:4b` has been measured. A
  weaker model judges worse; the fixed rules (the outcome floor, the package rule, the link rule)
  hold whatever any model says.
- **MCP clients other than DepScout's web app get no guardrail scoring.** Package text reaches them
  labelled as untrusted and capped in length, as before; the guards run only in DepScout's agent.
- **The claim check can reject a harmless but embellished claim,** sending a run's report back,
  and after two refusals the run ends as `needs_review` on the rules' own reasons.
- **Native Windows isn't supported yet.** The scanner and the archive extraction are written and
  tested for Unix-like systems; on Windows, run DepScout inside WSL.

## Documentation

- [Design plan](docs/PLAN.md): architecture, roadmap and rationale
- [How it works](docs/EXPLANATION.md): explanation of the code as it is built
- [Phase 1 feasibility report](docs/phase1-feasibility.md): what was measured, and the decision
- [Phase 2 report](docs/phase2-report.md): remote MCP, the gate, and what Phase 3 carries forward
- [Phase 3 report](docs/phase3-report.md): the agent and the web app, the gate, the local model's
  results, and what Phase 4 carries forward
- [Phase 4 report](docs/phase4-report.md): the guardrails and model settings, the gate, the guards'
  measured results, and what later phases carry forward
- [Architecture decisions](docs/adr/): one short record per decision

## Data sources

- Popular-package list for `typosquat_check`: "top-pypi-packages" by Hugo van Kemenade and
  contributors, release 2026.10.1, https://doi.org/10.5281/zenodo.23082845, licensed
  CC-BY-4.0. DepScout redistributes only the project names, normalized, in download order.

## License

_To be decided._
