# ADR-0008: Phase 5: the web app's design system, its accessibility gate, and the release

- Status: accepted
- Date: 2026-12-29
- Jira: DS-89, DS-96, DS-98, DS-99 (from the Phase 5 kickoff, DS-88)

## Context

Phase 5 turned the Phase 3 web app (plain CSS, DS-64) into something a first-time user can use
without docs, and made the project releasable. Four constraints shaped it: the web app is one more
client of the MCP tools, not the product's centre; its strict Content-Security-Policy allows nothing
from other sites (no outside fonts, scripts or trackers); no token or key may reach the browser
(the backend-for-frontend, ADR-0006); and the release has to work from a fresh clone without
building anything.

## Decision

- **Tailwind and a handful of shadcn/ui components, copied into the repository**
  (`apps/web/src/components/ui`). shadcn/ui is source code to own, not a dependency to update: seven
  small components on Radix primitives where keyboard and focus handling matter (select, tabs). One
  set of colour tokens serves a dark theme (the default) and a light one; the outcome colours mean
  the same everywhere.
- **Fonts and motion bundled, the CSP unchanged.** Inter, Space Grotesk and JetBrains Mono ship with
  the app (font files only, `font-src 'self'`); the landing page's motion is CSS and a small canvas
  script, off for reduced motion.
- **Accessibility measured in a real browser, in CI.** axe (WCAG 2.1 A and AA) runs with Playwright
  on every page, in both themes, at desktop and phone width, with the App API faked; the gate is no
  serious or critical violation. jsdom can't measure colour contrast, so the unit tests can't stand
  in for this. The two user journeys (landing page to a report; a team admin's search) run on a live
  stack with a real sign-in, outside CI, because they need the model and the internet.
- **Images on GHCR, Compose on the published images.** A `v*` tag runs the image checks, publishes
  the six images (`ghcr.io/shayan2002saha/depscout-<name>`, the version and `latest`), then creates
  the GitHub release; each job gets only the permissions it needs. Compose names those images at
  `DEPSCOUT_VERSION` and keeps its `build:` sections, so `--build` still builds from source and a
  failed pull falls back to building.

## Consequences

- The UI is ordinary application code: no component library to upgrade, and nothing loaded at run
  time from elsewhere.
- Every pull request now runs a browser job (about a minute) besides the unit tests; a page that
  loses contrast or keyboard access fails CI.
- The live journeys aren't in CI; they're a script to run before a release.
- GHCR packages start private; each must be set public once, by the repository's owner, after the
  first release. The images are amd64 only.
