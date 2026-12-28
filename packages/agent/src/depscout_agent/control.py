"""How the graph's owner steps in during a run (DS-62).

The graph calls its ``RunControl``:

- **before each node** (``before``): to stop a run that was cancelled or stopped elsewhere
  (raise ``RunStopped``: nothing more is written), or to end it early with a reason, a budget
  run out or authorization ended (return the reason: the run ends on the rules' outcome and
  reasons, with the evidence so far). The agent worker also writes the run's state here.
- **for the injection guard** (``known_decision``, ``record_decision``, DS-80): each guard
  decision is kept with the run, and a resumed run finds the decisions it already made instead of
  asking the judge again.
- **around each tool step** (``run_step``): the worker records the step and its result as they
  happen, and on a resumed run reuses a step already done instead of calling the tool again
  (DS-63). ``call`` takes two optional keyword arguments, passed on to ``ToolRunner.call``:
  ``job_id`` (poll this tool job instead of calling the tool) and ``on_job`` (told a slow tool's
  job ID as soon as it exists).

``FreeRun`` does nothing but keep guard decisions in memory: the command-line tool and the
graph's own tests use it.
"""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from depscout_agent.tools import ToolResult
from depscout_guards.policy import GuardDecision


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

    async def known_decision(
        self, guard: str, content_hash: str, policy_version: str
    ) -> GuardDecision | None:
        """A guard decision this run already made for the same question and policy."""
        ...

    async def record_decision(
        self, step: int, decision: GuardDecision, *, target: str, content_hash: str
    ) -> None:
        """Keep a guard decision with the run (``step``: the tool step it judged)."""
        ...


class FreeRun:
    def __init__(self) -> None:
        self.decisions: dict[tuple[str, str, str], GuardDecision] = {}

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

    async def known_decision(
        self, guard: str, content_hash: str, policy_version: str
    ) -> GuardDecision | None:
        return self.decisions.get((guard, content_hash, policy_version))

    async def record_decision(
        self, step: int, decision: GuardDecision, *, target: str, content_hash: str
    ) -> None:
        key = (decision.guard, content_hash, decision.policy_version)
        self.decisions.setdefault(key, decision)
