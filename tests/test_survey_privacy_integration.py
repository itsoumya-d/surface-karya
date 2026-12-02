import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = ROOT / "integrations" / "survey-analytics-privacy-runtime"
FIXTURE_PATH = INTEGRATION_DIR / "fixtures" / "cohort_sample.json"


def _load_adapter():
    spec = importlib.util.spec_from_file_location("privacy_runtime_adapter", INTEGRATION_DIR / "adapter.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install_protocol_runtime(tmp_path: Path, threshold: int = 5) -> Path:
    """Create a minimal public-interface runtime harness matching src.survey_runtime."""
    pkg = tmp_path / "src" / "survey_runtime"
    pkg.mkdir(parents=True)
    (tmp_path / "src" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text(
        f"""from dataclasses import dataclass, field
from typing import Dict, List

@dataclass
class SurveyResponse:
    response_id: str
    survey_id: str
    demographics: Dict[str, str]
    scores: Dict[str, float]

@dataclass
class AggregatedCohort:
    demographics: Dict[str, str]
    respondent_count: int
    is_anonymized: bool
    average_scores: Dict[str, float] = field(default_factory=dict)
    redaction_reason: str = ""

class PrivacyEnforcer:
    def __init__(self, country: str = "us"):
        self.country = country
        self.k_threshold = {threshold}

    def evaluate_cohort(self, demographics: Dict[str, str], responses: List[SurveyResponse], is_special_category: bool = False) -> AggregatedCohort:
        if len(responses) < self.k_threshold:
            return AggregatedCohort(
                demographics=demographics,
                respondent_count=len(responses),
                is_anonymized=True,
                average_scores={{}},
                redaction_reason=f"Below k={{self.k_threshold}}",
            )
        keys = responses[0].scores.keys()
        avgs = {{k: round(sum(r.scores[k] for r in responses) / len(responses), 2) for k in keys}}
        return AggregatedCohort(demographics=demographics, respondent_count=len(responses), is_anonymized=False, average_scores=avgs)
""",
        encoding="utf-8",
    )
    return tmp_path


def test_integration_end_to_end_allowed_cohort(tmp_path: Path):
    adapter = _load_adapter()
    runtime_dir = _install_protocol_runtime(tmp_path, threshold=5)
    result = adapter.build_verified_analytics_surface(FIXTURE_PATH, runtime_dir=runtime_dir)
    assert result["verification"]["passed"] is True
    surface = result["surface"]
    assert surface["component_type"] == "chart"
    assert surface["status"] == "ready"
    assert surface["props"]["is_anonymized"] is False
    assert surface["props"]["respondent_count"] == 5
    assert surface["props"]["average_scores"]["engagement"] == 4.5


def test_integration_redacts_below_k_threshold(tmp_path: Path):
    adapter = _load_adapter()
    runtime_dir = _install_protocol_runtime(tmp_path, threshold=10)
    result = adapter.build_verified_analytics_surface(FIXTURE_PATH, runtime_dir=runtime_dir)
    assert result["verification"]["passed"] is True
    surface = result["surface"]
    assert surface["status"] == "redacted"
    assert surface["props"]["is_anonymized"] is True
    assert surface["props"]["average_scores"] == {}
    assert "Below k=10" in surface["props"]["redaction_reason"]


def test_empty_responses_rejected(tmp_path: Path):
    adapter = _load_adapter()
    runtime_dir = _install_protocol_runtime(tmp_path)
    bad = tmp_path / "empty.json"
    bad.write_text(json.dumps({"demographics": {"team": "eng"}, "responses": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty 'responses'"):
        adapter.build_verified_analytics_surface(bad, runtime_dir=runtime_dir)


def test_malformed_fixture_rejected(tmp_path: Path):
    adapter = _load_adapter()
    malformed = tmp_path / "malformed.json"
    malformed.write_text("{not-valid-json", encoding="utf-8")
    with pytest.raises(ValueError, match="Malformed fixture JSON"):
        adapter.build_verified_analytics_surface(malformed, runtime_dir=tmp_path)


def test_missing_or_failing_runtime_raises_clear_error(tmp_path: Path):
    adapter = _load_adapter()
    with pytest.raises(adapter.PrivacyRuntimeAdapterError, match="does not exist"):
        adapter.build_verified_analytics_surface(FIXTURE_PATH, runtime_dir=tmp_path / "missing-repo")

    with pytest.raises(adapter.PrivacyRuntimeAdapterError, match="Privacy runtime execution failed"):
        adapter.build_verified_analytics_surface(FIXTURE_PATH, runtime_dir=tmp_path)


def test_example_cli_runs_end_to_end(tmp_path: Path):
    runtime_dir = _install_protocol_runtime(tmp_path, threshold=5)
    proc = subprocess.run(
        [
            sys.executable,
            str(INTEGRATION_DIR / "run_example.py"),
            "--fixture",
            str(FIXTURE_PATH),
            "--runtime-dir",
            str(runtime_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    parsed = json.loads(proc.stdout)
    assert parsed["verification"]["passed"] is True
    assert parsed["surface"]["status"] == "ready"
