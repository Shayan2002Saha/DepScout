"""Tool and prompt descriptions are a public contract: any change must be deliberate.

tool_contract.json records every tool's name, description, annotations, scope tags and input
and output schemas, and every prompt. If this test fails, the server's contract changed. If the
change is intended, regenerate the file and review its diff:

    DEPSCOUT_UPDATE_CONTRACT=1 uv run pytest packages/mcp-server/tests/test_contract.py
"""

import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client

from depscout_mcp.server import create_server

pytestmark = pytest.mark.anyio

CONTRACT = Path(__file__).with_name("tool_contract.json")
EXPECTED_TOOLS = {
    "get_package_metadata",
    "list_versions",
    "check_provenance",
    "osv_lookup",
    "typosquat_check",
    "diff_versions",
    "static_scan",
    "assess_package",
    "get_job_status",
    "get_job_result",
}


async def current_contract() -> dict[str, Any]:
    async with Client(create_server()) as client:
        tools = await client.list_tools()
        prompts = await client.list_prompts()
    return {
        "tools": [
            {
                "name": tool.name,
                "description": tool.description,
                "annotations": tool.annotations.model_dump(exclude_none=True)
                if tool.annotations
                else None,
                "meta": tool.meta,
                "input_schema": tool.input_schema,
                "output_schema": tool.output_schema,
            }
            for tool in sorted(tools, key=lambda t: t.name)
        ],
        "prompts": [
            {
                "name": prompt.name,
                "description": prompt.description,
                "arguments": [
                    argument.model_dump(exclude_none=True) for argument in prompt.arguments or []
                ],
            }
            for prompt in sorted(prompts, key=lambda p: p.name)
        ],
    }


async def test_exactly_the_phase_1_tools_are_exposed() -> None:
    contract = await current_contract()
    assert {tool["name"] for tool in contract["tools"]} == EXPECTED_TOOLS
    assert [prompt["name"] for prompt in contract["prompts"]] == ["assess-dependency"]


async def test_contract_has_not_changed_silently() -> None:
    current = json.loads(json.dumps(await current_contract()))
    if os.environ.get("DEPSCOUT_UPDATE_CONTRACT") == "1":
        CONTRACT.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n")
    recorded = json.loads(CONTRACT.read_text())
    assert current == recorded, "the tool contract changed: see this test's docstring"
