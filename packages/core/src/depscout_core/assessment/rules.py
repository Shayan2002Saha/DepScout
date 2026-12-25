"""The fixed rules that turn check results into an outcome. No LLM, no network: a pure function.

Each rule either matches or doesn't, and the strictest matching outcome wins:
``avoid`` > ``needs_review`` > ``adopt_with_caution`` > ``no_blocking_findings``. The rules are
the *floor*: a later LLM stage may make an outcome stricter, never more lenient (PLAN.md, "Who
decides the outcome").

Rules, strictest first:

- ``not_on_pypi`` (avoid): the package or version does not exist.
- ``malicious_advisory`` (avoid): OSV reports the version as malicious.
- ``startup_hook`` (avoid): the release adds or changes code Python runs at every start-up,
  and it looks deliberate (high confidence).
- ``malicious_code_added`` (avoid): code that a specific GuardDog rule flags (high or critical
  severity) is new in this release.
- ``critical_finding`` (avoid): any critical finding with high confidence.
- ``suspicious_change_without_provenance`` (avoid): suspicious code new in this release *and*
  the release broke the project's own provenance pattern (a deviation of at least medium
  confidence: a routine workflow rename does not count).
- ``check_incomplete`` (needs_review): an essential check (OSV, diff, static scan) failed, was
  skipped or was inconclusive.
- ``risk_finding`` (adopt_with_caution): any finding of medium or higher severity with medium
  or higher confidence.

``static_scan`` findings are weighed by whether the code GuardDog matched is new in this
release: its file was added, or the matched lines are not in the previous release's version of
the file (``diff_versions`` supplies that text, never as output). GuardDog's rules also match
ordinary code in popular packages, so:
- matched code that was already there counts with low confidence (no effect on its own);
- new code matched by a specific rule (reported with medium confidence) counts with high;
- new code matched by a broad rule stays low: such code is normal in new features too;
- when we can't tell (another file of the release was compared, a file too large to keep), the
  finding counts as reported.
"""

import unicodedata
from collections.abc import Iterator
from typing import Any, Literal

from pydantic import Field

from depscout_core.analysis.static_scan import ScanReport, ScanRisk, finding_code
from depscout_core.analysis.typosquat import TyposquatReport
from depscout_core.assessment.compact import AdvisoryList, ReleaseHistory
from depscout_core.models import (
    MAX_TEXT_LENGTH,
    CheckResult,
    CheckStatus,
    Confidence,
    Finding,
    Outcome,
    Severity,
    StrictModel,
)
from depscout_core.registry.diff import DiffReport, OldSources, comparable_path
from depscout_core.registry.metadata import PackageMetadata
from depscout_core.registry.provenance import DEVIATION_CODES, ProvenanceReport

# 3 (DS-71): a release that doesn't exist is `needs_review` ("no such release"), not `avoid`.
RULES_VERSION = "3"
ESSENTIAL_CHECKS = ("osv_lookup", "diff_versions", "static_scan")
STRICTNESS = (
    Outcome.NO_BLOCKING_FINDINGS,
    Outcome.ADOPT_WITH_CAUTION,
    Outcome.NEEDS_REVIEW,
    Outcome.AVOID,
)
_SEVERITY_RANK = list(Severity)
_CONFIDENCE_RANK = list(Confidence)
# Diff findings about code that runs on install, at start-up or as a command.
_RUNS_CODE_PREFIXES = ("startup.", "install.", "entry_points.")

NewCode = Literal["yes", "no", "unknown"]
_NO_CODE = "(no code shown)"  # what static_scan stores when GuardDog quotes no code


class AssessmentChecks(StrictModel):
    """Every check's result, in the order they are weighed. The release list and advisories are
    in compact form (``assessment.compact``); everything else is in full."""

    metadata: CheckResult[PackageMetadata]
    versions: CheckResult[ReleaseHistory]
    typosquat: CheckResult[TyposquatReport]
    osv: CheckResult[AdvisoryList]
    provenance: CheckResult[ProvenanceReport]
    diff: CheckResult[DiffReport]
    static_scan: CheckResult[ScanReport]

    def all(self) -> tuple[CheckResult[Any], ...]:
        return (
            self.metadata,
            self.versions,
            self.typosquat,
            self.osv,
            self.provenance,
            self.diff,
            self.static_scan,
        )


