"""
Public API contracts for the Site Intelligence endpoints.

* JSON field names are camelCase (alias generator); Python code uses snake_case.
* Requests reject unknown fields, so frontend/backend drift fails loudly.
* These models are the source for the OpenAPI schema and the generated
  frontend client — change them deliberately and version the API.

Endpoints served with these contracts (router added in a later step):
    POST /api/site-intelligence/recommend        RecommendRequest → RecommendResponse
    GET  /api/site-intelligence/map?runId=…      → MapFeatureCollection (GeoJSON, RFC 7946)
    GET  /api/site-intelligence/trials/{uid}     → TrialDetailResponse
"""
from __future__ import annotations

import math
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.alias_generators import to_camel

from ..models.enums import (
    CanonicalPhase,
    ClassSource,
    ConfidenceLevel,
    CriterionDirection,
    CriterionId,
    DatePrecision,
    EndReason,
    EnrollmentType,
    GeoPrecision,
    HardConstraintStatus,
    InvestigatorRole,
    Lifecycle,
    MeshMatchTier,
    MissingReason,
    RecruitingNow,
    RecruitmentStatus,
    Registry,
    SponsorClass,
    TimeBasis,
    TimeWindowMode,
    UndatedPolicy,
    ValueStatus,
)
from ..models.identifiers import ISO2_PATTERN, SITE_ID_PATTERN, is_valid_trial_uid
from ..models.time_window import DEFAULT_LENGTH_YEARS, TimeWindow
from ..models.trial_record import MESH_UI_PATTERN
from ..models.values import GeoPoint, PartialDate

PROBABILITY_TOLERANCE = 1e-6


class ApiModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
        # Responses always serialise every field, so response schemas mark defaulted fields as
        # REQUIRED (accurate generated client types: `evidence: TrialRef[]`, never `evidence?`).
        # Request schemas keep them optional. FastAPI emits separate "-Input"/"-Output" schemas
        # for models used in both directions (e.g. ApiTimeWindow).
        json_schema_serialization_defaults_required=True,
    )


def _iso2(value: str) -> str:
    upper = value.strip().upper()
    if not ISO2_PATTERN.match(upper):
        raise ValueError(f"{value!r} is not an ISO 3166-1 alpha-2 code")
    return upper


# ── Shared fragments ───────────────────────────────────────────────────────
class ApiPartialDate(ApiModel):
    """A date shown at its real precision, e.g. "2021-03" (MONTH)."""

    value: str
    precision: DatePrecision

    @classmethod
    def from_domain(cls, pdate: PartialDate | None) -> ApiPartialDate | None:
        return None if pdate is None else cls(value=pdate.iso(), precision=pdate.precision)


class ApiGeoPoint(ApiModel):
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    precision: GeoPrecision
    source: str

    @classmethod
    def from_domain(cls, point: GeoPoint | None) -> ApiGeoPoint | None:
        if point is None:
            return None
        return cls(lat=point.lat, lon=point.lon, precision=point.precision, source=point.source.value)


class LinkedRegistration(ApiModel):
    """Another registration of the same trial (e.g. the NCT record of a CTIS trial)."""

    id_type: str = Field(description="CTGOV / CTIS / NCT / EU_CT / EUDRACT / OTHER")
    registry_id: str
    url: str | None = None


class MissingFieldOut(ApiModel):
    field: str
    reason: MissingReason


