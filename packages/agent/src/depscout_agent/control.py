"""How the graph's owner steps in during a run (DS-62).

The graph calls its ``RunControl``:

- **before each node** (``before``): to stop a run that was cancelled or stopped elsewhere
  (raise ``RunStopped``: nothing more is written), or to end it early with a reason, a budget
  run out or authorization ended (return the reason: the run ends on the rules' outcome and
  reasons, with the evidence so far). The agent worker also writes the run's state here.
- **around each tool step** (``run_step``): the worker records the step and its result as they
  happen, and on a resumed run reuses a step already done instead of calling the tool again
  (DS-63). ``call`` takes two optional keyword arguments, passed on to ``ToolRunner.call``:
  ``job_id`` (poll this tool job instead of calling the tool) and ``on_job`` (told a slow tool's
  job ID as soon as it exists).

``FreeRun`` does nothing: the command-line tool and the graph's own tests use it.
"""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from depscout_agent.tools import ToolResult


class RunStopped(Exception):
    """The run was cancelled or stopped elsewhere: stop now, and write nothing more."""


class RunControl(Protocol):
    async def before(self, node: str, state: Mapping[str, Any]) -> str | None:
        """None to go on; a reason to end the run early; or raise ``RunStopped``."""
        ...

    async def run_step(
        self,
        number: int,
        node: str,
        tool: str,
        arguments: dict[str, Any],
        call: Callable[..., Awaitable[ToolResult]],
    ) -> ToolResult:
        """Run one tool step (``call``), recording it."""
        ...


class FreeRun:
    async def before(self, node: str, state: Mapping[str, Any]) -> str | None:
        return None

    async def run_step(
        self,
        number: int,
        node: str,
        tool: str,
        arguments: dict[str, Any],
        call: Callable[..., Awaitable[ToolResult]],
    ) -> ToolResult:
        return await call()
