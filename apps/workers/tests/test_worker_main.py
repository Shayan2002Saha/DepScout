"""The depscout-worker program: what it needs to start, and what it must never carry."""

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[3]
# The worker unpacks hostile packages; it carries no MCP server, web server or LLM code.
FORBIDDEN = {"fastmcp", "mcp", "starlette", "uvicorn", "fastapi", "langchain", "litellm"}


def start(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("DEPSCOUT_REDIS")}
    return subprocess.run(
        [sys.executable, "-m", "depscout_worker"],
        env={**clean, **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_it_refuses_to_start_without_redis() -> None:
    done = start({})
    assert done.returncode == 2
    assert "DEPSCOUT_REDIS_URL" in done.stderr
    assert done.stdout == ""


def test_a_bad_address_is_refused_without_repeating_the_password() -> None:
    done = start({"DEPSCOUT_REDIS_URL": "http://depscout:hunter2@redis:6379"})
    assert done.returncode == 2
    assert "redis:// or rediss://" in done.stderr
    assert "hunter2" not in done.stderr


def test_the_worker_never_loads_the_mcp_server() -> None:
    probe = (
        "import sys, depscout_worker.__main__; "
        f"print(sorted(m for m in sys.modules if m.split('.')[0] in {sorted(FORBIDDEN)!r}))"
    )
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=60
    )
    assert done.stdout.strip() == "[]"


@pytest.mark.parametrize("package", ["apps/workers/src", "packages/queue/src"])
def test_no_mcp_imports_in_the_worker_or_the_queue(package: str) -> None:
    for path in (ROOT / package).rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                assert name.split(".")[0] not in FORBIDDEN, f"{path.name} imports {name}"


def test_a_bad_concurrency_is_refused() -> None:
    done = start(
        {"DEPSCOUT_REDIS_URL": "redis://redis:6379/0", "DEPSCOUT_WORKER_CONCURRENCY": "lots"}
    )
    assert done.returncode == 2
    assert "DEPSCOUT_WORKER_CONCURRENCY must be a whole number" in done.stderr
