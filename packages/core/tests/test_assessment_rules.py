"""The outcome rules, tested on hand-built check results (no network, no downloads)."""

from datetime import UTC, datetime
from typing import Any, Literal

import pytest

from depscout_core.analysis.static_scan import ScanReport, ScanRisk
from depscout_core.assessment.rules import AssessmentChecks, decide
from depscout_core.models import (
    CheckResult,
    CheckStatus,
    Confidence,
    Evidence,
    Finding,
    Outcome,
    Severity,
    UntrustedContent,
)
from depscout_core.registry.artifacts import ArtifactInfo
from depscout_core.registry.diff import DiffReport, FileChange
from depscout_core.registry.provenance import ProvenanceReport, VersionProvenance

NOW = datetime(2026, 10, 21, tzinfo=UTC)
WHEEL = "demo-1.1-py3-none-any.whl"
SDIST = "demo-1.1.tar.gz"
CHECKS = {
    "metadata": "get_package_metadata",
    "versions": "list_versions",
    "typosquat": "typosquat_check",
    "osv": "osv_lookup",
    "provenance": "check_provenance",
    "diff": "diff_versions",
    "static_scan": "static_scan",
}


def finding(
    code: str,
    severity: Severity = Severity.HIGH,
    confidence: Confidence = Confidence.MEDIUM,
    title: str | None = None,
) -> Finding:
    evidence = Evidence(source="https://example.test", retrieved_at=NOW, observation="seen")
    return Finding(
        code=code,
        title=title or code,
        severity=severity,
        confidence=confidence,
        evidence=(evidence,),
    )


def result(
    field: str,
    *findings: Finding,
    status: CheckStatus = CheckStatus.COMPLETED,
    data: Any = None,
) -> CheckResult[Any]:
    reason = None if status is CheckStatus.COMPLETED else f"{field} did not finish"
    return CheckResult(
        check=CHECKS[field], status=status, reason=reason, data=data, findings=findings
    )


def checks(**results: CheckResult[Any]) -> AssessmentChecks:
    return AssessmentChecks(**{field: results.get(field, result(field)) for field in CHECKS})


def artifact(filename: str) -> ArtifactInfo:
    return ArtifactInfo(
        version="1.1",
        filename=filename,
        package_type="wheel" if filename.endswith(".whl") else "sdist",
        size=1,
        sha256="a" * 64,
        url=f"https://files.example/{filename}",
    )


def diff(
    changes: dict[str, Literal["added", "removed", "modified"]],
    *,
    to_file: str = WHEEL,
    truncated: bool = False,
) -> CheckResult[DiffReport]:
    report = DiffReport(
        name="demo",
        from_version="1.0",
        to_version="1.1",
        from_artifact=artifact(to_file.replace("1.1", "1.0")),
        to_artifact=artifact(to_file),
        added=0,
        removed=0,
        modified=0,
        unchanged=10,
        changes=tuple(
            FileChange(path=path, change=change, size_before=1, size_after=1)
            for path, change in changes.items()
        ),
        changes_truncated=truncated,
        startup_hooks=(),
        entry_points_added=(),
    )
    return result("diff", data=report)


def scan(
    rule: str, file: str, *, artifact_name: str = WHEEL, confidence: Confidence = Confidence.MEDIUM
) -> CheckResult[ScanReport]:
    """A static_scan result with one risk of ``rule`` in ``file``, and its finding."""
    risk = ScanRisk(
        rule=rule,
        risk="risk",
        severity=Severity.HIGH,
        tactics=(),
        artifact=artifact_name,
        file=file,
        line=1,
        code=UntrustedContent.wrap("x()", source="test"),
        counted=True,
    )
    report = ScanReport(
        name="demo",
        version="1.1",
        artifacts=(artifact(artifact_name),),
        risk_label="high_risk",
        risk_score=8.0,
        risks=(risk,),
        risks_truncated=False,
        capabilities={},
    )
    code = "static." + rule.replace("-", "_")
    return result("static_scan", finding(code, Severity.HIGH, confidence), data=report)


def provenance(history: Literal["consistent", "deviation", "unverifiable"]) -> CheckResult[Any]:
    target = VersionProvenance(
        version="1.1", uploaded_at=NOW, attested=False, publisher=None, tagged=None, tag=None
    )
    report = ProvenanceReport(
        name="demo",
        version="1.1",
        target=target,
        previous=(),
        claimed_repository_url=None,
        tag_repository=None,
        history=history,
    )
    found = (finding("provenance.attestation_missing"),) if history == "deviation" else ()
    return result("provenance", *found, data=report)


# --- Clean and incomplete -------------------------------------------------------------------


def test_nothing_found_is_no_blocking_findings_and_not_a_guarantee() -> None:
    decision = decide(checks())
    assert decision.outcome is Outcome.NO_BLOCKING_FINDINGS
    assert "not a safety guarantee" in decision.rationale
    assert decision.reasons == () and decision.findings == ()


