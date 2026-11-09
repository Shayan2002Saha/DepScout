"""Run a DepScout scanner: ``depscout-scanner`` (needs ``DEPSCOUT_SCAN_DIR`` and GuardDog).

It answers the scans workers hand over through the shared scan folder
(``depscout_core.analysis.handoff``), running GuardDog on each. In the Compose stack it runs in a
container with no network, no Redis and no secrets: a scanner fooled by a hostile package has
nothing to steal and nowhere to send it. Logs go to stderr.

``DEPSCOUT_SCANNER_CONCURRENCY`` sets how many scans run at once (default 2).
"""

import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

from depscout_core import __version__
from depscout_core.analysis.guarddog import GuardDogScanner
from depscout_core.analysis.handoff import ENV_VAR, serve_scans

logger = logging.getLogger("depscout_scanner")
CONCURRENCY_VAR = "DEPSCOUT_SCANNER_CONCURRENCY"


def concurrency_from_env() -> int:
    text = os.environ.get(CONCURRENCY_VAR, "").strip() or "2"
    try:
        value = int(text)
    except ValueError:
        raise ValueError(f"{CONCURRENCY_VAR} must be a whole number, not {text!r}") from None
    if value < 1:
        raise ValueError(f"{CONCURRENCY_VAR} must be at least 1")
    return value


async def run(scan_dir: Path, scanner: GuardDogScanner, concurrency: int) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await serve_scans(scan_dir, scanner, stop, concurrency=concurrency)
    logger.info("stopped")


def main() -> None:
    logging.basicConfig(
        stream=sys.stderr,
        level=os.environ.get("DEPSCOUT_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    configured = os.environ.get(ENV_VAR, "").strip()
    if not configured:
        logger.error("can't start: set %s to the scan folder shared with the workers", ENV_VAR)
        sys.exit(2)
    scanner = GuardDogScanner.locate()
    if scanner is None:
        logger.error("can't start: GuardDog not found (set DEPSCOUT_GUARDDOG)")
        sys.exit(2)
    try:
        concurrency = concurrency_from_env()
    except ValueError as error:
        logger.error("can't start: %s", error)
        sys.exit(2)
    logger.info(
        "DepScout scanner %s answering scans in %s, %d at a time", __version__, configured,
        concurrency,
    )  # fmt: skip
    asyncio.run(run(Path(configured), scanner, concurrency))


if __name__ == "__main__":
    main()
