"""Run a DepScout worker: ``depscout-worker`` (needs ``DEPSCOUT_REDIS_URL``).

It takes jobs that the MCP server queued on Redis, runs them from the task table with its own
PyPI, GitHub and OSV clients, and stores the results as JSON. GuardDog runs here if installed, or,
with ``DEPSCOUT_SCAN_DIR`` set (the Compose stack), in a separate scanner with no network (DS-43).
It has no MCP server inside and listens on no port. Logs go to stderr; task arguments and results
are never logged.

``DEPSCOUT_WORKER_CONCURRENCY`` sets how many jobs run at once (default 2).
"""

import logging
import os
import sys

from depscout_core import __version__
from depscout_core.assessment.assess import live_checkers
from depscout_core.tasks import TASKS
from depscout_queue.connection import CA_ENV_VAR, ENV_VAR, redis_url
from depscout_queue.worker import build_worker

logger = logging.getLogger("depscout_worker")
CONCURRENCY_VAR = "DEPSCOUT_WORKER_CONCURRENCY"


def concurrency_from_env() -> int:
    """Jobs at once: 2 by default, so two large packages unpacked together fit in 1 GB."""
    text = os.environ.get(CONCURRENCY_VAR, "").strip() or "2"
    try:
        value = int(text)
    except ValueError:
        raise ValueError(f"{CONCURRENCY_VAR} must be a whole number, not {text!r}") from None
    if value < 1:
        raise ValueError(f"{CONCURRENCY_VAR} must be at least 1")
    return value


def main() -> None:
    logging.basicConfig(
        stream=sys.stderr,
        level=os.environ.get("DEPSCOUT_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    url = redis_url()
    if url is None:
        logger.error("can't start: set %s to the Redis the MCP server queues jobs on", ENV_VAR)
        sys.exit(2)
    try:
        worker = build_worker(
            url,
            TASKS,
            live_checkers,
            ca_file=os.environ.get(CA_ENV_VAR),
            concurrency=concurrency_from_env(),
        )
    except ValueError as error:
        logger.error("can't start: %s", error)
        sys.exit(2)
    logger.info("DepScout worker %s starting for tasks: %s", __version__, ", ".join(TASKS))
    worker.run()


if __name__ == "__main__":
    main()
