from typing import Any

import pytest
from cases import RESULTS, table
from core_testing import require_real_guarddog

from depscout_core.analysis.guarddog import GuardDogScanner


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def real_guarddog() -> GuardDogScanner:
    return require_real_guarddog()


def pytest_terminal_summary(terminalreporter: Any) -> None:
    """Print the labelled set's results table after the test run."""
    if RESULTS:
        terminalreporter.write_sep("=", "labelled set")
        terminalreporter.write_line(table(RESULTS))
