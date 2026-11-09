"""Per-user call counting in fixed windows (DS-42)."""

import pytest

from depscout_core.ratelimit import Limit, MemoryCounter, Refusal, user_key

pytestmark = pytest.mark.anyio

PER_MINUTE = Limit(3, 60)
PER_HOUR = Limit(5, 3600)


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_a_limit_describes_itself_and_its_windows() -> None:
    assert PER_MINUTE.describe() == "3 per minute"
    assert PER_HOUR.describe() == "5 per hour"
    assert Limit(2, 90).describe() == "2 per 90 seconds"
    assert PER_MINUTE.window(119.9) == 1 and PER_MINUTE.window(120.0) == 2
    assert PER_MINUTE.wait(100.0) == 20  # until the minute ends at 120 s
    assert PER_MINUTE.wait(119.9) == 1  # never zero
    with pytest.raises(ValueError):
        Limit(0, 60)


def test_user_keys_are_short_fixed_and_distinct() -> None:
    assert user_key("alice") == user_key("alice")
    assert user_key("alice") != user_key("bob")
    assert len(user_key("x" * 500)) == 24
    assert ":" not in user_key("a:b")  # can't be confused with the separators in counter names


async def test_calls_over_a_limit_are_refused_until_its_window_ends() -> None:
    clock = Clock(1000.0)  # 40 s into a minute (960..1020)
    counter = MemoryCounter(clock)
    checks = [("alice:tool", PER_MINUTE)]
    for _ in range(3):
        assert await counter.hit(checks) is None
    assert await counter.hit(checks) == Refusal(PER_MINUTE, "alice:tool", 20)
    clock.now = 1019.5
    assert await counter.hit(checks) is not None  # refused calls count too
    clock.now = 1020.0  # a new minute
    assert await counter.hit(checks) is None


async def test_each_counter_name_is_separate() -> None:
    counter = MemoryCounter(Clock(0.0))
    for _ in range(3):
        await counter.hit([("alice:tool", PER_MINUTE)])
    assert await counter.hit([("alice:tool", PER_MINUTE)]) is not None
    assert await counter.hit([("bob:tool", PER_MINUTE)]) is None


async def test_the_longest_wait_is_given_when_several_limits_are_over() -> None:
    clock = Clock(30.0)
    counter = MemoryCounter(clock)
    checks = [("a:tool", Limit(100, 60)), ("a:all", PER_HOUR)]
    for _ in range(5):
        assert await counter.hit(checks) is None
    refusal = await counter.hit(checks)
    assert refusal == Refusal(PER_HOUR, "a:all", 3570)  # the hourly limit, not the minute one
    clock.now = 90.0  # a new minute, but the same hour
    assert await counter.hit(checks) == Refusal(PER_HOUR, "a:all", 3510)


async def test_ended_windows_are_forgotten() -> None:
    clock = Clock(0.0)
    counter = MemoryCounter(clock)
    for subject in ("a", "b", "c"):
        await counter.hit([(subject, PER_MINUTE)])
    clock.now = 60.0
    await counter.hit([("d", PER_MINUTE)])
    assert len(counter._counts) == 1
