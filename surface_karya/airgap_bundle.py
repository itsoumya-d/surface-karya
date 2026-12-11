"""Air-gapped release bundle verifier for offline images, packages, model weights, and rollback readiness."""
from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

ALLOWED_ARTIFACT_KINDS = ("image", "package", "model_weights")
ALLOWED_LOCAL_SCHEMES = ("file", "oci-archive", "local", "")


class AirgapVerificationError(RuntimeError):
    """Raised when reading offline bundle artifacts or verifying dependencies fails."""


@dataclass(frozen=True)
class ArtifactSpec:
    artifact_id: str
    kind: str
    source_uri: str
    expected_sha256: str
    size_bytes: int


@dataclass(frozen=True)
class AirgapReleaseManifest:
    release_version: str
    previous_version: Optional[str]
    backup_snapshot_id: Optional[str]
    artifacts: Tuple[ArtifactSpec, ...]
    signature_hmac_sha256: str
    min_gpu_vram_gb: int


@dataclass(frozen=True)
class AirgapVerificationReport:
    release_version: str
    passed: bool
    verdict: str
    signature_valid: bool
    egress_isolated: bool
    rollback_ready: bool
    verified_artifacts: int
    failures: Tuple[str, ...]


@dataclass(frozen=True)
class AirgapEvalSummary:
    total_cases: int
    baseline_passed: int
    guarded_passed: int
    baseline_accuracy: float
    guarded_accuracy: float


