import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = ROOT / "integrations" / "aeo_geo"
FIXTURE_PATH = INTEGRATION_DIR / "fixtures" / "sg_doc_audit.json"


def _load_adapter():
    spec = importlib.util.spec_from_file_location("aeo_geo_adapter", INTEGRATION_DIR / "adapter.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install_protocol_aeo_geo(tmp_path: Path, broken_cli: bool = False) -> Path:
    packs = tmp_path / "packs" / "sg"
    packs.mkdir(parents=True)
    (packs / "rules.json").write_text(
        json.dumps(
            {
                "country": "sg",
                "name": "Singapore",
                "rules_as_of": "2026-12-04",
                "rules": [
                    {"id": "SG-PDPA-ACCOUNTABILITY-DPO", "decides": "DPO & privacy links", "values": {"require_designated_dpo": True}, "source_url": "https://www.pdpc.gov.sg/data-protection-obligations", "checked_on": "2026-12-04"},
                    {"id": "SG-PDPA-BREACH-NOTIFY-3D", "decides": "72h breach notice", "values": {"max_notify_hours": 72}, "source_url": "https://www.pdpc.gov.sg/organisations/e-services/report-your-organisations-data-breach", "checked_on": "2026-12-04"},
                ],
            }
        ),
        encoding="utf-8",
    )
    cli_path = tmp_path / "packs" / "evaluate.py"
    if broken_cli:
        cli_path.write_text("import sys; sys.exit(2)\n", encoding="utf-8")
    else:
        cli_path.write_text(
            """import json, sys
from pathlib import Path
p = json.load(sys.stdin)
pack = json.loads((Path(__file__).resolve().parent / p["country"] / "rules.json").read_text())
failed = []
dp = p.get("dataProtection", {})
if not dp.get("hasDesignatedDpo") or not p.get("hasPrivacyPolicyLink") or not p.get("hasNoticeAtCollection"):
    failed.append("SG-PDPA-ACCOUNTABILITY-DPO")
if int(dp.get("dataBreachNotifyHours", 999)) > 72:
    failed.append("SG-PDPA-BREACH-NOTIFY-3D")
print(json.dumps({
    "country": pack["country"], "domain": p["domain"],
    "rules_evaluated": len(pack["rules"]), "compliant": len(failed) == 0,
    "failed_rule_ids": failed, "rules_as_of": pack["rules_as_of"],
    "source_urls": [r["source_url"] for r in pack["rules"]],
}))
""",
            encoding="utf-8",
        )
    return tmp_path


def test_aeo_geo_sg_compliant_integration(tmp_path: Path) -> None:
    adapter = _load_adapter()
    aeo_dir = _install_protocol_aeo_geo(tmp_path)
    result = adapter.build_verified_seo_compliance_surface(FIXTURE_PATH, aeo_geo_dir=aeo_dir)
    assert result["verification"]["passed"] is True
    assert result["surface"]["component_type"] == "table"
    assert result["surface"]["status"] == "ready"
    assert result["surface"]["props"]["compliant"] is True
    assert result["surface"]["props"]["failed_rule_ids"] == []


def test_aeo_geo_sg_pdpa_breach_blocked(tmp_path: Path) -> None:
    adapter = _load_adapter()
    aeo_dir = _install_protocol_aeo_geo(tmp_path)
    bad_file = tmp_path / "bad.json"
    bad_file.write_text(json.dumps({
        "country": "sg", "domain": "portal.example.sg",
        "hasPrivacyPolicyLink": True, "hasNoticeAtCollection": True,
        "dataProtection": {"hasDesignatedDpo": False, "dataBreachNotifyHours": 96},
    }), encoding="utf-8")
    result = adapter.build_verified_seo_compliance_surface(bad_file, aeo_geo_dir=aeo_dir)
    assert result["verification"]["passed"] is True
    assert result["surface"]["status"] == "blocked"
    assert result["surface"]["props"]["failed_rule_ids"] == ["SG-PDPA-ACCOUNTABILITY-DPO", "SG-PDPA-BREACH-NOTIFY-3D"]


def test_aeo_geo_12_case_benchmark(tmp_path: Path) -> None:
    adapter = _load_adapter()
    aeo_dir = _install_protocol_aeo_geo(tmp_path)
    baseline_pass, integrated_pass, total = adapter.run_aeo_geo_benchmark(aeo_dir)
    assert total == 12
    assert baseline_pass == 0
    assert integrated_pass == 12


def test_empty_and_malformed_fixture_rejected(tmp_path: Path) -> None:
    adapter = _load_adapter()
    aeo_dir = _install_protocol_aeo_geo(tmp_path)
    with pytest.raises(ValueError, match="non-empty"):
        adapter.run_aeo_geo_audit(aeo_dir, {})
    with pytest.raises(ValueError, match="domain"):
        adapter.run_aeo_geo_audit(aeo_dir, {"country": "sg"})


def test_boundary_breach_window_hours(tmp_path: Path) -> None:
    adapter = _load_adapter()
    aeo_dir = _install_protocol_aeo_geo(tmp_path)
    base = {"country": "sg", "domain": "edge.example.sg", "hasPrivacyPolicyLink": True, "hasNoticeAtCollection": True}
    ok = adapter.run_aeo_geo_audit(aeo_dir, {**base, "dataProtection": {"hasDesignatedDpo": True, "dataBreachNotifyHours": 72}})
    over = adapter.run_aeo_geo_audit(aeo_dir, {**base, "dataProtection": {"hasDesignatedDpo": True, "dataBreachNotifyHours": 73}})
    assert ok["compliant"] is True
    assert over["failed_rule_ids"] == ["SG-PDPA-BREACH-NOTIFY-3D"]


def test_dependency_missing_dir_and_subprocess_failure(tmp_path: Path) -> None:
    adapter = _load_adapter()
    with pytest.raises(adapter.AeoGeoAdapterError):
        adapter.run_aeo_geo_audit(tmp_path / "does-not-exist", {"country": "sg", "domain": "a.sg"})
    broken = _install_protocol_aeo_geo(tmp_path / "broken", broken_cli=True)
    with pytest.raises(adapter.AeoGeoAdapterError, match="failed"):
        adapter.run_aeo_geo_audit(broken, {"country": "sg", "domain": "a.sg"})


def test_invariant_determinism_and_conservation(tmp_path: Path) -> None:
    adapter = _load_adapter()
    aeo_dir = _install_protocol_aeo_geo(tmp_path)
    a = adapter.build_verified_seo_compliance_surface(FIXTURE_PATH, aeo_geo_dir=aeo_dir)
    b = adapter.build_verified_seo_compliance_surface(FIXTURE_PATH, aeo_geo_dir=aeo_dir)
    assert a == b
    assert a["surface"]["props"]["rules_evaluated"] >= len(a["surface"]["props"]["failed_rule_ids"])
    proc = subprocess.run([sys.executable, str(INTEGRATION_DIR / "run_example.py"), "--aeo-geo-dir", str(aeo_dir)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["verification"]["passed"] is True
