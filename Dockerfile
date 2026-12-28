# DepScout images, built from one file with six targets (EXPLANATION §5.5, §5.11, §5.14, §6.6):
#
#   docker build --target server -t depscout-server:dev .     # the MCP server, no scanners
#   docker build --target worker -t depscout-worker:dev .     # the worker: the slow checks
#   docker build --target scanner -t depscout-scanner:dev .   # GuardDog, run with no network
#   docker build --target api -t depscout-api:dev .           # the web app's backend (Phase 3)
#   docker build --target agent -t depscout-agent:dev .       # the agent workers (Phase 3)
#   docker build --target web -t depscout-web:dev .           # the web app's pages (Phase 3)
#
# The server faces the network and never runs a slow check itself: it queues jobs on Redis. The
# worker runs them, with no MCP server, web server or FastMCP, and hands each GuardDog scan to the
# scanner through a shared folder. The scanner has GuardDog and nothing else: no Redis client and,
# in the Compose stack, no network at all. Each image carries only what its role uses. Base images are pinned by digest to builds at least two weeks
# old; dependencies are installed exactly as uv.lock says, with hashes. Both run as an
# unprivileged user.

ARG PYTHON_IMAGE=python:3.12.14-slim-trixie@sha256:f77ac9e44ae96ef2c90b8053ea08c31f8be030f824196b0ae4db6d462c84e51f

FROM ghcr.io/astral-sh/uv:0.12.21@sha256:a7aed3216253ee804de3e2d8afa5073baa1a177335345d43845cd4165e43b711 AS uv

# --- Build: the project files, shared by both builds below ----------------------------------
FROM ${PYTHON_IMAGE} AS sources
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
# Project files first: the dependency layers below are rebuilt only when one of these changes.
COPY pyproject.toml uv.lock ./
COPY packages/agent/pyproject.toml packages/agent/
COPY packages/core/pyproject.toml packages/core/
COPY packages/guards/pyproject.toml packages/guards/
COPY packages/llm-providers/pyproject.toml packages/llm-providers/
COPY packages/mcp-server/pyproject.toml packages/mcp-server/
COPY packages/queue/pyproject.toml packages/queue/
COPY packages/setup/pyproject.toml packages/setup/
COPY packages/store/pyproject.toml packages/store/
COPY apps/agent-worker/pyproject.toml apps/agent-worker/
COPY apps/api/pyproject.toml apps/api/
COPY apps/workers/pyproject.toml apps/workers/
COPY apps/scanner/pyproject.toml apps/scanner/

# --- Build: the server's environment ---------------------------------------------------------
FROM sources AS build-server
RUN uv sync --locked --no-dev --no-install-workspace --package depscout-mcp
COPY packages/core packages/core
COPY packages/queue packages/queue
COPY packages/mcp-server packages/mcp-server
RUN uv sync --locked --no-dev --no-editable --package depscout-mcp

# --- Build: the worker's environment (no FastMCP) --------------------------------------------
FROM sources AS build-worker
RUN uv sync --locked --no-dev --no-install-workspace --package depscout-worker
COPY packages/core packages/core
COPY packages/queue packages/queue
COPY apps/workers apps/workers
RUN uv sync --locked --no-dev --no-editable --package depscout-worker

# --- Build: the scanner's environment (core only: no Redis client, no MCP) -------------------
FROM sources AS build-scanner
RUN uv sync --locked --no-dev --no-install-workspace --package depscout-scanner
COPY packages/core packages/core
COPY apps/scanner apps/scanner
RUN uv sync --locked --no-dev --no-editable --package depscout-scanner

# --- Build: the App API's environment (no MCP server, no scanners) ----------------------------
FROM sources AS build-api
RUN uv sync --locked --no-dev --no-install-workspace --package depscout-api
COPY packages/core packages/core
COPY packages/queue packages/queue
COPY packages/store packages/store
COPY apps/api apps/api
RUN uv sync --locked --no-dev --no-editable --package depscout-api