class TrialRef(ApiModel):
    """Compact trial reference used as evidence everywhere in the UI."""

    trial_uid: str
    registry: Registry
    registry_id: str
    url: str
    title: str | None = None
    phases: list[CanonicalPhase]
    recruiting_now: RecruitingNow
    lifecycle: Lifecycle
    end_reason: EndReason
    #: Total crosswalk of (lifecycle, end_reason). Six states, not two: a binary
    #: Completed/Ongoing field would mislabel 25.2% of the stored corpus.
    recruitment_status: RecruitmentStatus
    #: Target or achieved accrual as the registry states it. Read it WITH
    #: ``enrolled_type``: PLANNED is a protocol target, not people who enrolled, and
    #: presenting the two identically overstates accrual at any site that has not
    #: finished recruiting.
    enrolled_count: int | None = Field(default=None, ge=0)
    enrolled_type: EnrollmentType = EnrollmentType.UNKNOWN
    #: Subjects completing the FIRST posted results period, summed over arms.
    #: None when the registry has posted no results — the common case.
    completed_participants_count: int | None = Field(default=None, ge=0)
    #: Periods in the posted participant flow; >1 means the count above is the first
    #: stage only. None when no results are posted.
    completed_period_count: int | None = Field(default=None, ge=0)
    #: Does this trial match the requested indication?
    #:
    #: A site's evidence list is its trial RECORD, not its on-indication trials: C2 scores
    #: general clinical volume, so the list deliberately includes work in other diseases,
    #: ordered indication-first. Without this flag the UI renders one undifferentiated list
    #: and a bladder-cancer study under a diabetes query reads as a false match when it is
    #: really the site's other work. None outside an indication-scoped response.
    aligned: bool | None = None
    start_date: ApiPartialDate | None = None
    nct_id: str | None = Field(default=None, description="Compatibility field for legacy UI code")
    linked_registrations: list[LinkedRegistration] = Field(default_factory=list)
    retrieved_at: datetime

    @field_validator("trial_uid")
    @classmethod
    def _uid(cls, value: str) -> str:
        if not is_valid_trial_uid(value):
            raise ValueError(f"{value!r} is not a valid trial UID")
        return value


# ── Time window (API mirror of the domain object) ──────────────────────────
class ApiTimeWindow(ApiModel):
    anchor_date: date | None = Field(default=None, description="Defaults to today (UTC)")
    basis: TimeBasis = TimeBasis.START_DATE
    mode: TimeWindowMode = TimeWindowMode.HARD
    length_years: float | None = Field(default=DEFAULT_LENGTH_YEARS, gt=0, le=50)
    half_life_years: float | None = Field(default=None, gt=0, le=50)
    undated_policy: UndatedPolicy = UndatedPolicy.EXCLUDE

    def to_domain(self) -> TimeWindow:
        data = self.model_dump(exclude_none=False)
        if data["anchor_date"] is None:
            data.pop("anchor_date")
        return TimeWindow(**data)

    @classmethod
    def from_domain(cls, window: TimeWindow) -> ApiTimeWindow:
        return cls(**window.model_dump())

    @model_validator(mode="after")
    def _valid_domain(self) -> ApiTimeWindow:
        self.to_domain()  # reuse the domain validation rules (mode requirements)
        return self


# ── Requests ───────────────────────────────────────────────────────────────
class WeightConstraint(ApiModel):
    """Optional ordinal preference for SMAA: weight(more_important) ≥ weight(less_important)."""

    more_important: CriterionId
    less_important: CriterionId

    @model_validator(mode="after")
    def _distinct(self) -> WeightConstraint:
        if self.more_important is self.less_important:
            raise ValueError("a criterion cannot be constrained against itself")
        return self


def _has_cycle(constraints: list[WeightConstraint]) -> bool:
    graph: dict[CriterionId, set[CriterionId]] = {}
    for c in constraints:
        graph.setdefault(c.more_important, set()).add(c.less_important)
    visiting: set[CriterionId] = set()
    done: set[CriterionId] = set()

    def visit(node: CriterionId) -> bool:
        if node in done:
            return False
        if node in visiting:
            return True
        visiting.add(node)
        if any(visit(nxt) for nxt in graph.get(node, ())):
            return True
        visiting.discard(node)
        done.add(node)
        return False

    return any(visit(n) for n in list(graph))


class RecommendRequest(ApiModel):
    condition_text: str = Field(min_length=1, max_length=300)
    mesh_uis: list[str] = Field(default_factory=list, max_length=20)
    phases: list[CanonicalPhase] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list, max_length=60)
    shortlist_size: int = Field(
        ge=1, le=100, description="K for top-K acceptability — chosen by the user, never by the system"
    )
    time_window: ApiTimeWindow | None = None
    weight_constraints: list[WeightConstraint] = Field(default_factory=list, max_length=30)
    include_unverified: bool = True
    evidence_limit: int = Field(default=20, ge=1, le=100, description="Max evidence items per site/area")

    @field_validator("mesh_uis")
    @classmethod
    def _mesh(cls, values: list[str]) -> list[str]:
        for v in values:
            if not MESH_UI_PATTERN.match(v):
                raise ValueError(f"{v!r} is not a MeSH unique identifier")
        return list(dict.fromkeys(values))

    @field_validator("countries")
    @classmethod
    def _countries(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(_iso2(v) for v in values))

    @field_validator("phases")
    @classmethod
    def _phases(cls, values: list[CanonicalPhase]) -> list[CanonicalPhase]:
        return list(dict.fromkeys(values))

    @model_validator(mode="after")
    def _acyclic_constraints(self) -> RecommendRequest:
        if _has_cycle(list(self.weight_constraints)):
            raise ValueError("weight constraints are contradictory (they form a cycle)")
        return self


