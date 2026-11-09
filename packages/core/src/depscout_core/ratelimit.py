"""Counting calls per user in fixed windows, to limit how fast one user can call (DS-42).

A limit allows ``count`` calls per ``seconds``. Each window (this minute, this hour) has its own
counter, which starts at zero when the window starts. A call adds one to the counter of every
limit it falls under, and is refused if any of them is now over its count; the caller is told
how long to wait, until the end of that window. Every call counts, refused ones included, so
counting stays one atomic step; a client that keeps retrying before it was told to only prolongs
its own wait.

Fixed windows are simple, and can let through up to twice a limit across the boundary between
two windows (the end of one minute and the start of the next). For keeping one user from
flooding the others, that is enough.

``Counter`` is the interface: ``MemoryCounter`` counts in this process (one server, no Redis);
``depscout_queue.ratelimit.RedisCounter`` counts in Redis, shared by every server copy.
"""

import asyncio
import hashlib
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class Limit:
    count: int
    seconds: int

    def __post_init__(self) -> None:
        if self.count < 1 or self.seconds < 1:
            raise ValueError("a limit needs a positive count and window")

    def describe(self) -> str:
        unit = {60: "minute", 3600: "hour", 86400: "day"}.get(self.seconds)
        return f"{self.count} per {unit}" if unit else f"{self.count} per {self.seconds} seconds"

    def window(self, now: float) -> int:
        return int(now // self.seconds)

    def wait(self, now: float) -> int:
        """Whole seconds until the current window ends (at least one)."""
        return max(1, math.ceil((self.window(now) + 1) * self.seconds - now))


def user_key(subject: str) -> str:
    """A short, fixed-format stand-in for a user's subject, for use in counter names."""
    return hashlib.sha256(subject.encode()).hexdigest()[:24]


Check = tuple[str, Limit]  # a counter's name (who and what), and the limit it counts against


@dataclass(frozen=True)
class Refusal:
    limit: Limit
    name: str
    retry_after: int


class Counter(Protocol):
    async def hit(self, checks: Sequence[Check]) -> Refusal | None:
        """Count one call against every check; the longest wait if any is over its limit."""
        ...


def refusal(checks: Sequence[Check], counts: Sequence[int], now: float) -> Refusal | None:
    over = [
        Refusal(limit, name, limit.wait(now))
        for (name, limit), count in zip(checks, counts, strict=True)
        if count > limit.count
    ]
    return max(over, key=lambda r: r.retry_after) if over else None


@dataclass
class MemoryCounter:
    """Counts in this process's memory; for a single server without Redis."""

    clock: Callable[[], float] = time.time
    _counts: dict[tuple[str, int, int], int] = field(default_factory=dict)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def hit(self, checks: Sequence[Check]) -> Refusal | None:
        async with self._lock:
            now = self.clock()
            counts = []
            for name, limit in checks:
                key = (name, limit.seconds, limit.window(now))
                self._counts[key] = self._counts.get(key, 0) + 1
                counts.append(self._counts[key])
            # Forget windows that have ended, so memory doesn't grow.
            for key in [k for k in self._counts if k[2] < int(now // k[1])]:
                del self._counts[key]
            return refusal(checks, counts, now)
