# DepScout: MCP-native Package Due-Diligence Platform

Oct 15, 2026 · @Shayan Saha

## Executive summary

DepScout (working name) answers one question with evidence: is it safe to adopt this open-source package or version? A user asks in plain language, an LLM agent investigates through MCP tools, and the system returns a verdict (adopt, adopt with caution, avoid) with every claim linked to a tool result.

Three properties shape the design:

- **MCP-native and standalone.** The MCP servers are the product. Our web app is just one client; Claude Desktop, Cursor or any MCP client can plug in with the same OAuth, scopes and rate limits.
- **Bring your own LLM.** Users pick a local model (Ollama, vLLM, LM Studio) or an API (OpenAI, Anthropic), via the UI or environment variables.
- **Model-agnostic safety.** A Jev-style decision model runs guardrails and evals, so safety does not depend on which LLM the user chose.

The primary goal is learning production system design: MCP, OAuth 2.1, RBAC, distributed rate limiting, Redis-backed queues, durable agent execution and evals. The secondary goal is a genuinely useful open-source tool. The project is developed locally with Docker Compose and published on GitHub with Kubernetes manifests, so anyone can deploy it at scale.

## Problem statement

Developers add third-party packages faster than anyone can vet them, and attackers now target that gap directly. Three trends make it worse in 2026.

**Trusted packages get compromised, not just fake ones.** Attacks increasingly hit legitimate, popular projects: a maintainer account is taken over, or a CI/CD pipeline is abused, and a malicious version ships under the real name. Version pinning to a known name offers no protection when the next version itself is the attack. The xz-utils backdoor (2024), the self-spreading npm worms of 2025 and the LiteLLM compromise of March 2026 (see the case study) all follow this pattern.

**AI coding assistants add dependencies with less scrutiny.** Agents install packages as part of generating code, and sometimes suggest names that do not exist. Attackers register those hallucinated names ("slopsquatting"). The human review step that used to catch odd dependencies is thinning out.

**Existing checks answer narrow questions.** A vulnerability database answers "does this version have a known CVE?" It does not answer "did this release change behaviour in a suspicious way?", "was it published outside the project's normal release process?" or "does installing it make unexpected network calls?" Commercial products (Socket, Snyk and others) cover more, which validates the demand, but they are closed, hosted services.

**The gap DepScout fills:** an open-source, self-hostable investigator that combines registry metadata, vulnerability data, release-process signals, static analysis and sandboxed install behaviour into one evidence-backed verdict, and exposes all of it over MCP so a coding agent can check a package before installing it.

## Case study: the LiteLLM PyPI compromise (March 2026)

On 24 March 2026, two malicious versions of LiteLLM (1.82.7 and 1.82.8) were published to PyPI under the real project name, and a vulnerability database would have reported nothing about them. LiteLLM is a widely used Python library that routes calls to 100+ LLM providers, so it typically runs on machines holding API keys and cloud credentials. Reports link the attack to the TeamPCP campaign, which had earlier compromised parts of the Trivy scanner's supply chain.

### What happened

| Date (2026) | Event |
| --- | --- |
| 30 Mar | LiteLLM ships clean v1.83.0 through a rebuilt release pipeline with isolated environments and stronger gates |
| 24 Mar, afternoon | Compromised versions removed; LiteLLM rotates maintainer accounts and publishes SHA-256 checksums of audited releases |
| 24 Mar, \~13:38 UTC | PyPI quarantines the package (reported exposure windows range from about 40 minutes to about 3 hours) |
| 24 Mar, \~10:39 UTC | 1.82.7 (payload in `proxy_server.py`) and 1.82.8 (adds `litellm_init.pth`) uploaded directly to PyPI, bypassing the project's GitHub CI/CD |
| Before 24 Mar | Attackers obtain publishing access; Snyk reports credentials stolen in the earlier Trivy compromise were used |

### How the payload worked

- **Execution without import.** A `.pth` file in site-packages runs any line starting with `import` on every Python startup. Installing 1.82.8 was enough; no code had to import LiteLLM.
- **Credential theft.** It collected SSH keys, `.env` files, cloud credentials, Kubernetes configs, shell history and cloud metadata, encrypted them, and posted them to `models.litellm.cloud`, a lookalike domain.
- **Lateral movement.** With Kubernetes access it tried to create privileged pods and install a persistent backdoor.
- **Accidental fork bomb.** Each spawned Python process re-triggered the `.pth` file, crashing machines, which helped victims notice.

The compromise was discovered by FutureSearch after the package arrived as a **transitive dependency of an MCP plugin** in Cursor. LiteLLM's official Proxy Docker image was not affected because its dependencies were pinned.

### Why existing checks missed it

- **Vulnerability databases lag.** A CVE or advisory scanner sees nothing until someone files an advisory. In the first hours, "no known vulnerabilities" was the answer.
- **The name was legitimate.** Typosquat detection and allowlists of trusted packages both pass a real package.
- **Version ranges pulled it in automatically.** Any unpinned `litellm>=…` or transitive dependency resolved to the malicious release.

### How DepScout would analyse litellm 1.82.8

These are the signals DepScout is designed to collect; each maps to a tool in the MCP catalogue.

| Signal | Tool | Expected finding |
| --- | --- | --- |
| Release provenance | `registry.check_provenance` | Version on PyPI with no matching GitHub release, tag or CI run |
| Version diff | `registry.diff_versions` | New `.pth` file containing an `import` line, absent in 1.82.6 |
| Static heuristics | `analysis.static_scan` | Obfuscated payload, `subprocess` spawning, credential file paths |
| Sandbox behaviour | `analysis.sandbox_install` | Reads of planted honeytoken credentials; outbound POST to an unknown domain; runaway process count |
| Advisory lookup | `vuln.osv_lookup` | Nothing in the first hours (shows why this check alone is insufficient) |
| Dependency path | `registry.resolve_tree` | Which direct dependency pulls LiteLLM in, for transitive cases |

Expected verdict: **avoid**, citing the provenance gap and `.pth` diff as primary evidence. This case becomes a named entry in the eval dataset: "would the agent have flagged litellm 1.82.8 using only data available on 24 March?"

### Lessons applied to DepScout itself

- Pin every dependency with hashes and every container image by digest (the pinned Docker image survived).
- Treat security tools as attack surface: Trivy credentials were the entry point, so scanners run in isolated containers with no secrets mounted.
- Prefer fewer dependencies in the credential path, one reason the project dropped LiteLLM.

