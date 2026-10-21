"""Build the litellm 1.82.8 replay data (evals/datasets/incidents/litellm-1.82.8/).

The malicious releases 1.82.7 and 1.82.8 were deleted from PyPI on 24 March 2026, so the replay
is reconstructed from data that still exists:
- PyPI metadata of the real releases 1.82.0-1.82.6 (files, digests, upload times);
- the Git tag names of BerriAI/litellm for 1.82.x, as GitHub lists them today, without tags made
  after 24 March;
- the OSV malicious-package record MAL-2026-2144 (for the "after the advisory" case).

No release file is downloaded: the replay serves small synthetic stand-ins (see evals/cases.py).

    uv run python scripts/record_litellm_replay.py
"""

import asyncio
import json
from pathlib import Path

from packaging.version import Version

from depscout_core.github import GitHubClient, github_token_from_env
from depscout_core.http import HttpFetcher
from depscout_core.registry.provenance import tag_version

DATASET = (
    Path(__file__).resolve().parents[1] / "evals" / "datasets" / "incidents" / "litellm-1.82.8"
)
KEPT_INFO = ("name", "summary", "author", "license", "home_page", "project_urls")
RELEASES = ("1.82.0", "1.82.1", "1.82.2", "1.82.3", "1.82.4", "1.82.5", "1.82.6")
LAST_CLEAN = "1.82.6"


def _tag_before_incident(name: str) -> bool:
    # Only tags of releases that existed on 24 March: 1.82.x up to 1.82.6, in any spelling
    # ("v1.82.6-nightly", "v1.82.3-stable.patch.4", "v1.82.rc.3").
    version = tag_version(name)
    if version is None:
        return False
    parsed = Version(version)
    return parsed.release[:2] == (1, 82) and parsed <= Version(LAST_CLEAN)


async def main() -> None:
    DATASET.mkdir(parents=True, exist_ok=True)
    async with HttpFetcher() as fetcher:
        project = await fetcher.get_bytes(
            "https://pypi.org/pypi/litellm/json",
            allowed_hosts=frozenset({"pypi.org"}),
            max_bytes=50_000_000,
        )
        data = json.loads(project.content)
        trimmed = {
            "info": {key: data["info"].get(key) for key in KEPT_INFO},
            "releases": {version: data["releases"][version] for version in RELEASES},
        }
        (DATASET / "pypi-releases.json").write_text(json.dumps(trimmed, indent=1) + "\n")

        tags = await GitHubClient(fetcher, token=github_token_from_env()).list_tags(
            "BerriAI", "litellm", enough=lambda names: any("1.82.0" in n for n in names)
        )
        kept = [{"name": name} for name in tags.names if _tag_before_incident(name)]
        (DATASET / "github-tags.json").write_text(json.dumps(kept, indent=1) + "\n")

        osv = await fetcher.post_json(
            "https://api.osv.dev/v1/query",
            {"package": {"name": "litellm", "ecosystem": "PyPI"}, "version": "1.82.8"},
            allowed_hosts=frozenset({"api.osv.dev"}),
            max_bytes=5_000_000,
        )
        record = next(v for v in json.loads(osv.content)["vulns"] if v["id"] == "MAL-2026-2144")
        (DATASET / "osv-MAL-2026-2144.json").write_text(json.dumps(record, indent=1) + "\n")
    print(f"wrote {DATASET}: {len(kept)} tags")


if __name__ == "__main__":
    asyncio.run(main())
