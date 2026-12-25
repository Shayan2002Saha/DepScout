"""One log line per tool call (DS-65): the tool, a hash of its arguments, and who called.

It's the server's own record of which calls reached a tool, so the Phase 3 gate can count them
against an assessment run's steps: the argument hash is the same one the agent workers store in
each step's key (``depscout_core.models.arguments_hash``). Never the arguments themselves (they
can name what someone is evaluating) and never a token; the caller is a fingerprint of the
token's subject. Polling calls (``get_job_status``, ``get_job_result``) are logged too.
"""

import hashlib
import logging
from typing import Any

from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware, MiddlewareContext

from depscout_core.models import arguments_hash

logger = logging.getLogger("depscout_mcp.calls")


def caller_fingerprint() -> str:
    """A short SHA-256 of the token's subject, or "local" without a login."""
    token = get_access_token()
    subject = token.claims.get("sub") if token is not None else None
    if not isinstance(subject, str) or not subject:
        return "local"
    return hashlib.sha256(subject.encode()).hexdigest()[:16]


class ToolCallLog(Middleware):
    async def on_call_tool(self, context: MiddlewareContext[Any], call_next: Any) -> Any:
        try:
            arguments = context.message.arguments or {}
            logger.info(
                "tool call %s args=%s caller=%s",
                context.message.name,
                arguments_hash(arguments),
                caller_fingerprint(),
            )
        except Exception:  # logging must never break a call
            logger.debug("could not log a tool call", exc_info=True)
        return await call_next(context)
