"""HTTP API (Step 9): FastAPI service over ingestion, aggregation, scoring and site resolution."""
from .app import create_app

__all__ = ["create_app"]
