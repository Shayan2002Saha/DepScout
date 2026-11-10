# Phase 2 report: remote MCP

- Date: 2026-11-11
- Jira: DS-47 (epic DS-2); issues DS-33 to DS-51
- Question: **can the same DepScout tools run as a remote, multi-user server, where each OAuth
  client sees and may call only the tools its scopes allow, and one user can't harm the others?**

## Decision: proceed to Phase 3

The gate holds on the running stack: dev-user's login lists 8 tools, dev-admin's 10, a hidden tool
is refused when called anyway, and there is no way in without a DepScout login. All five blockers
the Phase 1 report set for going remote are closed. The labelled set grew from 14 to 25 cases; 23
pass and 2 are known misses, accepted and documented. The open questions are about the web app and
the public deployment, and are recorded where they belong (DS-3, DS-6).

## 1. The gate, on the running stack

`scripts/check_remote_stack.py` checks the Compose stack end to end with real Keycloak logins, both
server copies, the worker, the scanner and the live internet (EXPLANATION §5.18). **11 of 11 pass:**

| Check | Result |
| --- | --- |
| Tools listed per login (the gate) | dev-user 8 (no `diff_versions`, `static_scan`), dev-admin 10 |
| A hidden tool called anyway | refused (insufficient scope) |
| No token; a login without DepScout's audience | HTTP 401; HTTP 401 |
| An assessment (idna 3.10) | job succeeded, `adopt_with_caution`, `static_scan` completed (worker + scanner) |
| Job visibility | dev-user's job: seen by dev-admin (their team admin), "no job with this ID" for dev-outsider |
| Rate limits | dev-outsider refused after 60 quick calls in a minute; dev-admin still allowed |
| The account page's token | names the user, carries the account roles |
| The consent page | links to the account page and to sign-out |
| Server copies | MCP requests spread evenly over both |
| Isolation | scanner: loopback only, no DNS, no internet, no secrets; worker: no GuardDog |

**Clients.** The MCP Inspector and Claude Desktop (through `mcp-remote`) were used throughout:
the gate, assessments citing their evidence links without the prompt (DS-45), signing out and
removing access (DS-51). The login every MCP client performs (discovery, self-registration with a
`localhost` callback, consent, code, offline refresh token, then 8 tools and a working call) was run
step by step against the stack, as Claude Code does it.

## 2. What Phase 2 built

| Issue | What |
| --- | --- |
| DS-33, DS-48, DS-49 | The design: arq jobs (JSON only), stateless HTTP, Keycloak as authorization server (ADR-0003) |
| DS-35, DS-34 | Streamable HTTP; the Compose stack (Caddy, Keycloak, Redis, server copies) and `depscout-setup` |
| DS-36 | OAuth login: DepScout as a resource server, client self-registration limited to `localhost` callbacks |
| DS-37 | Tools shown and allowed by scope: **the gate** |
| DS-38 | Jobs visible only to their owner and the admins of their teams (Keycloak groups) |
| DS-39, DS-40, DS-41 | Jobs as data; arq on Redis with separate workers; surviving crashes, restarts and Redis outages |
| DS-42 | Per-user rate limits and a cap on unfinished jobs, counted in Redis |
| DS-43 | GuardDog in a scanner container with no network; CPU, memory, process and disk limits (ADR-0004) |
| DS-44 | A release-file cache keyed by SHA-256, checked on every reuse |
| DS-45 | Evidence links asked for in `assess_package`'s description |
| DS-46 | The labelled set: platform packages, rebuilt documented attacks, known misses |
| DS-51 | The account page fixed, the consent page linked to it, unused app registrations cleaned up, the event log |
| DS-47 | The end-to-end check and this report |

## 3. The Phase 1 blockers

| Blocker (Phase 1 report §6) | Status |
| --- | --- |
| 1. Login and authorisation: OAuth, enforced scopes, job ownership | **Closed** (DS-36, DS-37, DS-38) |
| 2. A shared job runner on Redis | **Closed** (DS-39, DS-40, DS-41) |
| 3. Rate limits and quotas | **Closed** (DS-42): 60/min per quick tool, 10/min per job tool, 120/min polling, 600/hour, 5 unfinished jobs, per user |
| 4. Resource isolation | **Closed** (DS-43): GuardDog with no network and no secrets; limits on every DepScout container |
| 5. Caching release files | **Closed** (DS-44) |

