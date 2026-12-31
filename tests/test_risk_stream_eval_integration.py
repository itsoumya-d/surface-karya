"""Integration tests for surface-karya + risk-stream-eval subprocess adapter."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
ADAPTER_PATH = REPO_ROOT / "integrations" / "risk-stream-eval" / "adapter.py"
FIXTURE_PATH = REPO_ROOT / "integrations" / "risk-stream-eval" / "fixtures" / "dry_run_repair_output.json"

_spec = importlib.util.spec_from_file_location("risk_stream_eval_adapter", ADAPTER_PATH)
assert _spec and _spec.loader
_mod = importlib.util.module_from_spec(_spec)
sys.modules["risk_stream_eval_adapter"] = _mod
_spec.loader.exec_module(_mod)

RiskStreamBridgeError = _mod.RiskStreamBridgeError
benchmark_card_pipeline = _mod.benchmark_card_pipeline
build_verified_risk_card = _mod.build_verified_risk_card
call_risk_stream_cli = _mod.call_risk_stream_cli


def test_normal_fixture_produces_verified_ui_card() -> None:
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    rep = build_verified_risk_card(raw)
    assert rep.initial_score == 25
    assert rep.final_score == 100
    assert rep.risk_passed is True
    assert rep.card_score == 100
    assert rep.card_passed is True


def test_missing_risk_stream_cli_raises_typed_error(tmp_path: Path) -> None:
    with pytest.raises(RiskStreamBridgeError) as exc:
        call_risk_stream_cli(tmp_path, FIXTURE_PATH)
    assert exc.value.code == "CLI_MISSING"


def test_malformed_output_rejected() -> None:
    with pytest.raises(RiskStreamBridgeError) as exc:
        build_verified_risk_card({"oops": True})
    assert exc.value.code == "MALFORMED_OUTPUT"


def test_boundary_human_issues_marks_card_needs_review() -> None:
    rep = build_verified_risk_card({
        "initialScore": 75,
        "finalScore": 75,
        "passed": False,
        "humanIssues": ["sig-1 missing sourceUrl"],
    })
    assert rep.risk_passed is False
    assert rep.card["status"] == "NEEDS_REVIEW"
    assert rep.card_passed is True
    assert rep.human_issues == ("sig-1 missing sourceUrl",)


def test_runner_failure_propagates_cleanly() -> None:
    def boom() -> dict:
        raise RiskStreamBridgeError("CLI_NONZERO", "exit 1")

    with pytest.raises(RiskStreamBridgeError) as exc:
        build_verified_risk_card({}, runner=boom)
    assert exc.value.code == "CLI_NONZERO"


def test_property_latency_benchmark_verifies_every_card() -> None:
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    bench = benchmark_card_pipeline(raw, iterations=25)
    assert bench["iterations"] == 25
    assert bench["cards_verified"] == 25
    assert bench["p95_ms"] >= 0.0
