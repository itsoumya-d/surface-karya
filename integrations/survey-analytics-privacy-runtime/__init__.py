"""Public adapter package connecting surface-karya to survey-analytics-privacy-runtime."""

from .adapter import (
    PrivacyRuntimeAdapterError,
    build_verified_analytics_surface,
    run_privacy_cohort_check,
)

__all__ = [
    "PrivacyRuntimeAdapterError",
    "build_verified_analytics_surface",
    "run_privacy_cohort_check",
]
