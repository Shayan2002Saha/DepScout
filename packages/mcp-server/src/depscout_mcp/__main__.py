"""Run the DepScout MCP server: ``uv run depscout-mcp`` (stdio) or ``depscout-mcp --http``.

stdio is the local, single-user mode: stdout carries the MCP protocol, so every log line goes to
stderr. ``--http`` serves Streamable HTTP for remote use; its settings come from the environment
(see ``depscout_mcp.http_transport``). Logs go to stderr in both modes.
"""

import argparse
import logging
import os
import sys

from depscout_mcp import __version__
from depscout_mcp.http_transport import HttpSettings, run_http
from depscout_mcp.server import create_server

logger = logging.getLogger("depscout_mcp")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="depscout-mcp", description="DepScout MCP server")
    parser.add_argument(
        "--http",
        action="store_true",
        help="serve Streamable HTTP instead of stdio (settings: DEPSCOUT_HTTP_* variables)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    logging.basicConfig(
        stream=sys.stderr,
        level=os.environ.get("DEPSCOUT_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    if args.http:
        settings = HttpSettings.from_env()  # a bad setting stops the server before it starts
        logger.info("DepScout MCP server %s starting on HTTP", __version__)
        run_http(create_server(), settings)
    else:
        logger.info("DepScout MCP server %s starting on stdio", __version__)
        create_server().run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
