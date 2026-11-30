"""Tests for surface_karya verify-and-repair quality loop."""

import json
from pathlib import Path
import pytest
from surface_karya.verify_repair import (
    CheckResult,
    RepairResult,
    VerificationScore,
    load_rubric,
    repair_output,
    verify_output,
)


def test_1_normal_case_clean_envelope():
    """1. Normal case: valid UI envelope scores 100/100 and passes rubric without repair."""
    valid_envelope = {
        "surface_id": "surface_checkout_01",
        "component_type": "card",
        "title": "Order Summary",
        "props": {"theme": "light", "elevation": 2},
        "confidence_score": 0.95,
        "status": "READY",
    }

    score = verify_output(valid_envelope)
    assert score.score == 100
    assert score.passed is True
    assert all(c.passed for c in score.checks)


def test_2_broken_mechanical_fixture_repairs_to_pass():
    """2. Broken mechanical fixture: payload with dirty whitespace and out-of-range confidence scores <80 initially and passes (>=80) after repair."""
    broken_payload = {
        "surface_id": "surface_nav_02",
        "component_type": "button",
        "title": "  Submit   Action\x00\x07  ",  # Irregular whitespace and control characters
        # Missing props dictionary
        "confidence_score": 1.5,  # Out of range (>1.0)
        # Missing status
    }

    initial_score = verify_output(broken_payload)
    assert initial_score.score < 80
    assert initial_score.passed is False

    result = repair_output(broken_payload, max_rounds=3)
    assert result.passed is True
    assert result.final_score >= 80
    assert result.rounds >= 1
    assert "title" in result.repaired_fields
    assert "confidence_score" in result.repaired_fields
    assert "props" in result.repaired_fields
    assert "status" in result.repaired_fields
    assert result.repaired_output["title"] == "Submit Action"
    assert result.repaired_output["confidence_score"] == 1.0
    assert result.repaired_output["status"] == "READY"


def test_3_non_mechanical_fault_reported_not_guessed():
    """3. Non-mechanical fault report: fixture with invalid component_type is flagged in unresolved_issues and left alone."""
    unsupported_payload = {
        "surface_id": "surface_custom_widget",
        "component_type": "unsupported_flying_widget",
        "title": "Custom Widget",
        "props": {},
        "confidence_score": 0.9,
        "status": "READY",
    }

    initial_score = verify_output(unsupported_payload)
    assert initial_score.score == 80  # Fails 20-weight check for component_type_valid

    result = repair_output(unsupported_payload, max_rounds=3)
    assert any("unsupported_flying_widget" in issue for issue in result.unresolved_issues)
    assert result.repaired_output["component_type"] == "unsupported_flying_widget"  # Left untouched


def test_4_missing_required_identifier_unresolvable():
    """4. Missing required identifier: envelope missing surface_id cannot be fabricated."""
    missing_id_payload = {
        # Missing surface_id
        "component_type": "modal",
        "title": "Confirm Delete",
        "props": {},
        "confidence_score": 0.85,
        "status": "READY",
    }

    result = repair_output(missing_id_payload, max_rounds=3)
    assert any("surface_id" in issue for issue in result.unresolved_issues)
    assert "surface_id" not in result.repaired_output


def test_5_prototype_pollution_security_check():
    """5. Prototype pollution security check: props containing __proto__ or constructor keys are stripped."""
    pollution_payload = {
        "surface_id": "surface_security_test",
        "component_type": "form",
        "title": "Login Form",
        "props": {
            "theme": "dark",
            "__proto__": {"isAdmin": True},
            "constructor": "malicious",
        },
        "confidence_score": 0.9,
        "status": "READY",
    }

    initial_score = verify_output(pollution_payload)
    assert initial_score.check_map["props_integrity"] is False

    result = repair_output(pollution_payload, max_rounds=3)
    assert "__proto__" not in result.repaired_output["props"]
    assert "constructor" not in result.repaired_output["props"]
    assert result.repaired_output["props"]["theme"] == "dark"
    assert result.final_score == 100


def test_6_max_rounds_enforced_and_ledger_written(tmp_path: Path):
    """6. Max rounds enforcement & JSONL ledger: runs at most max_rounds and records each attempt."""
    ledger_file = tmp_path / "repair_ledger.jsonl"

    unrepairable_payload = {
        # Missing surface_id and empty title (both non-mechanical)
        "component_type": "unknown_type",
        "title": "",
        "props": {},
        "confidence_score": "not_a_number",
    }

    result = repair_output(
        unrepairable_payload,
        ledger_path=str(ledger_file),
        max_rounds=3,
    )

    assert result.passed is False
    assert result.rounds <= 3
    assert ledger_file.exists()

    lines = ledger_file.read_text(encoding="utf-8").strip().split("\n")
    assert len(lines) == result.rounds
    for line in lines:
        entry = json.loads(line)
        assert "timestamp" in entry
        assert "round" in entry
        assert "score_before" in entry
        assert "score_after" in entry
