import pytest
from core_testing import require_real_guarddog

from depscout_core.analysis.guarddog import GuardDogScanner


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def real_guarddog() -> GuardDogScanner:
    """The real GuardDog scanner, for tests marked ``guarddog`` (see ``require_real_guarddog``)."""
    return require_real_guarddog()