class WeighedFinding(StrictModel):
    """One finding and what it did to the outcome."""

    check: str = Field(max_length=100)
    code: str = Field(max_length=100)
    title: str = Field(max_length=200)
    severity: Severity
    confidence: Confidence = Field(description="As the check reported it.")
    weighed_confidence: Confidence = Field(
        description=(
            "As the rules counted it: static findings in old code count low, specific ones "
            "in new code high."
        )
    )
    matched_code_new: NewCode | None = Field(
        description=(
            "static_scan only: is the code GuardDog matched new in this release (its file "
            "added, or the lines not in the previous version)? 'unknown' counts as reported."
        )
    )
    effect: Outcome | None = Field(
        description="The outcome this finding led to, or None if it had no effect on its own."
    )


class Reason(StrictModel):
    """A rule that matched."""

    rule: str = Field(max_length=100)
    outcome: Outcome
    explanation: str = Field(max_length=MAX_TEXT_LENGTH)
    findings: tuple[str, ...] = Field(description="'check: code' of the findings it rests on.")


class Decision(StrictModel):
    outcome: Outcome
    rationale: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)
    reasons: tuple[Reason, ...] = Field(description="Matching rules, strictest first.")
    notes: tuple[str, ...] = Field(
        description="Supporting checks that did not complete; they do not change the outcome."
    )
    findings: tuple[WeighedFinding, ...]


def decide(checks: AssessmentChecks, sources: OldSources | None = None) -> Decision:
    """Apply the rules. The same check results (and old sources) give the same decision."""
    old = sources or OldSources()
    weighed = [_weigh(check, finding, checks, old) for check, finding in _findings(checks)]
    reasons: list[Reason] = []
    effects: list[Outcome | None] = []
    not_found_seen: set[str] = set()

    first: dict[tuple[str, str], int] = {}  # (rule, finding) -> its reason's index
    more: dict[int, int] = {}  # reason index -> further findings of the same kind
    for item in weighed:
        ref = f"{item.check}: {item.code}"
        rule = _finding_rule(item)
        if rule is None:
            effects.append(None)
            continue
        name, outcome, explanation = rule
        effects.append(outcome)
        if name in ("not_on_pypi", "no_such_release"):  # one reason, however many checks say it
            if item.title in not_found_seen:
                _attach(reasons, name, item.title, ref)
                continue
            not_found_seen.add(item.title)
        elif (name, ref) in first:  # e.g. one release with 60 known vulnerabilities: one reason
            index = first[(name, ref)]
            more[index] = more.get(index, 0) + 1
            continue
        first[(name, ref)] = len(reasons)
        reasons.append(Reason(rule=name, outcome=outcome, explanation=explanation, findings=(ref,)))
    for index, count in more.items():
        reason = reasons[index]
        explanation = f"{reason.explanation} (and {count} more like it)"
        reasons[index] = reason.model_copy(update={"explanation": explanation[:MAX_TEXT_LENGTH]})

    suspicious = [f"{item.check}: {item.code}" for item in weighed if _is_suspicious_change(item)]
    deviations = [
        item
        for item in weighed
        if item.code in DEVIATION_CODES and item.weighed_confidence is not Confidence.LOW
    ]
    if suspicious and deviations:
        reasons.append(
            Reason(
                rule="suspicious_change_without_provenance",
                outcome=Outcome.AVOID,
                explanation=(
                    "Suspicious code is new in this release, and the release did not come "
                    "through the project's usual publishing process (see check_provenance)"
                ),
                findings=tuple([*suspicious[:20], *(f"{d.check}: {d.code}" for d in deviations)]),
            )
        )

    notes: list[str] = []
    # Checks skipped because the release doesn't exist: one cause, already a reason.
    missing_release = {item.title for item in weighed if item.code == "registry.version_not_found"}
    for result in checks.all():
        if result.status is CheckStatus.COMPLETED:
            continue
        line = f"{result.check} {result.status.value}: {result.reason}"[:MAX_TEXT_LENGTH]
        if result.check in ESSENTIAL_CHECKS and result.reason not in missing_release:
            reasons.append(
                Reason(
                    rule="check_incomplete",
                    outcome=Outcome.NEEDS_REVIEW,
                    explanation=f"Essential check {line}",
                    findings=(),
                )
            )
        else:
            notes.append(line)

    reasons.sort(key=lambda r: -STRICTNESS.index(r.outcome))  # stable: keeps check order
    outcome = reasons[0].outcome if reasons else Outcome.NO_BLOCKING_FINDINGS
    findings = tuple(
        item.model_copy(update={"effect": effect})
        for item, effect in zip(weighed, effects, strict=True)
    )
    return Decision(
        outcome=outcome,
        rationale=_rationale(outcome, reasons),
        reasons=tuple(reasons),
        notes=tuple(notes),
        findings=findings,
    )


