"""Rate-limit counters in Redis, shared by every server copy (DS-42).

One transaction per call: ``INCR`` each window's counter, and set it to expire just after its
window ends. No Lua scripts, so DepScout's Redis user needs no permission to run code inside
Redis. If Redis can't be reached, the call is allowed (and logged): rate limiting must not take
down the quick tools, which keep working during a Redis outage (DS-41).
"""

import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from arq.connections import ArqRedis
from redis.exceptions import RedisError

from depscout_core.jobs import JobsError
from depscout_core.ratelimit import Check, Refusal, refusal
from depscout_queue.keys import LIMITS_PREFIX

logger = logging.getLogger("depscout_queue.ratelimit")


@dataclass
class RedisCounter:
    connection: Callable[[], Awaitable[ArqRedis]]
    clock: Callable[[], float] = time.time

    async def hit(self, checks: Sequence[Check]) -> Refusal | None:
        now = self.clock()
        try:
            pool = await self.connection()
            async with pool.pipeline(transaction=True) as transaction:
                for name, limit in checks:
                    key = f"{LIMITS_PREFIX}{name}:{limit.seconds}:{limit.window(now)}"
                    transaction.incr(key)
                    transaction.expire(key, limit.seconds + 1)
                results = await transaction.execute()
        except (JobsError, RedisError, OSError) as error:
            logger.warning("rate limits not counted: Redis unavailable (%s)", type(error).__name__)
            return None
        return refusal(checks, [int(count) for count in results[0::2]], now)
