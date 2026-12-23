"""Integration tests combining surface-karya with gcp-workspace-identity-governor."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = ROOT / "integrations" / "gcp-workspace-identity-governor"
FIXTURE_PATH = INTEGRATION_DIR / "fixtures" / "surface_governance_cases.json"
RUN_EXAMPLE_PATH = INTEGRATION_DIR / "run_example.py"

_STUB_COUNTRY_PACK = """class JurisdictionGovernor:
    def __init__(self, country="global"):
        c = country.strip().lower()
        if c not in ("global", "sg", "in", "nz"):
            raise ValueError(f"Unsupported country pack '{country}'")
        self.country = c

    def audit_logging_policy(self, retention_days, reporting_hours=None):
        if self.country == "sg":
            ok = retention_days >= 1 and (reporting_hours is None or reporting_hours <= 72)
            return {"compliant": ok, "action": "APPROVED" if ok else "ENFORCE_REPORTING_SLA"}
        if self.country == "in":
            ok = retention_days >= 180 and (reporting_hours is None or reporting_hours <= 6)
            return {"compliant": ok, "action": "APPROVED" if ok else "ENFORCE_RETENTION_EXPANSION"}
        ok = retention_days >= 1
        return {"compliant": ok, "action": "APPROVED" if ok else "ENFORCE_RETENTION_EXPANSION"}
"""


def _load_adapter() -> Any:
    spec = importlib.util.spec_from_file_location("gcp_gov_adapter", INTEGRATION_DIR / "adapter.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ensure_governor_dir(tmp_path: Path) -> Path:
    env_dir = os.environ.get("GOVERNOR_DIR")
    for cand in (
        Path(env_dir) if env_dir else None,
        ROOT.parent / "gcp-workspace-identity-governor",
        ROOT.parent / "tmp-gcp-gov",
        ROOT.parent.parent / "tmp-gcp-gov",
    ):
        if cand is not None and (cand / "src" / "governor" / "country_pack.py").is_file():
            return cand.resolve()
    pkg = tmp_path / "src" / "governor"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text(
        "from .country_pack import JurisdictionGovernor\n", encoding="utf-8"
    )
    (pkg / "country_pack.py").write_text(_STUB_COUNTRY_PACK, encoding="utf-8")
    return tmp_path


def test_compliant_and_blocked_fixture_cases(tmp_path: Path) -> None:
    gov_dir = _ensure_governor_dir(tmp_path)
    mod = _load_adapter()
    cases = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["cases"]

    res_ok = mod.evaluate_combined_surface(cases[0], governor_dir=gov_dir)
    assert res_ok["ui_passed"] is True
    assert res_ok["gov_compliant"] is True
    assert res_ok["combined_passed"] is True
    assert res_ok["exit_code"] == 0

    res_ui_bad = mod.evaluate_combined_surface(cases[1], governor_dir=gov_dir)
    assert res_ui_bad["ui_passed"] is False
    assert res_ui_bad["gov_compliant"] is True
    assert res_ui_bad["combined_passed"] is False
    assert res_ui_bad["exit_code"] == 2


def test_clean_ui_blocked_by_sg_pdpa_breach_window(tmp_path: Path) -> None:
    gov_dir = _ensure_governor_dir(tmp_path)
    mod = _load_adapter()
    cases = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["cases"]

    res = mod.evaluate_combined_surface(cases[2], governor_dir=gov_dir)
    assert res["ui_passed"] is True
    assert res["gov_compliant"] is False
    assert res["combined_passed"] is False
    assert res["exit_code"] == 2


def test_boundary_sg_72h_and_in_180d_thresholds(tmp_path: Path) -> None:
    gov_dir = _ensure_governor_dir(tmp_path)
    mod = _load_adapter()
    assert mod.run_governor_logging_audit("sg", 90, 72, governor_dir=gov_dir)["compliant"] is True
    assert mod.run_governor_logging_audit("sg", 90, 73, governor_dir=gov_dir)["compliant"] is False
    assert mod.run_governor_logging_audit("in", 180, 6, governor_dir=gov_dir)["compliant"] is True
    assert mod.run_governor_logging_audit("in", 179, 6, governor_dir=gov_dir)["compliant"] is False


def test_unknown_country_and_malformed_inputs_rejected(tmp_path: Path) -> None:
    gov_dir = _ensure_governor_dir(tmp_path)
    mod = _load_adapter()
    with pytest.raises(mod.GcpGovernorAdapterError):
        mod.evaluate_combined_surface({}, governor_dir=gov_dir)
    with pytest.raises(mod.GcpGovernorAdapterError):
        mod.run_governor_logging_audit("zz", 90, 24, governor_dir=gov_dir)
    with pytest.raises(mod.GcpGovernorAdapterError, match="non-negative integer"):
        mod.run_governor_logging_audit("sg", True, 24, governor_dir=gov_dir)


def test_missing_governor_dir_raises_actionable_error(tmp_path: Path) -> None:
    mod = _load_adapter()
    with pytest.raises(mod.GcpGovernorAdapterError, match="GOVERNOR_DIR"):
        mod.resolve_governor_dir(tmp_path / "does-not-exist")


def test_cli_run_example_end_to_end(tmp_path: Path) -> None:
    gov_dir = _ensure_governor_dir(tmp_path)
    proc = subprocess.run(
        [sys.executable, str(RUN_EXAMPLE_PATH), "--governor-dir", str(gov_dir)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    summary = json.loads(proc.stdout)
    assert summary["cases_evaluated"] == 4
    assert summary["matched_expected"] == 4