# --- Build: the agent workers' environment (no MCP server, no FastAPI, no scanners) -----------
FROM sources AS build-agent
RUN uv sync --locked --no-dev --no-install-workspace --package depscout-agent-worker
COPY packages/core packages/core
COPY packages/queue packages/queue
COPY packages/store packages/store
COPY packages/guards packages/guards
COPY packages/llm-providers packages/llm-providers
COPY packages/agent packages/agent
COPY apps/agent-worker apps/agent-worker
RUN uv sync --locked --no-dev --no-editable --package depscout-agent-worker

# --- Build: the web app's pages (DS-64): Node only here, never in an image that runs ----------
FROM node:22.23.1-bookworm-slim@sha256:6c74791e557ce11fc957704f6d4fe134a7bc8d6f5ca4403205b2966bd488f6b3 AS build-web
WORKDIR /web
# Exactly what package-lock.json says, with its integrity hashes; no install scripts run.
COPY apps/web/package.json apps/web/package-lock.json apps/web/.npmrc ./
RUN npm ci --ignore-scripts
COPY apps/web/index.html apps/web/tsconfig.json apps/web/vite.config.ts ./
COPY apps/web/src src
RUN npm run build

# --- Build: the scanners, in their own locked environment ------------------------------------
FROM ${PYTHON_IMAGE} AS scanners
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/scanners
WORKDIR /src
COPY tools/scanners/pyproject.toml tools/scanners/uv.lock ./
RUN uv sync --locked --no-dev

# --- What both images start from -------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
RUN useradd --system --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin depscout
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# --- Server ----------------------------------------------------------------------------------
FROM runtime AS server
COPY --from=build-server /app/.venv /app/.venv
ENV DEPSCOUT_HTTP_HOST=0.0.0.0
USER depscout
EXPOSE 8000
CMD ["depscout-mcp", "--http"]

# --- App API ---------------------------------------------------------------------------------
# The web app's backend-for-frontend (DS-58): the Keycloak login, sessions, under /app.
FROM runtime AS api
COPY --from=build-api /app/.venv /app/.venv
USER depscout
EXPOSE 8000
CMD ["depscout-api"]

# --- Agent workers ---------------------------------------------------------------------------
# Assessment runs from the pipeline queue (DS-62): the model, DepScout's tools over MCP as the
# run's user, Postgres. Listens on no port.
FROM runtime AS agent
COPY --from=build-agent /app/.venv /app/.venv
USER depscout
CMD ["depscout-agent-worker"]

# --- Web app ---------------------------------------------------------------------------------
# The built pages, served by Caddy (the proxy's own image) as an unprivileged user (DS-64). No
# Node, no secrets, no state: the browser runs the app, which talks to the App API.
FROM caddy:2.11.4-alpine@sha256:6aeddd44c3078b0f9a35206472a11420648a79c184603ef95957d0a20044cb2b AS web
# Caddy's binary carries a capability for binding ports below 1024, which a container with every
# capability dropped (the stack's hardening) isn't allowed to run. This server listens on 8080
# and needs none, so the capability is removed.
RUN setcap -r /usr/bin/caddy
COPY apps/web/Caddyfile /etc/caddy/Caddyfile
COPY --from=build-web /web/dist /srv
ENV XDG_CONFIG_HOME=/tmp XDG_DATA_HOME=/tmp
USER 10001:10001
EXPOSE 8080

# --- Worker ----------------------------------------------------------------------------------
# No GuardDog: in the Compose stack, scans go to the scanner below (DEPSCOUT_SCAN_DIR).
FROM runtime AS worker
COPY --from=build-worker /app/.venv /app/.venv
# Where the release-file cache's volume is mounted (DS-44). A new volume takes this folder's
# owner, so DepScout's user can write to it while the rest of the filesystem stays read-only.
RUN mkdir -m 0700 /releases && chown depscout:depscout /releases
USER depscout
CMD ["depscout-worker"]

# --- Scanner ---------------------------------------------------------------------------------
FROM runtime AS scanner
COPY --from=build-scanner /app/.venv /app/.venv
COPY --from=scanners /opt/scanners /opt/scanners
ENV DEPSCOUT_GUARDDOG=/opt/scanners/bin/guarddog
USER depscout
CMD ["depscout-scanner"]
