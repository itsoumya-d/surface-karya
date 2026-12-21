"""Mobile REST and AI streaming response gate with bounded retries and secret redaction."""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

_SECRET_RE = re.compile(r"(?:api_?key|token|secret|authorization)=[^\s&]+", re.IGNORECASE)


class MobileApiConfigError(ValueError):
    """Raised when a mobile API request or endpoint policy is empty or malformed."""


@dataclass(frozen=True)
class EndpointPolicy:
    allowed_methods: tuple[str, ...] = ("GET", "POST")
    max_payload_bytes: int = 8192
    max_latency_ms: int = 2000
    max_chunks: int = 16
    max_retries: int = 1


@dataclass(frozen=True)
class MobileApiRequest:
    request_id: str
    method: str
    path: str
    idempotency_key: str
    timeout_ms: int = 1000
    payload_bytes: int = 0
    stream: bool = False


@dataclass(frozen=True)
class MobileApiOutcome:
    request_id: str
    ok: bool
    status_code: int
    attempts: int
    latency_ms: int
    assembled_text: str
    digest: str
    error_code: str | None = None
    error_detail: str | None = None


@dataclass(frozen=True)
class StreamEvalSummary:
    total_cases: int
    before_correct: int
    after_correct: int
    before_accuracy: float
    after_accuracy: float
    elapsed_ms: float


