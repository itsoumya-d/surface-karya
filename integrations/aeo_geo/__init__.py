"""Subprocess adapter combining surface-karya Generative UI verification with aeo_geo compliance packs."""

from .adapter import (
    AeoGeoAdapterError,
    build_verified_seo_compliance_surface,
    run_aeo_geo_audit,
    run_aeo_geo_benchmark,
)

__all__ = [
    "AeoGeoAdapterError",
    "build_verified_seo_compliance_surface",
    "run_aeo_geo_audit",
    "run_aeo_geo_benchmark",
]
