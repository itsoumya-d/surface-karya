import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = ROOT / "integrations" / "llm-control-plane"
SAMPLE_FIXTURE = INTEGRATION_DIR / "fixtures" / "sample_gateway_output.json"
BROKEN_FIXTURE = INTEGRATION_DIR / "fixtures" / "broken_gateway_output.json"


def _load_adapter():
    spec = importlib.util.spec_from_file_location("llm_cp_adapter", INTEGRATION_DIR / "adapter.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install_cli_protocol(tmp_path: Path) -> Path:
    """Install minimal CLI stub matching llm_control_plane.cli public interface."""
    pkg = tmp_path / "llm_control_plane"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "cli.py").write_text(
        '''import json, sys
from pathlib import Path

cmd = sys.argv[1]
data = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))

def _score(d):
    repaired = []
    unresolved = []
    score = 100
    if not str(d.get("text", "")).strip() or not str(d.get("provider", "")).strip():
        score -= 30
        unresolved.append("content_presence")
    if d.get("trace_id", "") != str(d.get("trace_id", "")).strip():
        score -= 10
        repaired.append("trace_id")
    usage = d.get("usage") or {}
    if usage.get("prompt_tokens", 0) < 0 or usage.get("completion_tokens", 0) < 0:
        score -= 20
        repaired.append("usage")
    if d.get("cost_usd", 0) < 0 or d.get("latency_ms", 0) < 0:
        score -= 20
        repaired.append("cost_usd")
    if "audit_seq" not in d:
        score -= 20
        repaired.append("audit_seq")
    return max(0, score), repaired, unresolved

score, repaired, unresolved = _score(data)
if cmd == "verify":
    passed = score >= 80
    print(json.dumps({"score": score, "threshold": 80, "passed": passed, "checks": []}))
    raise SystemExit(0 if passed else 2)
if cmd == "repair":
    final_score = 100 - (30 if unresolved else 0)
    passed = final_score >= 80 and not unresolved
    print(json.dumps({
        "applied": False,
        "passed": passed,
        "final_score": final_score,
        "rounds": 1 if repaired else 0,
        "repaired_fields": repaired,
        "unresolved_issues": unresolved,
    }))
    raise SystemExit(0 if passed else 2)
raise SystemExit(1)
''',
        encoding="utf-8",
    )
    return tmp_path


def test_normal_valid_gateway_envelope_ready(tmp_path: Path):
    adapter = _load_adapter()
    cp_dir = _install_cli_protocol(tmp_path)
    result = adapter.build_verified_governance_surface(SAMPLE_FIXTURE, control_plane_dir=cp_dir)
    assert result["verification"]["passed"] is True
    assert result["surface"]["status"] == "ready"
    assert result["surface"]["props"]["initial_score"] == 100
    assert result["surface"]["props"]["final_score"] == 100
    assert result["surface"]["props"]["repaired_fields"] == []


def test_mechanical_defects_trigger_dry_run_repair_needs_review(tmp_path: Path):
    adapter = _load_adapter()
    cp_dir = _install_cli_protocol(tmp_path)
    result = adapter.build_verified_governance_surface(BROKEN_FIXTURE, control_plane_dir=cp_dir)
    assert result["verification"]["passed"] is True
    assert result["surface"]["status"] == "needs_review"
    assert result["surface"]["props"]["initial_passed"] is False
    assert result["surface"]["props"]["final_passed"] is True
    assert len(result["surface"]["props"]["repaired_fields"]) >= 3


def test_unrecoverable_semantic_defect_blocked(tmp_path: Path):
    adapter = _load_adapter()
    cp_dir = _install_cli_protocol(tmp_path)
    bad = tmp_path / "empty_text.json"
    bad.write_text(json.dumps({"text": "", "provider": "", "trace_id": "tr-bad", "cost_usd": -1}), encoding="utf-8")
    result = adapter.build_verified_governance_surface(bad, control_plane_dir=cp_dir)
    assert result["verification"]["passed"] is True
    assert result["surface"]["status"] == "blocked"
    assert "content_presence" in result["surface"]["props"]["unresolved_issues"]


def test_empty_or_malformed_fixture_raises_value_error(tmp_path: Path):
    adapter = _load_adapter()
    cp_dir = _install_cli_protocol(tmp_path)
    empty_obj = tmp_path / "empty.json"
    empty_obj.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty object"):
        adapter.build_verified_governance_surface(empty_obj, control_plane_dir=cp_dir)

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ValueError, match="Malformed fixture JSON"):
        adapter.build_verified_governance_surface(bad_json, control_plane_dir=cp_dir)


def test_missing_fixture_or_control_plane_dir_errors(tmp_path: Path):
    adapter = _load_adapter()
    with pytest.raises(FileNotFoundError, match="Fixture file not found"):
        adapter.build_verified_governance_surface(tmp_path / "nope.json", control_plane_dir=tmp_path)
    with pytest.raises(adapter.ControlPlaneAdapterError, match="does not exist"):
        adapter.build_verified_governance_surface(SAMPLE_FIXTURE, control_plane_dir=tmp_path / "missing-dir")


def test_dependency_timeout_and_malformed_cli_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    adapter = _load_adapter()
    cp_dir = _install_cli_protocol(tmp_path)

    def _timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=0.1)

    monkeypatch.setattr(subprocess, "run", _timeout)
    with pytest.raises(adapter.ControlPlaneAdapterError, match="timed out"):
        adapter.run_control_plane_gate(SAMPLE_FIXTURE, control_plane_dir=cp_dir, timeout_seconds=0.1)

    def _bad_stdout(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout="not-json", stderr="")

    monkeypatch.setattr(subprocess, "run", _bad_stdout)
    with pytest.raises(adapter.ControlPlaneAdapterError, match="Malformed JSON"):
        adapter.run_control_plane_gate(SAMPLE_FIXTURE, control_plane_dir=cp_dir)


def test_property_and_cli_example_end_to_end(tmp_path: Path):
    adapter = _load_adapter()
    cp_dir = _install_cli_protocol(tmp_path)
    for fx in (SAMPLE_FIXTURE, BROKEN_FIXTURE):
        out = adapter.build_verified_governance_surface(fx, control_plane_dir=cp_dir)
        assert 0 <= out["surface"]["props"]["final_score"] <= 100
        assert out["surface"]["status"] in {"ready", "needs_review", "blocked"}

    proc = subprocess.run(
        [sys.executable, str(INTEGRATION_DIR / "run_example.py"), "--control-plane-dir", str(cp_dir)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["surface"]["status"] == "ready"
    assert payload["verification"]["passed"] is True
