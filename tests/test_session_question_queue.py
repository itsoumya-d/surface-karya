import math
import random
import pytest

from surface_karya import (
    QuestionDispatchError,
    QueueCapacityError,
    SessionQuestion,
    SessionQuestionQueue,
    SessionQueueError,
    TeamLane,
)


def test_normal_enqueue_and_dispatch_within_session_window():
    """Normal case: B2B, B2C, and Enabler session questions enqueue and resolve cleanly."""
    queue = SessionQuestionQueue(session_id="sess-101", max_queue_size=4, silence_timeout_ms=5_000)
    queue.enqueue(SessionQuestion("q-1", TeamLane.B2B, "partner-ops", "Can partners customize webhook retries?", 1_000, 10_000))
    queue.enqueue(SessionQuestion("q-2", TeamLane.B2C, "guest", "How do offline QR vouchers refresh?", 1_500, 10_000))
    snapshot = queue.dispatch_next(responder=lambda q: f"Answered ({q.team_lane.value}): {q.question_id}", now_ms=2_000)
    assert snapshot.question_id == "q-1"
    assert snapshot.status == "ANSWERED"
    health = queue.evaluate_health(now_ms=3_000)
    assert health.pending_count == 1 and health.answered_count == 1 and health.alerts == ()


def test_empty_input_and_empty_dispatch_rejected():
    """Empty input: blank prompts, blank IDs, or empty queue dispatch raise SessionQueueError."""
    with pytest.raises(SessionQueueError, match="session_id"):
        SessionQuestionQueue(session_id="   ", max_queue_size=2)
    queue = SessionQuestionQueue(session_id="sess-empty", max_queue_size=2)
    with pytest.raises(SessionQueueError, match="prompt"):
        queue.enqueue(SessionQuestion("q-e", TeamLane.ENABLER, "eng", "   ", 1_000, 5_000))
    with pytest.raises(SessionQueueError, match="pending"):
        queue.dispatch_next(responder=lambda q: "ok", now_ms=1_000)


def test_malformed_and_garbage_inputs_rejected():
    """Malformed/garbage case: invalid lane, negative TTL, or bad queue limit fail loudly."""
    with pytest.raises(SessionQueueError, match="max_queue_size"):
        SessionQuestionQueue(session_id="sess-bad", max_queue_size=0)
    queue = SessionQuestionQueue(session_id="sess-garbage", max_queue_size=3)
    with pytest.raises(SessionQueueError, match="team_lane"):
        queue.enqueue(SessionQuestion("q-bad-lane", "unknown", "user", "Valid?", 1_000, 5_000))  # type: ignore[arg-type]
    with pytest.raises(SessionQueueError, match="ttl_ms"):
        queue.enqueue(SessionQuestion("q-neg-ttl", TeamLane.B2B, "user", "Valid?", 1_000, -10))
    with pytest.raises(SessionQueueError, match="now_ms"):
        queue.evaluate_health(now_ms=-5)
    assert math.isfinite(queue.evaluate_health(now_ms=1_000).failure_handling_rate)


def test_boundary_queue_limit_and_exact_ttl_cutoff():
    """Boundary case: enforces exact max_queue_size cap and inclusive TTL boundary."""
    queue = SessionQuestionQueue(session_id="sess-bound", max_queue_size=2, silence_timeout_ms=20_000)
    queue.enqueue(SessionQuestion("q-1", TeamLane.B2B, "u1", "First?", 1_000, 5_000))
    queue.enqueue(SessionQuestion("q-2", TeamLane.B2C, "u2", "Second?", 1_000, 5_000))
    with pytest.raises(QueueCapacityError, match="Queue capacity 2 reached"):
        queue.enqueue(SessionQuestion("q-3", TeamLane.ENABLER, "u3", "Overflow?", 1_000, 5_000))
    assert queue.evaluate_health(now_ms=6_000).expired_count == 0
    past_edge = queue.evaluate_health(now_ms=6_001)
    assert past_edge.expired_count == 2
    assert any(a.kind == "LATE_RESPONSE" and "Extend deadline" in a.action for a in past_edge.alerts)


def test_dependency_failure_and_silent_session_alerts():
    """Dependency failure & silent session: responder failure preserves queue item and silent host emits alert."""
    queue = SessionQuestionQueue(session_id="sess-dep", max_queue_size=3, silence_timeout_ms=2_000)
    queue.enqueue(SessionQuestion("q-1", TeamLane.ENABLER, "ops", "Why are workers delayed?", 1_000, 10_000))
    with pytest.raises(QuestionDispatchError, match="upstream Q&A service timed out"):
        queue.dispatch_next(responder=lambda _q: (_ for _ in ()).throw(TimeoutError("upstream Q&A service timed out")), now_ms=1_500)
    health = queue.evaluate_health(now_ms=4_000)
    assert health.pending_count == 1 and health.failed_dispatch_count == 1
    assert any(a.kind == "SILENT_SESSION" and "Page facilitator" in a.action for a in health.alerts)


def test_property_queue_bounds_and_conservation_across_random_ops():
    """Property test: active queue never exceeds max_queue_size and all submitted counts remain conserved."""
    rng = random.Random(20261206)
    queue = SessionQuestionQueue(session_id="sess-prop", max_queue_size=5, silence_timeout_ms=3_000)
    submitted = 0
    for step in range(40):
        now = 1_000 + step * 400
        if rng.random() < 0.7:
            q = SessionQuestion(f"q-{step}", rng.choice([TeamLane.B2B, TeamLane.B2C, TeamLane.ENABLER]), f"u-{step}", f"Q{step}?", now, rng.choice([500, 2_000, 5_000]))
            try:
                queue.enqueue(q)
                submitted += 1
            except QueueCapacityError:
                pass
        if queue.pending_count > 0 and rng.random() < 0.5:
            if rng.random() < 0.2:
                try:
                    queue.dispatch_next(lambda _q: (_ for _ in ()).throw(RuntimeError("boom")), now_ms=now)
                except QuestionDispatchError:
                    pass
            else:
                queue.dispatch_next(lambda q: f"ok:{q.question_id}", now_ms=now)
        health = queue.evaluate_health(now_ms=now)
        assert health.pending_count <= 5
        assert health.answered_count + health.pending_count + health.expired_count == submitted
