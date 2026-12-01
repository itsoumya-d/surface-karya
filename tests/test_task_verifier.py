"""Tests for Reproducible Task Environment & Deterministic Verifier Engine."""

import pytest

from surface_karya.task_verifier import (
    BehaviorProbe,
    CodingTaskSpec,
    EnvironmentSpec,
    ReproducibleTaskVerifier,
    TaskVerificationError,
)


def _pinned_env() -> EnvironmentSpec:
    return EnvironmentSpec(
        base_image="python:3.11.8-slim",
        runtime_version="3.11.8",
        base_commit="a1b2c3d4",
        dependencies={"pytest": "8.2.0", "fastapi": "0.111.0"},
        seed=42,
        timeout_seconds=10.0,
    )


def test_normal_valid_solution_passes_deterministically() -> None:
    """1. Normal case: valid non-hardcoded solution passes all probes deterministically."""
    env = _pinned_env()
    task = CodingTaskSpec(
        task_id="task-rate-limit-01",
        repo_slug="core/router",
        problem_statement="Compute clamped sliding-window rate allowance",
        environment=env,
        probes=[
            BehaviorProbe("p1", {"count": 2, "limit": 5}, 3),
            BehaviorProbe("p2", {"count": 7, "limit": 5}, 0),
        ],
    )
    verifier = ReproducibleTaskVerifier()
    outcome = verifier.verify_solution(task, lambda inp, _env: max(0, inp["limit"] - inp["count"]))

    assert outcome.passed is True
    assert outcome.passed_probes == 2
    assert outcome.hardcoded_stub_detected is False
    assert outcome.environment_hash == env.fingerprint()


def test_empty_probes_or_empty_image_rejected() -> None:
    """2. Empty input: empty probes or empty base_image raises TaskVerificationError."""
    with pytest.raises(TaskVerificationError, match="base_image must be non-empty"):
        EnvironmentSpec("", "3.11.8", "a1b2c3d")

    with pytest.raises(TaskVerificationError, match="at least one BehaviorProbe"):
        CodingTaskSpec("t-empty", "repo/x", "Fix bug", _pinned_env(), probes=[])


def test_invalid_floating_tags_or_short_commit_rejected() -> None:
    """3. Malformed input: floating :latest tags, '*' versions, or short commits rejected."""
    with pytest.raises(TaskVerificationError, match="floating ':latest'"):
        EnvironmentSpec("python:latest", "3.11.8", "a1b2c3d")

    with pytest.raises(TaskVerificationError, match="pinned version"):
        EnvironmentSpec("python:3.11.8-slim", "3.11.8", "a1b2c3d", dependencies={"pytest": "*"})

    with pytest.raises(TaskVerificationError, match="git commit hash"):
        EnvironmentSpec("python:3.11.8-slim", "3.11.8", "abc")


def test_boundary_hardcoded_constant_stub_rejected() -> None:
    """4. Boundary value: hardcoded constant returning single expected output fails verification."""
    task = CodingTaskSpec(
        task_id="task-stub-check",
        repo_slug="core/calc",
        problem_statement="Sum distinct pairs",
        environment=_pinned_env(),
        probes=[
            BehaviorProbe("p1", {"x": 1}, 10),
            BehaviorProbe("p2", {"x": 2}, 20),
        ],
    )
    verifier = ReproducibleTaskVerifier(reject_constant_stubs=True)
    outcome = verifier.verify_solution(task, lambda _inp, _env: 10)

    assert outcome.passed is False
    assert outcome.hardcoded_stub_detected is True
    assert any("hardcoded constant" in r for r in outcome.failure_reasons)


def test_timeout_dependency_raises_verification_error() -> None:
    """5. Failing dependency: executor TimeoutError surfaces clear TaskVerificationError."""
    task = CodingTaskSpec(
        task_id="task-timeout",
        repo_slug="core/worker",
        problem_statement="Execute slow job",
        environment=_pinned_env(),
        probes=[BehaviorProbe("p1", {"n": 1}, 1)],
    )
    verifier = ReproducibleTaskVerifier()

    def timeout_executor(_inp, _env):
        raise TimeoutError("container sandbox exceeded deadline")

    with pytest.raises(TaskVerificationError, match="Executor timed out on probe 'p1'"):
        verifier.verify_solution(task, timeout_executor)


def test_invariant_environment_fingerprint_reproducible() -> None:
    """6. Property invariant: identical pinned environments yield identical SHA-256 fingerprints."""
    env_a = EnvironmentSpec(
        base_image="python:3.11.8-slim",
        runtime_version="3.11.8",
        base_commit="deadbeef",
        dependencies={"b": "2.0.0", "a": "1.0.0"},
        seed=7,
    )
    env_b = EnvironmentSpec(
        base_image="python:3.11.8-slim",
        runtime_version="3.11.8",
        base_commit="deadbeef",
        dependencies={"a": "1.0.0", "b": "2.0.0"},
        seed=7,
    )
    env_mutated = EnvironmentSpec(
        base_image="python:3.11.8-slim",
        runtime_version="3.11.8",
        base_commit="deadbeef",
        dependencies={"a": "1.0.0", "b": "2.0.1"},
        seed=7,
    )
    assert env_a.fingerprint() == env_b.fingerprint()
    assert env_a.fingerprint() != env_mutated.fingerprint()
