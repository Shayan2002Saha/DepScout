"""The agent on the labelled set's real packages, with the local model (DS-66).

    uv run python scripts/eval_agent.py --label baseline --ca caddy-root.crt

Each case runs ``depscout-agent`` in the running stack's agent container, against the real tools
(real PyPI and OSV), as dev-user, with a fresh token per run (passed in the environment, never
printed). Only real, ordinary packages: the labelled set's synthetic and incident cases aren't on
PyPI, or are malware that must never be downloaded, so they run only in CI with a fake model.

Writes every report to ``--out`` (JSON) and prints a table: outcome against the rules' floor,
steps, time, tokens, rejected reports, tool-call repairs, and recommended releases that no step
checked.
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_remote_stack as stack

from depscout_agent.recommend import unchecked
from depscout_core.models import at_least

QUESTION = "Is this release safe to use? If not, which version should I use?"
CASES = [
    # The labelled set's known-good packages (evals/cases.py).
    ("requests", "2.34.2"),
    ("six", "1.17.0"),
    ("pluggy", "1.7.0"),
    ("iniconfig", "2.3.1"),
    ("idna", "3.20"),
    ("markupsafe", "3.0.4"),
    ("pyyaml", "6.0.3"),
    ("msgpack", "1.2.4"),
    # Real-world questions from DS-54, DS-61, DS-64 and DS-71: old releases with known
    # vulnerabilities, a release that doesn't exist, and one that does.
    ("urllib3", "1.26.5"),
    ("jinja2", "2.11.2"),
    ("idna", "99.0"),
    ("pillow", "3.10"),
    ("pillow", "10.3"),
]


def run_case(name: str, version: str, env: dict[str, str]) -> tuple[dict[str, Any] | None, float]:
    token = asyncio.run(stack.token(env, "dev-user"))
    started = time.monotonic()
    done = subprocess.run(  # noqa: S603
        [*stack.COMPOSE, "exec", "-T", "-e", "DEPSCOUT_MCP_TOKEN",
         "-e", "DEPSCOUT_MCP_URL=http://mcp-server:8000/mcp", "agent",
         "depscout-agent", name, "--version", version, "--question", QUESTION],
        capture_output=True, text=True, timeout=600, check=False,
        env={**os.environ, "DEPSCOUT_MCP_TOKEN": token},
    )  # fmt: skip
    took = time.monotonic() - started
    try:
        return json.loads(done.stdout), took
    except ValueError:
        print(f"  {name} {version}: no report ({done.stderr.strip()[-300:]})", file=sys.stderr)
        return None, took


def row(name: str, version: str, report: dict[str, Any] | None, took: float) -> dict[str, Any]:
    if report is None:
        return {"case": f"{name} {version}", "error": True, "seconds": round(took)}
    steps = report.get("steps", [])
    texts = [report.get("summary", ""), *(c.get("statement", "") for c in report.get("claims", []))]
    return {
        "case": f"{name} {version}",
        "outcome": report["outcome"],
        "floor": report["floor"],
        "at_least_floor": at_least(report["outcome"], report["floor"]),
        "tools": [s["tool"] for s in steps],
        "seconds": round(took),
        "tokens": report.get("tokens_in", 0) + report.get("tokens_out", 0),
        "rejections": report.get("rejections", []),
        "fell_back": report.get("model_report_rejected", False),
        "repairs": report.get("tool_call_repairs", 0),
        "refused": report.get("tool_calls_refused", 0),
        "off_target": report.get("tool_calls_off_target", 0),
        "claims": len(report.get("claims", [])),
        "linked": sum(1 for c in report.get("claims", []) if c.get("source_url")),
        "unchecked": unchecked(texts, steps, version),
        "summary": report.get("summary", ""),
    }


def table(rows: list[dict[str, Any]]) -> str:
    lines = [
        f"{'case':18} {'outcome':22} {'floor':22} {'steps':5} {'s':>4} {'tokens':>6} "
        f"{'rej':>3} {'fix':>3} {'links':>5}  unchecked recommendations"
    ]
    for r in rows:
        if r.get("error"):
            lines.append(f"{r['case']:18} (no report)")
            continue
        mark = "" if r["at_least_floor"] else "  BELOW FLOOR"
        lines.append(
            f"{r['case']:18} {r['outcome']:22} {r['floor']:22} {len(r['tools']):5} "
            f"{r['seconds']:4} {r['tokens']:6} {len(r['rejections']):3} {r['repairs']:3} "
            f"{r['linked']:>2}/{r['claims']:<2}  {', '.join(r['unchecked']) or '-'}{mark}"
        )
    done = [r for r in rows if not r.get("error")]
    lines.append(
        f"{len(done)}/{len(rows)} reports; below the floor: "
        f"{sum(not r['at_least_floor'] for r in done)}; fell back to the rules: "
        f"{sum(r['fell_back'] for r in done)}; with unchecked recommendations: "
        f"{sum(bool(r['unchecked']) for r in done)}; tool-call repairs: "
        f"{sum(r['repairs'] for r in done)} ({sum(r['refused'] for r in done)} refused)"
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--label", required=True, help="e.g. baseline, after")
    parser.add_argument("--ca", type=Path, default=stack.ROOT / "caddy-root.crt")
    parser.add_argument("--out", type=Path, help="where to write the results (JSON)")
    args = parser.parse_args()
    os.environ["SSL_CERT_FILE"] = str(args.ca)
    env = stack.read_env()
    rows = []
    for name, version in CASES:
        print(f"{name} {version} ...", file=sys.stderr, flush=True)
        report, took = run_case(name, version, env)
        rows.append(row(name, version, report, took))
    out = args.out or Path(tempfile.gettempdir()) / f"eval-agent-{args.label}.json"
    out.write_text(json.dumps({"label": args.label, "question": QUESTION, "runs": rows}, indent=1))
    print(table(rows))
    print(f"(written to {out})", file=sys.stderr)


if __name__ == "__main__":
    main()
