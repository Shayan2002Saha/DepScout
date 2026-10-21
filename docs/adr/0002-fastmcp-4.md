# ADR-0002: Use FastMCP 4, pinned to an exact version

- Status: accepted
- Date: 2026-10-21
- Jira: DS-24

## Context

The plan said to build the MCP server on FastMCP 3.x and stay off FastMCP 4 until it was stable.
By the time the server was written (DS-24), FastMCP 4.0 had been stable since 31 August 2026, and
3.x's native task API follows SEP-1686, which SEP-2663 has replaced (ADR-0001). DepScout had no MCP
code yet, so either line could be chosen at no migration cost.

Candidates allowed by the two-week rule (`exclude-newer = 2026-10-01`), checked on 2026-10-21:

| | FastMCP 3.4.7 | FastMCP 4.0.10 |
| --- | --- | --- |
| Released | 2026-08-10 | 2026-09-25 |
| MCP SDK | `mcp` 1.30.0 | `mcp` 2.2.0 |
| Packages added to `uv.lock` | 57 | 61 |
| Protocol | handshake-era protocol versions | both the handshake-era protocol and 2026-07-28, negotiated per connection |
| Native tasks | SEP-1686 (superseded) | SEP-2663 extension, optional `fastmcp[tasks]` |

`fastmcp-slim` does not reduce the footprint meaningfully: running a server needs its `[server]`
extra (60 packages).

## Decision

Use **FastMCP 4**, pinned to an exact version (`fastmcp==4.0.10`) and hash-locked in `uv.lock`.
Upgrades are deliberate, in their own commit, like every other dependency.

## Consequences

- Works with clients on either protocol era, so Claude Desktop is served whichever version it
  speaks.
- No 3-to-4 migration later; every tool is written once.
- FastMCP 4 removed server-side sampling (`ctx.sample`), roots (`ctx.list_roots`) and
  elicitation on new-protocol connections. DepScout uses none of them; the Phase 3 agent brings
  its own model rather than borrowing the client's.
- FastMCP 4.0 had ten patch releases in its first month, so it is still moving. The exact pin
  means a change only arrives when we choose it, after reading its changelog.
- Native MCP tasks, if added (ADR-0001), use the SEP-2663 extension.
- Phase 2 must confirm the OAuth pieces the plan relies on against 4.x. The Keycloak provider and
  scope checks are present in 4.0.10; `require_roles`, CIMD and audience validation are to be
  checked then.

## Alternatives considered

- **FastMCP 3.4.7:** still patched and about the same size, but its task API follows a
  superseded spec, and moving to 4 later would mean rewriting the server's wiring.
- **The MCP Python SDK directly (`mcp` 2.x), without FastMCP:** fewer layers, but the plan relies
  on FastMCP's auth providers, scope checks and background tasks in later phases.
