"""Regenerate DepScout's bundled list of popular PyPI projects.

The list comes from Hugo van Kemenade et al., "top-pypi-packages" (monthly download counts
from the public ClickHouse PyPI dataset), licensed CC-BY-4.0. Only project names are kept, in
download order; counts are dropped. Pass the Zenodo DOI and version of the release used, so
the data file records exactly where it came from:

    uv run python scripts/update_top_pypi_packages.py \
        --version 2026.10.1 --doi https://doi.org/10.5281/zenodo.23082845
"""

import argparse
import asyncio
import json
from pathlib import Path
from typing import TypedDict

from depscout_core.http import HttpFetcher
from depscout_core.models import normalize_name

SOURCE_HOST = "hugovk.dev"
SOURCE_URL = f"https://{SOURCE_HOST}/top-pypi-packages/top-pypi-packages.min.json"
OUTPUT = (
    Path(__file__).resolve().parents[1]
    / "packages/core/src/depscout_core/data/top_pypi_packages.json"
)


class DataFile(TypedDict):
    dataset: str
    version: str
    doi: str
    source_url: str
    license: str
    attribution: str
    last_update: str
    projects: list[str]


async def fetch() -> dict[str, object]:
    async with HttpFetcher() as fetcher:
        fetched = await fetcher.get_bytes(
            SOURCE_URL, allowed_hosts=frozenset({SOURCE_HOST}), max_bytes=5 * 1024 * 1024
        )
    data = json.loads(fetched.content)
    if not isinstance(data, dict):
        raise SystemExit("unexpected dataset format")
    return data


def build(data: dict[str, object], version: str, doi: str) -> DataFile:
    rows = data.get("rows")
    if not isinstance(rows, list):
        raise SystemExit("dataset has no rows")
    projects: list[str] = []
    seen: set[str] = set()
    for row in rows:
        try:
            name = normalize_name(str(row["project"]))
        except (KeyError, TypeError, ValueError):
            continue  # skip anything that isn't a valid project name
        if name not in seen:
            seen.add(name)
            projects.append(name)
    return {
        "dataset": "top-pypi-packages",
        "version": version,
        "doi": doi,
        "source_url": SOURCE_URL,
        "license": "CC-BY-4.0",
        "attribution": (
            "Hugo van Kemenade et al., top-pypi-packages "
            f"(release {version}), {doi}, licensed CC-BY-4.0. "
            "DepScout keeps only the project names, normalized (PEP 503), in download order."
        ),
        "last_update": str(data.get("last_update", "")),
        "projects": projects,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", required=True, help="Zenodo release, e.g. 2026.10.1")
    parser.add_argument("--doi", required=True, help="DOI URL of that release")
    args = parser.parse_args()
    output = build(asyncio.run(fetch()), args.version, args.doi)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(output, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {len(output['projects'])} projects to {OUTPUT}")


if __name__ == "__main__":
    main()
