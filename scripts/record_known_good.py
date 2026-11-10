"""Record the known-good control packages for the labelled set (evals/datasets/known-good/).

Runs ``assess_package`` live against PyPI, GitHub and OSV for each control and saves every
response, including the release files. Run it by hand when the controls should be refreshed;
CI only ever replays the recordings.

    DEPSCOUT_GUARDDOG=tools/scanners/.venv/bin/guarddog \
        uv run python scripts/record_known_good.py [NAME ...]

Name controls to record only those; with none, every control is recorded again.

GuardDog is required: static_scan only downloads the release's files when a scanner is set.
Set GITHUB_TOKEN to avoid GitHub's unauthenticated rate limit (it is never stored).
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals"))

from recording import Recording, RecordingTransport, recorded_at

from depscout_core.analysis.guarddog import GuardDogScanner
from depscout_core.assessment.assess import AssessRequest, Checkers, assess_package
from depscout_core.github import GitHubClient, github_token_from_env
from depscout_core.http import HttpFetcher
from depscout_core.registry.pypi import PyPIClient
from depscout_core.vuln.osv import OsvClient

DATASET = Path(__file__).resolve().parents[1] / "evals" / "datasets" / "known-good"

# Small, popular, well-maintained pure-Python projects; each pinned to one release and the one
# before it. Their licences (in each archive) allow redistribution.
CONTROLS = [
    ("requests", "2.34.2", "2.34.1", "Apache-2.0"),
    ("six", "1.17.0", "1.16.0", "MIT"),
    ("pluggy", "1.7.0", "1.6.0", "MIT"),  # renamed its publishing workflow in this release
    ("iniconfig", "2.3.1", "2.3.0", "MIT"),
    ("idna", "3.20", "3.19", "BSD-3-Clause"),  # unicode tables match broad GuardDog rules
    # Platform-specific (DS-46): compiled code, no pure-Python wheel, so the diff and the scan
    # pick platform wheels. Small, unlike pillow (a 47 MB sdist).
    ("markupsafe", "3.0.4", "3.0.3", "BSD-3-Clause"),
    ("pyyaml", "6.0.3", "6.0.2", "MIT"),
    ("msgpack", "1.2.4", "1.2.3", "Apache-2.0"),
]


async def record(name: str, version: str, compare_to: str, licence: str) -> None:
    scanner = GuardDogScanner.locate()
    if scanner is None:
        raise SystemExit("GuardDog not found: set DEPSCOUT_GUARDDOG (see tools/scanners)")
    recording = Recording(
        meta={
            "name": name,
            "version": version,
            "compare_to": compare_to,
            "licence": licence,
            "recorded_at": recorded_at(),
        }
    )
    transport = RecordingTransport(recording)
    async with HttpFetcher(transport=transport) as fetcher:
        checkers = Checkers(
            pypi=PyPIClient(fetcher),
            github=GitHubClient(fetcher, token=github_token_from_env()),
            osv=OsvClient(fetcher),
            scanner=scanner,
        )
        report = await assess_package(
            checkers, AssessRequest(name=name, version=version, compare_to=compare_to)
        )
    recording.meta["outcome_when_recorded"] = report.outcome.outcome.value
    recording.save(DATASET / f"{name}-{version}")
    size = sum(len(body) for _, _, body in recording.responses.values())
    print(
        f"{name} {version}: {len(recording.responses)} responses, {size // 1024} KiB, "
        f"{report.outcome.outcome.value}"
    )


async def main(names: list[str]) -> None:
    """Record the named controls (all of them if none are named)."""
    unknown = set(names) - {name for name, *_ in CONTROLS}
    if unknown:
        raise SystemExit(f"not a control: {', '.join(sorted(unknown))}")
    for control in CONTROLS:
        if not names or control[0] in names:
            await record(*control)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
