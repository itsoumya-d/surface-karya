"""Subprocess adapter invoking survey-analytics-privacy-runtime via its public API."""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, Optional

from surface_karya.verify_repair import verify_output


class PrivacyRuntimeAdapterError(RuntimeError):
    """Raised when the privacy runtime cannot be resolved, executed, or parsed."""


_BRIDGE_SCRIPT = r"""
import json, sys
from pathlib import Path
from src.survey_runtime import PrivacyEnforcer, SurveyResponse

payload = json.load(sys.stdin)
enforcer = PrivacyEnforcer(country=payload.get("country", "us"))
responses = [
    SurveyResponse(
        response_id=str(item["response_id"]),
        survey_id=str(item["survey_id"]),
        demographics=dict(item["demographics"]),
        scores={k: float(v) for k, v in item["scores"].items()},
    )
    for item in payload["responses"]
]
cohort = enforcer.evaluate_cohort(
    demographics=dict(payload["demographics"]),
    responses=responses,
    is_special_category=bool(payload.get("is_special_category", False)),
)
print(json.dumps({
    "country": enforcer.country,
    "k_threshold": enforcer.k_threshold,
    "demographics": cohort.demographics,
    "respondent_count": cohort.respondent_count,
    "is_anonymized": cohort.is_anonymized,
    "average_scores": cohort.average_scores,
    "redaction_reason": cohort.redaction_reason,
}))
"""


def _validate_fixture_payload(fixture_data: Dict[str, Any]) -> None:
    if not isinstance(fixture_data, dict):
        raise ValueError("Fixture payload must be a JSON object")
    demographics = fixture_data.get("demographics")
    responses = fixture_data.get("responses")
    if not isinstance(demographics, dict) or not demographics:
        raise ValueError("Fixture payload requires a non-empty 'demographics' object")
    if not isinstance(responses, list) or not responses:
        raise ValueError("Fixture payload requires a non-empty 'responses' list")
    for idx, entry in enumerate(responses):
        if not isinstance(entry, dict) or not {"response_id", "survey_id", "demographics", "scores"} <= set(entry):
            raise ValueError(f"Response item at index {idx} is missing required keys")


def _resolve_runtime_dir(runtime_dir: Optional[Path]) -> Optional[Path]:
    candidate = runtime_dir
    if candidate is None:
        env_path = os.environ.get("SURVEY_PRIVACY_RUNTIME_DIR", "").strip()
        if env_path:
            candidate = Path(env_path)
    if candidate is not None and not candidate.is_dir():
        raise PrivacyRuntimeAdapterError(f"Privacy runtime directory does not exist: {candidate}")
    return candidate


def run_privacy_cohort_check(
    runtime_dir: Optional[Path],
    fixture_data: Dict[str, Any],
    timeout_seconds: float = 15.0,
) -> Dict[str, Any]:
    """Invoke PrivacyEnforcer.evaluate_cohort in survey-analytics-privacy-runtime over stdin/stdout."""
    _validate_fixture_payload(fixture_data)
    resolved_dir = _resolve_runtime_dir(runtime_dir)

    env = dict(os.environ)
    if resolved_dir is not None:
        existing_py = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{resolved_dir}{os.pathsep}{existing_py}" if existing_py else str(resolved_dir)

    proc = subprocess.run(
        [sys.executable, "-c", _BRIDGE_SCRIPT],
        input=json.dumps(fixture_data),
        text=True,
        capture_output=True,
        env=env,
        timeout=timeout_seconds,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise PrivacyRuntimeAdapterError(f"Privacy runtime execution failed: {detail}")

    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise PrivacyRuntimeAdapterError(f"Malformed JSON from privacy runtime: {exc}") from exc
    if not isinstance(parsed, dict) or "is_anonymized" not in parsed:
        raise PrivacyRuntimeAdapterError("Unexpected response shape from privacy runtime")
    return parsed


def build_verified_analytics_surface(
    fixture_path: Path,
    runtime_dir: Optional[Path] = None,
    rubric_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run privacy cohort gating and validate the rendered Generative UI chart envelope."""
    if not fixture_path.is_file():
        raise FileNotFoundError(f"Fixture file not found: {fixture_path}")
    try:
        fixture_data = json.loads(fixture_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed fixture JSON in {fixture_path}: {exc}") from exc

    cohort_result = run_privacy_cohort_check(runtime_dir, fixture_data)
    is_anonymized = bool(cohort_result["is_anonymized"])
    surface_payload: Dict[str, Any] = {
        "surface_id": str(fixture_data.get("surface_id", "cohort-analytics-surface")),
        "component_type": "chart",
        "title": str(fixture_data.get("title", "Cohort Privacy Summary")).strip() or "Cohort Privacy Summary",
        "status": "redacted" if is_anonymized else "ready",
        "confidence_score": 1.0,
        "props": cohort_result,
    }
    verification = verify_output(surface_payload, rubric_path=rubric_path)
    return {
        "surface": surface_payload,
        "verification": asdict(verification),
    }
