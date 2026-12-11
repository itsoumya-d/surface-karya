"""Tests for air-gapped release bundle signature, egress isolation, digest, and rollback checks."""
from __future__ import annotations

import hashlib
import pytest

from surface_karya.airgap_bundle import (
    AirgapReleaseManifest,
    AirgapVerificationError,
    ArtifactSpec,
    run_airgap_eval_benchmark,
    sign_manifest,
    verify_airgap_bundle,
)

SECRET = b"unit-test-signing-key"


def _build_signed_bundle(
    *,
    version: str = "2.1.0",
    prev: str | None = "2.0.0",
    snap: str | None = "snap-200",
    vram_req: int = 24,
    uri: str = "oci-archive:///opt/offline/vllm.tar",
) -> tuple[AirgapReleaseManifest, dict[str, bytes]]:
    blobs = {
        "image": b"oci-image-layer-bytes",
        "package": b"wheel-binary-bytes",
        "model_weights": b"quantized-weights-bytes",
    }
    artifacts = (
        ArtifactSpec("image", "image", uri, hashlib.sha256(blobs["image"]).hexdigest(), len(blobs["image"])),
        ArtifactSpec("package", "package", "file:///opt/offline/pkg.whl", hashlib.sha256(blobs["package"]).hexdigest(), len(blobs["package"])),
        ArtifactSpec("model_weights", "model_weights", "file:///opt/offline/weights.safetensors", hashlib.sha256(blobs["model_weights"]).hexdigest(), len(blobs["model_weights"])),
    )
    unsigned = AirgapReleaseManifest(version, prev, snap, artifacts, "", vram_req)
    sig = sign_manifest(unsigned, SECRET)
    return AirgapReleaseManifest(version, prev, snap, artifacts, sig, vram_req), blobs


def test_verifies_signed_airgap_upgrade_with_backup_and_gpu_headroom() -> None:
    manifest, blobs = _build_signed_bundle()
    report = verify_airgap_bundle(
        manifest,
        blobs.__getitem__,
        signing_secret=SECRET,
        available_gpu_vram_gb=48,
        available_snapshots=("snap-199", "snap-200"),
    )
    assert report.passed is True
    assert report.verdict == "READY_AIRGAP_INSTALL"
    assert report.signature_valid is True
    assert report.egress_isolated is True
    assert report.rollback_ready is True
    assert report.verified_artifacts == 3
    assert report.failures == ()


def test_rejects_empty_and_malformed_manifests() -> None:
    empty_arts = AirgapReleaseManifest("1.0.0", None, None, (), "a" * 64, 8)
    with pytest.raises(ValueError, match="artifacts must be non-empty"):
        verify_airgap_bundle(empty_arts, lambda _: b"", signing_secret=SECRET, available_gpu_vram_gb=16)

    bad_digest = AirgapReleaseManifest(
        "1.0.0", None, None, (ArtifactSpec("img", "image", "file:///a.tar", "short", 10),), "a" * 64, 8
    )
    with pytest.raises(ValueError, match="Invalid digest/size"):
        verify_airgap_bundle(bad_digest, lambda _: b"", signing_secret=SECRET, available_gpu_vram_gb=16)


def test_enforces_exact_gpu_vram_and_rollback_boundaries() -> None:
    manifest, blobs = _build_signed_bundle(vram_req=48, prev="2.0.0", snap="snap-200")
    exact_ok = verify_airgap_bundle(
        manifest, blobs.__getitem__, signing_secret=SECRET, available_gpu_vram_gb=48, available_snapshots=("snap-200",)
    )
    assert exact_ok.passed is True

    one_gb_short = verify_airgap_bundle(
        manifest, blobs.__getitem__, signing_secret=SECRET, available_gpu_vram_gb=47, available_snapshots=()
    )
    assert one_gb_short.passed is False
    assert "INSUFFICIENT_GPU_VRAM:47<48" in one_gb_short.failures
    assert "ROLLBACK_BACKUP_MISSING" in one_gb_short.failures
    assert one_gb_short.rollback_ready is False


def test_detects_egress_leak_and_tampered_model_weights() -> None:
    manifest, blobs = _build_signed_bundle(uri="https://registry.external.io/vllm.tar")
    tampered_blobs = dict(blobs)
    tampered_blobs["model_weights"] = b"corrupted-weights-bytes!!"
    report = verify_airgap_bundle(
        manifest,
        tampered_blobs.__getitem__,
        signing_secret=SECRET,
        available_gpu_vram_gb=64,
        available_snapshots=("snap-200",),
        observed_egress_hosts=("telemetry.remote.dev",),
    )
    assert report.passed is False
    assert report.egress_isolated is False
    assert "EXTERNAL_EGRESS_DETECTED" in report.failures
    assert "ARTIFACT_TAMPERED_OR_SIZE_MISMATCH:model_weights" in report.failures


def test_fails_loudly_when_offline_artifact_store_misses_or_returns_invalid_type() -> None:
    manifest, _ = _build_signed_bundle()
    with pytest.raises(AirgapVerificationError, match="Offline store read failed"):
        verify_airgap_bundle(
            manifest,
            lambda aid: (_ for _ in ()).throw(FileNotFoundError(f"missing {aid}")),
            signing_secret=SECRET,
            available_gpu_vram_gb=48,
            available_snapshots=("snap-200",),
        )
    with pytest.raises(AirgapVerificationError, match="non-bytes"):
        verify_airgap_bundle(
            manifest,
            lambda _aid: "not-bytes",  # type: ignore[return-value]
            signing_secret=SECRET,
            available_gpu_vram_gb=48,
            available_snapshots=("snap-200",),
        )


def test_signature_always_invalidates_when_any_artifact_digest_changes() -> None:
    manifest, blobs = _build_signed_bundle()
    mutated_art = ArtifactSpec(
        "image", "image", manifest.artifacts[0].source_uri, "f" * 64, manifest.artifacts[0].size_bytes
    )
    forged = AirgapReleaseManifest(
        manifest.release_version,
        manifest.previous_version,
        manifest.backup_snapshot_id,
        (mutated_art, *manifest.artifacts[1:]),
        manifest.signature_hmac_sha256,
        manifest.min_gpu_vram_gb,
    )
    report = verify_airgap_bundle(
        forged, blobs.__getitem__, signing_secret=SECRET, available_gpu_vram_gb=48, available_snapshots=("snap-200",)
    )
    assert report.signature_valid is False
    assert report.passed is False


def test_airgap_eval_benchmark_improves_baseline_to_full_pass() -> None:
    summary = run_airgap_eval_benchmark()
    assert summary.total_cases == 12
    assert summary.baseline_passed == 4
    assert summary.guarded_passed == 12
    assert summary.guarded_accuracy == 1.0
