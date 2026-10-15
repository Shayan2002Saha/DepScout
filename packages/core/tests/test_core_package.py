import ast
from pathlib import Path

import depscout_core

# core must stay usable as a plain library: no MCP, web-server or LLM frameworks.
FORBIDDEN_IMPORTS = {
    "fastmcp",
    "mcp",
    "fastapi",
    "starlette",
    "uvicorn",
    "langchain",
    "langchain_core",
    "langgraph",
    "openai",
    "anthropic",
    "litellm",
}

SRC = Path(depscout_core.__file__).parent


def _top_level_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def test_version_is_set() -> None:
    assert depscout_core.__version__


def test_core_has_no_forbidden_imports() -> None:
    offenders = {
        str(path.relative_to(SRC)): sorted(_top_level_imports(path) & FORBIDDEN_IMPORTS)
        for path in SRC.rglob("*.py")
    }
    offenders = {file: names for file, names in offenders.items() if names}
    assert offenders == {}
