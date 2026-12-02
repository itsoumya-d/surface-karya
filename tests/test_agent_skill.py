"""End-to-end and boundary tests for the surface-karya agent skill and CLI."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO_ROOT / "skills" / "surface-karya-runtime"
FIXTURES = SKILL_DIR / "fixtures"


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "surface_karya.cli", *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


def test_skill_markdown_contract_has_numbered_steps_and_commands() -> None:
    content = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    steps = re.findall(r"(?m)^\s*\d+[.)]\s+.+", content)
    assert len(steps) >= 5
    assert "python3 -m surface_karya.cli" in content
    assert "--approve" in content


def test_skill_cli_end_to_end_on_fixtures(tmp_path: Path) -> None:
    rubric_res = _run_cli("inspect-rubric")
    assert rubric_res.returncode == 0
    assert json.loads(rubric_res.stdout)["threshold"] == 80

    verify_broken = _run_cli("verify", str(FIXTURES / "broken_surface.json"))
    assert verify_broken.returncode == 1
    assert json.loads(verify_broken.stdout)["passed"] is False

    dry_res = _run_cli("repair", str(FIXTURES / "broken_surface.json"), "--dry-run")
    assert dry_res.returncode == 0
    assert json.loads(dry_res.stdout)["passed"] is True

    repaired_file = tmp_path / "repaired.json"
    ledger_file = tmp_path / "repair_ledger.jsonl"
    approve_res = _run_cli(
        "repair",
        str(FIXTURES / "broken_surface.json"),
        "--approve",
        "--out",
        str(repaired_file),
        "--ledger",
        str(ledger_file),
    )
    assert approve_res.returncode == 0
    assert repaired_file.is_file()
    assert ledger_file.is_file()

    probe_res = _run_cli("probe-check", str(FIXTURES / "probes.json"))
    assert probe_res.returncode == 0
    probe_json = json.loads(probe_res.stdout)
    assert probe_json["availability_percentage"] == 100.0
    assert probe_json["active_incident"] is None

    task_res = _run_cli("check-task", str(FIXTURES / "task_spec.json"))
    assert task_res.returncode == 0
    task_json = json.loads(task_res.stdout)
    assert task_json["passed"] is True
    assert len(task_json["environment_hash"]) == 64


def test_repair_refuses_file_writes_without_approval(tmp_path: Path) -> None:
    target = tmp_path / "should_not_exist.json"
    ledger = tmp_path / "should_not_exist.jsonl"
    res = _run_cli(
        "repair",
        str(FIXTURES / "broken_surface.json"),
        "--out",
        str(target),
        "--ledger",
        str(ledger),
    )
    assert res.returncode == 2
    assert "--approve" in res.stderr
    assert not target.exists()
    assert not ledger.exists()


def test_cli_rejects_empty_and_malformed_json_input(tmp_path: Path) -> None:
    empty_file = tmp_path / "empty.json"
    empty_file.write_text("{}", encoding="utf-8")
    empty_res = _run_cli("verify", str(empty_file))
    assert empty_res.returncode == 2
    assert "non-empty" in empty_res.stderr

    bad_file = tmp_path / "bad.json"
    bad_file.write_text("{not-valid-json", encoding="utf-8")
    bad_res = _run_cli("verify", str(bad_file))
    assert bad_res.returncode == 2
    assert "Malformed JSON" in bad_res.stderr


def test_cli_missing_fixture_file_returns_error(tmp_path: Path) -> None:
    res = _run_cli("verify", str(tmp_path / "does_not_exist.json"))
    assert res.returncode == 2
    assert "not found" in res.stderr.lower()


def test_probe_check_invalid_sla_boundary_fails(tmp_path: Path) -> None:
    bad_probes = tmp_path / "bad_probes.json"
    bad_probes.write_text(
        json.dumps(
            {
                "service_id": "edge",
                "url": "https://api.example.internal/health",
                "target_sla_percent": 105.0,
                "probes": [{"status": "healthy", "latency_ms": 10.0, "timestamp": 1.0}],
            }
        ),
        encoding="utf-8",
    )
    res = _run_cli("probe-check", str(bad_probes))
    assert res.returncode == 2
    assert "100.0" in res.stderr


def test_repaired_mechanical_payload_always_re_verifies(tmp_path: Path) -> None:
    out_file = tmp_path / "fixed.json"
    repair_res = _run_cli(
        "repair",
        str(FIXTURES / "broken_surface.json"),
        "--approve",
        "--out",
        str(out_file),
    )
    assert repair_res.returncode == 0
    verify_res = _run_cli("verify", str(out_file))
    assert verify_res.returncode == 0
    scored = json.loads(verify_res.stdout)
    assert scored["passed"] is True
    assert scored["score"] == 100