@pytest.mark.parametrize("field", ["osv", "diff", "static_scan"])
@pytest.mark.parametrize(
    "status", [CheckStatus.FAILED, CheckStatus.SKIPPED, CheckStatus.INCONCLUSIVE]
)
def test_an_incomplete_essential_check_needs_review(field: str, status: CheckStatus) -> None:
    decision = decide(checks(**{field: result(field, status=status)}))
    assert decision.outcome is Outcome.NEEDS_REVIEW
    assert decision.reasons[0].rule == "check_incomplete"
    assert CHECKS[field] in decision.rationale


def test_an_incomplete_supporting_check_is_noted_but_not_decisive() -> None:
    decision = decide(checks(provenance=result("provenance", status=CheckStatus.FAILED)))
    assert decision.outcome is Outcome.NO_BLOCKING_FINDINGS
    assert decision.notes == ("check_provenance failed: provenance did not finish",)


# --- Blocking findings ----------------------------------------------------------------------


def test_malicious_advisory_is_avoid_even_when_other_checks_failed() -> None:
    decision = decide(
        checks(
            osv=result(
                "osv", finding("vuln.malicious_package", Severity.CRITICAL, Confidence.HIGH)
            ),
            static_scan=result("static_scan", status=CheckStatus.FAILED),
        )
    )
    assert decision.outcome is Outcome.AVOID
    assert [r.rule for r in decision.reasons] == ["malicious_advisory", "check_incomplete"]
    assert "1 less severe reason also applies" in decision.rationale


@pytest.mark.parametrize(
    ("confidence", "expected"),
    [(Confidence.HIGH, Outcome.AVOID), (Confidence.MEDIUM, Outcome.ADOPT_WITH_CAUTION)],
)
def test_critical_finding_is_avoid_only_with_high_confidence(
    confidence: Confidence, expected: Outcome
) -> None:
    osv = result("osv", finding("vuln.known_vulnerability", Severity.CRITICAL, confidence))
    assert decide(checks(osv=osv)).outcome is expected


@pytest.mark.parametrize(
    ("confidence", "expected"),
    [(Confidence.HIGH, Outcome.AVOID), (Confidence.MEDIUM, Outcome.ADOPT_WITH_CAUTION)],
)
def test_new_startup_hook_is_avoid_when_it_looks_deliberate(
    confidence: Confidence, expected: Outcome
) -> None:
    hook = result("diff", finding("startup.pth_import", Severity.HIGH, confidence))
    assert decide(checks(diff=hook)).outcome is expected


def test_missing_package_is_avoid_and_reported_once() -> None:
    missing = finding(
        "registry.version_not_found", Severity.HIGH, Confidence.HIGH, "demo has no release 9.9"
    )
    decision = decide(
        checks(
            provenance=result("provenance", missing),
            diff=result("diff", missing),
            static_scan=result("static_scan", missing),
        )
    )
    assert decision.outcome is Outcome.AVOID
    assert len(decision.reasons) == 1
    assert decision.reasons[0].findings == (
        "check_provenance: registry.version_not_found",
        "diff_versions: registry.version_not_found",
        "static_scan: registry.version_not_found",
    )


# --- Caution and no effect ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("severity", "confidence", "expected"),
    [
        (Severity.HIGH, Confidence.MEDIUM, Outcome.ADOPT_WITH_CAUTION),
        (Severity.MEDIUM, Confidence.HIGH, Outcome.ADOPT_WITH_CAUTION),
        (Severity.HIGH, Confidence.LOW, Outcome.NO_BLOCKING_FINDINGS),  # a hint, not evidence
        (Severity.LOW, Confidence.HIGH, Outcome.NO_BLOCKING_FINDINGS),  # minor if true
    ],
)
def test_caution_needs_medium_severity_and_medium_confidence(
    severity: Severity, confidence: Confidence, expected: Outcome
) -> None:
    typo = result("typosquat", finding("typosquat.similar_name", severity, confidence))
    decision = decide(checks(typosquat=typo))
    assert decision.outcome is expected
    assert decision.findings[0].effect is (
        None if expected is Outcome.NO_BLOCKING_FINDINGS else expected
    )


# --- Static findings weighed by the diff ----------------------------------------------------


def test_static_finding_in_an_unchanged_file_is_weak_on_its_own() -> None:
    decision = decide(
        checks(
            static_scan=scan("threat-runtime-obfuscation-base64exec", "demo/old.py"),
            diff=diff({"demo/other.py": "modified"}),
        )
    )
    assert decision.outcome is Outcome.NO_BLOCKING_FINDINGS
    weighed = decision.findings[0]
    assert weighed.in_changed_file == "no"
    assert weighed.confidence is Confidence.MEDIUM and weighed.weighed_confidence is Confidence.LOW
    assert weighed.effect is None


