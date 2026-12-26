"""Which releases a report recommends, and whether this run checked them (DS-66).

Three live runs recommended releases the model never looked at: "2.8.0 should fix all the security
issues" (urllib3), "Pillow 10.4.0 or later" (pillow 3.10), "13.0.0, or any version from the 12.x
series onwards" (pillow 10.3; 12.x carries a critical advisory fixed only in 13.0.0). A release is
*checked* if an ``osv_lookup`` step in this run completed for exactly that release, or it's the
release step 1 assessed. A lookup on a release that isn't on PyPI is inconclusive, so it checks
nothing: a live run recommended "pillow 14.0.0, which has no known vulnerabilities", a release
that doesn't exist. A whole series ("12.x") can't be checked: only a specific release.

Recommendations are found by their wording ("use", "upgrade to", "recommend", "safe version is",
"X or later", "the X.x series"), not by every version number in the text: "the nearest releases are
3.4.2 and 4.0.0" recommends nothing.
"""

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from depscout_core.models import version_key

VERSION = r"\d+(?:\.\d+)+(?:(?:a|b|rc)\d+)?|\d+\.x\b"
_GAP = r"(?:[\w'-]+\s+){0,3}?"  # "use pillow 13.0.0", "upgrade to the latest 13.0.0"
_PATTERNS = [
    re.compile(
        r"\b(?:use|using|upgrade[sd]?\s+to|updat(?:e|ed|ing)\s+to|switch(?:ing)?\s+to|mov(?:e|ing)"
        r"\s+to|recommend(?:s|ed)?|pin(?:ned)?\s+to|go\s+with|stick\s+with|choose|install)\s+"
        rf"{_GAP}(?:version\s+|release\s+|v)?({VERSION})",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\bsafe(?:r|st)?\s+(?:version|release|choice|option)\s+(?:is|would\s+be|:)\s+{_GAP}"
        rf"(?:version\s+|release\s+|v)?({VERSION})",
        re.IGNORECASE,
    ),
    re.compile(
        rf"({VERSION})\s+(?:or|and)\s+(?:later|newer|above|higher|onwards?|up)\b", re.IGNORECASE
    ),
    re.compile(rf"\bthe\s+({VERSION})\s+(?:series|line|branch)\b", re.IGNORECASE),
    re.compile(
        rf"({VERSION})\s+(?:is|would\s+be)\s+(?:the\s+)?(?:recommended|safest)", re.IGNORECASE
    ),
]


# A list after a recommendation: "use 13.0.0, 12.1.0 or 11.0.0".
_MORE = re.compile(rf"\s*(?:,\s*(?:or\s+|and\s+)?|\s+or\s+|\s+and\s+)(?:version\s+|v)?({VERSION})")


def recommended(text: str) -> list[str]:
    """The releases ``text`` recommends, in order, each once ("12.x" for a whole series)."""
    found: list[str] = []
    for pattern in _PATTERNS:
        for match in pattern.finditer(text):
            versions = [match.group(1)]
            end = match.end()
            while more := _MORE.match(text, end):
                versions.append(more.group(1))
                end = more.end()
            found.extend(v for v in versions if v not in found)
    return found


def _completed(step: Mapping[str, Any]) -> bool:
    """The step's check completed: not skipped, failed or inconclusive. An ``osv_lookup`` on a
    release that isn't on PyPI is inconclusive (DS-66): it checks nothing."""
    try:
        result = json.loads(str(step.get("evidence") or "{}"))
    except ValueError:
        return False
    status = result.get("status") if isinstance(result, dict) else None
    return status is None or status == "completed"


def checked(steps: Iterable[Mapping[str, Any]], assessed: str | None) -> set[str]:
    """The releases this run looked up advisories for: step 1's, and each completed
    ``osv_lookup``'s."""
    keys: set[str] = set()
    if assessed and (key := version_key(assessed)):
        keys.add(key)
    for step in steps:
        version = (step.get("arguments") or {}).get("version")
        is_lookup = step.get("tool") == "osv_lookup" and step.get("ok") and _completed(step)
        if is_lookup and isinstance(version, str) and (key := version_key(version)):
            keys.add(key)
    return keys


def unchecked(
    texts: Iterable[str], steps: Iterable[Mapping[str, Any]], assessed: str | None
) -> list[str]:
    """Releases recommended in ``texts`` that no step of this run checked."""
    done = checked(steps, assessed)
    missing: list[str] = []
    for text in texts:
        for version in recommended(text):
            key = None if version.endswith(".x") else version_key(version)
            if (key is None or key not in done) and version not in missing:
                missing.append(version)
    return missing
