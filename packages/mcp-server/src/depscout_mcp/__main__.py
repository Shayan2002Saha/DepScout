"""Run the DepScout MCP server over stdio: ``uv run depscout-mcp``.

stdout carries the MCP protocol, so every log line goes to stderr.
"""

import logging
import os
import sys

from depscout_mcp import __version__
from depscout_mcp.server import create_server

logger = logging.getLogger("depscout_mcp")


def main() -> None:
    logging.basicConfig(
        stream=sys.stderr,
        level=os.environ.get("DEPSCOUT_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    logger.info("DepScout MCP server %s starting on stdio", __version__)
    create_server().run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
