"""Rate limits per user (DS-42): one user flooding the server is limited, not everyone.

Over HTTP with a login, each tool call counts against two limits for the person calling (their
token's subject, so every app they use shares one budget): one for that tool, and one for all
tools together. Over the limit, the call gets a tool error naming the limit and how long to wait.
Without a login (stdio, ``DEPSCOUT_AUTH=off``) there is one local user and nothing is limited.

The numbers, per user, from the environment (defaults in brackets):
- ``DEPSCOUT_LIMIT_QUICK_PER_MINUTE``: each quick lookup tool (60)
- ``DEPSCOUT_LIMIT_JOBS_PER_MINUTE``: each tool that starts a job (10)
- ``DEPSCOUT_LIMIT_POLLS_PER_MINUTE``: each job-polling tool (120; clients poll every few seconds)
- ``DEPSCOUT_LIMIT_PER_HOUR``: all tools together (600)
- ``DEPSCOUT_LIMIT_ACTIVE_JOBS``: unfinished jobs at once (5; enforced by the job runner)
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware, MiddlewareContext

from depscout_core.ratelimit import Check, Limit, Refusal, user_key
from depscout_mcp.auth import current_caller

JOB_TOOLS = frozenset({"assess_package", "diff_versions", "static_scan"})
POLL_TOOLS = frozenset({"get_job_status", "get_job_result"})

_SETTINGS = {
    "quick_per_minute": ("DEPSCOUT_LIMIT_QUICK_PER_MINUTE", 60),
    "jobs_per_minute": ("DEPSCOUT_LIMIT_JOBS_PER_MINUTE", 10),
    "polls_per_minute": ("DEPSCOUT_LIMIT_POLLS_PER_MINUTE", 120),
    "per_hour": ("DEPSCOUT_LIMIT_PER_HOUR", 600),
    "active_jobs": ("DEPSCOUT_LIMIT_ACTIVE_JOBS", 5),
}


@dataclass(frozen=True)
class LimitSettings:
    quick_per_minute: int = 60
    jobs_per_minute: int = 10
    polls_per_minute: int = 120
    per_hour: int = 600
    active_jobs: int = 5

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "LimitSettings":
        values: dict[str, int] = {}
        for field_name, (variable, default) in _SETTINGS.items():
            text = env.get(variable, "").strip()
            try:
                value = int(text) if text else default
            except ValueError:
                raise ValueError(f"{variable} must be a whole number, not {text!r}") from None
            if value < 1:
                raise ValueError(f"{variable} must be at least 1")
            values[field_name] = value
        return cls(**values)

    def checks(self, subject: str, tool: str) -> list[Check]:
        if tool in JOB_TOOLS:
            per_minute = self.jobs_per_minute
        elif tool in POLL_TOOLS:
            per_minute = self.polls_per_minute
        else:
            per_minute = self.quick_per_minute
        user = user_key(subject)
        return [
            (f"{user}:tool:{tool}", Limit(per_minute, 60)),
            (f"{user}:all", Limit(self.per_hour, 3600)),
        ]


def refusal_message(refusal: Refusal, tool: str) -> str:
    what = "all tools" if refusal.name.endswith(":all") else tool
    seconds = refusal.retry_after
    unit = "second" if seconds == 1 else "seconds"
    return (
        f"rate limit reached for {what}: {refusal.limit.describe()} per user; "
        f"try again in {seconds} {unit} (retry_after={seconds})"
    )


class RateLimits(Middleware):
    """Counts each tool call against the caller's limits; refuses calls over a limit."""

    def __init__(self, settings: LimitSettings) -> None:
        self.settings = settings

    async def on_call_tool(self, context: MiddlewareContext[Any], call_next: Any) -> Any:
        caller = current_caller()
        if caller is None or context.fastmcp_context is None:
            return await call_next(context)  # no login: one local user, nothing to limit
        tool = str(context.message.name)
        limiter = context.fastmcp_context.lifespan_context["services"].limiter
        refusal = await limiter.hit(self.settings.checks(caller.subject, tool))
        if refusal is not None:
            raise ToolError(refusal_message(refusal, tool))
        return await call_next(context)
