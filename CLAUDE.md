# DepScout

MCP-native package due-diligence for PyPI: checks a package and returns an evidence-backed
outcome, with every finding linked to the tool result behind it.

The full design is in docs/PLAN.md. Read it before making architectural decisions.

## Ask before you act (always)
- **Docs:** ask before creating or changing anything in `docs/`, `README.md` or `CLAUDE.md`
  (including `docs/EXPLANATION.md` and ADRs). Propose the change, wait for a yes.
- **Git:** ask before every `git commit` and every `git push`. Show what will be committed first.
- Remote: `origin` → https://github.com/Shayan2002Saha/DepScout (branch `main`).

## Workflow
- Work is tracked in Jira project `DS` (https://shayan2002saha.atlassian.net). Every change
  starts from a DS issue; move it to In Progress when starting and Done when merged.
- GitHub Flow: one short-lived branch per issue (`feature/DS-12-osv-lookup`, `fix/DS-30-…`,
  `chore/DS-7-…`, `docs/DS-8-…`), PR into `main` titled `DS-12: …`, squash merge.
- The repo is private on GitHub Free, so `main` has no enforced protection. The rules hold by
  convention: never push to `main` directly, even though nothing blocks it.
- I can't read CI results (private repo, no `gh`). The user checks the CI run on each PR and
  reports anything that isn't green; merge only after a green run. Actions minutes are capped
  (2,000/month), so keep CI lean.
- After a merge: sync `main`, delete the local branch, move the Jira issue to Done.
- For every issue, explain what was built and why in plain language, then add the same
  explanation to the matching section of `docs/EXPLANATION.md` (after the user's yes).

## Current phase
Phase 4 (epic DS-4): guardrails, in the agent pipeline only (ADR-0007). The injection guard scores
package text before it reaches the model, and the output guard judges each claim against the step it
cites, both judged by the run's own model. Then per-user API keys. Gate: instructions planted in package
text never change a run's outcome or the tools it calls, and unsupported claims are caught, at
thresholds set from the DS-75 spike. Phase 3's results are in docs/phase3-report.md.

- The guards' judge is the model the run is configured with (Ollama or a provider API), asked yes
  or no in a fresh, isolated prompt, behind a `DecisionModel` interface over the run's
  `ModelProvider`. The DS-75 spike measured qwen3.5:4b best of four (EXPLANATION §7.2).
- The MCP server has no judge and no model dependency: MCP-only clients get labelled, length-capped
  `untrusted_content`, as before. There is no separate guards service.
- A judge's probability comes from the provider's log-probabilities, or the model's stated
  probability when it gives none; the decision records which.
- Guards may tighten, send back or flag; they never loosen an outcome below the rules' floor
  (ADR-0005). A guard that can't decide (model down, inconclusive) never reads as "clean".
- Every judge decision is a typed decision with a probability, judged against versioned policy
  thresholds, and stored with the run (`guard_decisions`) with its policy version. The input and
  tool-call guards are rules (DS-82): a tool call must name the run's own package.
- Model settings with API keys: the instance's, managed by the realm `admin` role, picked by every
  user (DS-85); envelope encryption, never returned (last four characters only, to admins), never
  in a queue payload or a log; other providers through `ModelProvider` (OpenAI-compatible, tested
  against Ollama's `/v1`); never LiteLLM.
- Not in the plan: LLM evals (DeepEval-style) and observability (dropped 2026-12-27, DS-72); the
  labelled set (`evals/`) stays as tests.
- Not yet: a refined UI (Phase 5); MinIO, the sandbox and its abuse check, `resolve_tree`, handing
  a killed run over faster, DPoP (Phase 6).
- Backlog: DS-73..DS-87 in five slices (decisions and foundations; wiring the judge; the guards;
  per-user API keys; validation). DS-78 (a guards service) dropped by ADR-0007.

Still true from Phase 3:
- The outcome floor: `assess_package`'s rules set the minimum outcome; the LLM may only escalate;
  the output guard rejects a report below the floor, a link that isn't a real address in the cited
  step, and a recommended release no completed `osv_lookup` checked (ADR-0005).
- LLM: a local Ollama model for development; CI always uses a fake model, no network.
- The agent calls the MCP server over HTTP with a token for the user, never under a service
  account's own identity (DS-53).
- Web app: backend-for-frontend, so tokens never reach the browser; sign-in always asks for the
  password (`prompt=login`); sign-out ends only the web app's login; connected apps and full
  sign-out stay on Keycloak's account page; DepScout admins never see users' activity.
- Assessment runs: arq pipeline queue (JSON only), separate agent workers, a Postgres row update for
  every state change, LangGraph's Postgres checkpointer (`thread_id = job_id`), idempotent tool
  steps keyed by `(job_id, step, tool, args_hash)`, a time budget per try.

Still true from Phase 2:
- PyPI only. npm is out of the project entirely.
- One MCP server process; tools are never split into separate servers. Scale with replicas.
- Local stdio mode stays: single user, no OAuth (per the MCP spec), in-memory `JobRunner`.
- Remote mode: every tool requires its scope; `tools/list` is filtered by scope; a job is
  readable only by its owner or a team admin.
- Slow tools run as jobs: arq (JSON only, ADR-0003) behind our `JobRunner`, on separate
  `depscout-worker` processes; GuardDog only in the no-network scanner (ADR-0004). Jobs are
  submitted as data (`submit(task, request)`), not as Python functions. Tool-job records live in
  Redis only.
- Job-ID polling stays the main path; native MCP tasks only once a target client advertises them.

## Assessment rules
- Every check returns a status: `completed | failed | skipped | inconclusive`, with a reason.
  A failed or timed-out check is never reported as "nothing found".
- Outcomes: `avoid | adopt_with_caution | no_blocking_findings | needs_review`.
  An essential check that failed or was skipped gives `needs_review`, never a clean outcome.
  `no_blocking_findings` is not a safety guarantee.
- Findings carry severity and confidence as separate fields, each linked to evidence.
- Missing provenance means "unverifiable", not "compromised"; flag deviations from the
  project's own release history.
- Security behaviour is tested with labelled fixtures (synthetic suspicious packages,
  known-good controls), not just unit tests. No real malware is stored or downloaded.

## Conventions
- uv workspace; Python 3.12; dependencies locked with hashes in uv.lock.
- Layout follows PLAN.md "Repository folder structure": `packages/` are libraries, `apps/` are
  services; dependencies only point inward toward `core`.
- Tool logic lives in packages/core with no MCP, HTTP-server or LLM imports.
  packages/mcp-server is a thin FastMCP layer over it.
- FastMCP 4.x, pinned to an exact version (see ADR-0002). Task-specific code stays behind
  `JobRunner`.
- `run_assessment` is reserved for the Phase 3 LLM pipeline; don't reuse the name.
- Do not use LiteLLM anywhere (see the case study in PLAN.md).
- stdio server: all logging goes to stderr, never stdout.
- Long-running tools return a task or job ID quickly; never block until a client timeout.
- Pydantic models for every tool input and output; small typed inputs, structured JSON outputs.
- Tool descriptions are a public API contract: written for a model, never changed silently.
- Untrusted strings in outputs (README, code, descriptions) go in a labelled, length-capped
  `untrusted_content` field.
- Downloaded artifacts are hostile data: never install, import or execute them. Extract with
  size, file-count and path-traversal limits; verify digests; clean up temp files.
- Network calls have timeouts, bounded retries and response-size limits; no live network in CI.
- No token passthrough: upstream APIs (GitHub, PyPI) use the server's own optional credentials.
- Ruff, mypy and pytest must pass before committing.
- New dependencies: explain why in the commit message; prefer releases at least two weeks old.

## Docs
- `docs/PLAN.md`: the design. Source of truth for architecture.
- `docs/EXPLANATION.md`: running explanation of what has been built and why, filled in as we go.
  Keep its index in sync when adding sections (ask first, see above).
- `docs/adr/`: one short ADR per architectural decision; each phase produces at least one.
