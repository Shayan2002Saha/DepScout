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

> **Status:** early development. Phase 1 is a short feasibility check: can DepScout reliably
> assess one PyPI package and explain why? Nothing is released yet and interfaces will change.

## Why

Supply-chain attacks increasingly ship malicious versions of *legitimate* packages, as in the
LiteLLM PyPI compromise of March 2026. A vulnerability database reports nothing in the first hours;
signals like "this release has no matching tag or CI run" or "this version adds a `.pth` file that
runs on every Python startup" do. DepScout collects those signals.

## Planned tools (Phase 1)

| Area | Tools |
| --- | --- |
| Registry | `get_package_metadata`, `list_versions`, `check_provenance`, `diff_versions` |
| Vulnerabilities | `osv_lookup` (OSV.dev, including malicious-package reports) |
| Analysis | `typosquat_check`, `static_scan` (GuardDog, Semgrep) |
| Assessment | `assess_package`: runs the checks and applies fixed outcome rules, no LLM |
| Jobs | `get_job_status`, `get_job_result` |

Downloaded packages are inspected as data and never installed or executed. Sandboxed installs,
multi-user OAuth, the web app and the bring-your-own-LLM agent come in later phases.

## Getting started

_Coming soon._ Setup instructions and Claude Desktop / Cursor / Claude Code config snippets will be
added once the first MCP server runs.

## Documentation

- [Design plan](docs/PLAN.md): architecture, roadmap and rationale
- [How it works](docs/EXPLANATION.md): explanation of the code as it is built

## Data sources

- Popular-package list for `typosquat_check`: "top-pypi-packages" by Hugo van Kemenade and
  contributors, release 2026.10.1, https://doi.org/10.5281/zenodo.23082845, licensed
  CC-BY-4.0. DepScout redistributes only the project names, normalized, in download order.

## License

_To be decided._
