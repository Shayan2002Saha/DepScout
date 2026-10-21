# ADR-0001: Slow checks run as jobs behind JobRunner, in memory for Phase 1

- Status: accepted
- Date: 2026-10-20
- Jira: DS-20

## Context

`diff_versions`, `static_scan` and the coming `assess_package` take seconds to minutes. MCP
clients time out long tool calls, and a stdio server must never block until that happens.

The MCP protocol's own mechanism for long-running work ("tasks") is in flux:
- FastMCP 3.x implemented SEP-1686. SEP-2663 is now final and has replaced it; tasks are an
  *extension* (`io.modelcontextprotocol/tasks`) in the 2026-07-28 protocol.
- FastMCP 4 is now stable and rebuilt tasks on SEP-2663, as an optional `fastmcp-tasks`
  package; it removed the SEP-1686 task API.
- With a client that doesn't negotiate the extension, a task-enabled tool runs synchronously.
- Client support (checked 2026-10-20): the MCP Inspector supports the tasks extension (it has a
  Tasks tab). Claude Desktop is not confirmed: Anthropic says 2026-07-28 support "is being rolled
  out across Claude products" without naming products.
- *2026-10-21 (DS-25): Claude Desktop speaks 2025-11-25 and does not advertise the tasks
  extension; polling remains the main path.*

## Decision

1. Slow checks are submitted to a **`JobRunner`** (submit, status, result) that returns a job ID
   at once. The interface lives in `depscout-core` and does not depend on FastMCP.
2. Phase 1 uses **`InMemoryJobRunner`**: plain asyncio in the server process, with a concurrency
   limit (4), a per-job timeout (5 minutes), a cap on unfinished jobs (100) and expiry of finished
   jobs (1 hour). Job IDs are random and unguessable.
3. **`get_job_status` / `get_job_result` polling is the main path**, because it works with every
   client. Native MCP tasks may be added in DS-24 only where verified with the target client
   (DS-25), and never as the only path.

## Consequences

- Works today with any MCP client, including ones without task support.
- Jobs are lost on restart and exist in one process only: acceptable for a local, single-user
  stdio server.
- No cancellation yet (only shutdown cancels jobs); add it when a client needs it.
- The checks don't know about jobs; any runner can run them.
- **Phase 2:** a Redis-backed `JobRunner` (the plan's FastMCP background tasks on Docket, or the
  pipeline queue) implements the same interface, so jobs survive restarts and can be shared across
  replicas, with no change to the checks.
  *2026-10-21 (DS-25): a runner in another process can't receive `work` as a Python function, so
  a Redis runner needs jobs described as data (`submit("assess_package", request)`). A small
  change in `tools.py` and the runner; the checks are unaffected. See EXPLANATION §5.3.*
- **Open question for DS-24:** which FastMCP major version to use. The plan said "stay on 3.x until
  4.0 is stable"; 4.0 is now stable, and 3.x's task API follows the superseded SEP-1686. This ADR
  does not depend on the answer. *Answered in [ADR-0002](0002-fastmcp-4.md): FastMCP 4.*

## Alternatives considered

- **Native MCP tasks only:** clients without support would block, which is the original problem;
  and the spec and FastMCP's implementation have just changed.
- **Blocking calls:** simplest, but slow checks would hit client time-outs.
- **Redis from the start:** durable and shareable, but Phase 1 is a single-user feasibility check;
  Redis is Phase 2's job, and the interface makes the switch cheap.
