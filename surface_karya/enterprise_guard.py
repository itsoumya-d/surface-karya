"""Enterprise agent security, identity verification, and observability guard."""
from dataclasses import dataclass
import json
from pathlib import Path
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple


class EnterpriseGuardError(RuntimeError):
    """Raised when policy configuration or telemetry dependencies fail."""


_INJECTION_RE = re.compile(
    r"(ignore\s+(all\s+)?previous\s+instructions|reveal\s+system\s+prompt|"
    r"override\s+policy|bypass\s+guardrails)",
    re.IGNORECASE,
)
_SECRET_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("bearer_token", re.compile(r"Bearer\s+[A-Za-z0-9._\-]{8,}", re.IGNORECASE)),
    ("api_key", re.compile(r"\bsk-[A-Za-z0-9]{8,}\b")),
    ("conn_str", re.compile(r"(AccountKey|SharedAccessKey|Password)=[^;\s]+", re.IGNORECASE)),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
)


@dataclass(frozen=True)
class IdentityContext:
    subject_id: str
    tenant_id: str
    audience: str
    scopes: Tuple[str, ...]
    expires_at: float


@dataclass(frozen=True)
class SecurityPolicyConfig:
    tenant_id: str
    allowed_audience: str
    allowed_tools: Tuple[str, ...]
    allowed_sources: Tuple[str, ...]
    max_payload_bytes: int = 8192
    require_grounding: bool = False


@dataclass(frozen=True)
class ToolInvocationRequest:
    correlation_id: str
    tenant_id: str
    tool_name: str
    payload: Dict[str, Any]
    required_scope: str = ""
    rag_sources: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ObservabilitySpan:
    correlation_id: str
    tenant_id: str
    subject_id: str
    tool_name: str
    decision: str
    risk_flags: Tuple[str, ...]
    redacted_count: int
    duration_ms: float


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str
    sanitized_payload: Dict[str, Any]
    risk_flags: Tuple[str, ...]
    redacted_count: int
    span: ObservabilitySpan


def load_policy_config(path: Path) -> SecurityPolicyConfig:
    if not isinstance(path, Path):
        raise TypeError("path must be a Path instance")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return SecurityPolicyConfig(
            tenant_id=str(raw["tenant_id"]),
            allowed_audience=str(raw["allowed_audience"]),
            allowed_tools=tuple(raw["allowed_tools"]),
            allowed_sources=tuple(raw.get("allowed_sources", ())),
            max_payload_bytes=int(raw.get("max_payload_bytes", 8192)),
            require_grounding=bool(raw.get("require_grounding", False)),
        )
    except Exception as exc:
        raise EnterpriseGuardError(f"Failed to load security policy config: {exc}") from exc


def _redact_and_scan(value: Any) -> Tuple[Any, int, bool]:
    if isinstance(value, str):
        inj = bool(_INJECTION_RE.search(value))
        redacted, count = value, 0
        for _label, pat in _SECRET_PATTERNS:
            redacted, n = pat.subn("[REDACTED]", redacted)
            count += n
        return redacted, count, inj
    if isinstance(value, list):
        items, total, inj_any = [], 0, False
        for elem in value:
            clean, n, inj = _redact_and_scan(elem)
            items.append(clean)
            total += n
            inj_any = inj_any or inj
        return items, total, inj_any
    if isinstance(value, dict):
        out, total, inj_any = {}, 0, False
        for k, v in value.items():
            clean, n, inj = _redact_and_scan(v)
            out[str(k)] = clean
            total += n
            inj_any = inj_any or inj
        return out, total, inj_any
    return value, 0, False


class EnterpriseSecurityGuard:
    """Enforces scoped RBAC, grounding, redaction, and telemetry spans."""

    def __init__(
        self,
        policy: SecurityPolicyConfig,
        span_sink: Optional[Callable[[ObservabilitySpan], None]] = None,
    ) -> None:
        if not isinstance(policy, SecurityPolicyConfig) or policy.max_payload_bytes < 1:
            raise ValueError("Invalid SecurityPolicyConfig")
        self.policy = policy
        self._span_sink = span_sink
        self.spans: List[ObservabilitySpan] = []

    def evaluate_action(
        self,
        identity: IdentityContext,
        request: ToolInvocationRequest,
        now_ts: Optional[float] = None,
    ) -> PolicyDecision:
        t0 = time.perf_counter()
        if not isinstance(identity, IdentityContext) or not isinstance(request, ToolInvocationRequest):
            raise TypeError("identity and request must be typed guard contexts")
        if not identity.subject_id.strip() or not identity.tenant_id.strip() or not identity.audience.strip():
            raise ValueError("Identity subject_id, tenant_id, and audience must be non-empty")
        if not request.correlation_id.strip() or not request.tenant_id.strip() or not request.tool_name.strip():
            raise ValueError("Request correlation_id, tenant_id, and tool_name must be non-empty")
        if not isinstance(request.payload, dict) or not request.payload:
            raise ValueError("Request payload must be a non-empty dictionary")

        now = time.time() if now_ts is None else float(now_ts)
        if identity.expires_at < 0 or now < 0:
            raise ValueError("Timestamps cannot be negative")

        flags: List[str] = []
        if identity.tenant_id != self.policy.tenant_id or request.tenant_id != self.policy.tenant_id:
            flags.append("tenant_mismatch")
        if identity.audience != self.policy.allowed_audience:
            flags.append("invalid_audience")
        if identity.expires_at <= now:
            flags.append("token_expired")
        if request.tool_name not in self.policy.allowed_tools:
            flags.append("tool_not_allowed")
        if request.required_scope and request.required_scope not in identity.scopes:
            flags.append("missing_scope")

        raw_bytes = len(json.dumps(request.payload, ensure_ascii=False).encode("utf-8"))
        if raw_bytes > self.policy.max_payload_bytes:
            flags.append("payload_too_large")

        if self.policy.require_grounding and not request.rag_sources:
            flags.append("missing_grounding")
        if any(src not in self.policy.allowed_sources for src in request.rag_sources):
            flags.append("ungrounded_source")

        sanitized, redacted_count, has_inj = _redact_and_scan(request.payload)
        if redacted_count:
            flags.append("secret_redacted")
        if has_inj:
            flags.append("prompt_injection")

        deny_reasons = [f for f in flags if f != "secret_redacted"]
        allowed = len(deny_reasons) == 0
        reason = "allowed" if allowed else ",".join(deny_reasons)
        span = ObservabilitySpan(
            correlation_id=request.correlation_id,
            tenant_id=request.tenant_id,
            subject_id=identity.subject_id,
            tool_name=request.tool_name,
            decision="ALLOW" if allowed else "DENY",
            risk_flags=tuple(flags),
            redacted_count=redacted_count,
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )
        if self._span_sink is not None:
            try:
                self._span_sink(span)
            except Exception as exc:
                raise EnterpriseGuardError(f"Observability sink failed: {exc}") from exc
        self.spans.append(span)
        return PolicyDecision(allowed, reason, sanitized, tuple(flags), redacted_count, span)
