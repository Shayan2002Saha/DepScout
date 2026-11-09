"""JSON in and out of Redis, never pickle (ADR-0003).

arq stores everything with pickle unless told otherwise, and unpickling data from Redis can run
code: anyone able to write to Redis (or a compromised worker) could then run code in the server.
DepScout gives arq these two functions instead, on both the server's side and the worker's.

``loads`` refuses anything that isn't JSON, so a pickled payload planted in Redis is rejected, not
unpickled. ``dumps`` turns an exception (a timeout, a worker shutdown, too many tries, all of which
arq stores as the job's result) into DepScout's own masked ``{kind, message}``: an exception
object can't be written as JSON, and its message could quote package-controlled text.
"""

import asyncio
import json
from typing import Any

from arq.worker import JobExecutionFailed

# arq stores a failed job's exception as its result; this key marks DepScout's stand-in for it.
ERROR_KEY = "__depscout_error__"
# What arq records when a worker skips a job that waited past its queue limit.
EXPIRED = "no worker picked this job up in time"


def error_from_exception(error: BaseException) -> dict[str, str]:
    """A masked description of an exception, safe to show to users (no exception message)."""
    if isinstance(error, TimeoutError):
        return {"kind": "timeout", "message": "did not finish within its time limit"}
    if isinstance(error, asyncio.CancelledError):
        return {"kind": "shutdown", "message": "cancelled"}
    if isinstance(error, JobExecutionFailed):  # arq's own failures, by their fixed texts
        if "expired" in str(error):  # "job expired": it waited past its queue limit
            return {"kind": "timeout", "message": EXPIRED}
        return {"kind": "error", "message": "gave up after too many tries"}  # "max N retries"
    return {"kind": "error", "message": f"internal error ({type(error).__name__})"}


def _encode(value: Any) -> Any:
    if isinstance(value, BaseException):
        return {ERROR_KEY: error_from_exception(value)}
    raise TypeError(f"{type(value).__name__} can't be stored as JSON")


def dumps(value: Any) -> bytes:
    return json.dumps(value, default=_encode, separators=(",", ":")).encode()


def loads(data: bytes) -> Any:
    """JSON only: a pickle (or anything else) is refused before it is looked at."""
    if not data.startswith((b"{", b"[")):
        raise ValueError("refusing to read a job that isn't JSON")
    return json.loads(data)
