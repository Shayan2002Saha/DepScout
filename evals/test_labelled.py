"""The labelled set as tests: one per case, and a results table at the end (see conftest.py)."""

from pathlib import Path

import pytest
from cases import CASES, RESULTS, Case, run_case

from depscout_core.analysis.guarddog import GuardDogScanner

pytestmark = [pytest.mark.anyio, pytest.mark.guarddog]


@pytest.mark.parametrize("case", CASES, ids=[case.name for case in CASES])
async def test_case(case: Case, real_guarddog: GuardDogScanner, tmp_path: Path) -> None:
    result = await run_case(case, real_guarddog, tmp_path)
    RESULTS.append(result)
    assert result.report.outcome.outcome is case.expected.outcome, result.report.outcome.rationale
    assert not result.missing, f"evidence missing: {result.missing}"