@pytest.mark.parametrize("change", ["added", "modified"])
def test_static_finding_in_a_changed_file_counts(
    change: Literal["added", "removed", "modified"],
) -> None:
    decision = decide(
        checks(
            static_scan=scan("threat-runtime-obfuscation-base64exec", "demo/proxy.py"),
            diff=diff({"demo/proxy.py": change}),
        )
    )
    assert decision.outcome is Outcome.ADOPT_WITH_CAUTION
    assert decision.findings[0].in_changed_file == "yes"


def test_sdist_paths_are_matched_without_their_top_folder() -> None:
    decision = decide(
        checks(
            static_scan=scan(
                "threat-setup-network-in-install", "demo-1.1/setup.py", artifact_name=SDIST
            ),
            diff=diff({"setup.py": "modified"}, to_file=SDIST),
        )
    )
    assert decision.findings[0].in_changed_file == "yes"


def test_unusual_archive_layout_cannot_make_a_new_file_look_old() -> None:
    # An sdist with several top folders: diff_versions keeps full paths, and so must we.
    decision = decide(
        checks(
            static_scan=scan(
                "threat-runtime-obfuscation-base64exec", "extra/evil.py", artifact_name=SDIST
            ),
            diff=diff({"extra/evil.py": "added"}, to_file=SDIST),
        )
    )
    assert decision.findings[0].in_changed_file == "yes"


@pytest.mark.parametrize(
    "diff_result",
    [
        diff({"a.py": "modified"}, truncated=True),  # the file may be in the part left out
        diff({}, to_file="demo-1.1-cp312-cp312-manylinux_x86_64.whl"),  # another file compared
        result("diff", status=CheckStatus.SKIPPED),  # e.g. a first release
    ],
)
def test_static_finding_counts_in_full_when_we_cannot_tell(
    diff_result: CheckResult[DiffReport],
) -> None:
    decision = decide(
        checks(
            static_scan=scan("threat-runtime-obfuscation-base64exec", "demo/x.py"), diff=diff_result
        )
    )
    weighed = decision.findings[0]
    assert weighed.in_changed_file == "unknown"
    assert weighed.weighed_confidence is Confidence.MEDIUM
    assert weighed.effect is Outcome.ADOPT_WITH_CAUTION


# --- Signals that only block together -------------------------------------------------------


def test_suspicious_new_code_plus_provenance_deviation_is_avoid() -> None:
    new_code: dict[str, CheckResult[Any]] = dict(
        static_scan=scan("threat-runtime-obfuscation-base64exec", "demo/proxy.py"),
        diff=diff({"demo/proxy.py": "modified"}),
    )
    alone = decide(checks(**new_code, provenance=provenance("unverifiable")))
    together = decide(checks(**new_code, provenance=provenance("deviation")))
    assert alone.outcome is Outcome.ADOPT_WITH_CAUTION
    assert together.outcome is Outcome.AVOID
    assert together.reasons[0].rule == "suspicious_change_without_provenance"
    assert together.reasons[0].findings == (
        "static_scan: static.threat_runtime_obfuscation_base64exec",
        "check_provenance: provenance.attestation_missing",
    )


def test_a_routine_workflow_rename_does_not_count_as_a_deviation() -> None:
    renamed = finding("provenance.publisher_changed", Severity.HIGH, Confidence.LOW)
    decision = decide(
        checks(
            static_scan=scan("threat-runtime-obfuscation-base64exec", "demo/proxy.py"),
            diff=diff({"demo/proxy.py": "modified"}),
            provenance=result("provenance", renamed),
        )
    )
    assert decision.outcome is Outcome.ADOPT_WITH_CAUTION


def test_provenance_deviation_with_only_old_code_is_caution() -> None:
    decision = decide(
        checks(
            static_scan=scan("threat-runtime-obfuscation-base64exec", "demo/old.py"),
            diff=diff({"demo/other.py": "modified"}),
            provenance=provenance("deviation"),
        )
    )
    assert decision.outcome is Outcome.ADOPT_WITH_CAUTION


# --- Determinism and size -------------------------------------------------------------------


def test_same_check_results_give_the_same_decision() -> None:
    inputs = checks(
        osv=result("osv", finding("vuln.known_vulnerability", Severity.HIGH, Confidence.HIGH)),
        static_scan=result("static_scan", status=CheckStatus.INCONCLUSIVE),
    )
    rebuilt = AssessmentChecks.model_validate_json(inputs.model_dump_json())
    assert decide(inputs) == decide(rebuilt)


def test_rationale_stays_within_its_limit() -> None:
    many = [finding(f"vuln.v{i}", Severity.CRITICAL, Confidence.HIGH, "x" * 190) for i in range(40)]
    decision = decide(checks(osv=result("osv", *many)))
    assert decision.outcome is Outcome.AVOID
    assert len(decision.rationale) <= 1000
    assert "and 35 more" in decision.rationale
