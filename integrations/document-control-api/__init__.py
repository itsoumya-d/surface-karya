"""Integration boundary between surface-karya and document-control-api."""

from .adapter import (
    DocumentControlAdapterError,
    build_verified_document_surface,
    query_document_control_search,
    run_document_control_benchmark,
)

__all__ = [
    "DocumentControlAdapterError",
    "build_verified_document_surface",
    "query_document_control_search",
    "run_document_control_benchmark",
]
