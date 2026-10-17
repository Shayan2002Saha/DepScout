"""Helpers that turn failures into ``CheckResult`` values, shared by every check."""

from pydantic import BaseModel

from depscout_core.http import FetchError
from depscout_core.models import CheckResult, CheckStatus


def failed_check[T: BaseModel](check: str, error: FetchError) -> CheckResult[T]:
    """A check that could not get its data. Never mistaken for "nothing found"."""
    return CheckResult(check=check, status=CheckStatus.FAILED, reason=error.reason)


def unexpected_format_check[T: BaseModel](check: str, source: str) -> CheckResult[T]:
    """A check whose upstream answered, but not in the shape we expect."""
    return CheckResult(
        check=check,
        status=CheckStatus.FAILED,
        reason=f"{source} returned data in an unexpected format",
    )
