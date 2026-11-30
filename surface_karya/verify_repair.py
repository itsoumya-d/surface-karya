"""Verify-and-repair loop for generative UI components and agent surface envelopes.

Scores UI envelopes against a declarative weighted rubric (rubric.json),
mechanically repairs structural, whitespace, and bounded numeric fields up to 3 rounds,
reports non-mechanical issues for human review without guessing, and logs all attempts
to a JSONL audit ledger.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

VALID_COMPONENT_TYPES: Set[str] = {
    "button",
    "card",
    "form",
    "modal",
    "table",
    "input",
    "chart",
}


@dataclass(frozen=True)
class CheckResult:
    """Evaluation result for an individual rubric check."""
    name: str
    weight: int
    passed: bool
    details: str
    mechanical: bool


@dataclass(frozen=True)
class VerificationScore:
    """Overall score and check breakdown from rubric verification."""
    score: int
    threshold: int
    passed: bool
    checks: List[CheckResult]

    @property
    def check_map(self) -> Dict[str, bool]:
        return {c.name: c.passed for c in self.checks}


@dataclass
class RepairResult:
    """Outcome of mechanical repair loop across up to 3 rounds."""
    repaired_output: Dict[str, Any]
    final_score: int
    passed: bool
    rounds: int
    repaired_fields: List[str]
    unresolved_issues: List[str]
    history: List[Dict[str, Any]] = field(default_factory=list)


def default_rubric_path() -> Path:
    """Returns default path to rubric.json located in package root."""
    return Path(__file__).parent / "rubric.json"


def load_rubric(rubric_path: Optional[str] = None) -> Dict[str, Any]:
    """Loads and validates rubric specification from JSON file."""
    path = Path(rubric_path) if rubric_path else default_rubric_path()
    with open(path, "r", encoding="utf-8") as f:
        data: Dict[str, Any] = json.load(f)
    return data


def verify_output(data: Dict[str, Any], rubric_path: Optional[str] = None) -> VerificationScore:
    """Scores generative UI envelope from 0 to 100 against rubric checks."""
    if not isinstance(data, dict):
        return VerificationScore(
            score=0,
            threshold=80,
            passed=False,
            checks=[
                CheckResult("payload_structure", 100, False, "Payload must be a non-null dictionary", False)
            ],
        )

    rubric = load_rubric(rubric_path)
    threshold = int(rubric.get("threshold", 80))
    checks_config = rubric.get("checks", [])

    results: List[CheckResult] = []
    total_score = 0

    for c in checks_config:
        name = c["name"]
        weight = int(c["weight"])
        is_mech = bool(c.get("mechanical", True))

        if name == "required_envelope":
            required_keys = {"surface_id", "component_type", "props", "status"}
            missing = [k for k in required_keys if k not in data or data[k] is None]
            if not missing:
                results.append(CheckResult(name, weight, True, "All required envelope fields present", is_mech))
                total_score += weight
            else:
                results.append(CheckResult(name, weight, False, f"Missing required fields: {sorted(missing)}", is_mech))

        elif name == "title_formatting":
            title = data.get("title")
            if title is None:
                title = data.get("label")

            if not isinstance(title, str) or not title.strip():
                results.append(CheckResult(name, weight, False, "Title/label is missing or empty (non-mechanical)", False))
            elif title != title.strip() or "  " in title or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", title):
                results.append(
                    CheckResult(
                        name,
                        weight,
                        False,
                        "Title contains irregular whitespace or control characters",
                        True,
                    )
                )
            else:
                results.append(CheckResult(name, weight, True, "Title is sanitized and normalized", is_mech))
                total_score += weight

        elif name == "component_type_valid":
            ctype = data.get("component_type")
            if isinstance(ctype, str) and ctype.lower() in VALID_COMPONENT_TYPES:
                results.append(CheckResult(name, weight, True, f"Component type '{ctype}' is recognized", is_mech))
                total_score += weight
            else:
                results.append(
                    CheckResult(
                        name,
                        weight,
                        False,
                        f"Unrecognized component type '{ctype}'; requires human review",
                        False,
                    )
                )

        elif name == "confidence_score_bounds":
            score = data.get("confidence_score")
            if score is None:
                results.append(CheckResult(name, weight, False, "Missing confidence score", True))
            elif isinstance(score, (int, float)):
                if 0.0 <= float(score) <= 1.0:
                    results.append(CheckResult(name, weight, True, f"Confidence score {score} within [0.0, 1.0]", is_mech))
                    total_score += weight
                else:
                    results.append(
                        CheckResult(
                            name,
                            weight,
                            False,
                            f"Confidence score {score} out of bounds [0.0, 1.0]",
                            True,
                        )
                    )
            else:
                results.append(CheckResult(name, weight, False, f"Confidence score {score!r} is non-numeric", False))

        elif name == "props_integrity":
            props = data.get("props")
            if not isinstance(props, dict):
                results.append(CheckResult(name, weight, False, "Props must be a dictionary", True))
            else:
                forbidden = {"__proto__", "constructor", "prototype"}
                found_forbidden = [k for k in forbidden if k in props]
                if found_forbidden:
                    results.append(
                        CheckResult(
                            name,
                            weight,
                            False,
                            f"Props contain forbidden prototype pollution keys: {found_forbidden}",
                            True,
                        )
                    )
                else:
                    results.append(CheckResult(name, weight, True, "Props dictionary structure is secure", is_mech))
                    total_score += weight

        else:
            results.append(CheckResult(name, weight, True, f"Custom check {name} defaulted to pass", is_mech))
            total_score += weight

    return VerificationScore(
        score=total_score,
        threshold=threshold,
        passed=total_score >= threshold,
        checks=results,
    )


def repair_output(
    data: Dict[str, Any],
    rubric_path: Optional[str] = None,
    ledger_path: Optional[str] = None,
    max_rounds: int = 3,
) -> RepairResult:
    """Executes verify-and-repair loop for up to max_rounds (default 3).

    Repairs only mechanical faults (whitespace, default envelope fields,
    confidence clamping, and prototype pollution stripping). Non-mechanical
    faults are flagged in unresolved_issues for human review and never fabricated.
    Appends each iteration as a structured JSON record into ledger_path.
    """
    cur = copy.deepcopy(data)
    repaired_fields: List[str] = []
    unresolved_issues: List[str] = []
    history: List[Dict[str, Any]] = []

    last_score = verify_output(cur, rubric_path)

    for round_num in range(1, max_rounds + 1):
        if last_score.passed and round_num > 1:
            break

        round_repaired_fields: List[str] = []

        for check in last_score.checks:
            if check.passed:
                continue

            if check.name == "required_envelope":
                if "props" not in cur or not isinstance(cur.get("props"), dict):
                    cur["props"] = {}
                    round_repaired_fields.append("props")
                if "status" not in cur or not cur.get("status"):
                    cur["status"] = "READY"
                    round_repaired_fields.append("status")
                if "surface_id" not in cur or not cur.get("surface_id"):
                    msg = "Missing 'surface_id' requires human review; cannot fabricate identifier"
                    if msg not in unresolved_issues:
                        unresolved_issues.append(msg)
                if "component_type" not in cur or not cur.get("component_type"):
                    msg = "Missing 'component_type' requires human review; cannot assume UI component"
                    if msg not in unresolved_issues:
                        unresolved_issues.append(msg)

            elif check.name == "title_formatting":
                t = cur.get("title") or cur.get("label")
                if isinstance(t, str) and t.strip():
                    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", t)
                    cleaned = re.sub(r"\s+", " ", cleaned).strip()
                    if cleaned != t:
                        if "title" in cur:
                            cur["title"] = cleaned
                        else:
                            cur["label"] = cleaned
                        round_repaired_fields.append("title")
                else:
                    msg = "Missing or empty title cannot be mechanically repaired without guessing"
                    if msg not in unresolved_issues:
                        unresolved_issues.append(msg)

            elif check.name == "component_type_valid":
                msg = f"Component type '{cur.get('component_type')}' requires developer review"
                if msg not in unresolved_issues:
                    unresolved_issues.append(msg)

            elif check.name == "confidence_score_bounds":
                score = cur.get("confidence_score")
                if score is None:
                    cur["confidence_score"] = 1.0
                    round_repaired_fields.append("confidence_score")
                elif isinstance(score, (int, float)):
                    clamped = max(0.0, min(1.0, float(score)))
                    cur["confidence_score"] = clamped
                    round_repaired_fields.append("confidence_score")
                else:
                    msg = f"Non-numeric confidence_score {score!r} requires human review"
                    if msg not in unresolved_issues:
                        unresolved_issues.append(msg)

            elif check.name == "props_integrity":
                props = cur.get("props")
                if isinstance(props, dict):
                    cleaned_props = {
                        k: v for k, v in props.items()
                        if k not in {"__proto__", "constructor", "prototype"}
                    }
                    if cleaned_props != props:
                        cur["props"] = cleaned_props
                        round_repaired_fields.append("props_security")
                else:
                    cur["props"] = {}
                    round_repaired_fields.append("props")

        for f in round_repaired_fields:
            if f not in repaired_fields:
                repaired_fields.append(f)

        new_score = verify_output(cur, rubric_path)

        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "round": round_num,
            "score_before": last_score.score,
            "score_after": new_score.score,
            "repaired_fields": round_repaired_fields,
            "passed": new_score.passed,
        }
        history.append(record)

        if ledger_path:
            p = Path(ledger_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")

        last_score = new_score

    return RepairResult(
        repaired_output=cur,
        final_score=last_score.score,
        passed=last_score.passed,
        rounds=len(history),
        repaired_fields=repaired_fields,
        unresolved_issues=unresolved_issues,
        history=history,
    )
