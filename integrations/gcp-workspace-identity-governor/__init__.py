"""Integration adapter combining surface-karya with gcp-workspace-identity-governor."""

from .adapter import (
    GcpGovernorAdapterError,
    evaluate_combined_surface,
    resolve_governor_dir,
    run_governor_logging_audit,
)

__all__ = [
    "GcpGovernorAdapterError",
    "evaluate_combined_surface",
    "resolve_governor_dir",
    "run_governor_logging_audit",
]
