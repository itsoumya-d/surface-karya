"""Thin CLI entry point enabling coding agents to run surface-karya safely."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional

from .availability_monitor import ProbeStatus, ProductionAvailabilityMonitor, ServiceEndpoint
from .task_verifier import (
    BehaviorProbe,
    CodingTaskSpec,
    EnvironmentSpec,
    ReproducibleTaskVerifier,
    TaskVerificationError,
)
from .lineage_surface import impact_analysis, render_lineage_mermaid, render_lineage_envelope, validate_lineage_spec
from .verify_repair import load_rubric, repair_output, verify_output


def _read_json_dict(path_str: str) -> Dict[str, Any]:
    path = Path(path_str)
    if not path.is_file():
        raise FileNotFoundError(f"Input file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed JSON in {path}: {exc}") from exc
    if not isinstance(data, dict) or not data:
        raise ValueError(f"Input JSON in {path} must be a non-empty JSON object")
    return data


def _emit(payload: Dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def _cmd_inspect_rubric(args: argparse.Namespace) -> int:
    rubric = load_rubric(args.rubric)
    _emit(rubric)
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    data = _read_json_dict(args.input_file)
    result = verify_output(data, rubric_path=args.rubric)
    _emit(asdict(result))
    return 0 if result.passed else 1


def _cmd_repair(args: argparse.Namespace) -> int:
    if (args.out or args.ledger) and not args.approve:
        raise PermissionError("Refusing to write files without explicit --approve flag")
    data = _read_json_dict(args.input_file)
    ledger_target = args.ledger if (args.approve and args.ledger) else None
    result = repair_output(data, rubric_path=args.rubric, ledger_path=ledger_target)
    if args.approve and args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result.repaired_output, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _emit(asdict(result))
    return 0 if result.passed else 1


def _cmd_probe_check(args: argparse.Namespace) -> int:
    data = _read_json_dict(args.input_file)
    probes = data.get("probes")
    if not isinstance(probes, list) or not probes:
        raise ValueError("probe-check input requires a non-empty 'probes' list")
    monitor = ProductionAvailabilityMonitor()
    endpoint = ServiceEndpoint(
        name=str(data["service_id"]),
        url=str(data["url"]),
        target_sla_percent=float(data.get("target_sla_percent", 99.99)),
        max_p99_latency_ms=float(data.get("max_p99_latency_ms", 500.0)),
    )
    monitor.register_endpoint(endpoint)
    for item in probes:
        monitor.record_probe(
            endpoint.name,
            ProbeStatus(item["status"]),
            float(item["latency_ms"]),
            float(item["timestamp"]),
        )
    metrics = monitor.evaluate_availability(endpoint.name)
    out = asdict(metrics)
    if metrics.active_incident is not None:
        out["active_incident"] = metrics.active_incident.value
    _emit(out)
    return 0


def _cmd_check_task(args: argparse.Namespace) -> int:
    data = _read_json_dict(args.input_file)
    env_raw = data.get("environment")
    if not isinstance(env_raw, dict):
        raise ValueError("check-task input requires an 'environment' object")
    env = EnvironmentSpec(**env_raw)
    probes = [BehaviorProbe(**p) for p in data.get("probes", [])]
    task = CodingTaskSpec(
        task_id=str(data["task_id"]),
        repo_slug=str(data["repo_slug"]),
        problem_statement=str(data["problem_statement"]),
        environment=env,
        probes=probes,
    )
    verifier = ReproducibleTaskVerifier()
    outcome = verifier.verify_solution(task, lambda inp, _env: inp)
    _emit(asdict(outcome))
    return 0 if outcome.passed else 1


def _cmd_lineage_check(args: argparse.Namespace) -> int:
    data = _read_json_dict(args.input_file)
    report = validate_lineage_spec(data)
    out: Dict[str, Any] = {
        "passed": report.passed,
        "issues": [asdict(i) for i in report.issues],
        "layers": [list(layer) for layer in report.layers],
    }
    if report.passed:
        envelope = render_lineage_envelope(report, str(data.get("surface_id") or "lineage"), str(data.get("title") or "Data lineage"))
        out["surface"] = envelope
        out["ui_score"] = verify_output(envelope).score
        if args.impact:
            out["downstream_impact"] = list(impact_analysis(report, args.impact))
        if args.mermaid:
            out["mermaid"] = render_lineage_mermaid(report)
    _emit(out)
    return 0 if report.passed else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m surface_karya.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    p_rubric = sub.add_parser("inspect-rubric", help="Print verification rubric and weights")
    p_rubric.add_argument("--rubric", default=None)
    p_verify = sub.add_parser("verify", help="Score a surface payload JSON file")
    p_verify.add_argument("input_file")
    p_verify.add_argument("--rubric", default=None)
    p_repair = sub.add_parser("repair", help="Preview or apply mechanical payload repairs")
    p_repair.add_argument("input_file")
    p_repair.add_argument("--rubric", default=None)
    p_repair.add_argument("--dry-run", action="store_true")
    p_repair.add_argument("--approve", action="store_true", help="Required before writing --out or --ledger")
    p_repair.add_argument("--out", default=None)
    p_repair.add_argument("--ledger", default=None)
    p_probe = sub.add_parser("probe-check", help="Evaluate service probe telemetry JSON")
    p_probe.add_argument("input_file")
    p_task = sub.add_parser("check-task", help="Validate pinned task environment and probes")
    p_task.add_argument("input_file")
    p_lineage = sub.add_parser("lineage-check", help="Validate and render a data-lineage graph spec")
    p_lineage.add_argument("input_file")
    p_lineage.add_argument("--impact", default=None, help="Node id whose downstream assets to list")
    p_lineage.add_argument("--mermaid", action="store_true", help="Include Mermaid flowchart text")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    handlers = {
        "inspect-rubric": _cmd_inspect_rubric,
        "verify": _cmd_verify,
        "repair": _cmd_repair,
        "probe-check": _cmd_probe_check,
        "check-task": _cmd_check_task,
        "lineage-check": _cmd_lineage_check,
    }
    try:
        return handlers[args.command](args)
    except (FileNotFoundError, KeyError, PermissionError, TaskVerificationError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
