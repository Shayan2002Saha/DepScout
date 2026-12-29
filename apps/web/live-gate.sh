#!/usr/bin/env bash
# Runs live-gate.mjs (the Phase 5 gate's journeys) against the local stack, in the pinned Playwright
# image. Reads the test accounts' passwords from deploy/compose/.env into the environment only;
# nothing is printed. Usage: ./live-gate.sh <folder for screenshots>
set -euo pipefail
IMAGE="mcr.microsoft.com/playwright:v1.63.0-noble"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
out="$(mkdir -p "${1:?a folder for the screenshots}" && cd "$1" && pwd)"
env_file="$here/../../deploy/compose/.env"
DEPSCOUT_DEV_USER_PASSWORD="$(grep -E '^DEPSCOUT_DEV_USER_PASSWORD=' "$env_file" | cut -d= -f2-)"
DEPSCOUT_DEV_ADMIN_PASSWORD="$(grep -E '^DEPSCOUT_DEV_ADMIN_PASSWORD=' "$env_file" | cut -d= -f2-)"
export DEPSCOUT_DEV_USER_PASSWORD DEPSCOUT_DEV_ADMIN_PASSWORD
exec docker run --rm --ipc=host --network host \
  --user "$(id -u):$(id -g)" --env HOME=/tmp \
  --env DEPSCOUT_DEV_USER_PASSWORD --env DEPSCOUT_DEV_ADMIN_PASSWORD --env DEPSCOUT_RUN_URL \
  --volume "$here:/web" --volume "$out:/shots" --workdir /web \
  "$IMAGE" node live-gate.mjs /shots
