"""Integration tests for surface-karya + industrial-telemetry-sentinel bridge."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import pytest

_ADAPTER_PATH = (
    Path(__file__).resolve().parents[1]
    / "integrations"
    / "industrial-telemetry-sentinel"
    / "adapter.py"
)
_SPEC = importlib.util.spec_from_file_location("its_adapter", _ADAPTER_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MOD
_SPEC.loader.exec_module(_MOD)

TelemetrySentinelAdapterError = _MOD.TelemetrySentinelAdapterError
build_verified_telemetry_surface = _MOD.build_verified_telemetry_surface
run_telemetry_optimize = _MOD.run_telemetry_optimize

FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "integrations"
    / "industrial-telemetry-sentinel"
    / "fixtures"
    / "telemetry_cases.json"
)


def _stub_runner(rows_in: int = 12, rows_out: int = 10, rows_rejected: int = 2):
    def _run(_sentinel_dir, _fixture_path, horizon_steps=3):
        return {
            "rows_in": rows_in,
            "rows_out": rows_out,
            "rows_rejected": rows_rejected,
            "elapsed_ms": 0.05,
            "recommendations": [{"tag_id": "heat_pump_flow_c", "recommended_setpoint": 70.0, "predicted_value": 64.0}],
        }

    return _run


def test_normal_telemetry_surface_verification() -> None:
    res = build_verified_telemetry_surface(FIXTURE, runner=_stub_runner())
    assert res["rows_in"] == 12
    assert res["rows_out"] == 10
    assert res["rows_rejected"] == 2
    assert res["rows_in"] == res["rows_out"] + res["rows_rejected"]
    assert res["surface"]["status"] == "warning"
    assert res["verification"]["score"] == 100
    assert res["verification"]["passed"] is True


def test_empty_readings_or_missing_envelope_rejected(tmp_path: Path) -> None:
    bad_empty = tmp_path / "empty.json"
    bad_empty.write_text(json.dumps({"envelope": {"tag_id": "t1"}, "readings": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty"):
        build_verified_telemetry_surface(bad_empty, runner=_stub_runner())


def test_malformed_horizon_or_non_object_fixture_rejected(tmp_path: Path) -> None:
    bad_json = tmp_path / "list.json"
    bad_json.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        build_verified_telemetry_surface(bad_json, runner=_stub_runner())

    with pytest.raises(ValueError, match="horizon_steps"):
        build_verified_telemetry_surface(FIXTURE, horizon_steps=0, runner=_stub_runner())


def test_boundary_zero_rejected_vs_all_rejected_surface_status() -> None:
    clean_res = build_verified_telemetry_surface(FIXTURE, runner=_stub_runner(10, 10, 0))
    assert clean_res["surface"]["status"] == "ready"
    assert clean_res["verification"]["passed"] is True

    broken_res = build_verified_telemetry_surface(FIXTURE, runner=_stub_runner(4, 0, 4))
    assert broken_res["surface"]["status"] == "warning"
    assert broken_res["rows_in"] == broken_res["rows_out"] + broken_res["rows_rejected"]


def test_dependency_missing_dir_or_cli_error_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(TelemetrySentinelAdapterError, match="does not exist"):
        run_telemetry_optimize(tmp_path / "missing-sentinel", FIXTURE)

    def _fail_runner(*_args, **_kwargs):
        raise TelemetrySentinelAdapterError("telemetry_sentinel.cli exited 2")

    with pytest.raises(TelemetrySentinelAdapterError, match="exited 2"):
        build_verified_telemetry_surface(FIXTURE, runner=_fail_runner)


def test_invariant_row_conservation_and_determinism() -> None:
    r1 = build_verified_telemetry_surface(FIXTURE, runner=_stub_runner())
    r2 = build_verified_telemetry_surface(FIXTURE, runner=_stub_runner())
    assert r1["rows_in"] == r1["rows_out"] + r1["rows_rejected"]
    assert r1 == r2
