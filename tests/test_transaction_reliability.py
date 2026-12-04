import pytest

from surface_karya import (
    CircuitOpenError,
    CircuitState,
    LoadShedError,
    ReliabilityPolicy,
    TransactionConflictError,
    TransactionReliabilityError,
    TransactionReliabilityGuard,
    TransactionRequest,
    evaluate_reliability_cases,
    route_shard,
)


def _ok_executor(req: TransactionRequest, shard_id: int) -> dict:
    return {"accepted": True, "shard": shard_id, "amount": req.amount_minor}


def test_1_normal_sharded_idempotent_dispatch_and_replay():
    guard = TransactionReliabilityGuard(ReliabilityPolicy(num_shards=4))
    req = TransactionRequest("tx-001", "tenant-alpha", 1999, {"plan": "pro"})
    first = guard.dispatch(req, _ok_executor, now_sec=10.0)
    second = guard.dispatch(req, _ok_executor, now_sec=10.2)
    assert first.deduplicated is False
    assert second.deduplicated is True
    assert first.shard_id == second.shard_id
    assert first.result == second.result


def test_2_empty_inputs_rejected():
    guard = TransactionReliabilityGuard()
    with pytest.raises(ValueError, match="idempotency_key"):
        guard.dispatch(TransactionRequest("  ", "tenant-a", 100, {}), _ok_executor, now_sec=0.0)
    with pytest.raises(ValueError, match="tenant_id"):
        route_shard("", 4)
    with pytest.raises(ValueError, match="non-empty"):
        evaluate_reliability_cases([])


def test_3_malformed_amount_and_idempotency_conflict_rejected():
    guard = TransactionReliabilityGuard()
    with pytest.raises(ValueError, match="amount_minor"):
        guard.dispatch(TransactionRequest("tx-bad", "tenant-a", -50, {}), _ok_executor, now_sec=0.0)
    guard.dispatch(TransactionRequest("tx-dup", "tenant-a", 500, {"tier": "a"}), _ok_executor, now_sec=1.0)
    with pytest.raises(TransactionConflictError, match="Idempotency conflict"):
        guard.dispatch(TransactionRequest("tx-dup", "tenant-a", 900, {"tier": "a"}), _ok_executor, now_sec=2.0)


def test_4_boundary_token_bucket_load_shedding():
    guard = TransactionReliabilityGuard(ReliabilityPolicy(num_shards=1, bucket_capacity=2, refill_per_sec=1.0))
    guard.dispatch(TransactionRequest("b-1", "t1", 100, {}), _ok_executor, now_sec=5.0)
    guard.dispatch(TransactionRequest("b-2", "t1", 100, {}), _ok_executor, now_sec=5.0)
    with pytest.raises(LoadShedError, match="shedding"):
        guard.dispatch(TransactionRequest("b-3", "t1", 100, {}), _ok_executor, now_sec=5.0)
    res = guard.dispatch(TransactionRequest("b-3", "t1", 100, {}), _ok_executor, now_sec=6.1)
    assert res.result["accepted"] is True


def test_5_dependency_timeout_trips_circuit_breaker_and_recovers():
    guard = TransactionReliabilityGuard(
        ReliabilityPolicy(num_shards=1, bucket_capacity=10, failure_threshold=2, recovery_timeout_sec=15.0)
    )

    def flaky_executor(req: TransactionRequest, sid: int) -> dict:
        raise TimeoutError("downstream gateway timeout")

    with pytest.raises(TransactionReliabilityError, match="downstream gateway timeout"):
        guard.dispatch(TransactionRequest("f-1", "t1", 100, {}), flaky_executor, now_sec=1.0)
    assert guard.shard_state(0) == CircuitState.CLOSED
    with pytest.raises(TransactionReliabilityError, match="downstream gateway timeout"):
        guard.dispatch(TransactionRequest("f-2", "t1", 100, {}), flaky_executor, now_sec=2.0)
    assert guard.shard_state(0) == CircuitState.OPEN
    with pytest.raises(CircuitOpenError, match="OPEN"):
        guard.dispatch(TransactionRequest("f-3", "t1", 100, {}), _ok_executor, now_sec=10.0)
    recovered = guard.dispatch(TransactionRequest("f-3", "t1", 100, {}), _ok_executor, now_sec=18.0)
    assert recovered.circuit_state == CircuitState.CLOSED
    assert guard.shard_state(0) == CircuitState.CLOSED


def test_6_property_shard_routing_deterministic_and_bounded():
    for i in range(40):
        tid = f"tenant-{i}"
        s1 = route_shard(tid, 8)
        s2 = route_shard(tid, 8)
        assert 0 <= s1 < 8
        assert s1 == s2


def test_7_eval_12_fixed_cases_and_replay_prevented():
    cases = [TransactionRequest(f"ev-{i}", f"tenant-{i % 4}", 500 + i, {"idx": i}) for i in range(12)]
    report = evaluate_reliability_cases(cases)
    assert report == {
        "total_cases": 12,
        "baseline_unprotected_passed": 0,
        "guarded_passed": 12,
        "downstream_executions": 12,
    }
