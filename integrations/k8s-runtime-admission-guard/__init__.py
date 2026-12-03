"""Integration adapter bridging surface-karya and k8s-runtime-admission-guard."""

from .adapter import (
    AdmissionGuardAdapterError,
    build_verified_deployment_surface,
    run_admission_and_dlp_check,
)

__all__ = [
    "AdmissionGuardAdapterError",
    "build_verified_deployment_surface",
    "run_admission_and_dlp_check",
]