def canonical_manifest_payload(manifest: AirgapReleaseManifest) -> bytes:
    items = [
        {"id": a.artifact_id, "kind": a.kind, "sha256": a.expected_sha256, "size": a.size_bytes, "uri": a.source_uri}
        for a in sorted(manifest.artifacts, key=lambda x: x.artifact_id)
    ]
    body = {
        "release_version": manifest.release_version,
        "previous_version": manifest.previous_version,
        "backup_snapshot_id": manifest.backup_snapshot_id,
        "min_gpu_vram_gb": manifest.min_gpu_vram_gb,
        "artifacts": items,
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_manifest(manifest: AirgapReleaseManifest, signing_secret: bytes) -> str:
    if not signing_secret:
        raise ValueError("signing_secret must be non-empty")
    return hmac.new(signing_secret, canonical_manifest_payload(manifest), hashlib.sha256).hexdigest()


def _is_offline_uri(uri: str) -> bool:
    parsed = urlparse(uri.strip())
    if parsed.scheme.lower() not in ALLOWED_LOCAL_SCHEMES:
        return False
    return parsed.netloc in ("", "localhost", "127.0.0.1")


def _validate_manifest(manifest: AirgapReleaseManifest) -> None:
    if not isinstance(manifest, AirgapReleaseManifest):
        raise TypeError("manifest must be an AirgapReleaseManifest")
    if not manifest.release_version.strip():
        raise ValueError("release_version must be non-empty")
    if not manifest.artifacts:
        raise ValueError("manifest.artifacts must be non-empty")
    if manifest.min_gpu_vram_gb < 0:
        raise ValueError("min_gpu_vram_gb must be >= 0")
    for art in manifest.artifacts:
        if not art.artifact_id.strip() or art.kind not in ALLOWED_ARTIFACT_KINDS:
            raise ValueError(f"Invalid artifact spec {art.artifact_id!r} (kind must be one of {ALLOWED_ARTIFACT_KINDS})")
        if len(art.expected_sha256.strip()) != 64 or art.size_bytes <= 0:
            raise ValueError(f"Invalid digest/size on artifact {art.artifact_id!r}")


def verify_airgap_bundle(
    manifest: AirgapReleaseManifest,
    artifact_reader: Callable[[str], bytes],
    *,
    signing_secret: bytes,
    available_gpu_vram_gb: int,
    available_snapshots: Sequence[str] = (),
    observed_egress_hosts: Sequence[str] = (),
) -> AirgapVerificationReport:
    """Verify offline air-gapped release bundle signature, artifact SHA-256s, egress isolation, GPU capacity, and rollback backup."""
    _validate_manifest(manifest)
    if not callable(artifact_reader):
        raise TypeError("artifact_reader must be callable")
    if available_gpu_vram_gb < 0:
        raise ValueError("available_gpu_vram_gb must be >= 0")

    expected_sig = sign_manifest(manifest, signing_secret)
    sig_valid = hmac.compare_digest(expected_sig, manifest.signature_hmac_sha256.strip().lower())
    failures: List[str] = []
    if not sig_valid:
        failures.append("SIGNATURE_MISMATCH")

    external_hosts = [h for h in observed_egress_hosts if h not in ("", "localhost", "127.0.0.1")]
    uri_isolated = all(_is_offline_uri(a.source_uri) for a in manifest.artifacts)
    egress_isolated = uri_isolated and not external_hosts
    if not egress_isolated:
        failures.append("EXTERNAL_EGRESS_DETECTED")

    if available_gpu_vram_gb < manifest.min_gpu_vram_gb:
        failures.append(f"INSUFFICIENT_GPU_VRAM:{available_gpu_vram_gb}<{manifest.min_gpu_vram_gb}")

    rollback_ready = True
    if manifest.previous_version:
        snap = (manifest.backup_snapshot_id or "").strip()
        if not snap or snap not in set(available_snapshots):
            rollback_ready = False
            failures.append("ROLLBACK_BACKUP_MISSING")

    verified_count = 0
    for art in manifest.artifacts:
        try:
            raw = artifact_reader(art.artifact_id)
        except Exception as exc:
            raise AirgapVerificationError(f"Offline store read failed for {art.artifact_id}: {exc}") from exc
        if not isinstance(raw, (bytes, bytearray)):
            raise AirgapVerificationError(f"Offline store returned non-bytes for {art.artifact_id}")
        digest = hashlib.sha256(raw).hexdigest()
        if digest != art.expected_sha256.lower() or len(raw) != art.size_bytes:
            failures.append(f"ARTIFACT_TAMPERED_OR_SIZE_MISMATCH:{art.artifact_id}")
        else:
            verified_count += 1

    passed = not failures
    verdict = "READY_AIRGAP_INSTALL" if passed else failures[0]
    return AirgapVerificationReport(
        release_version=manifest.release_version,
        passed=passed,
        verdict=verdict,
        signature_valid=sig_valid,
        egress_isolated=egress_isolated,
        rollback_ready=rollback_ready,
        verified_artifacts=verified_count,
        failures=tuple(failures),
    )


def _eval_case(
    blobs: Dict[str, bytes], secret: bytes, *, version: str, prev: Optional[str], snap: Optional[str],
    snaps: Tuple[str, ...], uri: str = "oci-archive:///opt/bundle/runtime.tar", vram_req: int = 24, vram_avail: int = 48,
    egress: Tuple[str, ...] = (), tamper_sig: bool = False, tamper_blob: bool = False,
) -> Tuple[AirgapReleaseManifest, Dict[str, bytes], int, Tuple[str, ...], Tuple[str, ...]]:
    data_map = {k: (b"BAD!" + v[4:] if tamper_blob else v) for k, v in blobs.items()}
    arts = tuple(
        ArtifactSpec(k, k, uri if k == "image" else f"file:///opt/bundle/{k}.bin", hashlib.sha256(v).hexdigest(), len(v))
        for k, v in blobs.items()
    )
    m = AirgapReleaseManifest(version, prev, snap, arts, "", vram_req)
    sig = "0" * 64 if tamper_sig else sign_manifest(m, secret)
    signed = AirgapReleaseManifest(version, prev, snap, arts, sig, vram_req)
    return signed, data_map, vram_avail, snaps, egress


def run_airgap_eval_benchmark(signing_secret: bytes = b"release-signing-key-v1") -> AirgapEvalSummary:
    """Measure naive presence-only check vs verified AirgapReleaseBundleVerifier on 12 fixed cases."""
    blobs = {"image": b"oci-tar-vllm", "package": b"wheel-core", "model_weights": b"safetensors-hdr"}
    cases: List[Tuple[Tuple[AirgapReleaseManifest, Dict[str, bytes], int, Tuple[str, ...], Tuple[str, ...]], bool]] = [
        (_eval_case(blobs, signing_secret, version="1.2.0", prev="1.1.0", snap="snap-110", snaps=("snap-110",)), True),
        (_eval_case(blobs, signing_secret, version="1.0.0", prev=None, snap=None, snaps=()), True),
        (_eval_case(blobs, signing_secret, version="1.2.1", prev="1.2.0", snap="snap-120", snaps=("snap-120",), tamper_sig=True), False),
        (_eval_case(blobs, signing_secret, version="1.2.2", prev="1.2.0", snap="snap-120", snaps=("snap-120",), tamper_blob=True), False),
        (_eval_case(blobs, signing_secret, version="1.2.3", prev=None, snap=None, snaps=(), uri="https://hub.example.com/img.tar"), False),
        (_eval_case(blobs, signing_secret, version="1.2.4", prev=None, snap=None, snaps=(), egress=("api.external.io",)), False),
        (_eval_case(blobs, signing_secret, version="1.2.5", prev="1.2.4", snap="snap-missing", snaps=("snap-120",)), False),
        (_eval_case(blobs, signing_secret, version="1.2.6", prev="1.2.5", snap=None, snaps=("snap-125",)), False),
        (_eval_case(blobs, signing_secret, version="1.2.7", prev=None, snap=None, snaps=(), vram_req=80, vram_avail=48), False),
        (_eval_case(blobs, signing_secret, version="1.2.8", prev=None, snap=None, snaps=(), vram_req=48, vram_avail=48), True),
        (_eval_case(blobs, signing_secret, version="1.2.9", prev="1.2.8", snap="snap-128", snaps=("snap-128",), uri="local:///mirror/img.tar"), True),
        (_eval_case(blobs, signing_secret, version="1.3.0", prev="1.2.9", snap="snap-129", snaps=("snap-129",), vram_req=24, vram_avail=23), False),
    ]
    baseline_ok = sum(1 for (args, exp) in cases if all(a.artifact_id in args[1] for a in args[0].artifacts) == exp)
    guarded_ok = sum(
        1 for (m, store, vram, snaps, egress), exp in cases
        if verify_airgap_bundle(m, store.__getitem__, signing_secret=signing_secret, available_gpu_vram_gb=vram, available_snapshots=snaps, observed_egress_hosts=egress).passed == exp
    )
    n = len(cases)
    return AirgapEvalSummary(n, baseline_ok, guarded_ok, round(baseline_ok / n, 4), round(guarded_ok / n, 4))


if __name__ == "__main__":
    summary = run_airgap_eval_benchmark()
    print(f"airgap_eval: baseline={summary.baseline_passed}/{summary.total_cases} ({summary.baseline_accuracy}) -> guarded={summary.guarded_passed}/{summary.total_cases} ({summary.guarded_accuracy})")
