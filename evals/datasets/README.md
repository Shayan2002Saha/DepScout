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
| `markupsafe-3.0.4` | markupsafe 3.0.4 | 3.0.3 | BSD-3-Clause |
| `pyyaml-6.0.3` | pyyaml 6.0.3 | 6.0.2 | MIT |
| `msgpack-1.2.4` | msgpack 1.2.4 | 1.2.3 | Apache-2.0 |

The wheels and sdists are the projects' own release files, unchanged, redistributed under their
licences (each archive contains its licence file). The first five were recorded on 2026-10-21,
the last three on 2026-11-10 (DS-46); the recording date is in each `responses.json`.

markupsafe, pyyaml and msgpack are compiled extensions with platform wheels only, so the diff and
the scan pick platform wheels. Their recordings are larger (6.4 MB together) mostly because PyPI's
metadata lists 70 to 150 wheels per release. pillow was left out: one assessment would store a
47 MB sdist.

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

## incidents/ctx-0.2.2/, aiocpa-0.1.13/, pyg-utils/ (DS-46)

Documented attacks, rebuilt in `evals/cases.py` with harmless stand-in files. No real malicious
package is stored or was downloaded (CLAUDE.md): each stand-in follows what a public report
describes, with a payload that would only `print(1)` and addresses under the reserved `.example`
domain. Only the public OSV data is stored here, as text, retrieved from api.osv.dev on 2026-11-10:

| Folder | File | What it is |
| --- | --- | --- |
| `ctx-0.2.2/` | `osv-query-0.2.2.json` | OSV's answer for ctx 0.2.2: GHSA-67r3-h899-9w95 ("Embedded Malicious Code in ctx", GitHub Advisory Database) and PYSEC-2022-199 (PyPA Advisory Database) |
| `aiocpa-0.1.13/` | `osv-MAL-2024-11518.json` | The malicious-package report for aiocpa (OpenSSF malicious-packages) |
| `pyg-utils/` | `osv-MAL-2022-7425.json` | The malicious-package report for pyg-utils (OpenSSF malicious-packages, from GitHub's advisory) |

The stand-ins: ctx 0.1.2 (clean) and 0.2.2, whose `Ctx` class collects `os.environ` and sends it
out (PYSEC-2022-199); aiocpa 0.1.12 (clean) and 0.1.13, which adds zlib+base64 `exec` to
`cryptopay/utils/sync.py` (MAL-2024-11518, PyPI's attack analysis); pyg-utils 0.1, an sdist whose
`setup.py` connects to a server when pip installs it (Check Point Research, August 2022). Upload
times are approximate. The pyg-utils record is kept for reference; its case replays day one only.

