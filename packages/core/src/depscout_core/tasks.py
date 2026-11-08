"""The slow checks that run as jobs, by name: what each name's request looks like, and what runs it.

A job is submitted as data (a task name and its request as JSON), never as a Python function, so
the runner can be in another process: a worker reads the name, validates the request with the
model below, and calls the function with its own ``Checkers``. The names are the tool names, and
appear to clients as a job's ``kind``.
"""

from typing import Any

from pydantic import BaseModel

from depscout_core.analysis.static_scan import ScanRequest, static_scan
from depscout_core.assessment.assess import AssessRequest, Checkers, assess_package
from depscout_core.jobs import Task
from depscout_core.registry.diff import DiffRequest, diff_versions


async def _diff_versions(checkers: Checkers, request: Any) -> BaseModel:
    return await diff_versions(checkers.pypi, request)


async def _static_scan(checkers: Checkers, request: Any) -> BaseModel:
    return await static_scan(checkers.pypi, checkers.scanner, request)


async def _assess_package(checkers: Checkers, request: Any) -> BaseModel:
    return await assess_package(checkers, request)


TASKS: dict[str, Task[Checkers]] = {
    "diff_versions": Task(DiffRequest, _diff_versions),
    "static_scan": Task(ScanRequest, _static_scan),
    "assess_package": Task(AssessRequest, _assess_package),
}