# ── Scoring outputs ────────────────────────────────────────────────────────
class CriterionValue(ApiModel):
    criterion_id: CriterionId
    direction: CriterionDirection
    value: float | None = Field(default=None, ge=0.0, le=1.0, description="Normalised value (percentile)")
    status: ValueStatus
    interval_low: float | None = Field(default=None, ge=0.0, le=1.0)
    interval_high: float | None = Field(default=None, ge=0.0, le=1.0)
    raw_value: float | None = None
    raw_unit: str | None = Field(default=None, description='e.g. "trials", "completion probability"')
    explanation: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> CriterionValue:
        if (self.status is ValueStatus.MISSING) != (self.value is None):
            raise ValueError("value must be null exactly when status is MISSING")
        if (self.interval_low is None) != (self.interval_high is None):
            raise ValueError("interval bounds must be given together")
        if self.interval_low is not None and self.interval_high is not None:
            if self.interval_low > self.interval_high:
                raise ValueError("interval_low must be <= interval_high")
        return self


class SmaaSummary(ApiModel):
    top_k: int = Field(ge=1)
    top_k_acceptability: float = Field(ge=0.0, le=1.0)
    expected_rank: float = Field(ge=1.0)
    rank_acceptability: list[float] = Field(
        default_factory=list, description="b_i^r for r = 1..len (may be truncated)"
    )
    central_weights: dict[CriterionId, float] | None = None
    confidence_factor: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("rank_acceptability")
    @classmethod
    def _probabilities(cls, values: list[float]) -> list[float]:
        if any(not 0.0 <= v <= 1.0 for v in values):
            raise ValueError("rank acceptabilities must lie in [0, 1]")
        if sum(values) > 1.0 + PROBABILITY_TOLERANCE:
            raise ValueError("rank acceptabilities cannot sum above 1")
        return values

    @field_validator("central_weights")
    @classmethod
    def _weights(cls, values: dict[CriterionId, float] | None) -> dict[CriterionId, float] | None:
        if values is None:
            return values
        if any(w < 0 for w in values.values()):
            raise ValueError("central weights must be non-negative")
        if not math.isclose(sum(values.values()), 1.0, abs_tol=1e-3):
            raise ValueError("central weights must sum to 1")
        return values


class SiteResult(ApiModel):
    site_id: str
    name: str
    city: str
    country_iso: str
    geo: ApiGeoPoint | None = None
    hard_constraint_status: HardConstraintStatus
    unverified_constraints: list[str] = Field(default_factory=list)
    criteria: list[CriterionValue]
    smaa: SmaaSummary
    confidence: ConfidenceLevel
    flags: list[str] = Field(default_factory=list)
    evidence: list[TrialRef] = Field(default_factory=list)
    evidence_total: int = Field(ge=0)
    #: Operational counters shown in the grid in place of the criterion percentiles.
    #: Both are DISTINCT CANONICAL TRIALS inside the request's time window, taken from
    #: SiteRollup.evidence (TrialEvidence.weight > 0), not from the normalised criteria.
    indication_trials: int = Field(default=0, ge=0)
    general_volume: int = Field(default=0, ge=0)

    @field_validator("site_id")
    @classmethod
    def _site_id(cls, value: str) -> str:
        if not SITE_ID_PATTERN.match(value):
            raise ValueError(f"{value!r} is not a valid site_id")
        return value

    @field_validator("country_iso")
    @classmethod
    def _country(cls, value: str) -> str:
        return _iso2(value)

    @model_validator(mode="after")
    def _invariants(self) -> SiteResult:
        ids = [c.criterion_id for c in self.criteria]
        if len(ids) != len(set(ids)):
            raise ValueError("each criterion may appear only once per site")
        if self.hard_constraint_status is HardConstraintStatus.PASS and self.unverified_constraints:
            raise ValueError("PASS sites cannot list unverified constraints")
        if self.evidence_total < len(self.evidence):
            raise ValueError("evidence_total cannot be smaller than the evidence list")
        if self.indication_trials > self.general_volume:
            raise ValueError("indication_trials cannot exceed general_volume")
        return self


