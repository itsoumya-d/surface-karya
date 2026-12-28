"""Verify-and-repair loop for generative UI components and agent surface envelopes.

Scores UI envelopes against a declarative weighted rubric (rubric.json),
fails any payload that carries a reserved prototype pollution key whatever its score,
mechanically repairs structural, whitespace, and bounded numeric fields up to 3 rounds,
reports non-mechanical issues for human review without guessing, and logs all attempts
to a JSONL audit ledger.
"""

from __future__ import annotations

import copy
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

VALID_COMPONENT_TYPES: Set[str] = {
    "button",
    "card",
    "form",
    "modal",
    "table",
    "input",
    "chart",
}

# Containers nested deeper than this are refused rather than scanned part way.
MAX_NESTING_DEPTH = 100
# Blocking findings listed one by one before the rest are only counted.
MAX_LISTED_FINDINGS = 20

_PATH_SEPARATORS = re.compile(r"[.\[\]/'\"]+")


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
    # Findings that fail verification on their own, whatever the score.
    blocking: List[str] = field(default_factory=list)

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
    # Paths of the reserved keys that were stripped, for example "$.props.__proto__".
    removed_keys: List[str] = field(default_factory=list)


def default_rubric_path() -> Path:
    """Returns default path to rubric.json located in package root."""
    return Path(__file__).parent / "rubric.json"


def load_rubric(rubric_path: Optional[str] = None) -> Dict[str, Any]:
    """Loads and validates rubric specification from JSON file."""
    path = Path(rubric_path) if rubric_path else default_rubric_path()
    with open(path, "r", encoding="utf-8") as f:
        data: Dict[str, Any] = json.load(f)
    return data


def _is_reserved_key(key: Any) -> bool:
    """True when a merge or path setter in JavaScript could reach a prototype through this key.

    JavaScript itself only reacts to the exact names. Copies disguised with
    compatibility characters, invisible characters or padding are refused too, because
    a later clean-up step would turn them into the real key. Case is ignored for
    __proto__ only: "Constructor" and "Prototype" are ordinary words, for example as
    table column names.
    """
    if not isinstance(key, str):
        return False
    text = "".join(ch for ch in unicodedata.normalize("NFKC", key) if unicodedata.category(ch)[0] not in "CZ")
    if "__proto__" in text.casefold():
        return True
    parts = [part for part in _PATH_SEPARATORS.split(text) if part]
    if parts in (["constructor"], ["prototype"]):
        return True
    return ("constructor", "prototype") in zip(parts, parts[1:])


def _child_path(path: str, key: Any) -> str:
    if isinstance(key, str) and key.isidentifier() and len(key) <= 60:
        return f"{path}.{key}"
    shown = str(key)
    return f"{path}[{json.dumps(shown if len(shown) <= 60 else shown[:60] + '...')}]"


def _is_container(value: Any) -> bool:
    return isinstance(value, (Mapping, list, tuple))


def _find_reserved_keys(data: Any) -> Tuple[List[str], bool]:
    """Returns the path of every reserved key at any depth, and whether nesting is too deep.

    Walks with an explicit stack so hostile nesting cannot exhaust the call stack.
    """
    found: List[str] = []
    stack: List[Tuple[Any, str, int]] = [(data, "$", 1)] if _is_container(data) else []
    while stack:
        value, path, depth = stack.pop()
        if isinstance(value, Mapping):
            found.extend(_child_path(path, key) for key in value if _is_reserved_key(key))
            children = [(child, _child_path(path, key)) for key, child in value.items() if _is_container(child)]
        else:
            children = [(child, f"{path}[{index}]") for index, child in enumerate(value) if _is_container(child)]
        if depth > MAX_NESTING_DEPTH:
            return found, True
        stack.extend((child, child_path, depth + 1) for child, child_path in children)
    return sorted(found), False


