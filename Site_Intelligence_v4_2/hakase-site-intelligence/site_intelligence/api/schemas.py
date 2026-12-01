"""
API contracts added in Step 9. Everything else (RecommendRequest/Response, SiteResult,
AreaResult, MapFeatureCollection, TrialDetailResponse, ErrorResponse) comes from
``delivery.contracts`` (Step 1) unchanged. JSON uses camelCase, like every contract.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from ..delivery.contracts import ApiGeoPoint, ApiModel, TrialRef
from ..models.enums import MeshMatchTier, Registry


class HealthResponse(ApiModel):
    status: Literal["ok"] = "ok"
    engine_version: str
    schema_version: int
    data_version: str


class RegistryFreshness(ApiModel):
    registry: Registry
    trials: int = Field(ge=0)
    last_successful_run: datetime | None = None
    watermark: str | None = None


class StoreCounts(ApiModel):
    registrations: int = Field(ge=0)
    canonical_trials: int = Field(ge=0)
    site_records: int = Field(ge=0)
    canonical_sites: int = Field(ge=0)
    sites_awaiting_review: int = Field(ge=0, description="Site pairs in the review queue")


class MetaResponse(ApiModel):
    engine_version: str
    data_version: str
    mesh_version: str | None = None
    mesh_attribution: str | None = None
    registries: list[RegistryFreshness]
    counts: StoreCounts


class ConditionOption(ApiModel):
    mesh_ui: str
    label: str
    tree_numbers: list[str]
    supplemental: bool = Field(description="MeSH supplementary concept (e.g. a rare disease)")
    match_tier: MeshMatchTier | None = Field(default=None, description="Set when the whole query matched this term")
    stored_trials: int = Field(ge=0, description="Raw tag count: canonical trials coded with THIS descriptor, any tier")
    #: What a search for this concept will actually return, under the same rule the ranker
    #: applies: the descriptor plus everything beneath it in the MeSH tree, counting a trial
    #: only where its OWN stated conditions match (the registry's derived browse list is
    #: used only for trials that state nothing).
    #:
    #: It can be either higher or lower than `stored_trials`. Higher when descendants carry
    #: trials the parent descriptor does not — D003920 Diabetes Mellitus, 22 tagged against
    #: 36 matching. Lower when tags on the descriptor itself were derived rather than stated
    #: — D000544 Alzheimer Disease, 2,408 tagged against 1,947 matching.
    matching_trials: int = Field(ge=0, description="Canonical trials a search for this concept returns")


class ConditionSearchResponse(ApiModel):
    query: str
    mesh_version: str
    options: list[ConditionOption]


class SiteVariant(ApiModel):
    site_id: str
    name: str
    resolution: str | None = Field(default=None, description="SELF · AUTO_NAME · AUTO_INSTITUTE · MANUAL")
    location_count: int = Field(ge=0)


class SiteProfile(ApiModel):
    site_id: str = Field(description="Canonical site ID")
    name: str
    city: str
    country_iso: str
    geo: ApiGeoPoint | None = None
    variants: list[SiteVariant] = Field(description="Registry name variants merged into this site")
    registries: list[Registry]
    trials_total: int = Field(ge=0)
    offset: int = Field(ge=0)
    trials: list[TrialRef]


class ReviewPair(ApiModel):
    city_key: str
    reason: str
    shared_words: list[str]
    site_a: SiteVariant
    site_b: SiteVariant


class ReviewQueueResponse(ApiModel):
    total: int = Field(ge=0)
    pairs: list[ReviewPair]


class SiteDecisionRequest(ApiModel):
    site_a: str
    site_b: str
    decision: Literal["APPROVE", "REJECT"]
    note: str | None = Field(default=None, max_length=500)


class SiteDecisionResponse(ApiModel):
    site_a: str
    site_b: str
    decision: Literal["APPROVE", "REJECT"]
    merged: bool
    canonical_site_id: str
    canonical_sites: int = Field(ge=0)
    pairs_to_review: int = Field(ge=0)
