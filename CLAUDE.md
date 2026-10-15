# DepScout

MCP-native package due-diligence: an agent investigates a PyPI or npm package through MCP tools
and returns an evidence-backed verdict (adopt, adopt with caution, avoid).

The full design is in docs/PLAN.md. Read it before making architectural decisions.

## Ask before you act (always)
- **Docs:** ask before creating or changing anything in `docs/`, `README.md` or `CLAUDE.md`
  (including `docs/EXPLANATION.md` and ADRs). Propose the change, wait for a yes.
- **Git:** ask before every `git commit` and every `git push`. Show what will be committed first.
- Remote: `origin` → https://github.com/Shayan2002Saha/DepScout (branch `main`).

## Current phase
Phase 1: core tools + FastMCP server over stdio, tested with MCP Inspector and Claude Desktop.
No Redis, Keycloak, Postgres, web app, agent or sandbox yet.

Phase 1 scope (from PLAN.md, "Roadmap" and "MCP servers and tools catalogue"):
- Every tool except `sandbox_install` (that waits for Phase 5):
  registry (`get_package_metadata`, `list_versions`, `check_provenance`, `resolve_tree`, `diff_versions`),
  vuln (`osv_lookup`, `check_advisories`), repo (`repo_activity`, `maintainer_changes`),
  analysis (`typosquat_check`, `static_scan`), plus `get_job_status` / `get_job_result`.
- Ecosystems: PyPI and npm only.
- Long-running tools (`resolve_tree`, `diff_versions`, `static_scan`) use FastMCP's in-memory task
  backend behind a `JobRunner` interface, with `get_job_status` / `get_job_result` as fallback.
  Phase 2 swaps the backend for Redis without touching tool code.
- stdio mode has no OAuth (per the MCP spec): local single-user mode.

## Conventions
- uv workspace; Python 3.12; dependencies locked with hashes in uv.lock.
- Layout follows PLAN.md "Repository folder structure": `packages/` are libraries, `apps/` are
  services; dependencies only point inward toward `core`.
- Tool logic lives in packages/core with no MCP, HTTP-server or LLM imports.
  packages/mcp-server is a thin FastMCP layer over it.
- FastMCP 3.x only; stay off the 4.0 beta. Task-specific code stays behind `JobRunner`.
- Do not use LiteLLM anywhere (see the case study in PLAN.md).
- stdio server: all logging goes to stderr, never stdout.
- Long-running tools return a task or job ID quickly; never block until a client timeout.
- Pydantic models for every tool input and output; small typed inputs, structured JSON outputs.
- Tool descriptions are a public API contract: written for a model, never changed silently.
- Untrusted strings in outputs (README, code, descriptions) go in a labelled, length-capped
  `untrusted_content` field.
- Downloaded package artifacts are data: never import or execute them.
- Ruff, mypy and pytest must pass before committing.
- New dependencies: explain why in the commit message; prefer releases at least two weeks old.

## Docs
- `docs/PLAN.md`: the design. Source of truth for architecture.
- `docs/EXPLANATION.md`: running explanation of what has been built and why, filled in as we go.
  Keep its index in sync when adding sections (ask first, see above).
- `docs/adr/`: one short ADR per architectural decision; each phase produces at least one.
