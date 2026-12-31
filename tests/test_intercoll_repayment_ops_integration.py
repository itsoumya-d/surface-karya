"""Integration tests for surface-karya x intercoll-repayment-ops adapter."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
INT_DIR = ROOT / "integrations" / "intercoll-repayment-ops"


def _load_adapter():
    spec = importlib.util.spec_from_file_location("intercoll_repayment_adapter", INT_DIR / "adapter.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["intercoll_repayment_adapter"] = mod
    spec.loader.exec_module(mod)
    return mod


def _write_in_pack(base: Path) -> Path:
    pack_dir = base / "packs" / "in"
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "rules.json").write_text(
        json.dumps(
            {
                "country": "in",
                "currency": "INR",
                "rules": [
                    {
                        "id": "in-affordability-cap",
                        "values": {"standardSurplusShare": 0.5, "hardshipSurplusShare": 0.25},
                    },
                    {
                        "id": "in-recovery-call-hours",
                        "values": {"earliestHourLocal": 8, "latestHourLocal": 19},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    return base


def test_normal_fixture_suite_matches_all_ten_cases(tmp_path: Path) -> None:
    adapter = _load_adapter()
    ops_dir = _write_in_pack(tmp_path)
    fixtures = json.loads((INT_DIR / "fixtures" / "repayment_cases.json").read_text(encoding="utf-8"))
    report = adapter.run_repayment_governance_check(fixtures, ops_dir=ops_dir)
    assert report["baseline_matched"] == 4
    assert report["matched"] == report["total"] == 10
    assert report["all_cards_verified"] is True


def test_empty_cases_rejected(tmp_path: Path) -> None:
    adapter = _load_adapter()
    ops_dir = _write_in_pack(tmp_path)
    with pytest.raises(ValueError, match="non-empty"):
        adapter.run_repayment_governance_check({"cases": []}, ops_dir=ops_dir)


def test_malformed_case_missing_case_id_or_negative_payment(tmp_path: Path) -> None:
    adapter = _load_adapter()
    ops_dir = _write_in_pack(tmp_path)
    with pytest.raises(ValueError, match="caseId"):
        adapter.run_repayment_governance_check({"cases": [{"country": "in"}]}, ops_dir=ops_dir)
    with pytest.raises(ValueError, match="non-negative"):
        adapter.run_repayment_governance_check(
            {
                "cases": [
                    {
                        "caseId": "neg-1",
                        "country": "in",
                        "accountId": "A1",
                        "monthlyIncome": 10000,
                        "monthlyExpense": 5000,
                        "proposedWeeklyPayment": -10,
                        "contactHourLocal": 10,
                    }
                ]
            },
            ops_dir=ops_dir,
        )


def test_boundary_contact_hours_and_hardship_cap(tmp_path: Path) -> None:
    adapter = _load_adapter()
    ops_dir = _write_in_pack(tmp_path)
    pack = adapter.load_country_pack(ops_dir, "in")
    # Hour 8 is allowed, hour 19 is blocked; hardship cap = (16000*0.25)/4 = 1000
    ok = adapter.evaluate_repayment_case(
        {"caseId": "b1", "country": "in", "accountId": "A1", "monthlyIncome": 40000, "monthlyExpense": 24000, "proposedWeeklyPayment": 1000, "contactHourLocal": 8, "hardship": True},  # noqa: E501
        pack,
    )
    bad_hr = adapter.evaluate_repayment_case(
        {"caseId": "b2", "country": "in", "accountId": "A1", "monthlyIncome": 40000, "monthlyExpense": 24000, "proposedWeeklyPayment": 1000, "contactHourLocal": 19, "hardship": True},  # noqa: E501
        pack,
    )
    bad_cap = adapter.evaluate_repayment_case(
        {"caseId": "b3", "country": "in", "accountId": "A1", "monthlyIncome": 40000, "monthlyExpense": 24000, "proposedWeeklyPayment": 1001, "contactHourLocal": 10, "hardship": True},  # noqa: E501
        pack,
    )
    assert ok["decision"] == "approve"
    assert bad_hr["decision"] == "block_contact_hours"
    assert bad_cap["decision"] == "block_affordability"


def test_missing_ops_dir_or_unknown_country_raises_adapter_error(tmp_path: Path) -> None:
    adapter = _load_adapter()
    with pytest.raises(adapter.IntercollAdapterError, match="not found"):
        adapter.run_repayment_governance_check({"cases": [{"caseId": "x", "country": "in"}]}, ops_dir=tmp_path / "nope")
    ops_dir = _write_in_pack(tmp_path)
    with pytest.raises(adapter.IntercollAdapterError, match="not found"):
        adapter.load_country_pack(ops_dir, "zz")


def test_property_decision_conservation_and_card_scores(tmp_path: Path) -> None:
    adapter = _load_adapter()
    ops_dir = _write_in_pack(tmp_path)
    fixtures = json.loads((INT_DIR / "fixtures" / "repayment_cases.json").read_text(encoding="utf-8"))
    report = adapter.run_repayment_governance_check(fixtures, ops_dir=ops_dir)
    assert report["conservation_ok"] is True
    assert sum(report["counts"].values()) == report["total"]
    assert all(r["cardScore"] == 100 and r["cardPassed"] is True for r in report["results"])
