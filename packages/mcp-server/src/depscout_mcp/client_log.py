"""Log which client connected and what it says it supports (to stderr, once per client).

This is how we learn, from real clients such as Claude Desktop, whether native MCP tasks would be
worth adding next to job polling (ADR-0001). A client describes itself in one of two ways:
- the handshake-era protocol: once, in the ``initialize`` request;
- the 2026-07-28 protocol: in ``server/discover`` and in each request's ``_meta``.
"""

import json
import logging
from typing import Any

from fastmcp.server.middleware import Middleware, MiddlewareContext
from pydantic import BaseModel

logger = logging.getLogger("depscout_mcp.clients")

META = "io.modelcontextprotocol/"
TASKS_EXTENSION = "io.modelcontextprotocol/tasks"
MAX_LOGGED_CHARS = 2000
MAX_REMEMBERED = 100


def describe_client(method: str, params: dict[str, Any]) -> dict[str, Any] | None:
    """What a request says about its client, or None if it says nothing."""
    if method == "initialize":
        return {
            "protocol_version": params.get("protocolVersion"),
            "client": params.get("clientInfo"),
            "capabilities": params.get("capabilities") or {},
        }
    meta = params.get("_meta")
    if not isinstance(meta, dict) or f"{META}clientCapabilities" not in meta:
        return None
    return {
        "protocol_version": meta.get(f"{META}protocolVersion"),
        "client": meta.get(f"{META}clientInfo"),
        "capabilities": meta.get(f"{META}clientCapabilities") or {},
    }


def supports_tasks(capabilities: dict[str, Any]) -> bool:
    """The tasks extension (SEP-2663), or the older built-in tasks capability (SEP-1686)."""
    extensions = capabilities.get("extensions")
    return "tasks" in capabilities or (
        isinstance(extensions, dict) and TASKS_EXTENSION in extensions
    )


class ClientCapabilitiesLog(Middleware):
    def __init__(self) -> None:
        self._seen: set[str] = set()

    async def on_message(self, context: MiddlewareContext[Any], call_next: Any) -> Any:
        try:
            self._note(context.method or "", context.message)
        except Exception:  # logging must never break a request
            logger.debug("could not read the client's capabilities", exc_info=True)
        return await call_next(context)

    def _note(self, method: str, message: Any) -> None:
        if not isinstance(message, BaseModel):
            return
        dump = message.model_dump(mode="json", by_alias=True, exclude_none=True)
        params = dump.get("params", dump)
        client = describe_client(method, params) if isinstance(params, dict) else None
        if client is None:
            return
        # The client chooses this text: json.dumps escapes newlines, and the length is capped.
        text = json.dumps(client, sort_keys=True)[:MAX_LOGGED_CHARS]
        if text in self._seen:
            return
        if len(self._seen) < MAX_REMEMBERED:
            self._seen.add(text)
        logger.info(
            "client connected: %s (MCP tasks: %s)",
            text,
            "supported" if supports_tasks(client["capabilities"]) else "not advertised",
        )
