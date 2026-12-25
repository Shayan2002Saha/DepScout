#!/usr/bin/env bash
# Run npm for the web app in the same pinned Node image the Docker build and CI use (DS-64), so
# nobody needs Node installed: ./npm.sh ci, ./npm.sh test, ./npm.sh run build, ./npm.sh run check.
# Only this folder is mounted; the container is removed when the command ends.
set -euo pipefail
NODE_IMAGE="node:22.23.1-bookworm-slim@sha256:6c74791e557ce11fc957704f6d4fe134a7bc8d6f5ca4403205b2966bd488f6b3"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tty=()
if [ -t 1 ]; then tty=(-t); fi
exec docker run --rm "${tty[@]}" \
  --user "$(id -u):$(id -g)" \
  --env HOME=/tmp --env npm_config_cache=/tmp/.npm --env CI="${CI:-}" \
  --volume "$here:/web" --workdir /web \
  "$NODE_IMAGE" npm "$@"
