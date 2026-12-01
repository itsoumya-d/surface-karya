"""Reproducible Coding Environment & Deterministic Verifier Engine."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List


class TaskVerificationError(ValueError):
    """Raised when a coding task specification or reproducible environment is invalid."""


@dataclass(frozen=True)
class EnvironmentSpec:
    """Pinned runtime environment required to reproduce a repository coding task."""

    base_image: str
    runtime_version: str
    base_commit: str
    dependencies: Dict[str, str] = field(default_factory=dict)
    seed: int = 42
    timeout_seconds: float = 30.0
    env_vars: Dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.base_image or not self.base_image.strip():
            raise TaskVerificationError("base_image must be non-empty")
        if ":latest" in self.base_image.lower():
            raise TaskVerificationError("base_image cannot use floating ':latest' tag")
        if not self.runtime_version or not self.runtime_version.strip():
            raise TaskVerificationError("runtime_version must be specified")
        if not self.base_commit or len(self.base_commit.strip()) < 7:
            raise TaskVerificationError("base_commit must be a valid git commit hash (>=7 chars)")
        if self.seed < 0:
            raise TaskVerificationError("seed must be non-negative")
        if self.timeout_seconds <= 0:
            raise TaskVerificationError("timeout_seconds must be positive")
        for pkg, ver in self.dependencies.items():
            if not ver or ver.strip() in ("*", "latest", "any"):
                raise TaskVerificationError(f"Dependency '{pkg}' must use a pinned version, got '{ver}'")

    def fingerprint(self) -> str:
        """Compute canonical SHA-256 hash uniquely identifying this pinned environment."""
        payload = {
            "base_image": self.base_image.strip(),
            "runtime_version": self.runtime_version.strip(),
            "base_commit": self.base_commit.strip(),
            "dependencies": dict(sorted(self.dependencies.items())),
            "seed": self.seed,
            "env_vars": dict(sorted(self.env_vars.items())),
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class BehaviorProbe:
    """Behavioral test probe verifying functional invariants beyond hardcoded outputs."""

    probe_id: str
    inputs: Dict[str, Any]
    expected_output: Any


@dataclass(frozen=True)
class CodingTaskSpec:
    """Self-contained coding benchmark task anchored to a repository commit and verifier."""

    task_id: str
    repo_slug: str
    problem_statement: str
    environment: EnvironmentSpec
    probes: List[BehaviorProbe] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.task_id or not self.task_id.strip():
            raise TaskVerificationError("task_id must be non-empty")
        if not self.repo_slug or not self.repo_slug.strip():
            raise TaskVerificationError("repo_slug must be non-empty")
        if not self.problem_statement or not self.problem_statement.strip():
            raise TaskVerificationError("problem_statement must be non-empty")
        if not self.probes:
            raise TaskVerificationError("CodingTaskSpec must define at least one BehaviorProbe")


@dataclass(frozen=True)
class VerificationOutcome:
    """Deterministic verdict returned after executing all probes under timeout bounds."""

    task_id: str
    passed: bool
    environment_hash: str
    passed_probes: int
    total_probes: int
    hardcoded_stub_detected: bool
    failure_reasons: List[str]
    duration_ms: float


class ReproducibleTaskVerifier:
    """Validates pinned environments and verifies candidate solutions deterministically."""

    def __init__(self, reject_constant_stubs: bool = True) -> None:
        self.reject_constant_stubs = reject_constant_stubs

    def verify_solution(
        self,
        task: CodingTaskSpec,
        executor: Callable[[Dict[str, Any], EnvironmentSpec], Any],
    ) -> VerificationOutcome:
        """Run all task probes inside a timed deterministic verification loop."""
        env_hash = task.environment.fingerprint()
        t0 = time.perf_counter()
        passed_count = 0
        observed_outputs: List[Any] = []
        expected_outputs: List[Any] = [p.expected_output for p in task.probes]
        failures: List[str] = []

        for probe in task.probes:
            elapsed = time.perf_counter() - t0
            if elapsed > task.environment.timeout_seconds:
                raise TaskVerificationError(
                    f"Task {task.task_id} exceeded timeout ({elapsed:.2f}s > {task.environment.timeout_seconds}s)"
                )
            try:
                actual = executor(probe.inputs, task.environment)
            except TimeoutError as exc:
                raise TaskVerificationError(f"Executor timed out on probe '{probe.probe_id}': {exc}") from exc
            except Exception as exc:
                failures.append(f"{probe.probe_id}: raised {type(exc).__name__}: {exc}")
                continue

            observed_outputs.append(actual)
            if actual == probe.expected_output:
                passed_count += 1
            else:
                failures.append(f"{probe.probe_id}: expected {probe.expected_output!r}, got {actual!r}")

        hardcoded = False
        distinct_expected = len({json.dumps(x, sort_keys=True, default=str) for x in expected_outputs})
        distinct_observed = len({json.dumps(x, sort_keys=True, default=str) for x in observed_outputs})
        if self.reject_constant_stubs and distinct_expected > 1 and distinct_observed == 1 and observed_outputs:
            hardcoded = True
            failures.append("hardcoded constant output rejected across varying behavioral probes")

        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        all_passed = passed_count == len(task.probes) and not hardcoded and not failures
        return VerificationOutcome(
            task_id=task.task_id,
            passed=all_passed,
            environment_hash=env_hash,
            passed_probes=passed_count,
            total_probes=len(task.probes),
            hardcoded_stub_detected=hardcoded,
            failure_reasons=failures,
            duration_ms=duration_ms,
        )
