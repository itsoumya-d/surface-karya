"""Reusable connector and agent-skill onboarding sanity-check harness."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
_AUTH_SCHEMES = frozenset({"oauth2", "oidc", "api_key", "mtls"})
_SECRET_REF_SCHEMES = ("vault://", "secret://", "env://")
_RAW_SECRET_RE = re.compile(
    r"(?:sk[-_][A-Za-z0-9_-]{8,}|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9._\-]{10,}|AIza[0-9A-Za-z\-_]{35})",
    re.IGNORECASE,
)


class OnboardingHarnessError(ValueError):
    """Raised on empty/malformed connector manifests or failing sanity probes."""


@dataclass(frozen=True)
class ConnectorManifest:
    """Declarative specification for onboarding a reusable connector and skill tools."""

    connector_id: str
    version: str
    auth_scheme: str
    secret_ref: str
    endpoints: tuple[str, ...]
    webhook_signature_header: str
    idempotency_supported: bool
    skill_tools: tuple[str, ...]
    timeout_ms: int = 3000


@dataclass(frozen=True)
class OnboardingFinding:
    """Single failing sanity check with an actionable remediation step."""

    check_id: str
    detail: str
    next_step: str


@dataclass(frozen=True)
class OnboardingDecision:
    """Structured onboarding readiness verdict with CI-safe exit code."""

    connector_id: str
    status: str
    exit_code: int
    passed_checks: int
    total_checks: int
    findings: tuple[OnboardingFinding, ...]


def redact_secrets(text: str) -> str:
    """Mask raw API keys, bearer tokens, and cloud access keys in error text."""
    return _RAW_SECRET_RE.sub("[REDACTED]", text)


def _validate_manifest(manifest: ConnectorManifest) -> None:
    if not isinstance(manifest, ConnectorManifest):
        raise OnboardingHarnessError("manifest must be a ConnectorManifest instance")
    if not isinstance(manifest.connector_id, str) or not manifest.connector_id.strip():
        raise OnboardingHarnessError("connector_id must be a non-empty string")
    if not isinstance(manifest.version, str) or not _SEMVER_RE.fullmatch(manifest.version.strip()):
        raise OnboardingHarnessError(f"version must be semver (x.y.z), got {manifest.version!r}")
    if not isinstance(manifest.auth_scheme, str) or manifest.auth_scheme.strip().lower() not in _AUTH_SCHEMES:
        raise OnboardingHarnessError(f"Unsupported auth_scheme {manifest.auth_scheme!r}")
    if not manifest.endpoints or not all(isinstance(e, str) and e.startswith("/") for e in manifest.endpoints):
        raise OnboardingHarnessError("endpoints must be a non-empty tuple of paths starting with '/'")
    if not manifest.skill_tools or not all(isinstance(t, str) and t.strip() for t in manifest.skill_tools):
        raise OnboardingHarnessError("skill_tools must be a non-empty tuple of tool names")
    if isinstance(manifest.timeout_ms, bool) or not isinstance(manifest.timeout_ms, int) or manifest.timeout_ms <= 0:
        raise OnboardingHarnessError("timeout_ms must be a positive integer")
    if not isinstance(manifest.idempotency_supported, bool):
        raise OnboardingHarnessError("idempotency_supported must be a boolean")


def validate_connector_onboarding(
    manifest: ConnectorManifest,
    *,
    max_timeout_ms: int = 10_000,
    sanity_probe: Callable[[str], Mapping[str, Any]] | None = None,
) -> OnboardingDecision:
    """Validate a connector onboarding manifest against platform sanity checks (fail-closed)."""
    _validate_manifest(manifest)
    if max_timeout_ms <= 0:
        raise OnboardingHarnessError("max_timeout_ms must be positive")

    probe_ok = True
    probe_detail = ""
    if sanity_probe is not None:
        try:
            snap = sanity_probe(manifest.connector_id.strip())
        except Exception as exc:
            raise OnboardingHarnessError(redact_secrets(f"Sanity probe failed: {exc}")) from exc
        if not isinstance(snap, Mapping) or not isinstance(snap.get("ok"), bool):
            raise OnboardingHarnessError("Sanity probe must return a mapping with boolean 'ok'")
        probe_ok = snap["ok"]
        probe_detail = redact_secrets(str(snap.get("detail", "probe returned ok=false")))

    ref = manifest.secret_ref.strip() if isinstance(manifest.secret_ref, str) else ""
    ref_safe = ref.startswith(_SECRET_REF_SCHEMES) and not _RAW_SECRET_RE.search(ref)
    unique_tools = len({t.strip().lower() for t in manifest.skill_tools}) == len(manifest.skill_tools)
    unique_endpoints = len({e.strip() for e in manifest.endpoints}) == len(manifest.endpoints)
    sig_ok = isinstance(manifest.webhook_signature_header, str) and bool(manifest.webhook_signature_header.strip())

    checks = (
        ("secret_ref_hygiene", ref_safe,
         f"Invalid or raw secret in secret_ref: {redact_secrets(ref)}",
         "Use vault://, secret://, or env:// references instead of inline secrets."),
        ("webhook_signature_header", sig_ok,
         "Missing webhook signature verification header.",
         "Declare a webhook signature header (e.g., X-Signature-256)."),
        ("idempotency_supported", manifest.idempotency_supported,
         "Connector does not declare idempotent write handling.",
         "Support idempotency keys before onboarding write connectors."),
        ("timeout_budget", manifest.timeout_ms <= max_timeout_ms,
         f"timeout_ms {manifest.timeout_ms} exceeds budget {max_timeout_ms}.",
         "Set timeout_ms within the platform ceiling."),
        ("unique_skill_tools", unique_tools,
         "Duplicate tool names found in skill_tools.",
         "Ensure every agent skill tool name is unique."),
        ("unique_endpoints", unique_endpoints,
         "Duplicate endpoint paths found in endpoints.",
         "Deduplicate OpenAPI endpoint paths in the manifest."),
        ("sanity_probe", probe_ok,
         f"Sanity probe failed: {probe_detail}",
         "Fix connector handshake or schema failure reported by probe."),
    )
    findings = tuple(OnboardingFinding(cid, msg, nxt) for cid, ok, msg, nxt in checks if not ok)
    ready = not findings
    return OnboardingDecision(
        connector_id=manifest.connector_id.strip(),
        status="READY" if ready else "BLOCKED",
        exit_code=0 if ready else 1,
        passed_checks=len(checks) - len(findings),
        total_checks=len(checks),
        findings=findings,
    )


def evaluate_onboarding_file(path: Path) -> OnboardingDecision:
    """Load a connector manifest JSON file and run onboarding validation."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise OnboardingHarnessError(f"Failed to load manifest JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise OnboardingHarnessError("Connector manifest JSON must be an object")
    try:
        manifest = ConnectorManifest(
            connector_id=raw["connector_id"],
            version=raw["version"],
            auth_scheme=raw["auth_scheme"],
            secret_ref=raw["secret_ref"],
            endpoints=tuple(raw["endpoints"]),
            webhook_signature_header=raw.get("webhook_signature_header", ""),
            idempotency_supported=raw["idempotency_supported"],
            skill_tools=tuple(raw["skill_tools"]),
            timeout_ms=raw.get("timeout_ms", 3000),
        )
    except KeyError as exc:
        raise OnboardingHarnessError(f"Missing required field: {exc}") from exc
    return validate_connector_onboarding(manifest)


