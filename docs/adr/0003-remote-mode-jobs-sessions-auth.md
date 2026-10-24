# ADR-0003: Remote mode: arq jobs, stateless HTTP sessions, Keycloak tokens

- Status: accepted
- Date: 2026-10-24
- Jira: DS-33

## Context

Phase 2 turns DepScout into a remote, multi-user MCP server: Streamable HTTP, OAuth with Keycloak as
the authorization server, per-tool scopes, slow tools as jobs on Redis run by separate workers, and
several server copies behind a proxy. The Phase 2 planning (2026-10-22) chose Docket behind our
`JobRunner`. The DS-33 spike checked that plan against the versions we would pin (nothing released
after 2026-10-01): FastMCP 4.0.10, pydocket 0.25.2, arq 0.28.0, taskiq 0.13.0 with taskiq-redis
1.2.4. Each was examined in its source and with small experiments in throwaway environments.

The spike found that Docket stores job arguments and results with pickle, with no way to change it.
A message written straight into Redis made a worker run a shell command (the arguments are unpickled
before the task name is checked), and the MCP server unpickles results when reading a job's status
or result. Workers unpack hostile packages, so a compromised worker could plant a "result" that runs
code in the server: hostile package → worker → Redis → server.

## Decision

1. **Jobs use arq 0.28.0, configured for JSON only, behind our `JobRunner`.** arq is used only inside
   the arq-based runner and the `depscout-worker` entry point (`apps/workers`), with JSON serialisers
   on both the pool and the worker. With these, a crafted pickle payload is rejected, not run
   (verified). Conditions:
   - arq's `Job(...)` defaults to pickle unless given our deserialiser: it is never constructed
     elsewhere, and a test asserts that no Redis read uses pickle;
   - errors are stored as our own `{kind, message}` JSON, not exception objects;
   - TLS hostname checking is enabled explicitly (arq's default is off);
   - every task validates its JSON request with Pydantic before acting; tasks handling hostile
     archives get 1–2 retries at most; task arguments and results are not logged;
   - job owner and team live in our own Redis record;
   - Redis is reachable only by the server and workers: private network, password, TLS across hosts,
     an ACL user limited to DepScout's keys.
2. **Separate worker processes**, also in the local development stack; local stdio mode keeps the
   in-memory runner. Jobs are submitted as data (`submit(task, request)`); tool-job records live in
   Redis only (Postgres arrives with the app in Phase 3).
3. **Streamable HTTP runs in stateless mode, with no sticky sessions.** FastMCP keeps stateful
   sessions in the memory of the copy that created them (verified: another copy answers "Session not
   found"), and they can't be moved to Redis. Stateless mode loses only server-to-client requests
   and push notifications, which DepScout doesn't use: slow work is polled as jobs. Anything that must
   persist goes in Redis, keyed by the token's subject, never by session.
4. **The server is a pure OAuth resource server for Keycloak's tokens.**
   - `RemoteAuthProvider` with an explicit `JWTVerifier` (Keycloak's JWKS, issuer, `RS256`,
     **`audience="depscout-mcp"`**) rather than the bare `KeycloakAuthProvider`, so the published
     metadata lists our scopes and the issuer can be a list in the dev stack. Without `audience`,
     FastMCP accepts any token from the realm, so Keycloak gets an audience mapper.
   - Tool scopes are enforced by `AuthMiddleware` with `restrict_tag`, reusing each tool's scope tag; a
     test checks every tool carries exactly one scope tag. Hidden tools are refused on direct calls
     (verified). Server-wide required scopes stay minimal.
   - Roles are read from `realm_access.roles` (`require_roles` with an extractor) only for whole-tool
     role gates; job ownership is checked in our job code.
   - Client registration is Keycloak's job (Keycloak 26.6 or later); DepScout serves only the
     protected-resource metadata. FastMCP skips all of this over stdio, so local mode is unchanged.

## Consequences

- Nothing DepScout reads from Redis can run code; a compromised worker can only send wrong data,
  which validation catches.
- arq is in maintenance-only mode and pins `redis<6`. The risk is contained: arq sits behind
  `JobRunner`, its code is small enough to take over, and Taskiq is the measured fallback.
- arq delivers at least once (a crashed worker's job reruns after its timeout + 10 seconds), so
  tasks must be safe to rerun; DepScout's checks only read public data.
- A scope denial is a tool result with an error, not HTTP 403, so there is no automatic step-up:
  clients must ask for the scopes they need when logging in.
- Unknown signing-key IDs make FastMCP refetch Keycloak's keys without a limit, so the proxy
  rate-limits them; FastMCP doesn't check `nbf`.
- Untested in the spike (its fake Redis couldn't): arq's crash recovery, retries and TLS against a
  real Redis or Valkey. DS-40 and DS-41 test them.

## Alternatives considered

- **Docket:** fits the design but pickles everything, with no option; rejected for the code-execution
  path above.
- **Taskiq:** can be pickle-free, but results default to pickle, error rebuilding uses reflection,
  there is no queued or running state (we'd keep our own records), labels from Redis control
  timeouts and retries, and its crash handling was untested. The fallback.
- **Our own queue on redis-py:** no new dependency, but leases, retries and crash recovery are where
  queues go wrong; not worth owning.
- **FastMCP's native tasks:** built on Docket, and Claude Desktop doesn't support them (ADR-0001).
- **Sticky sessions:** would keep server-to-client features, which DepScout doesn't use, at the
  cost of pinning each client to one copy.
