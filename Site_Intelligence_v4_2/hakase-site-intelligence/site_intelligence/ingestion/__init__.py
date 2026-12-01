"""Ingestion: orchestrates acquisition → raw store → normalisation → repository."""
from .pipeline import EXTRACT_FAILED, LINK_CONFLICT, WRITE_FAILED, IngestionPipeline, RunSummary

__all__ = ["EXTRACT_FAILED", "LINK_CONFLICT", "WRITE_FAILED", "IngestionPipeline", "RunSummary"]
