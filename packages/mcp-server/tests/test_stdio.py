"""The real entry point over stdio: stdout must carry only MCP protocol messages.

Starts ``python -m depscout_mcp`` as a client would, speaks JSON-RPC to it, and checks that every
line on stdout is a protocol message while the server's own log goes to stderr. Only a local tool
is called, so no network is used.
"""

import asyncio
import json
import os
import sys
from typing import Any

import pytest

pytestmark = pytest.mark.anyio

REQUESTS: list[dict[str, Any]] = [
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "depscout-test", "version": "0"},
        },
    },
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "typosquat_check", "arguments": {"name": "reqeusts"}},
    },
]


async def test_only_protocol_messages_reach_stdout() -> None:
    env = {key: value for key, value in os.environ.items() if key != "GITHUB_TOKEN"}
    env["DEPSCOUT_LOG_LEVEL"] = "DEBUG"  # as much logging as possible, all of it on stderr
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "depscout_mcp",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    assert process.stdin and process.stdout and process.stderr
    for request in REQUESTS:
        process.stdin.write(json.dumps(request).encode() + b"\n")
    await process.stdin.drain()

    lines: list[bytes] = []
    answered: set[int] = set()
    try:
        async with asyncio.timeout(60):
            while answered != {1, 2, 3}:
                line = await process.stdout.readline()
                assert line, "the server closed stdout before answering"
                lines.append(line)
                message = json.loads(line)  # anything that isn't JSON fails here
                if "id" in message:
                    answered.add(message["id"])
    finally:
        process.stdin.close()
        try:
            async with asyncio.timeout(20):
                await process.wait()
        except TimeoutError:
            process.kill()
            await process.wait()
    stderr = await process.stderr.read()

    messages = [json.loads(line) for line in lines]
    assert all(message.get("jsonrpc") == "2.0" for message in messages)
    by_id = {message["id"]: message for message in messages if "id" in message}
    assert by_id[1]["result"]["serverInfo"]["name"] == "DepScout"
    assert len(by_id[2]["result"]["tools"]) == 10
    call = by_id[3]["result"]
    assert call.get("isError") is not True
    assert call["structuredContent"]["data"]["similar_to"][0]["name"] == "requests"
    assert b"DepScout MCP server" in stderr  # the log went to stderr
