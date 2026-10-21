"""Tool and prompt descriptions are a public contract: any change must be deliberate.

tool_contract.json records every tool's name, description, annotations, scope tags and input
and output schemas, every prompt, and the schema of each job's result (the slow tools return a
job, so their results arrive later through get_job_result). If this test fails, the server's
contract changed. If the change is intended, regenerate the file and review its diff:

    DEPSCOUT_UPDATE_CONTRACT=1 uv run pytest packages/mcp-server/tests/test_contract.py
"""

import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from pydantic import BaseModel

from depscout_core.analysis.static_scan import ScanReport
from depscout_core.assessment.assess import AssessmentReport
from depscout_core.models import CheckResult
from depscout_core.registry.diff import DiffReport
from depscout_mcp.server import create_server

pytestmark = pytest.mark.anyio

CONTRACT = Path(__file__).with_name("tool_contract.json")
# What get_job_result's ``result`` holds for each kind of job.
JOB_RESULTS: dict[str, type[BaseModel]] = {
    "diff_versions": CheckResult[DiffReport],
    "static_scan": CheckResult[ScanReport],
    "assess_package": AssessmentReport,
}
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
        "job_results": {
            kind: model.model_json_schema(mode="serialization")
            for kind, model in sorted(JOB_RESULTS.items())
        },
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
