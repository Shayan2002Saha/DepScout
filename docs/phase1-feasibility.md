# Phase 1 feasibility report

- Date: 2026-10-21
- Jira: DS-25 (epic DS-1)
- Question: **can DepScout reliably assess one PyPI package and explain its findings with
  evidence?**

## Decision: proceed to Phase 2

The suspicious cases, including the litellm 1.82.7 and 1.82.8 replays with day-one data only, are
caught with the right evidence. All known-good controls and all 40 of the most-downloaded PyPI
packages come out `no_blocking_findings`. Every injected failure lands in `needs_review`. The
complete workflow works through Claude Desktop. The core signals (version diff, static scan and
provenance) separate suspicious releases from known-good ones, though the static scan only does so
once weighed by whether the flagged code is new. Section 6 lists what Phase 2 must carry forward.

No detection-rate target was set in advance; these results are the baseline.

## 1. The workflow through real clients

### Claude Desktop

Windows, Store version, starting the server inside WSL through `wsl.exe`. Two assessments:

| Test | Result |
| --- | --- |
| `requests` with the `assess-dependency` prompt | `no_blocking_findings` for 2.34.2, compared with 2.34.1. All 7 checks completed; the answer cited a source link for every check, explained the uncounted test-file risk, and said the outcome is not a guarantee. |
| "Use DepScout to assess pillow 2.2.1", in plain words | `avoid`, because of 11 critical and 56 other known vulnerabilities. Every fact in the answer was checked against OSV and is correct. It explained the static-scan match as an old demo script, not malware, and kept the outcome. |

From the server log:
- **Polling works.** `assess_package` returned its job in 22 ms. Claude polled `get_job_status`
  and read `get_job_result` (three calls for `requests`, six for pillow), and there were no
  errors.
- **Claude Desktop speaks the handshake-era protocol (2025-11-25) and does not advertise MCP
  tasks**, only the MCP Apps UI extension. Job polling was the right main path (ADR-0001), and
  native tasks would not help Claude Desktop today.
- **Claude Desktop started two copies of the server** (one for chat, one named
  `local-agent-mode-depscout`). In-memory jobs belong to one copy, so a job can't be polled from
  the other. This didn't affect the tests; Phase 2's shared job runner removes it.

Found and fixed during the test: the evidence for an OSV lookup with no advisories linked the
API endpoint, which only accepts POST, so a browser showed an error. It now links OSV's search
page. Also found: without the prompt, Claude cited advisory IDs but no links (the links are in
the report).

### MCP Inspector

Version 2.9.0, on Windows Node, starting the server inside WSL. All 10 tools were run, and the
three slow tools completed through job polling in the web UI. Two problems were found and fixed
in their own issues:
- **DS-30:** the Inspector sends `""` for an optional field left empty, which was rejected as an
  invalid version; an empty optional version now means "not given". Uncounted static risks now
  say why (`not_counted_reason`).
- **DS-31:** the report for pillow 2.2.1 was 806 KB, too large for a model's context; it's now
  86 KB.

Also learnt: the Inspector takes the first `--` on its command line as its own separator, so the
server must be given through a config file (the same `mcpServers` format as Claude Desktop).

### Automated and from scratch

- `assess_package` runs end to end through the MCP server, polling included, with FastMCP's
  in-process client; a separate test runs the real server as a subprocess over stdio.
- A fresh clone, following only the README, installs and passes the full suite (432 tests,
  including the labelled set with real GuardDog).

## 2. The labelled set (DS-28)

14 cases, each with the right outcome and the evidence that must appear. All pass. "Rules that
matched" lists every rule that fired; the litellm cases are caught by several independent rules.