def run_onboarding_benchmark() -> dict[str, int]:
    """Run fixed 12-case connector onboarding suite (8 faulty, 4 valid)."""
    base = dict(
        connector_id="okta-sync", version="1.0.0", auth_scheme="oauth2",
        secret_ref="vault://connectors/okta", endpoints=("/users", "/groups"),
        webhook_signature_header="X-Signature-256", idempotency_supported=True,
        skill_tools=("list_users", "sync_groups"), timeout_ms=3000,
    )
    faulty = (
        {**base, "connector_id": "f1-raw-key", "secret_ref": "sk-live1234567890"},
        {**base, "connector_id": "f2-no-scheme", "secret_ref": "plain-password"},
        {**base, "connector_id": "f3-no-sig", "webhook_signature_header": ""},
        {**base, "connector_id": "f4-no-idem", "idempotency_supported": False},
        {**base, "connector_id": "f5-timeout", "timeout_ms": 10001},
        {**base, "connector_id": "f6-dup-tool", "skill_tools": ("sync", "sync")},
        {**base, "connector_id": "f7-dup-ep", "endpoints": ("/users", "/users")},
        {**base, "connector_id": "f8-multi", "secret_ref": "raw", "idempotency_supported": False},
    )
    valid = (
        {**base, "connector_id": "v1-oauth2", "auth_scheme": "oauth2"},
        {**base, "connector_id": "v2-oidc", "auth_scheme": "oidc", "secret_ref": "secret://iam/oidc"},
        {**base, "connector_id": "v3-mtls", "auth_scheme": "mtls", "timeout_ms": 10000},
        {**base, "connector_id": "v4-apikey", "auth_scheme": "api_key", "secret_ref": "env://SYNC_KEY"},
    )
    return {
        "baseline_blocked": 0,
        "faulty_blocked": sum(validate_connector_onboarding(ConnectorManifest(**x)).status == "BLOCKED" for x in faulty),
        "faulty_total": len(faulty),
        "valid_ready": sum(validate_connector_onboarding(ConnectorManifest(**x)).status == "READY" for x in valid),
        "valid_total": len(valid),
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--eval"]:
        print(json.dumps(run_onboarding_benchmark(), indent=2))
        return 0
    if len(args) == 1:
        try:
            d = evaluate_onboarding_file(Path(args[0]))
        except OnboardingHarnessError as exc:
            print(json.dumps({"error": str(exc)}, indent=2))
            return 2
        print(json.dumps(asdict(d), indent=2))
        return d.exit_code
    print("Usage: python3 -m surface_karya.connector_onboarding_harness --eval | <manifest.json>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