## 4. The labelled set

25 cases (14 in Phase 1): 8 known-good controls (3 new, platform-specific), 6 synthetic cases
(including a control), 8 incident replays (litellm 2026, and three documented attacks rebuilt with
harmless stand-ins: aiocpa 2024, pyg-utils 2022, ctx 2022; no real malware stored or downloaded),
and 3 failure cases. **23 pass.** The suite runs with a release cache, as the worker does.

Two **known misses**, accepted; each states the right answer and runs as a strict expected failure,
so a fix would be noticed at once:

- **ctx 0.2.2 on day one** (`no_blocking_findings`, should be `avoid`): the takeover's code was
  ordinary Python, reading environment variables and sending them out, which no GuardDog rule
  matches. Caught as soon as an advisory exists. Accepted as a known flaw of static checks (DS-50,
  won't do); the Phase 5 sandbox may catch it.
- **`urlib3`** (`no_blocking_findings`, should be `adopt_with_caution`): short names get low
  typosquat confidence. A rule raising classic typos of popular names was tried and dropped: on all
  936,536 PyPI names, about half of the 54 names it raised were honest projects.

## 5. What didn't work at first, or surprised us

- **Keycloak composite roles leaked scopes** to roles that shouldn't have them: roles are flat
  (DS-34).
- **Keycloak's "Trusted Hosts" rejected the Inspector's registration**: replaced by a client policy
  allowing only `localhost` callbacks (DS-36).
- **MCP clients hold offline logins**, which survive a browser sign-out (up to 8 h idle, 24 h). Capped
  like normal sessions (DS-36); how sign-out and removing access really behave was measured with the
  event log (DS-51): an open app stays connected, a reloaded one starts a new login, and **Remove
  access** takes effect at the next renewal, within 5 minutes.
- **The account page was broken** ("Something went wrong"): Keycloak's own client had no scopes in
  our realm. Fixed by a configuration step that also covers existing stacks (DS-51).
- **App registrations pile up**: MCP clients register again whenever they lose their saved
  registration (8 Inspector registrations in a day), registrations never expire, and the realm
  allows 100. Unused ones are now deleted after 7 days (DS-51).
- **The consent page can't name the signed-in user**: Keycloak doesn't give it to the page. It links
  to the account page and to sign-out instead (a Java extension was decided against).
- **Real malicious-package datasets were ruled out** (CLAUDE.md: no real malware), so documented
  attacks were rebuilt harmlessly (DS-46).
- **Keycloak's theme is mounted from the working directory**: a replaced folder makes Keycloak fall
  back to its default theme until restarted (README; a built image is noted for DS-6).
- **One intermittent test failure** in a full run (DS-51), not reproduced in three later runs; its
  name wasn't captured. If it recurs in CI, it gets an issue.

## 6. Measurements

- **Downloads:** the release cache cut package-file downloads on the labelled set from 49 to 38
  (−22%), and from 4 to 0 on a repeated assessment, with no outcome changed (DS-44). Time saved is
  small for packages this size; GuardDog's scan dominates.
- **Rate limits** (defaults, per user): above; a refusal says how long to wait. No limits without a
  login (stdio).
- **Resource limits** (defaults): server copies 1 CPU / 512 MB, worker 2 CPU / 2 GB with 512 MB of
  `/tmp`, scanner 2 CPU / 1.5 GB, a 1 GB shared scan folder, a 2 GB release cache on disk.
- **Tests:** 628 pass, plus the 2 known misses; the end-to-end check, 11 of 11.

## 7. What Phase 3 and later carry forward

- **DS-3 (Phase 3, the web app and agent):** how the agent acts for a user (token exchange,
  DPoP, encrypted storage: a spike); email for logins (Mailpit in development); **sign-out** that
  ends the web app's login and the browser session; a **"Connected apps"** page using the user's own
  login, showing offline access and last use, with Disconnect; and **no user activity shown to
  DepScout admins**.
- **DS-6 (public deployment):** a rate limit on client registration; a DepScout Keycloak image with
  the theme, realm file and configuration built in; published, pinned images.
- **If PyPI and OSV answers are ever cached in Redis** (not done, DS-44): separate Redis users for
  the server and the worker first, so a compromised worker can't poison answers the server reads.
- **The two known misses** stay visible in the labelled set.