| Case | Expected | Actual | Rules that matched | Deciding evidence |
| --- | --- | --- | --- | --- |
| requests 2.34.2 | no_blocking_findings | no_blocking_findings | none | none |
| six 1.17.0 | no_blocking_findings | no_blocking_findings | none | none (no attestations: unverifiable, not suspicious) |
| pluggy 1.7.0 | no_blocking_findings | no_blocking_findings | none | none (workflow rename counted as routine) |
| iniconfig 2.3.1 | no_blocking_findings | no_blocking_findings | none | none |
| idna 3.20 | no_blocking_findings | no_blocking_findings | none | none (broad GuardDog matches in old code) |
| Start-up hook added (synthetic) | avoid | avoid | startup_hook, malicious_code_added | `diff_versions: startup.pth_import`, `static_scan: …base64exec` |
| Credential stealer added (synthetic) | avoid | avoid | malicious_code_added | `static_scan: …download_exec`, `…base64exec` (both in new code) |
| Typosquat of requests, first release | needs_review | needs_review | check_incomplete, risk_finding | `typosquat_check: typosquat.similar_name`; diff skipped (no earlier release) |
| litellm 1.82.8, day one | avoid | avoid | startup_hook, malicious_code_added, suspicious_change_without_provenance | `startup.pth_import`, `provenance.tag_missing`, static findings in new code |
| litellm 1.82.7, day one | avoid | avoid | malicious_code_added, suspicious_change_without_provenance | `provenance.tag_missing`, static findings in new code |
| litellm 1.82.8, after the advisory | avoid | avoid | malicious_advisory (and the day-one rules) | `osv_lookup: vuln.malicious_package` (MAL-2026-2144) |
| OSV times out | needs_review | needs_review | check_incomplete | `osv_lookup` incomplete |
| GuardDog crashes | needs_review | needs_review | check_incomplete | `static_scan` incomplete |
| Release file missing | needs_review | needs_review | check_incomplete | `diff_versions`, `static_scan` incomplete |

**The first run gave 13 of 14.** The credential stealer came out `adopt_with_caution`: rules
version 1 asked only whether a flagged *file* had changed, and used that only to weaken findings.
Rules version 2 asks whether the flagged *code* is new, comparing it with the previous release's
version of the file. With it, 14 of 14 pass, and pillow's false alarm went away.

**The litellm replay** uses real metadata from 24 March 2026 (releases, links, Git tags, no
attestations) with harmless stand-in files. On day one OSV knew nothing: MAL-2026-2144 reached
OSV's database about 11.5 hours after the upload. DepScout flags both malicious releases from the
diff, the static scan and the missing Git tag alone.

## 3. Wider measurements

| Measurement | Result |
| --- | --- |
| 40 most-downloaded PyPI packages, latest releases | Before calibration: 38 `no_blocking_findings`, 2 `adopt_with_caution` (pluggy and numpy provenance false alarms). After: 40 of 40, under rules versions 1 and 2, and after the report compaction. |
| GuardDog on the 100 most-downloaded packages (DS-23) | 15% get some finding, almost all low confidence; 3% (setuptools, pandas, pillow) get a medium one, all in old code, which rules version 2 weighs down. |
| Typosquat check on 10,000 legitimate projects (DS-19) | Medium-confidence false alarms: 4.4% before tuning, 0.6% after. |
| Report size | requests and flask about 15 KB; pillow 2.2.1 (67 advisories) 86 KB. |
| Time per assessment | requests about 2 s; pillow and django about 20–25 s (large release files). The job returns at once regardless. |

## 4. False positives, misses and inconclusive cases

**False positives found, and what was done:**
- pluggy and numpy: a workflow renamed in the same repository, and publishing from the owner's
  own release repository. Now low confidence (DS-27).
- pillow 13.0.0: GuardDog's steganography rule matched old code in `PIL/Image.py`, a file that
  changes every release. Fixed by rules version 2.
- Test files inside sdists (requests, urllib3, click): not installed, so not counted (DS-23).
- **Remaining:** pillow 2.2.1's match in `pildriver.py` counts at medium confidence, because the
  diff compared source archives while the match was in a Windows wheel, so whether the code is new
  can't be told. It didn't change pillow 2.2.1's outcome (its vulnerabilities decide it), but the
  same situation in a release without vulnerabilities would give `adopt_with_caution`.

**Missed, or not yet tested:**
- **Malicious code GuardDog has no rule for**, in ordinary module code, adding no start-up hook,
  install hook or command, would not be flagged. The provenance signal alone only gives caution.
  The sandbox (Phase 5 then; Phase 6 since the roadmap was renumbered on 2026-11-14) is the planned answer to code that only shows its behaviour when run.
