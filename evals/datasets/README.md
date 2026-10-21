# Labelled-set datasets

Data replayed by `evals/cases.py`, so the labelled set runs with no network access.
No malware is stored here: suspicious packages are built by `evals/cases.py` at test time, with
harmless payloads (the hidden code is `print(1)`), and are only ever read, never run.

## known-good/

Real responses from PyPI, GitHub and OSV, recorded by `scripts/record_known_good.py` with
`assess_package` (`responses.json` maps each URL to its status and body file). Only status,
`Location` and body are stored, never request headers, so no credentials end up here.

| Folder | Package | Compared with | Licence |
| --- | --- | --- | --- |
| `requests-2.34.2` | requests 2.34.2 | 2.34.1 | Apache-2.0 |
| `six-1.17.0` | six 1.17.0 | 1.16.0 | MIT |
| `pluggy-1.7.0` | pluggy 1.7.0 | 1.6.0 | MIT |
| `iniconfig-2.3.1` | iniconfig 2.3.1 | 2.3.0 | MIT |
| `idna-3.20` | idna 3.20 | 3.19 | BSD-3-Clause |

The wheels and sdists are the projects' own release files, unchanged, redistributed under their
licences (each archive contains its licence file). Recorded on 2026-10-21; the recording date is
in each `responses.json`.

## incidents/litellm-1.82.8/

The litellm compromise of 24 March 2026, replayed with only the data available that day.
Built by `scripts/record_litellm_replay.py` from data that still exists:

- `pypi-releases.json`: PyPI's metadata for the real releases 1.82.0-1.82.6 and the project's
  links (trimmed to those releases).
- `github-tags.json`: BerriAI/litellm's Git tags for 1.82.x up to 1.82.6. Later tags are left
  out; there were never tags for 1.82.7 or 1.82.8.
- `osv-MAL-2026-2144.json`: the OSV malicious-package report, used only in the case set after
  OSV published it (imported on 24 March at 22:11 UTC, about 11.5 hours after the upload).

The release files are synthetic stand-ins built by `evals/cases.py`: 1.82.6 clean, 1.82.7 with a
payload added to `proxy_server.py`, 1.82.8 with the same plus `litellm_init.pth`. The real files
were deleted from PyPI and are never downloaded. The upload times of 1.82.7 and 1.82.8 are
approximate (about 10:39 UTC). None of the releases had PyPI attestations, which is also true of
the real ones.
