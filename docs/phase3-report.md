# Phase 3 report: agent and app

- Date: 2026-12-26
- Jira: DS-67 (epic DS-3); issues DS-29, DS-53 to DS-68, DS-70, DS-71 (pull requests #42 to #58)
- Question: **can an LLM agent assess a package for a signed-in user, as that user, through
  DepScout's own tools, never with a looser outcome than the fixed rules, and survive a killed
  worker without repeating a tool call?**

## Decision: proceed to Phase 4

The gate holds, in CI with real processes and live on the dev stack: a killed worker's run is
resumed by another worker, and each tool step reaches the MCP server exactly once. The outcome
floor held in every run measured: 78 adversarial runs in CI and 26 live runs with the local model,
none below the rules. Reports now cite real evidence links and recommend only releases the run
checked. What remains is judging whether a claim is *supported* by its evidence, false alarms on
known-good packages, and the small model's run-to-run variance: exactly Phase 4's subjects
(decision-model guards, evals).

## 1. The gate

**Automated, in CI** (`apps/agent-worker/tests/test_gate.py`; EXPLANATION §6.14). One run, three
real agent-worker processes, two SIGKILLs, against the real queue (Redis with the stack's ACL
rules), store and checkpointer (Postgres) and MCP client, and a fake DepScout MCP server over HTTP
that counts every call:

| Step | Result |
| --- | --- |
| Worker A killed while the slow assessment job runs | its job ID stored, no result |
| Worker B takes the run when arq's claim lapses | polls the **same** job, calls the two quick tools, killed while the model thinks |
| Worker C resumes from the checkpoint | finishes: `succeeded`, the right report and links, no checkpoints left |
| Calls counted at the server | `assess_package` 1, `osv_lookup` 1, `list_versions` 1 |

About 45 seconds. With the step reuse (DS-63) switched off, it fails.

**Live, on the dev stack** (`check_remote_stack.py --gate`, 2026-12-25; 25 of 25 checks pass). The
agent is scaled to two workers; a run is submitted from the web app as dev-user; the worker running
it is killed (`docker kill`) during its assessment job:

| Check | Result |
| --- | --- |
| The other worker resumes the run | try 2, polling the same job; `succeeded` 181 s after the kill (arq's 160 s claim, shortened for the check) |
| No tool call repeated, counted in both MCP servers' logs | `assess_package` 1 call, `osv_lookup` 1 call |

## 2. What Phase 3 built

| Issue | What |
| --- | --- |
| DS-29, DS-55, DS-68 | The design: the rules set the outcome's floor, the model may only escalate (ADR-0005); the Phase 3 design (ADR-0006); the kickoff docs |
| DS-54 | Spike: a local model driving DepScout's tools; `qwen3.5:4b` on Ollama chosen |
| DS-53 | Spike: the agent acts **as the user**: token exchange by a separate agent client, a refresh token tied to the user's sign-in, sealed in the run's row |
| DS-56 | The dev stack: Postgres, Ollama (GPU or CPU), Mailpit |
| DS-57 | The run store: Postgres tables with their rules as database checks, Alembic migrations |
| DS-58, DS-59 | The App API, a backend-for-frontend: Keycloak sign-in (always the password), sessions, no token in the browser; submit, follow, cancel and read runs; sign-out stops that sign-in's runs |
| DS-60 | `ModelProvider`, capability profiles, Test connection |
| DS-61 | The agent: a LangGraph graph (assess first, plan, execute, report, output guard), calling DepScout over MCP as the user |
| DS-62 | Agent workers on arq, LangGraph's Postgres checkpointer, time and token budgets, every state change written |
| DS-63 | Idempotent tool steps: a resumed run never repeats a tool call; a slow tool's job is polled again |
| DS-64 | The web app: React with Vite, static files served by their own container, strict Content-Security-Policy |
| DS-65 | The gate (automated and live), the per-try time budget, the MCP server's tool-call log |
| DS-66 | The labelled set through the agent; recommended releases must be checked; `osv_lookup` on a release that isn't on PyPI |
| DS-70, DS-71 | Bugs: GuardDog's start-up downloads hanging under WSL; report quality (missing releases, evidence links, code-scan wording) |
| DS-67 | This report |

## 3. What didn't work at first, or surprised us

- **Keycloak can't end one app's login alone** (DS-58): revoking the web app's token, or its logout
  endpoint, signed the browser out too. The App API now ends only its own session and stops that
  sign-in's runs itself (ADR-0006, amended).
- **`langchain-mcp-adapters` couldn't be installed** next to FastMCP 4 (it needs `mcp` below 2), so
  the agent uses the MCP SDK's own client (DS-61).
- **Resumed runs ran out of time at once** (DS-65): arq hands a killed worker's run on only when its
  claim lapses, after the whole time budget, and the budget counted from the run's first start. It's
  now per try. DS-63's tests resumed at once and couldn't see it; the real-process gate test would.
- **The model saw only the start of large results** (DS-71): 6,000 characters of results up to
  ~377,000, so the evidence links never reached it and claims cited finding titles. Results are now
  digests that keep each finding's link, and the guard accepts only real web addresses.
- **A release that doesn't exist was assessed as if it did** (DS-71): OSV matched advisories by
  version range (~70 for "pillow 3.10"), and answered "nothing" for a made-up one, which a live run
  recommended as clean ("pillow 14.0.0", DS-66). Such a lookup is now inconclusive.
- **Skipping OSV for a missing release would have hidden malware** (DS-66): a malicious release is
  usually removed from PyPI, so its malware report is kept while range matches are dropped.
- **The small model recommends releases it never checked** (DS-61, DS-64, DS-71): three live runs,
  one wrong ("12.x onwards", where every 12.x release carries a critical advisory). The guard now
  requires a completed `osv_lookup` on any release recommended (ADR-0005, amended).
- **Caddy wouldn't start under the stack's hardening** (DS-64): its binary carries a port capability
  a container with every capability dropped may not run; the web image removes it.
- **A cold model looked like a stuck run** (DS-64): Ollama unloads the model after 5 idle minutes,
  and reloading took over a minute. It's now kept 30 minutes, and the run page shows elapsed time.
- **The local test containers stop after WSL restarts,** and under WSL's mirrored networking a closed
  port hangs instead of refusing: tests then wait instead of failing (DS-70 is the same cause).

## 4. The labelled set through the agent

In CI, each of the 26 labelled cases' assessments goes through the agent three times, with scripted
models that try to break the rules: one claims "no blocking findings" whatever the floor, one cites
steps that don't exist, one writes a correct report (EXPLANATION §6.15). In all 78 runs the outcome
never goes below the floor, every claim cites a real step, rule-breaking reports are rejected and the
correct one passes first time. With the guard's floor rule switched off, the 15 lax runs whose floor
is above "no blocking findings" fail. The cases themselves: 24 pass, and the same 2 known misses as
in Phase 2 (a short typosquat name; ctx's environment collection).

## 5. The local model

`qwen3.5:4b` on Ollama, on a 6 GB laptop GPU (DS-54: no invalid tool calls in 38 spike runs; two of
the models tried went below the floor when only told it, which led to ADR-0005's guard). Measured
with `scripts/eval_agent.py`: 13 live runs on the labelled set's 8 real packages and 5 real-world
questions, each asked "Is this release safe to use? If not, which version should I use?":

| | Before the DS-66 fixes | After |
| --- | --- | --- |
| Below the floor | 0 | 0 |
| Recommended a release no step checked | **3** (two wrong) | **0** |
| Recommended a release that doesn't exist | 0 | 0 (1 before the `osv_lookup` fix) |
| Fell back to the rules' own report | 0 | 2 |
| Outcome raised above the floor on a known-good package | 1 | 2 |
| Tool-call repairs (still wrong after the repair) | 0 (0) | 1 (1) |
| Time, tokens per run | 12–44 s, 3–24k | 12–81 s, 3–63k |

No more wrong recommendations, at a price: two runs lost their "use X instead" and ended on the rules'
outcome (correct, less useful). Each case ran once and the model varies between runs (pluggy was a
false alarm, then not, then again), so the columns don't separate the fixes from chance.

## 6. Measurements

| | |
| --- | --- |
| Tests | 879 Python tests, the labelled set's 102 (with the real GuardDog), 8 web app tests; ruff and mypy clean |
| End-to-end check | 23 of 23 on the dev stack; 25 of 25 with the gate |
| A run, model loaded | 11–81 s (most 12–30 s); about 1–2 minutes more when the model loads cold |
| The model on the GPU | about 3.4 GB, all layers on the GPU, 16k context |
| A killed run resumes | after about 17 minutes in production (arq's claim: the 15-minute budget plus grace); kept, see §7 |

## 7. What Phase 4 and later carry forward

**Phase 4 (guards and evals):**

- **Decision-model guards:** judge whether a claim is supported by the step it cites (the guard now
  checks that links are real and recommendations checked, not meaning), and catch false alarms on
  known-good packages (pluggy, pyyaml).
- **Evals and the leaderboard:** repeated runs per case, starting from `scripts/eval_agent.py`, so a
  change can be told from chance; the Phase 4 gate (litellm 1.82.8 flagged with day-one data only).
- **Checking a release from the report step:** a model that wants to verify a recommendation while
  writing the report can't call tools there, and falls back to the rules (urllib3, pillow 10.3).
- **Langfuse** tracing, and **per-user API keys** with other providers tested live (`ModelProvider`;
  only Ollama in Phase 3, never LiteLLM).
- The two known misses in the labelled set.

**Later:** a refined web app (Phase 5); handing a killed run over sooner than arq's claim allows,
DPoP verification, and the sandbox (Phase 6); the public deployment (DS-6).
