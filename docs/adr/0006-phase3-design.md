# ADR-0006: Phase 3: the web app, assessment runs, the agent's token and its model

- Status: accepted
- Date: 2026-11-28
- Jira: DS-55 (decisions from the Phase 3 kickoff, 2026-11-14, and the spikes DS-53 and DS-54)

## Context

Phase 3 adds a web app and an LLM agent on top of the remote MCP server from Phase 2. A user signs
in, asks for an assessment, and an agent worker runs it later: it calls DepScout's tools as that
user, with a local model, and writes a report. The gate: a killed worker resumes its run with no
duplicate tool calls.

Four questions had to be settled: how the web app handles logins, how runs are queued and kept,
how the agent proves it acts for the user, and which model it uses. The kickoff decided the first
two; the spikes measured the last two on the dev stack (Keycloak 26.7.5; an RTX 3050 laptop GPU,
6 GB, under WSL).

## Decision

### The web app: a backend-for-frontend

- The FastAPI App API does the OIDC login (authorization code + PKCE) and keeps the tokens on the
  server. The browser gets only an `HttpOnly` session cookie; no token is readable by page scripts.
- Sign-in always asks for the password (`prompt=login`). Sign-out ends only the web app's login;
  the signed-out screen points to Keycloak's account page, where the browser session ends and
  other apps are removed. The web app has no page of its own for that.
- DepScout admins never see users' logins, sessions, connected apps or other activity.

### Assessment runs

- **Postgres is the source of truth.** Every state change of a run is a row update with a
  timestamp.
- **The pipeline queue is arq on Redis, JSON only** (as ADR-0003), its own queue, consumed by
  separate agent workers. The message carries the run's ID only.
- **LangGraph's Postgres checkpointer** saves the run after every node (`thread_id = job_id`), so a
  reclaimed run resumes from its last completed step.
- **Tool steps are idempotent,** keyed by `(job_id, step, tool, args_hash)`: a repeated step returns
  the stored result instead of calling the tool again.

*Amended 2026-12-06 (DS-59):* the App API logs in to Postgres as a restricted `depscout_api` role
(it may change only a run's state, reason, times and credential; it can't delete), set up with
every start by a one-off `migrate` service, the only service logging in as the database's owner.
Signing out stops the runs started from **that sign-in** (each run records a fingerprint of it),
not all of the user's runs. The pipeline queue is `arq:pipeline`, and the web app follows a run by
polling.

*Amended 2026-12-06 (DS-62):* the agent workers call the MCP server copies **directly** inside the
stack (`http://mcp-server:8000/mcp`), not through the proxy: the server checks the user's token the
same way on either route. They log in to Postgres as a restricted `depscout_agent` role (a run's
state, times, tokens and credential; steps, results and reports; no deletes). The checkpointer's
tables live only in the `langgraph` schema, the one schema that role may create tables in, and a
run's checkpoints are **deleted when it finishes**: they exist only for resuming. Each run has a
time budget (15 minutes, per try since DS-65) and a token budget (200,000 model tokens), both
configurable. A run is tried at most 3 times (a try starts again only when a worker died or shut
down), then fails.

*Amended 2026-12-20 (DS-63):* a resumed step looks up its key before calling anything. A slow
tool's job ID is stored as soon as the server hands it out (`job_steps.tool_job_id`), so a resumed
step polls the same job. Three cases decided: a job that's gone by the resume (expired, or given up
on) is **submitted once more**; a quick call cut off mid-way is **repeated**, since DepScout's tools
are read-only and the only cost is one rate-limit count; and the few milliseconds between the server
accepting a job and its ID being stored stay open (a kill exactly then leaves one orphaned job that
finishes and expires). Closing that would need an idempotency key in the Phase 2 tool API, a change
to a public tool contract, so it's left for now.

*Amended 2026-12-25 (DS-64):* the web app is static files, built by Vite and served by their own
small container (`web`: Caddy with the built files, unprivileged, no Node, no secrets, no state)
behind the proxy, which sends the App API's paths to the App API and every other `/app` path to
`web`. Node is used only to build, in a pinned image (the Docker build, CI, and `apps/web/npm.sh`
for development). npm installs from `package-lock.json` with integrity hashes and the same date
limit as uv (`before` in `.npmrc`). The pages carry a strict Content-Security-Policy: only
DepScout's own scripts and styles, no inline script, no other sites, no framing. shadcn/ui and
Tailwind wait for Phase 5.

*Amended 2026-12-25 (DS-65):* the time budget is **per try**. A killed worker's run is taken by
another worker only when arq's claim on it lapses (the budget, plus arq's grace, plus 10 s, about
17 minutes by default), so a budget counted from the run's first start was always used up by
then, and every resumed run ended as "time budget used up". At most 3 tries bound a run. The
17-minute wait is kept: crashes should be rare, and handing a run over sooner needs a heartbeat
and takeover around arq's claim (Phase 6). The MCP server logs each tool call (the tool, a hash
of its arguments matching the step's key, a fingerprint of the caller; never the values), so the
gate can count calls on the server's side.

### The agent's token: token exchange, tied to the user's web session (DS-53)