def _strip_reserved_keys(value: Any) -> Any:
    """Copies value without reserved keys. Only call once nesting depth has been checked."""
    if isinstance(value, Mapping):
        return {k: _strip_reserved_keys(v) for k, v in value.items() if not _is_reserved_key(k)}
    if isinstance(value, list):
        return [_strip_reserved_keys(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_strip_reserved_keys(v) for v in value)
    return value


def _summarize(paths: List[str]) -> List[str]:
    if len(paths) <= MAX_LISTED_FINDINGS:
        return paths
    return paths[:MAX_LISTED_FINDINGS] + [f"... and {len(paths) - MAX_LISTED_FINDINGS} more"]


def verify_output(data: Dict[str, Any], rubric_path: Optional[str] = None) -> VerificationScore:
    """Scores generative UI envelope from 0 to 100 against rubric checks.

    A payload passes when its score reaches the threshold and nothing is listed in
    `blocking`. Reserved prototype pollution keys are searched for at every depth and
    always block, also when a custom rubric leaves out `props_integrity`.
    """
    if not isinstance(data, dict):
        return VerificationScore(
            score=0,
            threshold=80,
            passed=False,
            checks=[
                CheckResult("payload_structure", 100, False, "Payload must be a non-null dictionary", False)
            ],
        )

    reserved_keys, too_deep = _find_reserved_keys(data)
    if too_deep:
        issue = f"Payload is nested deeper than {MAX_NESTING_DEPTH} levels and cannot be checked safely"
        return VerificationScore(
            score=0,
            threshold=80,
            passed=False,
            checks=[CheckResult("payload_structure", 100, False, issue, False)],
            blocking=[issue],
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
            if reserved_keys:
                results.append(
                    CheckResult(
                        name,
                        weight,
                        False,
                        f"Payload contains forbidden prototype pollution keys: {_summarize(reserved_keys)}",
                        True,
                    )
                )
            elif not isinstance(data.get("props"), dict):
                results.append(CheckResult(name, weight, False, "Props must be a dictionary", True))
            else:
                results.append(CheckResult(name, weight, True, "Props dictionary structure is secure", is_mech))
                total_score += weight

        else:
            results.append(CheckResult(name, weight, True, f"Custom check {name} defaulted to pass", is_mech))
            total_score += weight

    blocking = [f"Reserved key: {path}" for path in _summarize(reserved_keys)]
    return VerificationScore(
        score=total_score,
        threshold=threshold,
        passed=total_score >= threshold and not blocking,
        checks=results,
        blocking=blocking,
    )


def repair_output(
    data: Dict[str, Any],
    rubric_path: Optional[str] = None,
    ledger_path: Optional[str] = None,
    max_rounds: int = 3,
) -> RepairResult:
    """Executes verify-and-repair loop for up to max_rounds (default 3).

    Repairs only mechanical faults (whitespace, default envelope fields,
    confidence clamping, and prototype pollution stripping at any depth). Non-mechanical
    faults are flagged in unresolved_issues for human review and never fabricated.
    Appends each iteration as a structured JSON record into ledger_path.
    Raises ValueError when the payload is nested too deeply to be checked safely.
    """
    if _find_reserved_keys(data)[1]:
        raise ValueError(f"Refusing to repair a payload nested deeper than {MAX_NESTING_DEPTH} levels")
    cur = copy.deepcopy(data)
    repaired_fields: List[str] = []
    unresolved_issues: List[str] = []
    history: List[Dict[str, Any]] = []
    removed_keys: List[str] = []

    last_score = verify_output(cur, rubric_path)

    for round_num in range(1, max_rounds + 1):
        if last_score.passed and round_num > 1:
            break

        round_repaired_fields: List[str] = []

        # Outside the per-check loop so a custom rubric cannot switch it off.
        round_removed_keys = _summarize(_find_reserved_keys(cur)[0])
        if round_removed_keys:
            cur = _strip_reserved_keys(cur)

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
                if not isinstance(cur.get("props"), dict):
                    cur["props"] = {}
                    round_repaired_fields.append("props")

        if round_removed_keys:
            round_repaired_fields.append("props_security")
            removed_keys.extend(round_removed_keys)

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
            "removed_keys": round_removed_keys,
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
        removed_keys=removed_keys,
    )
