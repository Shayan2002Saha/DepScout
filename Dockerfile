# DepScout images, built from one file with two targets (EXPLANATION §5.5):
#
#   docker build --target server -t depscout-server:dev .   # the MCP server, no scanners
#   docker build --target worker -t depscout-worker:dev .   # the same code plus GuardDog
#
# The server faces the network and never runs GuardDog in remote mode, so it carries less
# software. Base images are pinned by digest to builds at least two weeks old; dependencies are
# installed exactly as uv.lock says, with hashes. Both run as an unprivileged user.

ARG PYTHON_IMAGE=python:3.12.14-slim-trixie@sha256:f77ac9e44ae96ef2c90b8053ea08c31f8be030f824196b0ae4db6d462c84e51f

FROM ghcr.io/astral-sh/uv:0.12.21@sha256:a7aed3216253ee804de3e2d8afa5073baa1a177335345d43845cd4165e43b711 AS uv

# --- Build: install DepScout into /app/.venv --------------------------------------------------
FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src

# Dependencies first, in their own layer: it is rebuilt only when a lock or project file changes.
COPY pyproject.toml uv.lock ./
COPY packages/core/pyproject.toml packages/core/
COPY packages/mcp-server/pyproject.toml packages/mcp-server/
COPY packages/setup/pyproject.toml packages/setup/
RUN uv sync --locked --no-dev --no-install-workspace --package depscout-mcp

# Then DepScout itself, installed as a regular (non-editable) package.
COPY packages/core packages/core
COPY packages/mcp-server packages/mcp-server
RUN uv sync --locked --no-dev --no-editable --package depscout-mcp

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

# --- Server ----------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS server
RUN useradd --system --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin depscout
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEPSCOUT_HTTP_HOST=0.0.0.0
USER depscout
EXPOSE 8000
CMD ["depscout-mcp", "--http"]

# --- Worker ----------------------------------------------------------------------------------
FROM server AS worker
COPY --from=scanners /opt/scanners /opt/scanners
ENV DEPSCOUT_GUARDDOG=/opt/scanners/bin/guarddog
# The depscout-worker program arrives in DS-40, which sets the command. Until then the image
# only shows that the scanner is installed and runs.
CMD ["/opt/scanners/bin/guarddog", "--version"]