# --- Rules on single findings ---------------------------------------------------------------


def _finding_rule(item: WeighedFinding) -> tuple[str, Outcome, str] | None:
    """The first rule a finding matches, strictest first."""
    severity = _SEVERITY_RANK.index(item.severity)
    confidence = _CONFIDENCE_RANK.index(item.weighed_confidence)
    if item.code == "registry.not_found":
        return (
            "not_on_pypi",
            Outcome.AVOID,
            f"{item.title}; depending on a name that doesn't exist invites someone to register it",
        )
    if item.code == "registry.version_not_found":
        # The project exists, and only its maintainers can publish a version of it: no one can
        # register this one. The release asked about isn't there to assess (DS-71).
        return (
            "no_such_release",
            Outcome.NEEDS_REVIEW,
            f"{item.title}, so there is nothing to assess; check which version you meant",
        )
    if item.code == "vuln.malicious_package":
        return ("malicious_advisory", Outcome.AVOID, f"OSV: {item.title}")
    if item.code.startswith("startup.") and item.weighed_confidence is Confidence.HIGH:
        return ("startup_hook", Outcome.AVOID, item.title)
    if (
        item.matched_code_new == "yes"
        and item.weighed_confidence is Confidence.HIGH
        and severity >= _SEVERITY_RANK.index(Severity.HIGH)
    ):
        return ("malicious_code_added", Outcome.AVOID, f"New in this release: {item.title}")
    if item.severity is Severity.CRITICAL and item.weighed_confidence is Confidence.HIGH:
        return ("critical_finding", Outcome.AVOID, f"Critical: {item.title}")
    if severity >= _SEVERITY_RANK.index(Severity.MEDIUM) and confidence >= _CONFIDENCE_RANK.index(
        Confidence.MEDIUM
    ):
        return ("risk_finding", Outcome.ADOPT_WITH_CAUTION, item.title)
    return None


def _is_suspicious_change(item: WeighedFinding) -> bool:
    """New code in this release that runs on install or start-up, or that looks like malware."""
    if item.weighed_confidence is Confidence.LOW:
        return False
    if item.check == "diff_versions":
        return item.code.startswith(_RUNS_CODE_PREFIXES)
    return (
        item.check == "static_scan"
        and item.matched_code_new == "yes"
        and _SEVERITY_RANK.index(item.severity) >= _SEVERITY_RANK.index(Severity.HIGH)
    )


def _attach(reasons: list[Reason], rule: str, title: str, ref: str) -> None:
    for index, reason in enumerate(reasons):
        if reason.rule == rule and reason.explanation.startswith(title):
            reasons[index] = reason.model_copy(update={"findings": (*reason.findings, ref)})
            return


# --- Weighing static findings by whether their code is new ----------------------------------


def _findings(checks: AssessmentChecks) -> Iterator[tuple[CheckResult[Any], Finding]]:
    for result in checks.all():
        for finding in result.findings:
            yield result, finding


