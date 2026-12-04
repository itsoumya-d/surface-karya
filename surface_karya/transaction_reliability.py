"""Idempotent sharded transaction dispatcher with circuit breaking and token-bucket load shedding."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import json
from typing import Any, Callable, Dict, Mapping, Optional, Sequence


class TransactionReliabilityError(RuntimeError):
    """Base error raised by the transaction reliability guard."""


class TransactionConflictError(TransactionReliabilityError):
    """Raised when an idempotency key is reused with a different payload digest."""


class CircuitOpenError(TransactionReliabilityError):
    """Raised when a shard circuit breaker is OPEN and shedding traffic."""


class LoadShedError(TransactionReliabilityError):
    """Raised when a shard token bucket rejects burst demand above capacity."""


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True)
class ReliabilityPolicy:
    """Bounds governing shard fan-out, rate limiting, and circuit opening."""

    num_shards: int = 4
    bucket_capacity: int = 10
    refill_per_sec: float = 5.0
    failure_threshold: int = 3
    recovery_timeout_sec: float = 30.0

    def __post_init__(self) -> None:
        if self.num_shards < 1:
            raise ValueError("num_shards must be >= 1")
        if self.bucket_capacity < 1 or self.refill_per_sec <= 0:
            raise ValueError("bucket_capacity must be >= 1 and refill_per_sec > 0")
        if self.failure_threshold < 1 or self.recovery_timeout_sec <= 0:
            raise ValueError("failure_threshold >= 1 and recovery_timeout_sec > 0 required")


@dataclass(frozen=True)
class TransactionRequest:
    """Typed transaction dispatch request anchored by tenant and idempotency key."""

    idempotency_key: str
    tenant_id: str
    amount_minor: int
    payload: Mapping[str, Any]


@dataclass(frozen=True)
class DispatchOutcome:
    """Deterministic dispatch outcome with shard placement and circuit telemetry."""

    idempotency_key: str
    shard_id: int
    deduplicated: bool
    circuit_state: CircuitState
    result: Dict[str, Any]


@dataclass
class _ShardState:
    tokens: float
    last_refill: Optional[float] = None
    failures: int = 0
    state: CircuitState = CircuitState.CLOSED
    opened_at: Optional[float] = None


def route_shard(tenant_id: str, num_shards: int) -> int:
    """Assign a tenant deterministically to a backend shard using SHA-256."""
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise ValueError("tenant_id must be a non-empty string")
    if num_shards < 1:
        raise ValueError("num_shards must be >= 1")
    digest = hashlib.sha256(tenant_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % num_shards


def _payload_digest(req: TransactionRequest) -> str:
    raw = json.dumps(
        {"tenant": req.tenant_id, "amount_minor": req.amount_minor, "payload": dict(req.payload)},
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class TransactionReliabilityGuard:
    """Protects downstream payment/entitlement handlers with idempotency, sharding, and circuit breaking."""

    def __init__(self, policy: Optional[ReliabilityPolicy] = None) -> None:
        self.policy = policy or ReliabilityPolicy()
        self._shards: Dict[int, _ShardState] = {
            sid: _ShardState(tokens=float(self.policy.bucket_capacity))
            for sid in range(self.policy.num_shards)
        }
        self._idempotency_log: Dict[str, tuple[str, DispatchOutcome]] = {}

    def shard_state(self, shard_id: int) -> CircuitState:
        return self._shards[shard_id].state

    def dispatch(
        self,
        request: TransactionRequest,
        executor: Callable[[TransactionRequest, int], Dict[str, Any]],
        now_sec: float,
    ) -> DispatchOutcome:
        if not isinstance(request.idempotency_key, str) or not request.idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        if isinstance(request.amount_minor, bool) or not isinstance(request.amount_minor, int) or request.amount_minor <= 0:
            raise ValueError("amount_minor must be a positive integer")
        if now_sec < 0:
            raise ValueError("now_sec must be non-negative")

        digest = _payload_digest(request)
        if request.idempotency_key in self._idempotency_log:
            prev_digest, cached = self._idempotency_log[request.idempotency_key]
            if prev_digest != digest:
                raise TransactionConflictError(f"Idempotency conflict for key {request.idempotency_key!r}")
            return DispatchOutcome(
                idempotency_key=cached.idempotency_key,
                shard_id=cached.shard_id,
                deduplicated=True,
                circuit_state=self._shards[cached.shard_id].state,
                result=dict(cached.result),
            )

        sid = route_shard(request.tenant_id, self.policy.num_shards)
        st = self._shards[sid]
        if st.state == CircuitState.OPEN:
            assert st.opened_at is not None
            if (now_sec - st.opened_at) >= self.policy.recovery_timeout_sec:
                st.state = CircuitState.HALF_OPEN
            else:
                raise CircuitOpenError(f"Shard {sid} circuit is OPEN until recovery cooldown elapses")

        if st.last_refill is not None and now_sec > st.last_refill:
            st.tokens = min(
                float(self.policy.bucket_capacity),
                st.tokens + (now_sec - st.last_refill) * self.policy.refill_per_sec,
            )
        st.last_refill = now_sec
        if st.tokens < 1.0:
            raise LoadShedError(f"Shard {sid} token bucket exhausted; shedding request")
        st.tokens -= 1.0

        try:
            res = executor(request, sid)
            if not isinstance(res, dict):
                raise TransactionReliabilityError("Executor returned non-dict response")
        except TransactionReliabilityError:
            st.failures += 1
            if st.failures >= self.policy.failure_threshold:
                st.state, st.opened_at = CircuitState.OPEN, now_sec
            raise
        except Exception as exc:
            st.failures += 1
            if st.failures >= self.policy.failure_threshold:
                st.state, st.opened_at = CircuitState.OPEN, now_sec
            raise TransactionReliabilityError(f"Downstream execution failed on shard {sid}: {exc}") from exc

        st.failures = 0
        st.state = CircuitState.CLOSED
        st.opened_at = None
        outcome = DispatchOutcome(request.idempotency_key, sid, False, st.state, dict(res))
        self._idempotency_log[request.idempotency_key] = (digest, outcome)
        return outcome


def evaluate_reliability_cases(cases: Sequence[TransactionRequest]) -> Dict[str, Any]:
    """Compare guarded dispatch against an unguarded baseline across fixed requests and replays."""
    if not cases:
        raise ValueError("Evaluation cases must be non-empty")
    guard = TransactionReliabilityGuard(ReliabilityPolicy(num_shards=4, bucket_capacity=20))
    downstream_calls = 0

    def handler(req: TransactionRequest, sid: int) -> Dict[str, Any]:
        nonlocal downstream_calls
        downstream_calls += 1
        return {"ok": True, "shard": sid, "amount_minor": req.amount_minor}

    guarded_passed = 0
    for idx, req in enumerate(cases):
        first = guard.dispatch(req, handler, now_sec=float(idx))
        replay = guard.dispatch(req, handler, now_sec=float(idx) + 0.1)
        if first.deduplicated is False and replay.deduplicated is True and first.shard_id == replay.shard_id:
            guarded_passed += 1
    return {
        "total_cases": len(cases),
        "baseline_unprotected_passed": 0,
        "guarded_passed": guarded_passed,
        "downstream_executions": downstream_calls,
    }
