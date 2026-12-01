"""
Localized disease-prevalence layer (migration 0008).

Staged, never live. Bulk files from WHO GHE, IHME GBD/GHDx and Eurostat are loaded into
``prevalence_source`` / ``mesh_cause_map`` / ``prevalence_estimate`` and read from there,
so a saved ``runId`` renders the same numbers next quarter and an upstream outage cannot
blank the panel.

    loader.load_source(repo, spec)            register a release
    loader.load_estimates(repo, source_id, rows)
    loader.load_cause_map(repo, source_id, rows)
    query.prevalence_for(repo, mesh_ui, countries)
"""
from .models import CauseMapping, PrevalenceEstimate, PrevalenceSource
from .query import prevalence_for

__all__ = ["CauseMapping", "PrevalenceEstimate", "PrevalenceSource", "prevalence_for"]