def _redact(text: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", text)


def _validate_inputs(request: MobileApiRequest, policy: EndpointPolicy) -> None:
    if not policy.allowed_methods or any(not m.strip() for m in policy.allowed_methods):
        raise MobileApiConfigError("allowed_methods must be non-empty")
    if policy.max_payload_bytes <= 0 or policy.max_latency_ms <= 0 or policy.max_chunks <= 0 or policy.max_retries < 0:
        raise MobileApiConfigError("policy bounds must be positive (max_retries >= 0)")
    if not request.request_id.strip():
        raise MobileApiConfigError("request_id must be non-empty")
    if not request.idempotency_key.strip():
        raise MobileApiConfigError("idempotency_key must be non-empty")
    method = request.method.upper()
    if method not in {m.upper() for m in policy.allowed_methods}:
        raise MobileApiConfigError(f"unsupported method: {request.method!r}")
    if not request.path.startswith("/") or request.path.startswith("//") or ".." in request.path or "://" in request.path:
        raise MobileApiConfigError("path must be a safe relative API path")
    if request.timeout_ms <= 0 or request.payload_bytes < 0:
        raise MobileApiConfigError("timeout_ms must be positive and payload_bytes >= 0")


def _digest_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _fail(req: MobileApiRequest, code: str, attempts: int = 0, status: int = 0, latency: int = 0, detail: str | None = None) -> MobileApiOutcome:
    return MobileApiOutcome(req.request_id, False, status, attempts, latency, "", _digest_text(""), code, detail)


def handle_mobile_api_call(
    request: MobileApiRequest,
    policy: EndpointPolicy,
    transport: Callable[[MobileApiRequest], Mapping[str, object]],
    *,
    seen_keys: set[str] | None = None,
) -> MobileApiOutcome:
    """Validate, invoke with bounded retry, and verify REST or streamed AI responses."""
    _validate_inputs(request, policy)
    if request.payload_bytes > policy.max_payload_bytes:
        return _fail(request, "payload_too_large")
    if seen_keys is not None:
        if request.idempotency_key in seen_keys:
            return _fail(request, "duplicate_idempotency_key")
        seen_keys.add(request.idempotency_key)

    last_err = ""
    raw: Mapping[str, object] | None = None
    attempts = 0
    for attempts in range(1, policy.max_retries + 2):
        try:
            raw = transport(request)
            break
        except Exception as exc:
            last_err = _redact(f"{type(exc).__name__}: {exc}")
    if raw is None:
        return _fail(request, "transport_error", attempts=attempts, detail=last_err)
    if not isinstance(raw, Mapping):
        return _fail(request, "malformed_response", attempts=attempts)

    status = raw.get("status_code")
    latency = raw.get("latency_ms", 0)
    ctype = str(raw.get("content_type", "")).lower()
    if not isinstance(status, int) or not isinstance(latency, int) or latency < 0:
        return _fail(request, "malformed_response", attempts=attempts)
    if status < 200 or status >= 300:
        return _fail(request, f"http_{status}", attempts=attempts, status=status, latency=latency)
    if latency > policy.max_latency_ms:
        return _fail(request, "latency_budget_exceeded", attempts=attempts, status=status, latency=latency)

    if request.stream:
        if "text/event-stream" not in ctype:
            return _fail(request, "invalid_content_type", attempts=attempts, status=status, latency=latency)
        chunks = raw.get("chunks")
        if not isinstance(chunks, list) or not chunks:
            return _fail(request, "empty_stream", attempts=attempts, status=status, latency=latency)
        if len(chunks) > policy.max_chunks:
            return _fail(request, "stream_chunk_limit", attempts=attempts, status=status, latency=latency)
        if raw.get("done") is not True:
            return _fail(request, "unterminated_stream", attempts=attempts, status=status, latency=latency)
        parts: list[str] = []
        for chunk in chunks:
            try:
                parsed = json.loads(str(chunk))
            except json.JSONDecodeError:
                return _fail(request, "malformed_chunk_json", attempts=attempts, status=status, latency=latency)
            if not isinstance(parsed, dict) or not isinstance(parsed.get("delta"), str):
                return _fail(request, "malformed_chunk_schema", attempts=attempts, status=status, latency=latency)
            parts.append(parsed["delta"])
        text = "".join(parts)
    else:
        if "application/json" not in ctype:
            return _fail(request, "invalid_content_type", attempts=attempts, status=status, latency=latency)
        body = raw.get("body")
        if not isinstance(body, str) or not body.strip():
            return _fail(request, "empty_body", attempts=attempts, status=status, latency=latency)
        try:
            json.loads(body)
        except json.JSONDecodeError:
            return _fail(request, "malformed_json_body", attempts=attempts, status=status, latency=latency)
        text = body
    return MobileApiOutcome(request.request_id, True, status, attempts, latency, text, _digest_text(text))


def default_eval_cases() -> list[tuple[MobileApiRequest, dict[str, object], bool]]:
    p_s = {"status_code": 200, "content_type": "text/event-stream", "latency_ms": 120, "chunks": ['{"delta":"ok"}'], "done": True}
    p_j = {"status_code": 200, "content_type": "application/json", "latency_ms": 40, "body": '{"ok":true}'}
    mk = lambda cid, stream=True, pb=128: MobileApiRequest(cid, "POST" if stream else "GET", "/api/v1/chat", f"k-{cid}", 1000, pb, stream)
    return [
        (mk("c1", True), p_s, True),
        (mk("c2", False), p_j, True),
        (mk("c3", True, 4096), {**p_s, "latency_ms": 1500}, True),
        (mk("c4", False), {**p_j, "latency_ms": 1500}, True),
        (mk("c5", True, 4097), p_s, False),
        (mk("c6", True), {**p_s, "latency_ms": 1501}, False),
        (mk("c7", True), {**p_s, "content_type": "text/html"}, False),
        (mk("c8", True), {**p_s, "chunks": []}, False),
        (mk("c9", True), {**p_s, "chunks": ['{"delta":"a"}'] * 5}, False),
        (mk("c10", True), {**p_s, "done": False}, False),
        (mk("c11", True), {**p_s, "chunks": ["{bad-json"]}, False),
        (mk("c12", False), {**p_j, "body": "not-json"}, False),
    ]


def run_mobile_stream_eval(cases: Sequence[tuple[MobileApiRequest, Mapping[str, object], bool]] | None = None) -> StreamEvalSummary:
    dataset = default_eval_cases() if cases is None else list(cases)
    if not dataset:
        raise MobileApiConfigError("cases must be non-empty")
    pol = EndpointPolicy(max_payload_bytes=4096, max_latency_ms=1500, max_chunks=4, max_retries=1)
    t0 = time.perf_counter()
    before = sum(1 for _, resp, exp in dataset if (resp.get("status_code") == 200) == exp)
    after = sum(1 for req, resp, exp in dataset if handle_mobile_api_call(req, pol, lambda _, r=resp: r).ok == exp)
    n = len(dataset)
    return StreamEvalSummary(n, before, after, round(before / n, 4), round(after / n, 4), round((time.perf_counter() - t0) * 1000.0, 3))


def main(argv: Sequence[str] | None = None) -> int:
    if "--eval" not in (sys.argv[1:] if argv is None else argv) and (sys.argv[1:] if argv is None else argv):
        print("usage: python3 -m surface_karya.mobile_stream_gate --eval", file=sys.stderr)
        return 2
    s = run_mobile_stream_eval()
    print(f"cases={s.total_cases} before={s.before_correct}/{s.total_cases} ({s.before_accuracy:.4f}) after={s.after_correct}/{s.total_cases} ({s.after_accuracy:.4f}) elapsed_ms={s.elapsed_ms:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
