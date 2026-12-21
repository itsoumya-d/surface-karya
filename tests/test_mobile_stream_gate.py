"""Tests for mobile REST & AI streaming endpoint gate."""

from __future__ import annotations

import pytest

from surface_karya.mobile_stream_gate import (
    EndpointPolicy,
    MobileApiConfigError,
    MobileApiOutcome,
    MobileApiRequest,
    StreamEvalSummary,
    handle_mobile_api_call,
    run_mobile_stream_eval,
)


def _policy(**overrides: object) -> EndpointPolicy:
    base = dict(
        allowed_methods=("GET", "POST"),
        max_payload_bytes=4096,
        max_latency_ms=1500,
        max_chunks=4,
        max_retries=1,
    )
    base.update(overrides)
    return EndpointPolicy(**base)


def _req(**overrides: object) -> MobileApiRequest:
    base = dict(
        request_id="req-1",
        method="POST",
        path="/api/v1/assistant/stream",
        idempotency_key="idem-001",
        timeout_ms=1000,
        payload_bytes=256,
        stream=True,
    )
    base.update(overrides)
    return MobileApiRequest(**base)


def test_normal_rest_and_streaming_succeed() -> None:
    def ok_stream(_: MobileApiRequest) -> dict[str, object]:
        return {
            "status_code": 200,
            "content_type": "text/event-stream",
            "latency_ms": 120,
            "chunks": ['{"delta":"Hello "}', '{"delta":"world"}'],
            "done": True,
        }

    out = handle_mobile_api_call(_req(), _policy(), ok_stream)
    assert isinstance(out, MobileApiOutcome)
    assert out.ok is True
    assert out.error_code is None
    assert out.assembled_text == "Hello world"
    assert out.attempts == 1
    assert len(out.digest) == 64

    json_out = handle_mobile_api_call(
        _req(request_id="req-2", idempotency_key="idem-002", method="GET", path="/api/v1/profile", stream=False),
        _policy(),
        lambda _: {"status_code": 200, "content_type": "application/json", "latency_ms": 40, "body": '{"ok":true}'},
    )
    assert json_out.ok is True
    assert json_out.assembled_text == '{"ok":true}'


def test_empty_inputs_rejected() -> None:
    with pytest.raises(MobileApiConfigError, match="request_id"):
        handle_mobile_api_call(_req(request_id="  "), _policy(), lambda _: {})
    with pytest.raises(MobileApiConfigError, match="path"):
        handle_mobile_api_call(_req(path=""), _policy(), lambda _: {})
    with pytest.raises(MobileApiConfigError, match="allowed_methods"):
        handle_mobile_api_call(_req(), _policy(allowed_methods=()), lambda _: {})
    with pytest.raises(MobileApiConfigError, match="cases"):
        run_mobile_stream_eval([])


def test_malformed_inputs_and_unsafe_paths_rejected() -> None:
    with pytest.raises(MobileApiConfigError, match="method"):
        handle_mobile_api_call(_req(method="TRACE"), _policy(), lambda _: {})
    with pytest.raises(MobileApiConfigError, match="relative"):
        handle_mobile_api_call(_req(path="https://evil.example/steal"), _policy(), lambda _: {})
    with pytest.raises(MobileApiConfigError, match="relative"):
        handle_mobile_api_call(_req(path="/api/../../etc/passwd"), _policy(), lambda _: {})
    with pytest.raises(MobileApiConfigError, match="timeout_ms"):
        handle_mobile_api_call(_req(timeout_ms=0), _policy(), lambda _: {})


def test_boundary_payload_chunks_and_latency() -> None:
    at_limit = handle_mobile_api_call(
        _req(payload_bytes=4096),
        _policy(max_payload_bytes=4096, max_latency_ms=1500, max_chunks=2),
        lambda _: {
            "status_code": 200,
            "content_type": "text/event-stream",
            "latency_ms": 1500,
            "chunks": ['{"delta":"a"}', '{"delta":"b"}'],
            "done": True,
        },
    )
    assert at_limit.ok is True
    assert at_limit.assembled_text == "ab"

    over_payload = handle_mobile_api_call(_req(payload_bytes=4097), _policy(max_payload_bytes=4096), lambda _: {})
    assert over_payload.ok is False
    assert over_payload.error_code == "payload_too_large"

    over_chunks = handle_mobile_api_call(
        _req(),
        _policy(max_chunks=2),
        lambda _: {
            "status_code": 200,
            "content_type": "text/event-stream",
            "latency_ms": 100,
            "chunks": ['{"delta":"a"}', '{"delta":"b"}', '{"delta":"c"}'],
            "done": True,
        },
    )
    assert over_chunks.ok is False
    assert over_chunks.error_code == "stream_chunk_limit"


def test_dependency_timeout_retry_and_secret_redaction() -> None:
    calls = {"n": 0}

    def flaky(_: MobileApiRequest) -> dict[str, object]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("upstream timeout api_key=sk-secret-999")
        return {"status_code": 200, "content_type": "text/event-stream", "latency_ms": 90, "chunks": ['{"delta":"ok"}'], "done": True}

    recovered = handle_mobile_api_call(_req(), _policy(max_retries=1), flaky)
    assert recovered.ok is True
    assert recovered.attempts == 2

    def always_fail(_: MobileApiRequest) -> dict[str, object]:
        raise RuntimeError("boom token=secret-abc-123")

    failed = handle_mobile_api_call(_req(idempotency_key="idem-fail"), _policy(max_retries=1), always_fail)
    assert failed.ok is False
    assert failed.error_code == "transport_error"
    assert failed.attempts == 2
    assert "secret-abc-123" not in (failed.error_detail or "")


def test_invariants_idempotency_and_digest_determinism() -> None:
    seen: set[str] = set()
    transport = lambda _: {
        "status_code": 200,
        "content_type": "text/event-stream",
        "latency_ms": 50,
        "chunks": ['{"delta":"hi"}'],
        "done": True,
    }
    first = handle_mobile_api_call(_req(idempotency_key="dup-1"), _policy(), transport, seen_keys=seen)
    second = handle_mobile_api_call(_req(idempotency_key="dup-1"), _policy(), transport, seen_keys=seen)
    assert first.ok is True
    assert second.ok is False
    assert second.error_code == "duplicate_idempotency_key"
    assert first.digest == handle_mobile_api_call(_req(idempotency_key="other-1"), _policy(), transport).digest


def test_eval_suite_beats_naive_baseline() -> None:
    summary = run_mobile_stream_eval()
    assert isinstance(summary, StreamEvalSummary)
    assert summary.total_cases == 12
    assert summary.after_correct == 12
    assert summary.after_correct > summary.before_correct
    assert summary.after_accuracy == 1.0
    assert summary.elapsed_ms >= 0.0
