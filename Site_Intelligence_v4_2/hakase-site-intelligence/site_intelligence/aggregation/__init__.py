"""
Aggregation: site and city rollups over CANONICAL trials, time window applied at read time.

    result = Aggregator(repo).build(AggregationRequest(countries=("ES",), tree_prefixes=("C10.228.140.380",)))
"""
from .facts import CanonicalTrial, build_canonical_trials, partial_date
from .rollups import (
    ATTRIBUTABLE_TERMINATIONS,
    CityRollup,
    SiteRollup,
    SponsorPresence,
    TrialEvidence,
    build_city_rollups,
    build_site_rollups,
)
from .service import AggregationRequest, AggregationResult, Aggregator

__all__ = [
    "CanonicalTrial", "build_canonical_trials", "partial_date", "ATTRIBUTABLE_TERMINATIONS", "CityRollup",
    "SiteRollup", "SponsorPresence", "TrialEvidence", "build_city_rollups", "build_site_rollups",
    "AggregationRequest", "AggregationResult", "Aggregator",
]