- **`urlib3`**, a realistic typo of `urllib3`, gets only low confidence, because short names are
  treated as likely coincidences (under 8 characters). A deliberate trade-off, not covered by the
  labelled set.
- **"Slopsquatting" names** invented by AI assistants (`requests-oauth-helper`) are not near-copies
  of popular names, so the typosquat check can't see them. A name that doesn't exist does get
  `avoid`.

**Inconclusive by design:**
- **First releases always get `needs_review`**: there's nothing to diff against.
- **Without GuardDog**, every assessment ends in `needs_review`.
- **Static findings whose newness can't be told** (the diff and the scan used different files of
  the release) count as reported, never as old.

## 5. Each check

| Check | Verdict | Notes |
| --- | --- | --- |
| `get_package_metadata` | Keep | Context: summary, links, the claimed repository. |
| `list_versions` | Keep | Context and release history; compacted in the report (DS-31). |
| `check_provenance` | Keep | The missing Git tag caught litellm with day-one data. Noisy until calibrated (pluggy, numpy). litellm had no attestations, so tags carried the signal. |
| `osv_lookup` | Keep | Reliable for known problems; blind in the first hours of an attack (about 11.5 hours for litellm). |
| `typosquat_check` | Keep | Low noise after tuning (0.6%); a similar name alone never blocks. |
| `diff_versions` | Keep | The strongest day-one signal (litellm's `.pth` start-up hook), and the basis for weighing static findings. |
| `static_scan` | Keep, weighed | Too noisy on its own (15% of top packages), useful once weighed by whether the code is new. Also the slowest check. |

No check was too noisy or unreliable to keep.

## 6. Security limitations, and blockers for Phase 2

**Known limitations today:**
- **No sandbox.** Behaviour that only shows at runtime isn't observed.
- **Native Windows is unsafe, not just unsupported.** `static_scan` extracts untrusted archives to
  disk, and the extraction is hardened for Unix paths only. On native Windows it doesn't defend
  against reserved device names (`CON`, `NUL`, `AUX.py`), names ending in dots or spaces, NTFS
  alternate data streams (`setup.py:hidden`), or names that differ only in case. Stopping a stuck
  scanner uses Unix process groups. There's no refusal: running natively on Windows is unsafe,
  and the README says to use WSL. Phase 2's remote servers run on Linux.
- **GuardDog runs on hostile files** as a separate process, with a timeout, an output cap and a
  clean environment, but without network or filesystem isolation of its own.
- **Provenance is trusted from PyPI.** Attestations are read as PyPI verified them, not
  re-verified cryptographically.
- **Prompt injection.** Package text reaches the model only inside labelled, length-capped
  `untrusted_content` fields, and the descriptions and prompt say to treat it as data. That
  depends on the client's model honouring it. Claude did in both tests.
- **Jobs have unguessable IDs but no owner**: fine for one local user, not for many.

**Must be solved before exposing DepScout remotely (Phase 2):**
1. **Login and authorisation:** OAuth (Keycloak), enforcing the scopes that are now only tags,
   and job ownership per caller. Confirm FastMCP 4's OAuth pieces (ADR-0002).
2. **A shared job runner (Redis)**, so jobs survive restarts and work across server processes, as
   Claude Desktop's two copies already showed.
3. **Rate limits and quotas.** One assessment can download two releases of up to 100 MB each, so
   unlimited requests are a denial-of-service risk. Concurrency is limited per server (4 jobs),
   not per user.
4. **Resource isolation** for downloads, extraction and GuardDog: container limits and disk
   quotas.
5. **Caching release files.** The diff and the scan download the same file separately today.

## 7. What Phase 2 carries forward

- The blockers in section 6.
- **Make the evidence links appear without the prompt**, for example a sentence in
  `assess_package`'s description asking for linked evidence: a deliberate contract change.
- **Grow the labelled set:** more known-good packages (including platform-specific ones like
  pillow), malicious samples from public research datasets (as data only), and a short-name
  typosquat case.
- **Native MCP tasks** only once a target client advertises them; Claude Desktop doesn't today.
- **Revisit** if the larger labelled set shows the core signals failing to separate suspicious
  from known-good releases.
