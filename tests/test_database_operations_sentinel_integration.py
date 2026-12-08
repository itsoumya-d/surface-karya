"""Integration tests combining surface-karya with database-operations-sentinel."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any, Dict

import pytest

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = ROOT / "integrations" / "database-operations-sentinel"
FIXTURE_PATH = INTEGRATION_DIR / "fixtures" / "sentinel_cases.json"


def _load_adapter():
    adapter_file = INTEGRATION_DIR / "adapter.py"
    assert adapter_file.is_file(), f"Missing adapter module: {adapter_file}"
    spec = importlib.util.spec_from_file_location("db_sentinel_adapter", adapter_file)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install_sentinel_harness(tmp_path: Path, broken: bool = False) -> Path:
    """Install minimal public-interface harness matching database-operations-sentinel."""
    pkg = tmp_path / "sentinel"
    pkg.mkdir(parents=True)
    if broken:
        (pkg / "__init__.py").write_text("raise RuntimeError('sentinel bootstrap failure')\n", encoding="utf-8")
        return tmp_path

    (pkg / "__init__.py").write_text(
        '''from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

class DatabaseEngineType(Enum):
    POSTGRESQL = "postgresql"

class NodeRole(Enum):
    STANDBY = "standby"

class SyncState(Enum):
    SYNCHRONIZED = "synchronized"

class FailoverRecommendation(Enum):
    PROMOTE_REPLICA = "PROMOTE_REPLICA"
    NONE_STEADY_STATE = "NONE_STEADY_STATE"
    BLOCKED_REPLICA_LAG_EXCEEDED = "BLOCKED_REPLICA_LAG_EXCEEDED"

@dataclass(frozen=True)
class FailoverPolicy:
    max_replication_lag_seconds: float = 5.0

@dataclass(frozen=True)
class NodeTelemetry:
    node_id: str
    engine: DatabaseEngineType
    role: NodeRole
    is_alive: bool
    sync_state: SyncState
    replication_lag_seconds: float = 0.0

@dataclass(frozen=True)
class ClusterHealthReport:
    recommendation: FailoverRecommendation
    rationale: str

class FailoverEvaluator:
    def __init__(self, policy: Optional[FailoverPolicy] = None) -> None:
        self.policy = policy or FailoverPolicy()
    def evaluate_cluster(self, cluster_id: str, engine: DatabaseEngineType, primary: Any, replicas: List[NodeTelemetry]) -> ClusterHealthReport:
        if any(r.replication_lag_seconds <= self.policy.max_replication_lag_seconds for r in replicas):
            return ClusterHealthReport(FailoverRecommendation.PROMOTE_REPLICA, "Safe standby available")
        return ClusterHealthReport(FailoverRecommendation.BLOCKED_REPLICA_LAG_EXCEEDED, "Replica lag exceeds policy threshold")

@dataclass(frozen=True)
class CountryComplianceReport:
    country: str
    passed: bool
    controls_passed: int
    controls_total: int

def evaluate_country_compliance(country: str, state: Dict[str, Any]) -> CountryComplianceReport:
    if country.strip().lower() not in {"gb", "de"}:
        raise ValueError(f"Unknown country pack '{country}'")
    ok = (
        bool(state.get("encryption_at_rest"))
        and bool(state.get("tls_in_transit"))
        and bool(state.get("audit_logging"))
        and int(state.get("breach_notify_sla_hours", 999)) <= 72
        and not bool(state.get("personal_data_retention_expired", False))
        and (not bool(state.get("restricted_transfer", False)) or str(state.get("transfer_mechanism", "")).lower() in {"uk_adequacy_regulations", "idta_or_addendum", "binding_corporate_rules", "uk_gdpr_exception"})
        and int(state.get("accounting_records_retention_years", 0)) >= 6
    )
    return CountryComplianceReport(country=country.upper(), passed=ok, controls_passed=5 if ok else 3, controls_total=5)
''',
        encoding="utf-8",
    )
    return tmp_path


def test_integration_normal_ten_case_governance_accuracy(tmp_path: Path) -> None:
    adapter = _load_adapter()
    sentinel_dir = _install_sentinel_harness(tmp_path)
    result = adapter.build_verified_governance_surface(FIXTURE_PATH, sentinel_dir=sentinel_dir)
    assert result["verification"]["passed"] is True
    assert result["verification"]["score"] == 100
    assert result["matched_expected"] == 10
    assert result["total_count"] == 10
    assert result["compliant_count"] == 4
    assert result["blocked_count"] == 6


def test_integration_empty_cases_raises(tmp_path: Path) -> None:
    adapter = _load_adapter()
    sentinel_dir = _install_sentinel_harness(tmp_path)
    with pytest.raises(ValueError, match="non-empty"):
        adapter.run_sentinel_governance_check(sentinel_dir, {"cases": []})


def test_integration_malformed_payload_raises(tmp_path: Path) -> None:
    adapter = _load_adapter()
    sentinel_dir = _install_sentinel_harness(tmp_path)
    with pytest.raises(ValueError, match="cases"):
        adapter.run_sentinel_governance_check(sentinel_dir, {"not_cases": True})


def test_integration_boundary_lag_and_72h_ico_sla(tmp_path: Path) -> None:
    adapter = _load_adapter()
    sentinel_dir = _install_sentinel_harness(tmp_path)
    cases = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["cases"]
    res = adapter.run_sentinel_governance_check(sentinel_dir, {"cases": [cases[0], cases[1], cases[5], cases[6]]})
    by_id = {row["caseId"]: row for row in res["results"]}
    assert by_id["gb-01-compliant-pg"]["compliant"] is True
    assert by_id["gb-02-breach-sla-73h-fail"]["compliant"] is False
    assert by_id["gb-06-replica-lag-boundary-pass"]["compliant"] is True
    assert by_id["gb-07-replica-lag-breach-fail"]["compliant"] is False


def test_integration_dependency_failure_raises_adapter_error(tmp_path: Path) -> None:
    adapter = _load_adapter()
    bad_dir = _install_sentinel_harness(tmp_path, broken=True)
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    with pytest.raises(adapter.DatabaseSentinelAdapterError, match="execution failed"):
        adapter.run_sentinel_governance_check(bad_dir, data)
    with pytest.raises(adapter.DatabaseSentinelAdapterError, match="does not exist"):
        adapter.run_sentinel_governance_check(tmp_path / "missing-dir", data)


def test_integration_conservation_invariant_across_cases(tmp_path: Path) -> None:
    adapter = _load_adapter()
    sentinel_dir = _install_sentinel_harness(tmp_path)
    res = adapter.build_verified_governance_surface(FIXTURE_PATH, sentinel_dir=sentinel_dir)
    assert res["compliant_count"] + res["blocked_count"] == res["total_count"]
    assert res["surface"]["component_type"] == "card"
