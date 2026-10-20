import os
from pathlib import Path

import pytest

from depscout_core.analysis.guarddog import GuardDogScanner

# Where `uv sync --project tools/scanners` puts GuardDog in a checkout of this repository.
REPO_GUARDDOG = Path(__file__).resolve().parents[3] / "tools/scanners/.venv/bin/guarddog"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def real_guarddog() -> GuardDogScanner:
    """The real GuardDog scanner, for tests marked ``guarddog``.

    Skipped when it isn't installed, except where DEPSCOUT_REQUIRE_GUARDDOG=1 (as in CI),
    where a missing scanner fails the test instead of silently skipping it.
    """
    scanner = GuardDogScanner.locate()
    if scanner is None and REPO_GUARDDOG.is_file():
        scanner = GuardDogScanner(executable=REPO_GUARDDOG)
    if scanner is None:
        message = "GuardDog not installed: run `uv sync --project tools/scanners`"
        if os.environ.get("DEPSCOUT_REQUIRE_GUARDDOG") == "1":
            pytest.fail(message)
        pytest.skip(message)
    return scanner
