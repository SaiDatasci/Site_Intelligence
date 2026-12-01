"""
Hakase Site Intelligence — isolated sub-package.

Standalone service. Nothing outside this package is imported (enforced by
tests/site_intelligence/test_delivery.py::test_package_never_imports_legacy_api).

Layers (dependency direction flows downward only):

    models/          canonical domain schemas — no I/O
    acquisition/     network and file access (ClinicalTrials.gov, CTIS)
    registries/      per-registry extractors and vocabularies
    normalization/   SourceRecord → TrialRecord; MeSH terminology; site name keys
    storage/         SQLite store, migrations, repository interface
    linkage/         site entity resolution
    ingestion/       pipeline orchestrating the layers above
    aggregation/     site and city rollups over canonical trials
    delivery/        API contracts, links, serialisers
    scoring/         SMAA ranking over criteria C1–C5
    api/             HTTP API (FastAPI)
    (next)           ml/ (Model A, shadow mode)
"""

ENGINE_VERSION = "0.10.0"  # v4 engine corrections + operational-counter grid contract

__all__ = ["ENGINE_VERSION"]
