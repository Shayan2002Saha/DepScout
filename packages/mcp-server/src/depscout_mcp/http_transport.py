"""Serve DepScout over Streamable HTTP (remote mode).

The server runs **stateless** (ADR-0003): no session is kept between requests, so any server copy
behind the proxy can answer any request. DepScout loses nothing by it: it sends no requests or
push notifications to clients, and slow work is polled as jobs.

Settings come from the environment, so a container needs no command-line changes:
- ``DEPSCOUT_HTTP_HOST``: address to listen on (default ``127.0.0.1``; ``0.0.0.0`` in a container)
- ``DEPSCOUT_HTTP_PORT``: port (default 8000)
- ``DEPSCOUT_HTTP_ALLOWED_HOSTS``: comma-separated host names clients may use besides localhost,
  such as the public name the proxy serves. Requests naming any other host are refused (421),
  which blocks DNS-rebinding attacks from web pages.
"""

import logging
import os
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import anyio
from fastmcp import FastMCP

logger = logging.getLogger("depscout_mcp")

MCP_PATH = "/mcp"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


@dataclass(frozen=True)
class HttpSettings:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    allowed_hosts: tuple[str, ...] = ()

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "HttpSettings":
        port_text = env.get("DEPSCOUT_HTTP_PORT", "").strip()
        try:
            port = int(port_text) if port_text else DEFAULT_PORT
        except ValueError:
            raise ValueError(f"DEPSCOUT_HTTP_PORT must be a number, not {port_text!r}") from None
        if not 0 < port < 65536:
            raise ValueError(f"DEPSCOUT_HTTP_PORT must be between 1 and 65535, not {port}")
        allowed = env.get("DEPSCOUT_HTTP_ALLOWED_HOSTS", "")
        return cls(
            host=env.get("DEPSCOUT_HTTP_HOST", "").strip() or DEFAULT_HOST,
            port=port,
            allowed_hosts=tuple(name.strip() for name in allowed.split(",") if name.strip()),
        )


def http_options(settings: HttpSettings) -> dict[str, Any]:
    return {
        "transport": "http",
        "host": settings.host,
        "port": settings.port,
        "path": MCP_PATH,
        "stateless_http": True,
        # Strict: check the Host and Origin headers on every request, not only on localhost.
        "host_origin_protection": True,
        "allowed_hosts": list(settings.allowed_hosts),
    }


async def serve_http(
    server: FastMCP[Any], settings: HttpSettings, sockets: list[socket.socket] | None = None
) -> None:
    """Serve until stopped. Tests pass an already-bound socket on a free port."""
    logger.info(
        "serving Streamable HTTP (stateless) on %s:%d%s", settings.host, settings.port, MCP_PATH
    )
    await server.run_http_async(
        show_banner=False,
        sockets=sockets,
        # No logging config of uvicorn's own: its loggers (including the access log, which it
        # would print to stdout) go through ours, to stderr.
        uvicorn_config={"log_config": None},
        **http_options(settings),
    )


def run_http(server: FastMCP[Any], settings: HttpSettings) -> None:
    anyio.run(serve_http, server, settings)