class SponsorCount(ApiModel):
    name: str
    match_key: str
    sponsor_class: SponsorClass
    trial_count: int = Field(ge=0)


class AreaSummary(ApiModel):
    """City-level metrics: every count is distinct canonical trials, never location rows."""

    distinct_trials: int = Field(ge=0)
    recruiting_trials: int = Field(ge=0)
    competing_trials: int = Field(ge=0, description="Recruiting, same or narrower MeSH descriptor")
    competing_related_trials: int = Field(ge=0, description="Recruiting, same parent descriptor")
    sponsors: list[SponsorCount] = Field(default_factory=list)
    phase_distribution: dict[CanonicalPhase, int] = Field(default_factory=dict)
    named_site_count: int = Field(ge=0)
    masked_location_count: int = Field(ge=0)


class AreaResult(ApiModel):
    city_key: str
    city_name: str | None = Field(default=None, description="None for 'city not specified'")
    country_iso: str
    centroid: ApiGeoPoint | None = None
    summary: AreaSummary
    evidence: list[TrialRef] = Field(default_factory=list)
    evidence_total: int = Field(ge=0)

    @field_validator("country_iso")
    @classmethod
    def _country(cls, value: str) -> str:
        return _iso2(value)

    @model_validator(mode="after")
    def _centroid_precision(self) -> AreaResult:
        if self.centroid is not None and self.centroid.precision is GeoPrecision.SITE:
            raise ValueError("area centroids must not use SITE precision")
        return self


class RunMetadata(ApiModel):
    run_id: str = Field(min_length=1)
    generated_at: datetime
    engine_version: str
    registries: list[Registry]
    time_window: ApiTimeWindow
    time_window_description: str
    criteria_enabled: list[CriterionId]
    weight_constraints: list[WeightConstraint] = Field(default_factory=list)
    smaa_draws: int = Field(ge=1)
    smaa_seed: int = Field(ge=0)
    mesh_version: str | None = None
    data_snapshot_at: datetime | None = None


class RecommendResponse(ApiModel):
    run: RunMetadata
    sites: list[SiteResult]
    unverified_sites: list[SiteResult] = Field(default_factory=list)
    areas: list[AreaResult] = Field(default_factory=list)


# ── Trial detail (source-link panel) ───────────────────────────────────────
class SponsorOut(ApiModel):
    name: str
    sponsor_class: SponsorClass
    class_source: ClassSource
    is_lead: bool


class ConditionOut(ApiModel):
    raw_text: str
    match_tier: MeshMatchTier
    mesh_ui: str | None = None
    mesh_label: str | None = None


class CountryStatusOut(ApiModel):
    country_iso: str
    recruiting_now: RecruitingNow
    lifecycle: Lifecycle
    status_raw: str | None = None
    planned_participants: int | None = None
    site_count: int | None = None
    recruitment_start: ApiPartialDate | None = None
    recruitment_end: ApiPartialDate | None = None


class InvestigatorOut(ApiModel):
    """
    Public investigator view. Contact details are personal data and are deliberately
    absent from this contract; exposing them needs an approved lawful basis and a
    separate, access-controlled contract.
    """

    name: str
    role: InvestigatorRole
    affiliation: str | None = None
    site_id: str | None = None
    orcid: str | None = None


class LocationSummary(ApiModel):
    named: int = Field(ge=0)
    masked: int = Field(ge=0)
    country_only: int = Field(ge=0)
    unplaceable: int = Field(ge=0)


