import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = ROOT / "integrations" / "k8s-runtime-admission-guard"
FIXTURE_PATH = INTEGRATION_DIR / "fixtures" / "admission_sample.json"


def _load_adapter():
    spec = importlib.util.spec_from_file_location("k8s_admission_adapter", INTEGRATION_DIR / "adapter.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install_guard_protocol(tmp_path: Path) -> Path:
    """Install minimal public-interface harness matching k8s-runtime-admission-guard."""
    pkg = tmp_path / "admission_guard"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(
        '''from dataclasses import dataclass, field
from typing import Any, Dict, List

@dataclass
class DlpViolation:
    code: str

@dataclass
class DlpValidationResult:
    passed: bool
    risk_score: int
    violations: List[DlpViolation] = field(default_factory=list)

class AdmissionValidator:
    def __init__(self, country: str = "default"):
        self.country = country

    def handle_admission_review(self, review_dict: Dict[str, Any]) -> Dict[str, Any]:
        req = review_dict.get("request", {})
        uid = req.get("uid", "uid-0")
        spec = req.get("object", {}).get("spec", {})
        violations = []
        for c in spec.get("containers", []):
            sec = c.get("securityContext") or {}
            if sec.get("privileged"):
                violations.append(f"container '{c.get('name')}' must not run as privileged")
            if sec.get("runAsNonRoot") is not True:
                violations.append(f"container '{c.get('name')}' must explicitly set runAsNonRoot: true")
        return {
            "response": {
                "uid": uid,
                "allowed": len(violations) == 0,
                "status": {"message": "; ".join(violations) if violations else "Allowed"},
            }
        }

class DlpTransferGuard:
    def validate_workload(self, workload_spec: Dict[str, Any]) -> DlpValidationResult:
        violations = []
        for v in workload_spec.get("volumes", []):
            if "hostPath" in v:
                violations.append(DlpViolation(code="DLP-VOL-001"))
        return DlpValidationResult(
            passed=len(violations) == 0,
            risk_score=100 if violations else 0,
            violations=violations,
        )
''',
        encoding="utf-8",
    )
    return tmp_path


def test_integration_allowed_restricted_pod(tmp_path: Path):
    adapter = _load_adapter()
    guard_dir = _install_guard_protocol(tmp_path)
    result = adapter.build_verified_deployment_surface(FIXTURE_PATH, guard_dir=guard_dir)
    assert result["verification"]["passed"] is True
    surface = result["surface"]
    assert surface["component_type"] == "card"
    assert surface["status"] == "ready"
    assert surface["props"]["allowed"] is True
    assert surface["props"]["dlp_passed"] is True


def test_integration_privileged_pod_blocked(tmp_path: Path):
    adapter = _load_adapter()
    guard_dir = _install_guard_protocol(tmp_path)
    bad_fixture = tmp_path / "priv_pod.json"
    payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    payload["request"]["object"]["spec"]["containers"][0]["securityContext"]["privileged"] = True
    bad_fixture.write_text(json.dumps(payload), encoding="utf-8")

    result = adapter.build_verified_deployment_surface(bad_fixture, guard_dir=guard_dir)
    assert result["verification"]["passed"] is True
    assert result["surface"]["status"] == "blocked"
    assert result["surface"]["props"]["allowed"] is False
    assert "privileged" in result["surface"]["props"]["admission_message"]


def test_integration_dlp_hostpath_blocked(tmp_path: Path):
    adapter = _load_adapter()
    guard_dir = _install_guard_protocol(tmp_path)
    dlp_fixture = tmp_path / "dlp_pod.json"
    payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    payload["request"]["object"]["spec"]["volumes"] = [{"name": "host", "hostPath": {"path": "/etc"}}]
    dlp_fixture.write_text(json.dumps(payload), encoding="utf-8")

    result = adapter.build_verified_deployment_surface(dlp_fixture, guard_dir=guard_dir)
    assert result["surface"]["status"] == "blocked"
    assert result["surface"]["props"]["dlp_passed"] is False
    assert "DLP-VOL-001" in result["surface"]["props"]["dlp_violation_codes"]


def test_integration_empty_or_malformed_fixture_fails(tmp_path: Path):
    adapter = _load_adapter()
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ValueError):
        adapter.build_verified_deployment_surface(bad_json, guard_dir=tmp_path)

    empty_spec = tmp_path / "empty_spec.json"
    empty_spec.write_text(json.dumps({"request": {"uid": "1", "object": {}}}), encoding="utf-8")
    with pytest.raises(ValueError, match="spec"):
        adapter.build_verified_deployment_surface(empty_spec, guard_dir=tmp_path)


def test_integration_missing_guard_dir_and_bad_subprocess(tmp_path: Path):
    adapter = _load_adapter()
    missing_dir = tmp_path / "missing_guard"
    with pytest.raises(adapter.AdmissionGuardAdapterError, match="does not exist"):
        adapter.build_verified_deployment_surface(FIXTURE_PATH, guard_dir=missing_dir)

    broken_dir = tmp_path / "broken_guard"
    broken_pkg = broken_dir / "admission_guard"
    broken_pkg.mkdir(parents=True)
    (broken_pkg / "__init__.py").write_text("raise RuntimeError('guard broken')\n", encoding="utf-8")
    with pytest.raises(adapter.AdmissionGuardAdapterError, match="failed"):
        adapter.build_verified_deployment_surface(FIXTURE_PATH, guard_dir=broken_dir)


def test_integration_cli_example_exit_code(tmp_path: Path):
    guard_dir = _install_guard_protocol(tmp_path)
    example = INTEGRATION_DIR / "run_example.py"
    proc = subprocess.run(
        [sys.executable, str(example), "--fixture", str(FIXTURE_PATH), "--guard-dir", str(guard_dir)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    parsed = json.loads(proc.stdout)
    assert parsed["verification"]["passed"] is True
    assert parsed["surface"]["status"] == "ready"
