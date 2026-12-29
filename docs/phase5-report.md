# Phase 5 report: the UI, and the release

- Date: 2026-12-29
- Jira: epic DS-69 (the UI) and DS-6 (Release v1.0.0); issues DS-88 to DS-103, DS-97 to DS-101 for
  the release (pull requests #74 to #89)
- Question: **can a first-time user go from the landing page to a report without reading docs, can
  a team admin find a member's run, and does every page work for everyone?**

## Decision: release v1.0.0

The gate holds. In a real browser, axe finds no serious or critical accessibility violation on any
page, in either theme, at desktop or phone width; the pages work by keyboard. On the running stack,
with a real Keycloak sign-in, a first-time user went from the landing page to a report in 19
seconds (a "Try one" example), and a team admin found that run by searching for the member and the
package. The browser checks run in CI on every pull request. With the history scanned for secrets
(clean) and the release workflow in place, the project is ready for v1.0.0.

## 1. The gate

**In CI** (`apps/web/e2e`, job "Web app in a browser", about a minute): axe (WCAG 2.1 A and AA) on
the landing page, Ask, Runs, the run page, model settings and Connect, each in both themes at 1280
and 390 pixels wide, with the App API faked: 24 page checks, no serious or critical violation,
nothing wider than a phone's screen. Plus keyboard checks: Sign in reached by Tab with a visible
focus, asking about a package with no mouse, a team admin's member search. 27/27.

**On the running stack** (`apps/web/live-gate.sh`, not in CI: it needs the stack, the model and the
internet):

| Journey | Result |
| --- | --- |
| dev-user: landing page → Sign in → a "Try one" example → Assess → the report | the report in 19 s (requests, latest: no blocking findings) |
| dev-admin: Runs → Team → member "dev-user", package "requests" → open the run | found, and the same report |

## 2. What Phase 5 built

- **The design system** (DS-89): Tailwind and a handful of shadcn/ui components copied into the
  repository; one set of colour tokens for a dark theme (the default) and a light one; the outcome
  colours mean the same everywhere.
- **The landing page** (DS-90): what DepScout is and how it works, with a sample run playing out;
  motion in CSS and a small canvas script, off for reduced motion; fonts bundled, so the
  Content-Security-Policy stayed strict.
- **Ask** (DS-91): the App API's own rules checked next to each field before anything is sent;
  refusals that say why and what to do (a countdown for the rate limit).
- **The run page** (DS-92): a timeline in plain words; the outcome, the rules' minimum, each claim
  with its evidence and its check; only what the guardrails stopped; why a run ended, in plain
  words. The run detail gained the model used (provider and name only).
- **Runs with search** (DS-93): each run records its submitter's username (migration 0007); the
  runs list takes filters that only narrow the existing access rule, with paging; the page keeps the
  search in its address.
- **Model settings** (DS-94) and **Connect your client** (DS-95): the admins' page on the new design,
  with removal that asks first; the MCP setup for Claude Code and Claude Desktop, for this instance.
- **The gate** (DS-96), above.
- **The release** (DS-97 to DS-101): the git history scanned for secrets (clean); a workflow that
  publishes the six images to GHCR and the GitHub release on a version tag; Compose on the published
  images; a narrated demo video recorded with Playwright; the MIT licence; this README and these
  docs.

## 3. What didn't work at first, or surprised us

- **The guardrails panel was too technical.** The first version listed every judged text with its
  score, threshold and field path. The user's feedback cut it to two counts and only what the
  guardrails stopped; a flagged claim is shown, withheld package text is named but never shown.
- **The agent's own reasons leaked to the page** ("invalid report: submit_report: claims/2/
  source_url: …"). The page now says what happened in plain words; the full reason stays in the
  run's record.
- **A release that doesn't exist still ran the whole agent** (DS-102). pillow 10.3.1: the rules said
  "nothing to assess", but the agent planned six more tool calls and wrote two refused reports. Such
  a run now ends after the rules, in seconds; and it counts as finished, not "needs review"
  (DS-103, found while recording the demo: litellm 1.82.8 showed "needs review" next to Avoid).
- **The claim guard numbers claims from 1; the page assumed 0,** so a report's first claim lost its
  verdict. The live journey caught it; the faked API in the tests had used the same wrong numbering.
- **The running stack lagged behind the code.** Filters "didn't work" and outcomes read "no report"
  until the App API container was rebuilt with migration 0007.
- **Signing in through the Vite dev server fails by design:** the one-time sign-in cookie belongs to
  the dev server's address, and Keycloak returns to the stack's. Sign in at the stack first.

## 4. Measurements

| What | Result |
| --- | --- |
| Browser checks (CI) | 27/27, about a minute |
| Web unit tests | 35 |
| Python tests | 1,311 passed (with Postgres and Redis) |
| Live journey: landing page to a report | 19 s |
| Secret scan of the history | 21 findings, all false positives |
| Demo video | 2 min 3 s, 7 MB (three assessments: adopt with caution, avoid, no blocking findings) |

## 5. What's carried forward

Not planned, recorded for whoever continues:

- From Phase 4: the live guard-off/on comparison, the claim guard's live false-rejection rate, more
  models and real packages for a policy v3.
- Package text over 40 texts in one result is withheld unjudged (safe, but it hides evidence from
  the model on packages with many advisories); a smarter cap would judge the most relevant first.
- A run without a recorded username (from before DS-93) shows "not recorded" in team searches.
- The images are amd64 only.
- Dropped with Phase 6: the sandbox, `resolve_tree`, Helm/KEDA, load tests, DPoP.
