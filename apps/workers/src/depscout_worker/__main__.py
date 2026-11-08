"""Run a DepScout worker: ``depscout-worker`` (needs ``DEPSCOUT_REDIS_URL``).

It takes jobs that the MCP server queued on Redis, runs them from the task table with its own
PyPI, GitHub and OSV clients and GuardDog, and stores the results as JSON. It has no MCP server
inside and listens on no port. Logs go to stderr; task arguments and results are never logged.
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
        worker = build_worker(url, TASKS, live_checkers, ca_file=os.environ.get(CA_ENV_VAR))
    except ValueError as error:
        logger.error("can't start: %s", error)
        sys.exit(2)
    logger.info("DepScout worker %s starting for tasks: %s", __version__, ", ".join(TASKS))
    worker.run()


if __name__ == "__main__":
    main()
