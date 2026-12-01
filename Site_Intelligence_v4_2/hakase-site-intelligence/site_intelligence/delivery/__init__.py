"""Delivery layer: public API contracts, outbound links and serializers. Depends on models only."""
from .contracts import (
    ApiGeoPoint,
    ApiPartialDate,
    ApiTimeWindow,
    AreaResult,
    AreaSummary,
    CriterionValue,
    ErrorResponse,
    GeoJsonPoint,
    InvestigatorOut,
    LinkedRegistration,
    MapFeature,
    MapFeatureCollection,
    MapFeatureProperties,
    RecommendRequest,
    RecommendResponse,
    RunMetadata,
    SiteResult,
    SmaaSummary,
    SponsorCount,
    TrialDetailResponse,
    TrialRef,
    WeightConstraint,
)
from .links import registry_url, secondary_id_url
from .serializers import linked_registrations, to_trial_detail, to_trial_ref

__all__ = [
    "AreaResult", "AreaSummary", "ApiGeoPoint", "ApiPartialDate", "ApiTimeWindow",
    "CriterionValue", "ErrorResponse", "GeoJsonPoint", "InvestigatorOut", "LinkedRegistration", "MapFeature",
    "MapFeatureCollection", "MapFeatureProperties", "RecommendRequest", "RecommendResponse",
    "RunMetadata", "SiteResult", "SmaaSummary", "SponsorCount", "TrialDetailResponse",
    "TrialRef", "WeightConstraint", "registry_url", "secondary_id_url",
    "linked_registrations", "to_trial_detail", "to_trial_ref",
]