Sources: [LiteLLM security update](https://docs.litellm.ai/blog/security-update-march-2026), [GitHub incident issue #24518](https://github.com/BerriAI/litellm/issues/24518), [Bastion analysis](https://bastion.tech/blog/litellm-pypi-supply-chain-attack), [Let's Data Science summary](https://letsdatascience.com/news/litellm-breach-exposes-ai-supply-chain-risk-69f3c6f7), [Snyk on the Trivy link](https://snyk.io/blog/poisoned-security-scanner-backdooring-litellm/), [Datadog Security Labs on TeamPCP](https://securitylabs.datadoghq.com/articles/litellm-compromised-pypi-teampcp-supply-chain-campaign/).

## Goals, non-goals and success criteria

The project succeeds when an external MCP client and our own app get the same guarded, rate-limited, evidence-backed results, and the system scales by adding workers rather than rewriting code.

### Goals

1. Production-grade MCP servers usable standalone from Claude Desktop, Cursor or any MCP client, over stdio and Streamable HTTP.
2. OAuth 2.1 per the MCP authorization spec, per-tool scopes, role-based access and distributed rate limiting.
3. A one-way agent pipeline: natural-language query in, evidence-backed report out; no chat.
4. Bring-your-own LLM: local runtimes or API providers, configured via UI or environment.
5. Model-agnostic guardrails and a reproducible eval harness using a Jev-style decision model.
6. Horizontally scalable design: stateless services, queue-driven workers, Kubernetes manifests.

### Non-goals

- A chatbot or multi-turn conversational UI.
- Hosting a public SaaS; the deliverable is a self-hostable repo.
- Covering other package ecosystems: DepScout targets PyPI only.
- Replacing human security review; DepScout produces evidence and a recommendation.

### Success criteria

| Area | Criterion |
| --- | --- |
| Standalone MCP | Claude Desktop connects via OAuth, sees only tools its scopes allow, and completes an assessment |
| Detection | Flags the known-malicious cases in the eval set, including litellm 1.82.8 with day-one data |
| False negatives | Tracked per model; a missed malicious package blocks a release of the guard policy |
| Resilience | Killing a worker mid-run resumes the job from its last checkpoint without duplicate tool execution |
| Fairness | One user saturating the sandbox queue does not delay other users' lookups |
| Reproducibility | `docker compose up` brings up the full stack; eval results reproduce from the repo |

Detection-rate targets will be set after the first baseline eval run, not guessed upfront.

## Users, roles and permission model

Keycloak is the single source of truth: roles live in the identity provider, map to OAuth scopes, and both the app API and the MCP servers read the same token claims.

### App roles

| Role | Can do | Cannot do |
| --- | --- | --- |
| User | Submit assessments, view own reports, manage own LLM provider settings (if policy allows) | See other users' reports, change quotas |
| Admin | Everything a user can, plus manage team allowlists and blocklists, team default model, team quotas, view team reports | Change global policy, register tools |
| Superadmin | Everything, plus allowed LLM providers, tool registry, role-to-scope mapping, global rate limits | (none) |
| Service account | Machine identity for the agent worker and CI integrations; scopes granted explicitly | Interactive login |

### Tool scopes

| Scope | Tools covered | Default roles |
| --- | --- | --- |
| `registry:read` | metadata, versions, provenance, dependency tree, typosquat check | user, admin, superadmin |
| `vuln:read` | advisory and OSV lookups | user, admin, superadmin |
| `analysis:static` | version diff, static scan (download and unpack releases) | user (verified tier), admin, superadmin |
| `analysis:sandbox` | sandboxed install | admin, superadmin; users only with approval |
| `assess:run` | `assess_package` (deterministic composite) and, from Phase 3, `run_assessment` | user, admin, superadmin |
| `jobs:read` | job status and results for the caller's own jobs | all |

### Rules

- `tools/list` is filtered by scope, so a client never sees a tool it cannot call.
- Ownership is enforced on every job and report: a token can read only jobs it created, unless its role is admin for that team.
- Quotas are keyed by user identity, not by client, so usage from the web app and from Claude Desktop counts against the same budget.

## System architecture

The MCP servers sit at the centre: external clients and our own agent workers reach them through the same OAuth-protected interface, and nothing bypasses them to call tool code directly.

**MCP servers are the product; our own agent is just another client.**

```mermaid
flowchart TB
    web["<b>Web app</b><br/>React app; login through the App API"]
    ext["<b>External MCP clients</b><br/>Claude Desktop, Cursor, CI"]
    kc["<b>Keycloak</b><br/>OAuth 2.1, roles, scopes"]
    api["<b>App API</b><br/>FastAPI: jobs, RBAC, keys"]
    mcp["<b>MCP servers</b><br/>FastMCP: tools, scopes, limits"]
    dm["<b>Decision model</b><br/>Guards and eval scores"]
    agent["<b>Agent workers</b><br/>LangGraph pipeline + guards"]
    llm["<b>LLM providers</b><br/>Ollama, vLLM or APIs"]
    tw["<b>Tool workers</b><br/>Diff, scan, sandbox"]

    subgraph state["Shared state"]
        pg["<b>Postgres</b><br/>Jobs, reports, checkpoints"]
        redis["<b>Redis</b><br/>Queues, tasks, rate limits"]
        minio["<b>MinIO</b><br/>Packages, diffs, captures"]
    end

    web --> api
    ext --> mcp
    ext -.-> kc
    mcp --> dm
    api -- "jobs via Redis" --> agent
    agent -- "MCP calls + OAuth" --> mcp
    agent --> llm
    mcp -- "tool tasks via Redis" --> tw
    agent --> state
    tw --> state

    style mcp fill:#dbe8fb,stroke:#3b78d8,stroke-width:2px
```

*System architecture · 12 components*

A query enters through the App API, which records the job in Postgres and enqueues it on Redis. An agent worker picks it up, plans with the user's chosen LLM, and calls MCP tools over HTTP with a token for the user, obtained by token exchange (ADR-0006). Long-running tools hand work to tool workers through a Redis-backed job queue (arq, JSON only, behind `JobRunner`) and store large artifacts in MinIO. The decision model serves both the MCP servers' sanitization and abuse checks and the agent's pipeline guards; the agent's link to it is omitted from the drawing for clarity.

| Component | Stateless | Scales independently | Talks to |
| --- | --- | --- | --- |
| Web app | Yes | Yes (static files: its own small container behind the proxy, or a CDN) | App API (Keycloak only through the App API's sign-in redirects) |
| App API | Yes | Yes | Postgres, Redis, Keycloak |
| MCP servers | Yes | Yes (replicas) | Redis, Postgres, Keycloak, decision model, upstream registries |
| Agent workers | Yes | Yes, per provider class | Redis, Postgres, MCP servers, LLM, decision model |
| Tool workers | Yes | Yes, per tool class | Redis, MinIO, upstream registries, sandbox runtime |
| Decision model | Yes | Yes | (none) |

## Assessment pipeline

The agent is an explicit LangGraph graph, not a prebuilt agent loop, because the guards are fixed checkpoints that must run in a known order.

**Every step passes a guard; the loop ends only on a grounded report.**

```mermaid
flowchart LR
    ig["<b>Input guard</b><br/>In scope? injection?"]
    rej["<b>Rejected</b><br/>Reason returned"]
    plan["<b>Plan next step</b><br/>LLM picks a tool"]
    tg["<b>Tool-call guard</b><br/>Relevant? allowed?"]
    exec["<b>Execute via MCP</b><br/>Task or job ID"]
    san["<b>Sanitize result</b><br/>Wrap untrusted text"]
    more{"More steps?"}
    syn["<b>Synthesize report</b><br/>LLM writes claims"]
    og["<b>Output guard</b><br/>Claims grounded?"]
    nr["<b>Needs review</b><br/>Flagged for a human"]
    persist["<b>Persist report</b><br/>Verdict + evidence"]

    ig --> plan
    ig -- reject --> rej
    plan --> tg
    tg -- "denied: reason fed back to the model" --> plan
    tg --> exec
    exec --> san
    san --> more
    more -- yes --> plan
    more -- no --> syn
    syn --> og
    og -- grounded --> persist
    og -- "ungrounded twice" --> nr

    classDef guard fill:#dbe8fb,stroke:#3b78d8
    class ig,tg,san,og guard
```

*Assessment pipeline · LangGraph nodes and guards. Shaded: decision-model guard.*

The loop is plan, guard, execute, sanitize, until the model decides it has enough evidence; then it writes the report, which must pass the grounding check before it is stored.

### Who decides the outcome

The LLM reads text written by package authors, so it must not be the one that decides whether a package is safe. The outcome is set in two layers:

- **Rules set the floor.** Every run starts with `assess_package`, so every essential check runs whatever the model later chooses. Its deterministic rules compute a minimum outcome from the check results: for example, a malicious-package advisory or a high-confidence critical finding gives `avoid`, and a failed or skipped essential check gives `needs_review`. No prompt can move a package past these.
- **The LLM may only escalate.** It can make the outcome stricter (for example `no_blocking_findings` to `adopt_with_caution`) when it sees something the rules missed, but never downgrade it below the floor.
- **The LLM's job** is choosing which checks to run for the question asked, weighing nuanced evidence, and writing a readable report that explains the outcome.
- **The output guard enforces it:** a report whose outcome is below the rule floor is rejected, as is one whose claims name a tool not called in the run or cite a link not found verbatim in that tool's evidence. Strictness, least to most: `no_blocking_findings`, `adopt_with_caution`, `needs_review`, `avoid`. After one retry, a run whose report is still rejected ends as `needs_review`, or with the floor if that is stricter.

External MCP clients calling `assess_package` get the same rule-based outcome, so the guarantee holds whichever client or model is used. ADR-0005 records this decision; the DS-54 spike showed that telling the model the floor isn't enough (two models went below it).

### Limits and durability

- **Step budget:** LangGraph's recursion limit plus the model's capability profile cap the loop (for example, fewer steps for a small local model).
- **Time and token budgets** per job (by default 15 minutes and 200,000 model tokens, both configurable; DS-62); exceeding either ends the run as `needs_review` with partial evidence.
- **Checkpoint after every node** via the Postgres checkpointer with `thread_id = job_id`; a crashed worker's job resumes on another worker.
- **Interrupts** pause a run when a step needs approval, such as a `sandbox_install` requested by a user without the sandbox scope.

### Example run

Query: "Is it safe to upgrade litellm from 1.82.6 to 1.82.8?"

1. Input guard: in scope, no injection.
2. Plan: `check_provenance` → no matching GitHub release for 1.82.8.
3. Plan: `diff_versions(1.82.6, 1.82.8)` → new `litellm_init.pth` with an `import` line.
4. Plan: `static_scan` → obfuscated payload, credential file paths.
5. Plan: `osv_lookup` → no advisories yet.
6. Synthesize: verdict **avoid**, three claims each linked to a step's evidence.
7. Output guard: all claims grounded; report persisted.

## MCP servers and tools catalogue

One MCP server process exposes every tool, each with its own scope; tools are grouped by area below. All share one tool core library. Scaling is by running more replicas of the same server (see Scaling path), not by splitting it into separate servers.

| Area | Tool | Scope | Long-running | Notes |
| --- | --- | --- | --- | --- |
| registry | `get_package_metadata` | `registry:read` | No | Name, maintainers, release history, downloads |
| registry | `list_versions` | `registry:read` | No | With publish timestamps and uploader where available |
| registry | `check_provenance` | `registry:read` | No | Matches release to source tag, CI run, attestations |
| registry | `resolve_tree` | `registry:read` | Yes | Full transitive dependency graph; Phase 6, with the sandbox |
| registry | `diff_versions` | `analysis:static` | Yes | Downloads two artifacts, diffs files and install hooks |
| vuln | `osv_lookup` | `vuln:read` | No | OSV.dev advisories for a package and version |
| analysis | `typosquat_check` | `registry:read` | No | Edit distance against popular package names (local list, no download) |
| analysis | `static_scan` | `analysis:static` | Yes | GuardDog source-code rules (YARA) over the artifact |
| analysis | `sandbox_install` | `analysis:sandbox` | Yes | Isolated install with honeytokens, network and process capture |
| assess | `assess_package` | `assess:run` | Yes | Deterministic composite (no LLM): runs the checks and applies fixed outcome rules; Phase 1 baseline and small-model fallback |
| assess | `run_assessment` | `assess:run` | Yes | Runs the full server-side pipeline with the user's configured model |
| all | `get_job_status`, `get_job_result` | `jobs:read` | No | Fallback for clients without MCP task support |

Dropped after Phase 1: `check_advisories` (OSV already aggregates those feeds), `repo_activity` (a weak security signal) and `maintainer_changes` (PyPI doesn't publish uploader history).

### Beyond tools

- **Resources:** finished reports exposed as `report://{id}` and raw evidence as `evidence://{job_id}/{tool}`.
- **Prompts:** an `assess-dependency` prompt template so Claude Desktop users get a ready-made workflow.
- **Progress notifications** for clients that display them.

### Tool design rules

- Small, typed inputs (Pydantic models) and structured JSON outputs, so a 4B–8B model can call them reliably.
- Descriptions are a public API contract: written for a model, versioned with the server, never changed silently.
- Every untrusted string in an output (README, code, description) is wrapped in a clearly labelled `untrusted_content` field and length-capped.
- Long-running tools return within seconds with a task or `job_id`; the work runs in background workers.
- Every check reports a status (`completed`, `failed`, `skipped`, `inconclusive`) with a reason; a failed check is never reported as "nothing found".
- Findings carry severity and confidence as separate fields, each linked to evidence.

### Assessment outcomes

Missing data must never read as a clean result, so outcomes cover incomplete assessments explicitly.

| Outcome | Meaning |
| --- | --- |
| `avoid` | Sufficient evidence of malicious behaviour or another defined blocking condition |
| `adopt_with_caution` | Meaningful risks or unresolved concerns exist |
| `no_blocking_findings` | The completed checks found nothing blocking; not a safety guarantee |
| `needs_review` | An essential check failed or was skipped, evidence conflicts, or the result is inconclusive |

## Bring-your-own-LLM model layer

LangChain chat models behind a thin `ModelProvider` interface give every provider the same shape; LiteLLM is deliberately not used. LangChain's `init_chat_model` covers OpenAI, Anthropic, Ollama and any OpenAI-compatible endpoint via `base_url`, which includes vLLM, LM Studio and llama.cpp.

### Configuration precedence

The environment sets instance defaults and the outer limits; the UI works within them.

```
DEPSCOUT_LLM_PROVIDER=ollama
DEPSCOUT_LLM_MODEL=qwen3.5:4b
DEPSCOUT_LLM_BASE_URL=http://ollama:11434
DEPSCOUT_LLM_ALLOWED_PROVIDERS=ollama,openai,anthropic
DEPSCOUT_LLM_CONTEXT=16384
DEPSCOUT_LLM_ALLOW_USER_KEYS=true          # Phase 4
DEPSCOUT_SECRETS_MASTER_KEY=<from secret store>   # Phase 4
```

Every DepScout setting starts with `DEPSCOUT_` (DS-60).

1. Instance defaults from environment variables.
2. Superadmin policy: allowed providers, whether user keys are permitted (an air-gapped install can forbid external APIs entirely).
3. Team default model, set by an admin, optionally enforced.
4. User override, where policy allows.

The resolved configuration is snapshotted onto the job at creation, so every report records exactly which model produced it.

**Phase 3 scope (decided 2026-11-14):** development and testing use a local Ollama model only, and CI uses a fake model. Only step 1 (instance defaults) is built in Phase 3; team and user overrides, and per-user API keys, come in Phase 4. Other providers stay possible through `ModelProvider` but are not tested live until then.

### Model capability profiles

Small models call tools less reliably than frontier APIs, so each configured model carries a profile: context window, native tool-calling support, parallel tool calls, and a max-steps budget.

**The Phase 3 default (DS-54, ADR-0006):** `qwen3.5:4b` through LangChain's Ollama chat model (the OpenAI-compatible client stays for other providers), with 16,384 tokens of context, native tool calls, parallel calls allowed, at most 8 steps and no thinking phase. Ollama runs with `OLLAMA_CONTEXT_LENGTH=16384`, `OLLAMA_FLASH_ATTENTION=1` and `OLLAMA_KV_CACHE_TYPE=q8_0`, which fits the model fully on a 6 GB GPU; how many requests it answers at once is `DEPSCOUT_OLLAMA_PARALLEL` (1 by default; on the 6 GB card, 2 measured about 1.75 times the throughput for 0.4 GB more). `qwen3:8b` judged better in the spike but needs at least 8 GB of GPU memory.

- A **Test connection** button runs a one-tool probe and records whether the model actually produces a valid tool call. In Phase 3 it's the `depscout-llm-probe` command, which the agent workers run when they start (DS-60).
- Every tool call is validated against the tool's JSON Schema before execution. On failure, the validation error goes back to the model for one repair attempt, then the job fails cleanly.

### API key handling

*Phase 4 (per-user keys moved there at the Phase 3 kickoff).*

- Envelope encryption: a master key encrypts a per-record data key, which encrypts the user's API key.
- The UI shows only the last four characters; keys are never returned by the API.
- Redis job payloads carry a provider-config reference, never the key. The worker decrypts it in memory for the job's duration.
- Logs and traces redact authorization headers explicitly.

### Scheduling and cost

- Separate queues per provider class (local vs API), each with its own concurrency, so a slow local model never blocks API users.
- 429 responses retry with exponential backoff and jitter.
- Tokens and estimated cost are recorded per job; step and token budgets protect users who bring paid API keys from runaway loops.
- Users are told in the UI that tool outputs, including package code, are sent to their chosen provider.

## Guardrails and evals

Guardrails sit in two layers because external MCP clients bypass our pipeline: server-side guards always run, pipeline guards run only inside our agent. The decision model is an open Jev-style model (SemIf, Laya or Jevlike) served behind a `DecisionModel` interface, so it can be swapped or replaced by Jev's hosted API.

### Server-side guards (every client, always on)

| Guard | Type | Decision |
| --- | --- | --- |
| Argument validation | Deterministic | Schema-valid, size-bounded inputs only |
| Scope and quota check | Deterministic | Allowed and within budget, or rejected with a clear error |
| Abuse check | Rules + decision model | Refuse absurd or abusive requests, such as oversized sandbox jobs |
| Output sanitization | Decision model | Score untrusted text for injection; wrap, truncate and flag before returning |

### Pipeline guards (our agent only)

| Guard | Decision model question | On low confidence |
| --- | --- | --- |
| Input guard | Is the query in scope, and is it an injection or abuse attempt? | Reject with reason |
| Tool-call guard | Is this call relevant to the original query and within policy? | Skip the call and tell the model why |
| Output guard | Is every claim backed by a tool result, is the verdict consistent with the evidence, and is it no lower than the rule floor? | Regenerate once, then mark "needs review" |

Each guard returns a typed decision with a probability. Thresholds live in versioned policy files, and every decision is stored on the trace.

### Evals

- **Dataset:** known-malicious packages from public research datasets, historical incidents (litellm 1.82.8 among them) evaluated with only the data available at the time, and popular known-good packages.
- **Metrics:** verdict accuracy, false-negative rate (the costly error), steps and wall time per job, token cost, guard firing rate and guard precision.
- **Model leaderboard:** the same dataset runs against every supported model, from a local 4B model to frontier APIs, and results are published in the repo.
- **Trajectory scoring:** the decision model scores each step ("was this tool call necessary?"); a sample is checked by hand each run to calibrate it.
- **Gate:** a change to prompts, tools or guard policy that raises the false-negative rate fails CI.

## Authentication, RBAC and rate limiting

The MCP servers are OAuth 2.1 resource servers and Keycloak is the authorization server; FastMCP provides the Keycloak provider, scope checks, `require_roles`, CIMD and audience validation, so the work is configuration and threat modelling rather than protocol code. (FastMCP 4 still ships the Keycloak provider and scope checks; the rest is to be confirmed against 4.x when Phase 2 starts.)

### OAuth flow for an external MCP client

1. Client calls the MCP server without a token and receives a 401 pointing to `/.well-known/oauth-protected-resource`.
2. Client reads the Protected Resource Metadata and discovers Keycloak as the authorization server.
3. Client registers via Client ID Metadata Documents or Dynamic Client Registration.
4. User logs in through authorization code + PKCE and approves the requested scopes.
5. Client calls tools with a bearer token; the server validates signature, expiry, audience (must be this MCP server) and scopes on every call.

### Rules that prevent common mistakes

- **No token passthrough.** A client's token is never forwarded to GitHub, PyPI or any upstream API; the servers use their own credentials there.
- **Audience binding.** Tokens minted for the app API are rejected by MCP servers and vice versa.
- **stdio mode:** no OAuth, per the spec. Either a personal access token in an environment variable (talking to a hosted backend) or a local single-user mode.
- **The agent never acts under its own identity.** It calls the MCP server with a token for the user, obtained by token exchange (ADR-0006); its own client credentials only authenticate the exchange and renewals.

### Web app login (Phase 3, decided 2026-11-14)

- **Backend-for-frontend:** the App API does the OIDC login (authorization code + PKCE) and keeps the tokens on the server; the browser gets only an `HttpOnly` session cookie, so no token is ever readable by page scripts.
- **Sign-in always asks for the password** (`prompt=login`), even when the browser is already signed in to Keycloak.
- **Sign-out ends only the web app's login.** The signed-out screen points to Keycloak's account page, where the browser session ends and connected apps (Claude Desktop, the Inspector) are removed; the web app has no page of its own for that, and DepScout admins never see users' activity. Keycloak can't end one app's login alone (revoking the web app's token also signs the browser out, measured in DS-58), so the App API forgets its own session and tokens without telling Keycloak, and stops the runs started from that sign-in itself (DS-59).
- **The agent calls the MCP server with a token for the user** (DS-53, ADR-0006). A separate agent client exchanges the user's web-app token when a run is submitted, for `depscout-mcp` and the run's scopes, with a refresh token tied to the user's web session. It is stored encrypted in the run's Postgres row (never in the queue), renewed into 5-minute access tokens by the worker, and deleted when the run ends. Signing out of the web app stops the user's runs: they end as `needs_review` ("authorization ended"). No DPoP in Phase 3; FastMCP doesn't verify it (Phase 6).

### App-side RBAC

FastAPI dependencies check role claims per route (`require_role("admin")`) and ownership per resource (`job.owner_id == token.sub` or team admin). The same role-to-scope mapping configured in Keycloak drives both layers.

### Distributed rate limiting

- Our own fixed-window counter in Redis (DS-42): per window, one transaction of `INCR` and `EXPIRE` (no Lua), shared by every server copy; in memory for a single server without Redis. Wrapped as FastMCP middleware, after the scope check; the FastAPI dependency reuses it in Phase 3.
- Counted per user (the token's `sub`), so every client a person uses shares one budget: each call counts against a per-tool limit per minute (quick lookups, job tools and polling tools each have their own number) and an overall limit per hour. Defaults and settings: `DEPSCOUT_LIMIT_*`.
- Fixed windows can let through up to twice a limit across a window boundary; enough to stop one user flooding the others. Every call counts, refused ones included.
- Admission control: at most N unfinished jobs per user (default 5), from a per-user set of job IDs that drops finished ones as it is read.
- If Redis is unreachable, calls are let through and logged: the quick tools keep working during an outage. No limits without a login (stdio, `DEPSCOUT_AUTH=off`).
- Later: team quotas and `team:{id}:sandbox` capacity for `sandbox_install` (Phase 6), a limit on the client-registration endpoint (Phase 7).
- Rejections return a tool error naming the limit and `retry_after`, which well-behaved MCP clients and our agent both respect.

## Queues, jobs and failure handling

Redis is the transport. For assessment runs (Phase 3), Postgres is the source of truth: their state is never known only to Redis. Tool jobs (Phase 2) are short, read-only and safe to rerun, so their records live in Redis alone, with persistence on. Two queue systems, each with one clear job, and neither of them custom-built.

| Queue | Technology | Carries | Consumers |
| --- | --- | --- | --- |
| Pipeline queue | arq on Redis, JSON only (as ADR-0003), its own queue | Assessment runs (one per user query) | Separate agent workers, split by provider class later |
| Tool task queue | arq on Redis, JSON only, behind our `JobRunner` (ADR-0003) | Long-running tool executions | Separate `depscout-worker` processes, split by tool class later if needed |

### Job lifecycle

`queued → running → (waiting_on_tool ↔ running) → guarding → succeeded | failed | needs_review | cancelled`

Every transition is a row update in Postgres with a timestamp, so the UI, the API and external clients read one consistent state. The web app follows a run by polling it every few seconds (DS-59); server-sent events can come with the UI phase if needed.

### Failure handling

- **Idempotency.** Each tool execution has a key of `(job_id, step, tool, args_hash)`; a retried step returns the stored result instead of rerunning a 3-minute sandbox. On a resumed run (DS-63), a step looks up its key before calling anything: a stored result or failure is returned as it was; a slow tool's job, stored as soon as the server hands it out, is polled again rather than resubmitted (and submitted once more only if it's gone); a quick call cut off mid-way is repeated, since DepScout's tools are read-only.
- **Retries.** Transient errors (network, 429, worker crash) retry with exponential backoff and jitter, up to a per-tool limit.
- **Dead-letter queue.** Jobs that exhaust retries move to a DLQ with the full error and trace link; admins can inspect and replay them.
- **Heartbeats and timeouts.** Workers heartbeat while running; a job whose heartbeat stops is reclaimed by another worker.
- **Durable agent state.** LangGraph's Postgres checkpointer saves state after every node, with `thread_id = job_id`, so a reclaimed job resumes from its last completed step.
- **Admission control.** When a queue is over its depth limit, new jobs are accepted as `queued` with a position, or rejected with retry-after for that tool class; the system degrades instead of falling over.
- **Cancellation.** Users can cancel; workers check a cancellation flag between steps and kill sandbox containers.

### MCP task compatibility

The MCP tasks spec is still evolving (FastMCP 3 implemented SEP-1686; FastMCP 4, which DepScout uses, implements the SEP-2663 tasks extension as the optional `fastmcp[tasks]`). Task-specific code sits behind a small `JobRunner` interface, and the `get_job_status` / `get_job_result` tools remain as a fallback for every client.

Claude Desktop speaks the 2025-11-25 protocol and does not advertise the tasks extension (measured in Phase 1), so job-ID polling is the main path; native tasks are added only as an extra, once a target client advertises them. FastMCP's native tasks are built on Docket, which ADR-0003 rejected (it pickles job data), so adding them would mean revisiting that decision. Because workers run in other processes, jobs are submitted as data (`submit(task, request)`, with a task table in the tool core), never as Python functions.

## Data model

Postgres holds nine core tables; users and roles themselves live in Keycloak and are referenced by subject ID. Schema migrations use Alembic. Phase 3 builds four of these: `jobs`, `job_steps`, `tool_results` and `reports`; the others come with the phases that need them (DS-57).

| Table | Key fields | Notes |
| --- | --- | --- |
| `teams` | id, name, default\_model\_config\_id, quotas (JSON) | Admin-managed |
| `memberships` | user\_sub, team\_id, role | Mirrors Keycloak group membership for fast ownership checks |
| `provider_configs` | id, scope (instance/team/user), owner, provider, model, base\_url, encrypted\_key, data\_key\_wrapped, capability\_profile (JSON) | Keys never leave encrypted form outside workers |
| `jobs` | id, owner\_sub, owner\_teams, session\_ref, query, state, model\_config\_snapshot (JSON), cost, agent\_credential (sealed), created\_at, finished\_at | One row per assessment; `session_ref` is the sign-in it came from (DS-59) |
| `job_steps` | job\_id, step, node, tool, args\_hash, status, tool\_job\_id, started\_at, duration\_ms | Idempotency key = (job\_id, step, tool, args\_hash); `tool_job_id` is a slow tool's job, polled again on resume (DS-63) |
| `tool_results` | step\_id, result (JSONB), untrusted\_flags, size\_bytes | Large artifacts go to object storage, referenced by key |
| `guard_decisions` | job\_id, step, guard, decision, probability, policy\_version | Feeds evals and audits |
| `reports` | job\_id, outcome, floor, summary, claims (JSONB, each with evidence step IDs) | Exposed as `report://{id}`; the outcome is never below the floor (ADR-0005) |
| `policies` | team\_id, kind (allowlist/blocklist/guard), body, version | Versioned, never edited in place |

LangGraph's checkpoint tables are created by its Postgres checkpointer and kept in a separate schema. Large artifacts (downloaded packages, diffs, sandbox captures) go to S3-compatible object storage; MinIO runs locally.

## Standalone components

Six pieces are designed to be used without the rest of DepScout, each published as its own package or image with its own README. Our web app consumes them through the same public interfaces, with no private shortcuts.

| Component | Used standalone as | Install | Depends on |
| --- | --- | --- | --- |
| `depscout-mcp` (the MCP server) | MCP server for Claude Desktop, Cursor or any client | `uvx depscout-mcp`, Docker image | Tool core; Redis only for remote mode |
| `depscout-core` | Python library for package checks inside scripts or CI | `pip install depscout-core` | Nothing project-specific |
| `depscout-sandbox` | Isolated installer that reports file, network and process behaviour | Docker image | Container runtime |
| `depscout-guards` | Guardrail and eval library over any Jev-style decision model | `pip install depscout-guards` | A decision-model endpoint |
| `depscout-agent` | Headless pipeline: query in, JSON report out, against any MCP server | CLI + Docker image | MCP server URL, model config |
| `depscout-ci` | GitHub Action that assesses new dependencies in a pull request | GitHub Action | `depscout-mcp` endpoint |

### Modes for the MCP server

- **Local stdio, single user:** runs entirely on the developer's machine. Read-only lookups need no backend; static scans run locally; sandbox runs if Docker is available. Jobs run in an in-memory runner inside the server; no Redis or worker needed.
- **Remote, multi-user:** Streamable HTTP with Keycloak OAuth, Redis-backed jobs with separate workers, and rate limits. A team runs one instance and everyone connects.
- **Bridge:** stdio-only hosts reach a remote instance via `fastmcp-remote`.

The README ships copy-paste config snippets for Claude Desktop, Cursor and Claude Code, and the server is listed in the official MCP Registry.

## Frameworks and technology stack

One framework per responsibility, each wrapped at its boundary so an upgrade touches one module. Versions are pinned with hashes in `uv.lock`.

| Responsibility | Choice | Why | Wrapped by |
| --- | --- | --- | --- |
| MCP servers | FastMCP 4.x, pinned (ADR-0002) | Auth providers, scopes, `require_roles`, arq-backed jobs via `JobRunner`, OTEL spans | `mcp-server` package |
| Agent orchestration | LangGraph | Explicit graph, Postgres checkpointing, interrupts, recursion limits | `agent` package |
| MCP tools into the agent | The MCP SDK's own client (Streamable HTTP) | Calls DepScout's tools with the user's token; not langchain-mcp-adapters, which needs `mcp` below 2.0 while FastMCP 4 needs 2.x (DS-61) | `agent` package |
| Model access | LangChain chat models (`init_chat_model`) | Covers OpenAI, Anthropic, Ollama, any OpenAI-compatible endpoint | `ModelProvider` |
| Decision model | SemIf, Laya or Jevlike (open), Jev API optional | Typed choices and scores for guards and evals | `DecisionModel` |
| App API | FastAPI, Pydantic, SQLAlchemy 2, Alembic | Async, typed, mature | `api` app |
| Identity | Keycloak | Roles, scopes, OAuth 2.1, OIDC for the UI | Config only |
| Pipeline queue | arq on Redis, JSON only (decided 2026-11-14) | Same library as the tool queue; lightweight async workers | `JobRunner` |
| Rate limiting | Own fixed-window counter in Redis (DS-42) | Small, no Lua, shared by every server copy | Middleware |
| Storage | Postgres 16+, Redis 7+, MinIO (S3 API) | Source of truth, transport, artifacts | Repositories |
| Scanners | GuardDog (separate locked environment), OSV.dev API | Malicious-package heuristics and advisories; Semgrep deferred (GuardDog 3.x no longer needs it) | `core` tools |
| Sandbox | Docker locally; gVisor or Firecracker later | Isolation for untrusted installs | `depscout-sandbox` |
| Local LLM runtime | Ollama (dev), vLLM (scale) | Easy local start, high-throughput serving later | Provider config |
| Tracing and evals | Langfuse (self-hosted), OpenTelemetry, Prometheus, Grafana | Traces, datasets, scores, metrics | `observability` |
| Frontend | React with Vite, TanStack Query, shadcn/ui; login through the App API (backend-for-frontend) | Simple SPA, no server rendering; no token ever in the browser. Kept simple in Phase 3 (plain CSS; shadcn/ui and Tailwind come with Phase 5's refinement, DS-64), refined in Phase 5 (UI) | `web` app |
| Tooling | uv, Ruff, mypy, pytest, k6, pre-commit | Fast, strict, reproducible | CI |
| Deployment | Docker Compose (dev), Helm + KEDA (scale) | Same images everywhere; autoscale on queue depth | `deploy/` |

## Repository folder structure

A uv workspace monorepo: `packages/` are publishable libraries, `apps/` are deployable services, and dependencies only point inward toward `core`.

```
depscout/
├── packages/
│   ├── core/                  # tool logic; no MCP, HTTP or LLM imports
│   │   ├── registry/          # pypi.py, provenance.py, diff.py, tree.py
│   │   ├── vuln/              # osv.py
│   │   ├── analysis/          # typosquat.py, static_scan.py
│   │   ├── models.py          # Pydantic inputs and outputs shared by all tools
│   │   ├── jobs.py            # JobRunner interface, in-memory runner, who may see a job
│   │   └── tasks.py           # task table: slow tools by name (jobs are submitted as data)
│   ├── queue/                 # jobs on Redis: arq-based JobRunner and worker tasks (JSON only; ADR-0003)
│   ├── mcp-server/            # FastMCP layer
│   │   ├── tools.py           # every tool, grouped by area
│   │   ├── auth/              # keycloak provider, scope map, require_roles
│   │   ├── middleware/        # rate_limit.py, sanitize.py, abuse.py, telemetry.py
│   │   ├── resources.py       # report:// and evidence://
│   │   ├── prompts.py         # assess-dependency
│   │   └── __main__.py        # stdio and http entry points
│   ├── agent/                 # LangGraph pipeline (DS-61)
│   │   ├── graph.py           # input guard, assess, plan, execute (tool guard, sanitize), synthesize, output guard
│   │   ├── tools.py           # ToolRunner; McpToolRunner: the MCP SDK's client with the user's token, job polling
│   │   ├── report.py          # submit_report schema, the draft and the final report
│   │   ├── prompts.py
│   │   └── cli.py             # depscout-agent: a request in, a JSON report out
│   ├── llm-providers/         # depscout_llm: settings, profiles, ModelProvider, tool-call checks, probe, fake model
│   ├── guards/                # DecisionModel interface, guard policies, eval runner
│   │   └── policies/          # versioned threshold files
│   ├── sandbox/               # sandbox image, honeytokens, capture agent
│   └── store/                 # Postgres tables and Alembic migrations for assessment runs (DS-57)
├── apps/
│   ├── api/                   # FastAPI backend-for-frontend, under /app (DS-58)
│   │   ├── app.py             # routes: sign-in, sign-out, session; CSRF, limits, renewal
│   │   ├── oidc.py            # the Keycloak login: authorization code + PKCE, ID token checks
│   │   ├── sessions.py        # server-side sessions, sealed in Redis
│   │   ├── runs.py            # assessment runs: submit, list, cancel, stop on sign-out (DS-59)
│   │   └── settings.py
│   ├── workers/               # depscout-worker: runs queued tool jobs (no MCP server); pipeline workers later
│   └── web/                   # React SPA
├── deploy/
│   ├── compose/               # docker-compose.yml (MCP stack), docker-compose.app.yml (+ web app, agent), Caddyfile, keycloak realm, redis ACL rules, .env.example
│   ├── helm/                  # chart per service, KEDA ScaledObjects
│   └── grafana/               # dashboards as code
├── evals/
│   ├── datasets/              # malicious, incidents (litellm-1.82.8), known-good
│   ├── runs/                  # results per model and date
│   └── leaderboard.md
├── loadtests/                 # k6 scripts
├── docs/                      # architecture decisions (ADRs), threat model, runbooks
├── .github/workflows/         # lint, test, evals gate, image build with digest pinning
├── pyproject.toml             # uv workspace root
└── uv.lock                    # hashes for every dependency
```

Architecture decisions are recorded as short ADRs in `docs/adr/`, one per choice (why arq behind our own `JobRunner`, why no LiteLLM, why two queues). They are part of the learning record and the most useful thing in the repo for readers.

## Security and supply-chain hygiene

A supply-chain security tool that gets compromised through its own dependencies would be the worst possible outcome, so the project applies its own lessons first.

### Dependencies and builds

- Every Python dependency locked with hashes (`uv.lock`); installs fail on hash mismatch.
- Every container image referenced by digest, never by tag; Renovate proposes updates, a human merges them.
- New releases are not adopted until they are at least two weeks old, unless they fix a security issue.
- Our own releases use PyPI Trusted Publishing from GitHub Actions with build provenance attestations; no long-lived publishing tokens exist.
- Release workflows run in isolated jobs with minimal permissions; scanner jobs have no access to publishing credentials (the LiteLLM attack entered through stolen scanner-pipeline credentials).

### Running untrusted code

- `sandbox_install` runs in a throwaway container: no host mounts, no real secrets, dropped capabilities, CPU, memory, PID and time limits, egress only through a logging proxy.
- Planted honeytoken credentials (fake SSH keys, `.env`, cloud config) detect credential theft without exposing anything real.
- Downloaded artifacts are never imported or executed outside the sandbox; static tools read them as data.
- Static scanners run in their own container with no network and no secrets (from Phase 2, DS-43, ADR-0004): the worker unpacks a package into a shared, size-capped folder and hands the scan over through files there; the worker image contains no scanner. Every DepScout container has CPU, memory, process and temporary-space limits.

### Prompt injection

- Package content is untrusted input to the LLM. Server-side sanitization labels and truncates it, and the decision model flags instruction-like text.
- Tool-call guards and scope filtering limit what a hijacked model can do: it cannot call tools it does not know exist.

### Secrets and data

- User API keys use envelope encryption; the master key comes from the environment or a KMS.
- Logs and traces redact tokens and keys; OTEL HTTP instrumentation is configured not to record auth headers.
- A written threat model in `docs/threat-model.md` covers the MCP servers, sandbox, agent and secrets store.

## Observability

One trace ID follows each assessment from the HTTP request through Redis, the agent, every MCP call and every tool worker, so any slow or failed job can be opened as a single timeline.

- **Traces:** OpenTelemetry in every service, with context propagated through job payloads. FastMCP emits MCP spans natively; LangGraph runs report to Langfuse, linked by job ID.
- **Metrics (Prometheus):** queue depth and age per queue, job duration by state, tool latency and error rate per tool, rate-limit rejections, guard firing rate, LLM tokens and cost per provider, sandbox container count.
- **Logs:** structured JSON with job\_id, trace\_id, user\_sub and tool on every line; secrets redacted at the logger.
- **Dashboards:** Grafana dashboards stored as code in `deploy/grafana/`: system health, queues, per-tool performance, LLM usage, eval trends.
- **Alerts:** oldest-job age above threshold, DLQ growth, error-rate spikes per tool, guard false-negative regressions from the nightly eval run.

Queue depth and oldest-job age double as the autoscaling signals described in the scaling path.

## Scaling path

Every service except Postgres and Redis is stateless, so scaling means running more replicas of the component that is the bottleneck, driven by queue depth rather than CPU.

| Component | Scales by | Signal | First bottleneck to expect |
| --- | --- | --- | --- |
| API | Replicas behind a load balancer | Request rate, p95 latency | Database connections (add PgBouncer) |
| MCP servers | Replicas; Redis-backed jobs avoid sticky sessions | Request rate | Rate-limit Redis round trips |
| Agent workers | Replicas per provider class | Pipeline queue depth (KEDA) | LLM throughput, not CPU |
| Tool workers | Replicas per tool class | Tool queue depth (KEDA) | Sandbox node capacity |
| Local LLM | vLLM replicas with GPU | Pending requests | GPU memory and cost |
| Decision model | Replicas; small models run on CPU | Pending requests | Latency of guards on every step |
| Postgres | Vertical first, then read replicas | Connections, IOPS | Checkpoint writes per step |
| Redis | Vertical, then separate instances for queues and rate limits | Memory, ops/sec | Rate-limit traffic |

### How it is proven

- k6 scripts in `loadtests/` replay a realistic mix: many cheap lookups, fewer full assessments, rare sandbox runs.
- Each load test records where it broke first and what fixed it, as an ADR.
- Fairness test: one user floods sandbox jobs while another runs lookups; the second user's p95 latency must stay flat.

## Roadmap and milestones

Seven phases, each ending on a gate that can be demonstrated, not just a feature list; dates are left open because this is a self-paced learning project.

**Build the MCP server first; every phase ends on a testable gate.**

```mermaid
flowchart LR
    p1["<b>1. Tools + local MCP</b><br/>Feasibility check, PyPI only<br/>Core checks, diff, static scan<br/>assess_package over stdio<br/>◆ <i>Labelled packages get the right outcome; Claude Desktop runs an assessment</i>"]
    p2["<b>2. Remote MCP</b><br/>Streamable HTTP + Keycloak<br/>Scopes, require_roles, limits<br/>Tasks move to Redis backend<br/>◆ <i>OAuth client sees only the tools its scopes allow</i>"]
    p3["<b>3. Agent and app</b><br/>LangGraph pipeline, local LLM<br/>FastAPI backend-for-frontend<br/>Simple React app, Postgres<br/>◆ <i>Killed worker resumes job with no duplicate tool runs</i>"]
    p4["<b>4. Guards and evals</b><br/>Decision-model guards<br/>Eval dataset + leaderboard<br/>Langfuse, per-user API keys<br/>◆ <i>litellm 1.82.8 flagged using day-one data only</i>"]
    p5["<b>5. UI</b><br/>Refine the web app<br/>Guard decisions, eval results<br/>Usability, accessibility<br/>◆ <i>Gate set when the phase starts</i>"]
    p6["<b>6. Scale and harden</b><br/>Sandbox, hardened + opt-in<br/>resolve_tree<br/>OTEL, Grafana, alerts<br/>Helm, KEDA, k6 load tests<br/>◆ <i>A flooding user does not slow others' lookups</i>"]
    p7["<b>7. Ship it</b><br/>Packages and Docker images<br/>GitHub Action, MCP Registry<br/>ADRs, threat model, docs<br/>◆ <i>Fresh clone: compose up, evals reproduce</i>"]

    p1 --> p2 --> p3 --> p4 --> p5 --> p6 --> p7
```

*Roadmap · 7 phases, each with a gate (◆). The UI phase was added on 2026-11-14, after Phase 4; the later phases were renumbered (Scale and harden 5 → 6, Ship it 6 → 7).*

| Phase | Scope | Gate |
| --- | --- | --- |
| 1. Tools + local MCP | Short feasibility check, PyPI only: metadata, versions, provenance, OSV, typosquat, version diff, static scan; deterministic `assess_package`; FastMCP server over stdio; minimal in-memory `JobRunner` | Labelled known-good and suspicious packages get the expected outcome with evidence; Claude Desktop completes an assessment |
| 2. Remote MCP | Streamable HTTP + Keycloak; scopes, `require_roles`, rate limits; jobs on arq with separate workers; deferred Phase 1 tools decided (three dropped, `resolve_tree` moved to Phase 6) | OAuth client sees only the tools its scopes allow |
| 3. Agent and app | LangGraph pipeline with a local Ollama model (BYO-LLM interface); FastAPI as a backend-for-frontend; arq pipeline queue with agent workers; Postgres checkpointing; a simple React app | Killed worker resumes job with no duplicate tool runs |
| 4. Guards and evals | Decision-model guards; eval dataset + leaderboard; CI gate on false negatives; Langfuse; per-user API keys | litellm 1.82.8 flagged using day-one data only |
| 5. UI | Refine the web app: usability, guard decisions and eval results, accessibility | Set when the phase starts |
| 6. Scale and harden | Sandbox, hardened + opt-in; `resolve_tree`; OTEL, Grafana, alerts; Helm, KEDA, k6 load tests | A flooding user does not slow others' lookups |
| 7. Ship it | Packages and Docker images; GitHub Action, MCP Registry; ADRs, threat model, docs | Fresh clone: `compose up`, evals reproduce |

The MCP server is built and proven with Claude Desktop before our own agent exists. If a capable external model cannot complete an assessment with the tools, a small local model will not either, so tool design problems surface early. Each phase also produces at least one ADR in `docs/adr/` explaining the decisions it forced.

Phase 1 is a short feasibility check: can DepScout reliably assess one PyPI package and explain its findings with evidence? It covers only what that question needs: metadata, versions, provenance, OSV, a typosquat heuristic, `diff_versions`, `static_scan`, and a deterministic `assess_package` that combines them with fixed outcome rules and no LLM. A small labelled set (synthetic suspicious packages, known-good controls and a litellm 1.82.8 metadata replay) tests the outcomes, not just the code. If the signals prove too weak or noisy, the plan is revisited before any infrastructure is built. `resolve_tree`, `repo_activity`, `maintainer_changes` and `check_advisories` were deferred; in Phase 2 planning, `resolve_tree` moved to Phase 6 and the other three were dropped. Slow tools use a minimal in-memory `JobRunner` with `get_job_status` / `get_job_result` polling as the main path, since client support for MCP tasks varies; Phase 2 swaps that backend for Redis without changing tool code. The sandbox waits for Phase 6 because it needs Docker and careful hardening, and in local mode it stays an explicit opt-in. Two stdio rules apply from day one: all logging goes to stderr (stdout carries the protocol), and no tool blocks long enough to hit a client timeout.

## Risks and open questions

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Small local models call tools unreliably | Failed or low-quality assessments | Schema validation with one repair attempt, capability profiles, composite tool fallback, leaderboard to set expectations |
| MCP tasks spec and FastMCP 4 keep changing | Rework of long-running tool code | `JobRunner` wrapper, job-ID fallback tools, FastMCP pinned to an exact 4.x version |
| Sandbox escape or abuse | Host compromise, attacks on third parties | Hardened container, egress proxy, strict scope and quota, gVisor later |
| Prompt injection via package content | Hijacked agent, misleading report | Server-side sanitization, tool-call guards, scope filtering, output grounding check |
| Decision-model guards miscalibrated | Missed threats or too many false alarms | Hand-checked samples per eval run, thresholds in versioned policy, CI gate on false negatives |
| Registry and GitHub API rate limits | Slow or failed lookups at scale | Caching with TTLs, conditional requests, per-upstream rate limiters. Today (DS-44): per-process caches for PyPI, OSV and GitHub answers, and a SHA-256-keyed release-file cache in the worker; a shared Redis cache for answers waits for per-role Redis users |
| Scope creep across ecosystems | Nothing finished well | PyPI only |
| Plan proves infeasible (signals too weak or noisy) | Effort spent on infrastructure for a product that does not work | Phase 1 is a short feasibility check on labelled packages before any infrastructure is built |

### Open questions

- [ ] Which open decision model to standardise on (SemIf, Laya or Jevlike) after a small bake-off on the guard tasks?
- [x] arq or Taskiq for the pipeline queue? arq, JSON only, like the tool queue (Phase 3 kickoff, 2026-11-14).
- [ ] Which public malicious-package datasets permit redistribution in the repo, and which must be fetched at eval time?
- [ ] Should team admins be able to approve individual `sandbox_install` requests via LangGraph interrupts, or only grant the scope?
