# DepScout

**Is it safe to adopt this open-source package or version?** DepScout answers that with evidence.

DepScout is an open-source, self-hostable investigator for PyPI and npm packages. It combines
registry metadata, vulnerability data, release-provenance signals and static analysis into one
verdict (**adopt**, **adopt with caution**, **avoid**), with every claim linked to a tool result.

Everything is exposed over [MCP](https://modelcontextprotocol.io), so Claude Desktop, Cursor,
Claude Code or any MCP client can check a package before installing it.

> **Status:** early development (Phase 1: core tools and a local stdio MCP server).
> Nothing is released yet and interfaces will change.

## Why

Supply-chain attacks increasingly ship malicious versions of *legitimate* packages, as in the
LiteLLM PyPI compromise of March 2026. A vulnerability database reports nothing in the first hours;
signals like "this release has no matching tag or CI run" or "this version adds a `.pth` file that
runs on every Python startup" do. DepScout collects those signals.

## Planned tools (Phase 1)

| Area | Tools |
| --- | --- |
| Registry | `get_package_metadata`, `list_versions`, `check_provenance`, `resolve_tree`, `diff_versions` |
| Vulnerabilities | `osv_lookup`, `check_advisories` |
| Repository | `repo_activity`, `maintainer_changes` |
| Analysis | `typosquat_check`, `static_scan` |
| Jobs | `get_job_status`, `get_job_result` |

Sandboxed installs, multi-user OAuth, the web app and the bring-your-own-LLM agent come in later
phases.

## Getting started

_Coming soon._ Setup instructions and Claude Desktop / Cursor / Claude Code config snippets will be
added once the first MCP server runs.

## Documentation

- [Design plan](docs/PLAN.md): architecture, roadmap and rationale
- [How it works](docs/EXPLANATION.md): explanation of the code as it is built

## License

_To be decided._
