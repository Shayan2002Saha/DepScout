#!/usr/bin/env bash
# The Phase 5 gate in a real browser (DS-96): Playwright with axe, in the pinned Playwright image
# (the browsers match @playwright/test's version). Only this folder is mounted; nothing is fetched
# by the tests themselves: the App API is faked. Run ./npm.sh ci first.
set -euo pipefail
IMAGE="mcr.microsoft.com/playwright:v1.63.0-noble"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec docker run --rm --ipc=host \
  --user "$(id -u):$(id -g)" --env HOME=/tmp --env CI="${CI:-}" \
  --volume "$here:/web" --workdir /web \
  "$IMAGE" npx playwright test "$@"
