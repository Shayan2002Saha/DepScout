# ADR-0004: GuardDog runs in a scanner container with no network

- Status: accepted
- Date: 2026-11-09
- Jira: DS-43

## Context

Workers download packages anyone can publish to PyPI, unpack them and run GuardDog on them. Until
DS-43, GuardDog ran as a child process of the worker, in the worker's container. It started with a
clean environment and a closed proxy, but:

- a program can ignore proxy settings, so GuardDog still had the worker's network: the internet and
  Redis;
- it ran as the same user as the worker, so code running inside it could read the worker's
  environment through `/proc/<pid>/environ`: the Redis password and `GITHUB_TOKEN`. With the Redis
  password it could rewrite any user's job results, or the shared rate-limit counters and job lists.

GuardDog never runs the package's code; the realistic threats are a parser exploit in Semgrep or
YARA triggered by a crafted file, and a compromised release of GuardDog or one of its many
dependencies (the Trivy → LiteLLM pattern in PLAN.md). Removing the network and the secrets from
the place GuardDog runs closes both paths to the rest of the system.

Options considered:

- **A. A separate scanner container with no network** (`network_mode: none`), handed packages
  through a shared, size-capped folder.
- **B. A network namespace for GuardDog inside the worker** (`unshare`, bubblewrap). Docker's
  default seccomp profile blocks creating namespaces, so the worker, the container holding the
  Redis password, would need a weaker profile or more privileges.
- **C. An outbound filter for the whole worker** (only PyPI, OSV, GitHub). GuardDog would still
  share a container with the secrets and still reach those sites and Redis.

## Decision

1. **GuardDog runs only in a `scanner` container with no network interface besides loopback**: no
   internet, no Redis, no DNS, no secrets in its environment. Read-only filesystem, non-root user
   (uid 10001), all capabilities dropped, `no-new-privileges`, and CPU, memory and process limits.
2. **The worker hands scans over through a shared folder** (`DEPSCOUT_SCAN_DIR`, a memory-backed,
   size-capped volume private to uid 10001), never a network connection. The worker unpacks the
   package there and writes a request file; a scanner claims it with an atomic rename, runs
   GuardDog and writes the result through a rename. The protocol is in
   `depscout_core.analysis.handoff`.
3. **The worker image no longer contains GuardDog**; the scanner image contains GuardDog and
   `depscout-core` only: no Redis client, no MCP server.
4. **The worker treats a result as untrusted data**: size-capped, then validated like any GuardDog
   output. A missing or silent scanner fails the check with a reason, never "nothing found".
5. **Local mode is unchanged**: without `DEPSCOUT_SCAN_DIR`, stdio and plain HTTP run GuardDog as a
   child process, as before.

## Consequences

- A third image (`scanner`) and service. The Compose stack sets CPU, memory, process and
  temporary-space limits on every DepScout container; memory-backed temporary space counts toward
  memory, so each memory limit leaves room for it.
- The scanner can be scaled on its own (several scanners on one folder never take the same scan).
- Still open: a compromised scanner could tamper with other scans waiting in the shared folder or
  return a false "clean" report; the worker itself keeps the internet, Redis and its tokens (an
  outbound filter, option C, can be added later as an extra layer). Phase 5's sandbox builds on the
  same pattern: a container with no network, fed through a shared folder.
