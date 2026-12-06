"""``depscout-agent``: one assessment from the command line; a JSON report out (DS-61).

    DEPSCOUT_MCP_TOKEN=... depscout-agent urllib3 --version 1.26.5 --question "Which version?"

For trying the agent by hand. It calls DepScout's MCP server (``DEPSCOUT_MCP_URL``, default
``https://localhost/mcp``) with the token in ``DEPSCOUT_MCP_TOKEN``, a token for a user, with
DepScout's audience and scopes. The token comes from the environment only, never the command line
(where ``ps`` would show it), and is never printed. The model comes from ``DEPSCOUT_LLM_*``
(``depscout_llm.settings``). In the stack, the agent workers run assessments instead (DS-62).
"""

import argparse
import asyncio
import logging
import os
import sys

from depscout_agent.graph import RunInput, run_agent
from depscout_agent.tools import McpToolRunner
from depscout_llm.provider import provider_from_settings
from depscout_llm.settings import LlmSettings, SettingsError


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="depscout-agent", description=__doc__.split("\n\n")[0])
    parser.add_argument("package", help="the PyPI project to assess")
    parser.add_argument("--version", help="the release (default: the latest)")
    parser.add_argument("--compare-to", help="the release you're upgrading from")
    parser.add_argument("--question", help="what you want to know, in your own words")
    args = parser.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=os.environ.get("DEPSCOUT_LOG_LEVEL", "WARNING"))

    token = os.environ.get("DEPSCOUT_MCP_TOKEN", "").strip()
    if not token:
        print("depscout-agent: set DEPSCOUT_MCP_TOKEN (a token for a user)", file=sys.stderr)
        sys.exit(2)
    try:
        provider = provider_from_settings(LlmSettings.from_env())
    except SettingsError as error:
        print(f"depscout-agent: {error}", file=sys.stderr)
        sys.exit(2)

    async def current_token() -> str:
        return token

    url = os.environ.get("DEPSCOUT_MCP_URL", "").strip() or "https://localhost/mcp"
    request = RunInput(package=args.package, version=args.version, compare_to=args.compare_to,
                       question=args.question)  # fmt: skip
    report = asyncio.run(run_agent(provider, McpToolRunner(url, current_token), request))
    print(report.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
