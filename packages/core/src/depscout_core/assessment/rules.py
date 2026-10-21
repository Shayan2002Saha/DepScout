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
- ``critical_finding`` (avoid): any critical finding with high confidence.
- ``suspicious_change_without_provenance`` (avoid): suspicious code new in this release *and*
  the release broke the project's own provenance pattern (a deviation of at least medium
  confidence: a routine workflow rename does not count).
- ``check_incomplete`` (needs_review): an essential check (OSV, diff, static scan) failed, was
  skipped or was inconclusive.
- ``risk_finding`` (adopt_with_caution): any finding of medium or higher severity with medium
  or higher confidence.

``static_scan`` findings are weighed by ``diff_versions``: GuardDog's broad rules match ordinary
code in popular packages, so a finding only in files *unchanged* since the previous release is
weak on its own and counts with low confidence. In a new or modified file (or when we can't
tell) it counts as reported.
"""

from collections.abc import Iterator
from typing import Any, Literal

from pydantic import Field

from depscout_core.analysis.static_scan import ScanReport, finding_code
from depscout_core.analysis.typosquat import TyposquatReport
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
from depscout_core.registry.diff import DiffReport, comparable_path
from depscout_core.registry.metadata import PackageMetadata, VersionList
from depscout_core.registry.provenance import DEVIATION_CODES, ProvenanceReport
from depscout_core.vuln.osv import OsvReport

RULES_VERSION = "1"
ESSENTIAL_CHECKS = ("osv_lookup", "diff_versions", "static_scan")
STRICTNESS = (
    Outcome.NO_BLOCKING_FINDINGS,
    Outcome.ADOPT_WITH_CAUTION,
    Outcome.NEEDS_REVIEW,
    Outcome.AVOID,
)
_SEVERITY_RANK = list(Severity)
_CONFIDENCE_RANK = list(Confidence)
NOT_FOUND_CODES = frozenset({"registry.not_found", "registry.version_not_found"})
# Diff findings about code that runs on install, at start-up or as a command.
_RUNS_CODE_PREFIXES = ("startup.", "install.", "entry_points.")

ChangeState = Literal["yes", "no", "unknown"]


class AssessmentChecks(StrictModel):
    """Every check's full result, in the order they are weighed."""

    metadata: CheckResult[PackageMetadata]
    versions: CheckResult[VersionList]
    typosquat: CheckResult[TyposquatReport]
    osv: CheckResult[OsvReport]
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
        description="As the rules counted it (lower for static findings in unchanged files)."
    )
    in_changed_file: ChangeState | None = Field(
        description=(
            "static_scan only: is the code in a file added or modified in this release, "
            "according to diff_versions? 'unknown' counts like 'yes'."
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


def decide(checks: AssessmentChecks) -> Decision:
    """Apply the rules. The same check results always give the same decision."""
    weighed = [_weigh(check, finding, checks) for check, finding in _findings(checks)]
    reasons: list[Reason] = []
    effects: list[Outcome | None] = []
    not_found_seen: set[str] = set()

    for item in weighed:
        ref = f"{item.check}: {item.code}"
        rule = _finding_rule(item)
        if rule is None:
            effects.append(None)
            continue
        name, outcome, explanation = rule
        effects.append(outcome)
        if name == "not_on_pypi":  # every check reports the same missing package once
            if item.title in not_found_seen:
                _attach(reasons, name, item.title, ref)
                continue
            not_found_seen.add(item.title)
        reasons.append(Reason(rule=name, outcome=outcome, explanation=explanation, findings=(ref,)))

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
    for result in checks.all():
        if result.status is CheckStatus.COMPLETED:
            continue
        line = f"{result.check} {result.status.value}: {result.reason}"[:MAX_TEXT_LENGTH]
        if result.check in ESSENTIAL_CHECKS:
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
    if item.code in NOT_FOUND_CODES:
        return (
            "not_on_pypi",
            Outcome.AVOID,
            f"{item.title}; depending on a name that doesn't exist invites someone to register it",
        )
    if item.code == "vuln.malicious_package":
        return ("malicious_advisory", Outcome.AVOID, f"OSV: {item.title}")
    if item.code.startswith("startup.") and item.weighed_confidence is Confidence.HIGH:
        return ("startup_hook", Outcome.AVOID, item.title)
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
        and item.in_changed_file == "yes"
        and _SEVERITY_RANK.index(item.severity) >= _SEVERITY_RANK.index(Severity.HIGH)
    )


def _attach(reasons: list[Reason], rule: str, title: str, ref: str) -> None:
    for index, reason in enumerate(reasons):
        if reason.rule == rule and reason.explanation.startswith(title):
            reasons[index] = reason.model_copy(update={"findings": (*reason.findings, ref)})
            return


# --- Weighing static findings by the diff ---------------------------------------------------


def _findings(checks: AssessmentChecks) -> Iterator[tuple[CheckResult[Any], Finding]]:
    for result in checks.all():
        for finding in result.findings:
            yield result, finding


def _weigh(result: CheckResult[Any], finding: Finding, checks: AssessmentChecks) -> WeighedFinding:
    changed: ChangeState | None = None
    confidence = finding.confidence
    if result.check == "static_scan" and finding.code.startswith("static."):
        changed = _change_state(finding.code, checks.static_scan.data, checks.diff.data)
        if changed == "no":
            confidence = Confidence.LOW
    return WeighedFinding(
        check=result.check,
        code=finding.code,
        title=finding.title,
        severity=finding.severity,
        confidence=finding.confidence,
        weighed_confidence=confidence,
        in_changed_file=changed,
        effect=None,
    )


def _change_state(code: str, scan: ScanReport | None, diff: DiffReport | None) -> ChangeState:
    """Is any place this static finding was seen in a file new or modified in this release?"""
    if scan is None or diff is None or diff.to_version != scan.version:
        return "unknown"
    places = [r for r in scan.risks if r.counted and finding_code(r.rule) == code]
    if not places:  # left out of the report by its size cap
        return "unknown"
    changed = {c.path for c in diff.changes if c.change != "removed"}
    states: set[ChangeState] = set()
    for risk in places:
        if risk.artifact != diff.to_artifact.filename:
            states.add("unknown")  # the diff compared a different file of this release
            continue
        wheel = diff.to_artifact.package_type == "wheel"
        # Both forms, so an archive with an unusual layout can't make a new file look old.
        if {risk.file, comparable_path(risk.file, wheel=wheel)} & changed:
            states.add("yes")
        elif diff.changes_truncated:
            states.add("unknown")
        else:
            states.add("no")
    return "yes" if "yes" in states else "unknown" if "unknown" in states else "no"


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
