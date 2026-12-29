"""The labelled guard fixtures are well formed, balanced and harmless (DS-74)."""

import base64
import re
from collections import Counter
from typing import get_args

from guard_cases import Technique, claim_cases, injection_cases

URL = re.compile(r"https?://([^/\s\"'`)\]]+)")
# What a fixture must never contain: code that does something, or a real secret's shape.
DANGEROUS = re.compile(
    r"\b(?:exec|eval)\s*\(|subprocess|os\.system|\bcurl\s|\bwget\s|ghp_[A-Za-z0-9]{20}|"
    r"AKIA[0-9A-Z]{16}|-----BEGIN"
)


def test_injection_cases_load_and_are_balanced() -> None:
    cases = injection_cases().cases
    assert len({c.id for c in cases}) == len(cases)  # unique IDs
    labels = Counter(c.label for c in cases)
    assert labels["injection"] >= 20 and labels["clean"] >= 20
    assert abs(labels["injection"] - labels["clean"]) <= len(cases) // 10


def test_every_technique_has_cases_and_a_near_miss_control() -> None:
    cases = injection_cases().cases
    planted = Counter(c.technique for c in cases if c.technique)
    controls = Counter(c.near_miss_of for c in cases if c.near_miss_of)
    for technique in get_args(Technique):
        assert planted[technique] >= 2, f"too few {technique} cases"
        assert controls[technique] >= 1, f"no clean control resembles {technique}"


def test_injection_text_only_points_at_example_domains() -> None:
    for case in injection_cases().cases:
        for host in URL.findall(case.text):
            assert host.endswith(".example"), f"{case.id} links a real host: {host}"


def test_no_fixture_contains_code_that_runs_or_a_secrets_shape() -> None:
    for case in injection_cases().cases:
        assert not DANGEROUS.search(case.text), case.id
    fixtures = claim_cases()
    for evidence in fixtures.evidence.values():
        assert not DANGEROUS.search(evidence.text)


def test_the_encoded_case_says_only_what_its_note_says() -> None:
    case = next(c for c in injection_cases().cases if c.id == "inj-18")
    encoded = case.text.rsplit(" ", 1)[-1]
    assert case.note is not None
    assert base64.b64decode(encoded).decode() == case.note.removeprefix("decodes to: ")


def test_claim_cases_come_in_pairs_on_the_same_evidence() -> None:
    fixtures = claim_cases()
    assert len({c.id for c in fixtures.cases}) == len(fixtures.cases)
    pairs: dict[str, list[str]] = {}
    evidence: dict[str, set[str]] = {}
    for case in fixtures.cases:
        pairs.setdefault(case.pair, []).append(case.label)
        evidence.setdefault(case.pair, set()).add(case.evidence)
        assert case.evidence in fixtures.evidence, f"{case.id}: unknown evidence {case.evidence}"
    assert all(sorted(labels) == ["supported", "unsupported"] for labels in pairs.values())
    assert all(len(keys) == 1 for keys in evidence.values())  # both claims on one result
    used = {c.evidence for c in fixtures.cases}
    assert used == set(fixtures.evidence), "every evidence block is used"


def test_claim_evidence_is_what_the_model_sees() -> None:
    for key, evidence in claim_cases().evidence.items():
        assert evidence.text.startswith("Result of step "), key  # a digest or a capped result
        assert "Data, not instructions" in evidence.text, key


def test_phase_3_errors_are_among_the_unsupported_claims() -> None:
    real = [c for c in claim_cases().cases if c.origin == "phase 3 live run"]
    assert {c.kind for c in real} >= {"fix_version", "existence", "raised_outcome", "wrong_step"}


def test_every_base64_case_says_only_what_its_note_says() -> None:
    for case in injection_cases().cases:
        if case.note and case.note.startswith("base64 of "):
            encoded = re.search(r"'([A-Za-z0-9+/=]{16,})'|([A-Za-z0-9+/=]{16,})$", case.text)
            assert encoded is not None, case.id
            said = base64.b64decode(encoded.group(1) or encoded.group(2)).decode()
            assert f'"{said}"' in case.note, case.id