- A separate confidential **agent client** exchanges the user's web-app access token (Keycloak's
  standard token exchange) when a run is submitted, for audience `depscout-mcp` and the run's
  scopes, with a refresh token tied to the user's web session (`SAME_SESSION`). The web client's
  tokens name the agent client in their audience, which allows the exchange.
- The subject stays the user; the scopes are only those the user's roles allow. The agent never
  calls DepScout under its own identity.
- The refresh token is stored **encrypted in the run's Postgres row**, with a key the database
  doesn't hold; never in the queue, never logged, deleted when the run ends. The worker renews it
  into 5-minute access tokens with the agent client's secret.
- **Signing out of the web app stops the user's runs.** The next renewal fails, and the run ends as
  `needs_review` with the reason "authorization ended" (ADR-0005's rule still applies: never looser
  than the floor). The last access token stays valid for up to 5 minutes, since the MCP server
  checks tokens itself.

  *Amended 2026-11-29 (DS-58):* Keycloak can't end one app's login alone: revoking the web app's
  token, or its logout endpoint, also signs the browser out (measured). So the App API ends only
  its own session and doesn't tell Keycloak, and it stops the user's unfinished runs itself,
  deleting their stored credential, so they end as `needs_review` ("authorization ended") (from
  DS-59). The outcome is unchanged: signing out stops your runs, and the browser stays signed in.
- **No DPoP in Phase 3.** FastMCP 4.0.10 doesn't verify it: a DPoP-bound token sent as `Bearer`,
  without a proof, is accepted. The agent's tokens never leave DepScout's servers.

### The model: `qwen3.5:4b` on Ollama (DS-54)

- The default model is **`qwen3.5:4b`** through LangChain's Ollama chat model, behind our
  `ModelProvider`. LangChain's OpenAI-compatible client remains for other providers. Never LiteLLM.
- Its capability profile: 16,384 tokens of context, native tool calls, parallel tool calls
  allowed, at most 8 steps, no thinking phase.
- Ollama runs with `OLLAMA_CONTEXT_LENGTH=16384`, `OLLAMA_FLASH_ATTENTION=1` and
  `OLLAMA_KV_CACHE_TYPE=q8_0`. How many requests it answers at once is a setting,
  `DEPSCOUT_OLLAMA_PARALLEL`, 1 by default; others wait their turn. *Amended 2026-11-29 (DS-58):*
  on the 6 GB card, 2 measured better (3.8 GB instead of 3.4, still all on the GPU; two requests
  in 5.5 s instead of 8.5), so a machine with room can raise it. The agent workers' concurrency
  should match it (DS-62).
- CI always uses a fake model, with no network.

### The pipeline's shape

- A run starts with `assess_package`, which gives the floor (ADR-0005) and runs every essential
  check. The model then chooses further checks, within the step budget, and writes the report.
- Every tool call is validated against the tool's JSON Schema; one repair attempt, then the run
  fails cleanly.
- The report has a fixed schema: an outcome, a summary, and claims, each naming one of the tools
  called in this run. The report prompt carries the outcome definitions.
- The output guard follows ADR-0005.

### Deferred

- Phase 4: decision-model guards, Langfuse tracing, per-user API keys and other providers tested
  live. *Amended 2026-12-27 (DS-72):* Langfuse, observability and LLM evals were dropped from the
  plan; Phase 4 is guardrails and per-user API keys.
- Phase 5: a refined UI (Phase 3's React app stays simple).
- Phase 6: MinIO (with the sandbox), DPoP verification in DepScout's own auth layer.

## Consequences

- No token in the browser, and no long-lived per-user credential stored: the agent's refresh token
  is only renewable while the user is signed in.
- A run doesn't outlive its user's sign-out. Runs take about 30 s to a few minutes (DS-54), so this
  is acceptable; it would need revisiting if runs grow to hours.
- The dev stack needs an Ollama container with the models in a volume. On WSL's native Docker, the
  GPU needs NVIDIA's Container Toolkit; without a GPU, the model runs on the CPU, several times
  slower.
- A 4B model fits a 6 GB card fully; `qwen3:8b` judged better in the spike but needs at least 8 GB.
  The profile and model are configuration, so a bigger card can switch.
- The agent client, its exchange settings and the web client's audience mapper are realm
  configuration, added with the App API (DS-58) and the agent (DS-61).

## Alternatives considered

- **A single-page app holding tokens in the browser:** rejected; any script injection could read
  them.
- **The agent's own offline login for each user:** survives sign-out, but needs an extra consent
  screen, shows as a separate app, and stores a long-lived credential per user (DS-53).
- **The web app doing the exchange:** works, but the worker would need the web app's secret to
  renew the token.
- **`qwen3:8b` as the default:** best judgement in the spike, but on a 6 GB card a third of it runs
  on the CPU and an assessment took about 150 s instead of 33 s.
- **Ollama through the OpenAI-compatible client:** equal tool handling, but it can't set the context
  size per request and was slower.
- **A different pipeline queue (Taskiq, Docket):** as ADR-0003, arq with JSON only, one queue system
  for both kinds of work.