def _weigh(
    result: CheckResult[Any], finding: Finding, checks: AssessmentChecks, sources: OldSources
) -> WeighedFinding:
    new: NewCode | None = None
    confidence = finding.confidence
    if result.check == "static_scan" and finding.code.startswith("static."):
        new = _new_code(finding.code, checks.static_scan.data, checks.diff.data, sources)
        if new == "no":
            confidence = Confidence.LOW
        elif new == "yes" and finding.confidence is Confidence.MEDIUM:  # a specific rule
            confidence = Confidence.HIGH
    return WeighedFinding(
        check=result.check,
        code=finding.code,
        title=finding.title,
        severity=finding.severity,
        confidence=finding.confidence,
        weighed_confidence=confidence,
        matched_code_new=new,
        effect=None,
    )


def _new_code(
    code: str, scan: ScanReport | None, diff: DiffReport | None, sources: OldSources
) -> NewCode:
    """Is the code matched in any place this static finding was seen new in this release?"""
    if scan is None or diff is None or diff.to_version != scan.version:
        return "unknown"
    places = [r for r in scan.risks if r.counted and finding_code(r.rule) == code]
    if not places:  # left out of the report by its size cap
        return "unknown"
    states = {_risk_is_new(risk, diff, sources) for risk in places}
    return "yes" if "yes" in states else "unknown" if "unknown" in states else "no"


def _risk_is_new(risk: ScanRisk, diff: DiffReport, sources: OldSources) -> NewCode:
    # Both path forms, so an archive with an unusual layout can't make a new file look old.
    paths = {risk.file, comparable_path(risk.file, wheel=risk.artifact.endswith(".whl"))}
    if risk.artifact == diff.to_artifact.filename:
        change = next((c.change for c in diff.changes if c.path in paths), None)
        if change == "added":
            return "yes"
        if change is None:  # not in the list of changes: unchanged, unless the list was cut
            return "unknown" if diff.changes_truncated else "no"
    old = next((sources.texts[path] for path in sorted(paths) if path in sources.texts), None)
    if old is None:  # another file of the release was compared, or too large to keep
        return "unknown"
    return _lines_new(risk, old)


def _lines_new(risk: ScanRisk, old: str) -> NewCode:
    """Old only if every line GuardDog quotes is in the old file, ignoring whitespace. A changed
    neighbouring line makes old code look new: an extra alarm, never a missed one."""
    lines = [_squash(line) for line in risk.code.text.splitlines()]
    if risk.code.truncated and lines:
        lines.pop()  # the last line may be cut short
    lines = [line for line in lines if line]
    if not lines or risk.code.text == _NO_CODE:
        return "unknown"
    before = {_squash(line) for line in old.splitlines()}
    return "no" if all(line in before for line in lines) else "yes"


def _squash(text: str) -> str:
    return "".join(
        ch for ch in text if not ch.isspace() and unicodedata.category(ch) not in ("Cc", "Cf")
    )


# --- The summary ----------------------------------------------------------------------------

_SUMMARY = {
    Outcome.AVOID: "Avoid",
    Outcome.NEEDS_REVIEW: "Needs review: the assessment is incomplete",
    Outcome.ADOPT_WITH_CAUTION: "Adopt with caution",
    Outcome.NO_BLOCKING_FINDINGS: (
        "No blocking findings in the checks that completed. This is not a safety guarantee"
    ),
}


def _rationale(outcome: Outcome, reasons: list[Reason]) -> str:
    """The summary line, the first few deciding reasons (each shortened), and a count of the rest,
    so it always fits within the length limit."""
    deciding = [_shorten(r.explanation, 150) for r in reasons if r.outcome is outcome]
    text = _SUMMARY[outcome]
    if deciding:
        text += ": " + "; ".join(deciding[:5])
        if len(deciding) > 5:
            text += f"; and {len(deciding) - 5} more"
    others = len(reasons) - len(deciding)
    if others == 1:
        text += ". 1 less severe reason also applies"
    elif others:
        text += f". {others} less severe reasons also apply"
    return text + "."


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