class TrialDetailResponse(ApiModel):
    trial: TrialRef
    sponsors: list[SponsorOut]
    conditions: list[ConditionOut]
    therapeutic_area_branches: list[str]
    enrollment_count: int | None = None
    enrollment_type: EnrollmentType
    primary_completion_date: ApiPartialDate | None = None
    completion_date: ApiPartialDate | None = None
    country_statuses: list[CountryStatusOut] = Field(default_factory=list)
    location_summary: LocationSummary
    investigators: list[InvestigatorOut] = Field(default_factory=list)
    missing_fields: list[MissingFieldOut] = Field(default_factory=list)


# ── Map (GeoJSON, RFC 7946) ────────────────────────────────────────────────
class GeoJsonPoint(ApiModel):
    type: Literal["Point"] = "Point"
    coordinates: tuple[float, float] = Field(description="[longitude, latitude] per RFC 7946")

    @field_validator("coordinates")
    @classmethod
    def _lon_lat(cls, value: tuple[float, float]) -> tuple[float, float]:
        lon, lat = value
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            raise ValueError("coordinates must be [lon, lat] within WGS84 bounds")
        return value

    @classmethod
    def from_domain(cls, point: GeoPoint) -> GeoJsonPoint:
        return cls(coordinates=point.geojson_coordinates())


class MapFeatureProperties(ApiModel):
    kind: Literal["site", "area"]
    ref_id: str = Field(description="site_id for sites, city_key for areas")
    name: str
    country_iso: str
    precision: GeoPrecision
    top_k_acceptability: float | None = Field(default=None, ge=0.0, le=1.0)
    distinct_trials: int | None = Field(default=None, ge=0)
    recruiting_trials: int | None = Field(default=None, ge=0)
    masked_location_count: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _kind_rules(self) -> MapFeatureProperties:
        if self.kind == "area" and self.precision is GeoPrecision.SITE:
            raise ValueError("area features must not use SITE precision")
        if self.kind == "site" and self.top_k_acceptability is None:
            raise ValueError("site features require top_k_acceptability")
        return self


class MapFeature(ApiModel):
    type: Literal["Feature"] = "Feature"
    id: str
    geometry: GeoJsonPoint
    properties: MapFeatureProperties


class MapFeatureCollection(ApiModel):
    type: Literal["FeatureCollection"] = "FeatureCollection"
    run_id: str = Field(description="Foreign member linking the map to its recommendation run")
    features: list[MapFeature] = Field(default_factory=list)


# ── Errors ─────────────────────────────────────────────────────────────────
class ErrorResponse(ApiModel):
    code: str
    message: str
    details: dict[str, str] = Field(default_factory=dict)


# ── Epidemiology & prevalence (migration 0008) ────────────────────────────
class PrevalenceSourceOut(ApiModel):
    source_id: str
    source_name: str
    release_vintage: str
    licence: str = Field(description="Recorded, not assumed: IHME GBD is non-commercial-only")
    source_url: str
    retrieved_at: datetime


class PrevalenceCountry(ApiModel):
    """One country's figure from one source. Bounds are carried through deliberately."""

    country_iso: str
    year: int
    metric: str = Field(description="PERCENT | RATE_PER_100K | NUMBER")
    value: float
    prevalence_pct: float | None = Field(
        default=None, description="Convenience column the choropleth shades; None when the "
                                  "source's metric is not a percentage")
    lower_bound: float | None = None
    upper_bound: float | None = None
    sex: str = "BOTH"
    age_group: str = "ALL_AGES"

    @field_validator("country_iso")
    @classmethod
    def _country(cls, value: str) -> str:
        return _iso2(value)


class PrevalenceSourceBlock(ApiModel):
    """Estimates from one source, with the crosswalk that produced them."""

    source: PrevalenceSourceOut
    cause_code: str
    icd11_code: str | None = None
    match_tier: str = Field(description="EXACT | BROADER | NARROWER | MANUAL — a BROADER or "
                                        "NARROWER mapping is not a like-for-like estimate")
    countries: list[PrevalenceCountry] = Field(default_factory=list)


class PrevalenceResponse(ApiModel):
    """
    GET /v1/epidemiology/{mesh_ui}.

    ``blocks`` empty with a note is the correct, expected answer for an indication with no
    reviewed cause mapping — it means "unknown", never zero, and the UI must say so.
    """

    mesh_ui: str
    requested_countries: list[str] = Field(default_factory=list)
    blocks: list[PrevalenceSourceBlock] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    data_version: str
