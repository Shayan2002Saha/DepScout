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
Phase 3 (epic DS-3): agent and app. A LangGraph assessment pipeline driving DepScout's MCP tools
as the signed-in user, a FastAPI backend-for-frontend, a simple React app, and Postgres as the
source of truth for runs. Gate: a killed worker resumes its run with no duplicate tool calls.
Phase 2's results are in docs/phase2-report.md.

- The outcome floor: `assess_package`'s rules set the minimum outcome; the LLM may only escalate;
  the output guard rejects a report below the floor (ADR-0005).
- LLM: a local Ollama model for development (no API key); CI always uses a fake model, no network.
  Other providers only through `ModelProvider`; never LiteLLM.
- The agent calls the MCP server over HTTP with a token for the user, never under a service
  account's own identity (design from the DS-53 spike).
- Web app: backend-for-frontend, so tokens never reach the browser; sign-in always asks for the
  password (`prompt=login`); sign-out ends only the web app's login; connected apps and full
  sign-out stay on Keycloak's account page; DepScout admins never see users' activity.
- Assessment runs: arq pipeline queue (JSON only), separate agent workers, a Postgres row update for
  every state change, LangGraph's Postgres checkpointer (`thread_id = job_id`), idempotent tool
  steps keyed by `(job_id, step, tool, args_hash)`.
- Not yet: decision-model guards, Langfuse, per-user API keys (Phase 4); a refined UI (Phase 5);
  MinIO, the sandbox and `resolve_tree` (Phase 6).
- Backlog: DS-53..DS-67 in five slices (decisions and foundations; data and API; the agent; web
  app; validation).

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
