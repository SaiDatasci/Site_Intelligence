"""
Canonical trial model — the only shape the aggregation and scoring layers see.

Validation philosophy
---------------------
* Missing registry data is VALID: ``None`` / UNKNOWN plus a ``MissingField`` note.
* Contradictory states are INVALID: they mean a mapper produced an impossible
  combination (e.g. "recruiting" + "ended"), which is a bug to surface early.
* Registry data-entry errors (e.g. an end date before a start date) are NOT
  rejected here; the data-quality layer flags them, because they come from
  the source and must still be stored.
"""
from __future__ import annotations

import re

from pydantic import Field, field_validator, model_validator

from .base import CanonicalModel
from .enums import (
    RecruitmentStatus,
    DESCRIPTOR_TIERS,
    EXCLUSIVE_PHASES,
    PHASE_ORDER,
    CanonicalPhase,
    ClassSource,
    EndReason,
    EnrollmentType,
    GeoPrecision,
    InvestigatorRole,
    Lifecycle,
    LocationClass,
    MaskingReason,
    MeshMatchTier,
    RecruitingNow,
    Registry,
    SecondaryIdType,
    SponsorClass,
    TerminationCategory,
)
from .identifiers import (
    ISO2_PATTERN,
    SITE_ID_PATTERN,
    make_city_key,
    make_location_uid,
)
from .provenance import Provenance
from .values import GeoPoint, MissingField, PartialDate

MESH_UI_PATTERN = re.compile(r"^[DC]\d{6,9}$")               # descriptors D…, supplementary C…
MESH_TREE_PATTERN = re.compile(r"^[A-Z]\d{2}(\.[0-9A-Z]{3})*$")  # e.g. C04, C04.588.531

_ENDED_REASONS = frozenset(
    {EndReason.COMPLETED, EndReason.TERMINATED_EARLY, EndReason.WITHDRAWN}
)


def _check_iso2(value: str | None) -> str | None:
    if value is None:
        return value
    upper = value.upper()
    if not ISO2_PATTERN.match(upper):
        raise ValueError(f"{value!r} is not an ISO 3166-1 alpha-2 code")
    return upper


# ── Status ─────────────────────────────────────────────────────────────────
class StatusFacets(CanonicalModel):
    """
    Status split into three independent facets so lossy sources can fill only
    what they know. ``raw`` keeps the registry's own wording.
    """

    raw: str | None = None
    recruiting_now: RecruitingNow = RecruitingNow.UNKNOWN
    lifecycle: Lifecycle = Lifecycle.UNKNOWN
    end_reason: EndReason = EndReason.UNKNOWN

    @model_validator(mode="after")
    def _consistent(self) -> StatusFacets:
        if self.recruiting_now is RecruitingNow.YES and self.lifecycle is not Lifecycle.ONGOING:
            raise ValueError("recruiting_now=YES requires lifecycle=ONGOING")
        if self.end_reason in _ENDED_REASONS and self.lifecycle is not Lifecycle.ENDED:
            raise ValueError(f"end_reason={self.end_reason} requires lifecycle=ENDED")
        if self.lifecycle in (Lifecycle.PLANNED, Lifecycle.ONGOING, Lifecycle.HALTED):
            if self.end_reason not in (EndReason.NOT_APPLICABLE, EndReason.UNKNOWN):
                raise ValueError(f"lifecycle={self.lifecycle} cannot have an end reason")
        if self.lifecycle is Lifecycle.ENDED and self.end_reason is EndReason.NOT_APPLICABLE:
            raise ValueError("lifecycle=ENDED requires an end reason (or UNKNOWN)")
        return self

    @property
    def recruitment_status(self) -> RecruitmentStatus:
        """
        Total crosswalk from the two stored facets. Pure — no storage, no migration.
        HALTED reads as ONGOING: a temporarily halted trial has not finished.
        """
        if self.lifecycle is Lifecycle.PLANNED:
            return RecruitmentStatus.NOT_YET_STARTED
        if self.lifecycle in (Lifecycle.ONGOING, Lifecycle.HALTED):
            return RecruitmentStatus.ONGOING
        if self.lifecycle is Lifecycle.ENDED:
            return {
                EndReason.COMPLETED: RecruitmentStatus.COMPLETED,
                EndReason.TERMINATED_EARLY: RecruitmentStatus.TERMINATED,
                EndReason.WITHDRAWN: RecruitmentStatus.WITHDRAWN,
            }.get(self.end_reason, RecruitmentStatus.UNKNOWN)
        return RecruitmentStatus.UNKNOWN

    @classmethod
    def unknown(cls, raw: str | None = None) -> StatusFacets:
        return cls(raw=raw)


class TerminationInfo(CanonicalModel):
    reason_raw: str | None = None
    category: TerminationCategory = TerminationCategory.NOT_STATED


# ── Sponsors, conditions, identifiers ──────────────────────────────────────
class Sponsor(CanonicalModel):
    name: str = Field(min_length=1, description="Display name as registered")
    match_key: str = Field(min_length=1, description="Normalised key used for deduplication")
    sponsor_class: SponsorClass = SponsorClass.UNKNOWN
    class_source: ClassSource = ClassSource.UNKNOWN
    raw_class: str | None = None
    is_lead: bool = False

    @model_validator(mode="after")
    def _class_source_matches(self) -> Sponsor:
        unknown_class = self.sponsor_class is SponsorClass.UNKNOWN
        unknown_source = self.class_source is ClassSource.UNKNOWN
        if unknown_class != unknown_source:
            raise ValueError("sponsor_class and class_source must both be UNKNOWN or both known")
        return self


class ConditionRef(CanonicalModel):
    """
    One registered condition and its MeSH mapping.

    * Descriptor tiers (CTGOV_DERIVED, EXACT_TERM, ENTRY_TERM, TOKEN_MATCH) carry a MeSH UI.
    * BRANCH_ONLY carries tree prefixes (e.g. "C04") but no descriptor.
    * NON_DISEASE / UNMAPPED carry neither.
    ICD-11 codes are stored exactly as published (CC BY-ND: no adaptation).
    """

    raw_text: str = Field(min_length=1)
    match_tier: MeshMatchTier
    mesh_ui: str | None = None
    mesh_label: str | None = None
    mesh_tree_numbers: list[str] = Field(default_factory=list)
    icd11_code: str | None = None

    @field_validator("mesh_ui")
    @classmethod
    def _mesh_ui_format(cls, value: str | None) -> str | None:
        if value is not None and not MESH_UI_PATTERN.match(value):
            raise ValueError(f"{value!r} is not a MeSH unique identifier")
        return value

    @field_validator("mesh_tree_numbers")
    @classmethod
    def _tree_format(cls, values: list[str]) -> list[str]:
        for tree in values:
            if not MESH_TREE_PATTERN.match(tree):
                raise ValueError(f"{tree!r} is not a MeSH tree number")
        return sorted(set(values))

    @model_validator(mode="after")
    def _tier_consistency(self) -> ConditionRef:
        if self.match_tier in DESCRIPTOR_TIERS and self.mesh_ui is None:
            raise ValueError(f"tier {self.match_tier} requires mesh_ui")
        if self.match_tier not in DESCRIPTOR_TIERS and self.mesh_ui is not None:
            raise ValueError(f"tier {self.match_tier} must not carry a mesh_ui")
        if self.match_tier is MeshMatchTier.BRANCH_ONLY and not self.mesh_tree_numbers:
            raise ValueError("BRANCH_ONLY requires at least one tree number")
        if self.match_tier in (MeshMatchTier.NON_DISEASE, MeshMatchTier.UNMAPPED) and (
            self.mesh_tree_numbers or self.mesh_label
        ):
            raise ValueError(f"tier {self.match_tier} must not carry MeSH data")
        return self

    @property
    def is_disease(self) -> bool:
        return self.match_tier is not MeshMatchTier.NON_DISEASE


class SecondaryId(CanonicalModel):
    id_type: SecondaryIdType
    value: str = Field(min_length=1)


class Enrollment(CanonicalModel):
    count: int | None = Field(default=None, ge=0)
    enrollment_type: EnrollmentType = EnrollmentType.UNKNOWN
    #: Subjects reaching the COMPLETED milestone of the FIRST reported results period,
    #: summed over arms. None whenever the registry has posted no results section.
    #: See ``completed_period_count`` before comparing this across trials.
    completed_participants: int | None = Field(default=None, ge=0)
    #: Number of periods in the posted participant flow. 1 is unambiguous; >1 means the
    #: trial reported staged phases and this count covers only the first of them.
    completed_period_count: int | None = Field(default=None, ge=0)


# ── Investigators (schema only — extraction is a later, separately approved step) ──
class InvestigatorContact(CanonicalModel):
    """
    PERSONAL DATA (GDPR / DPDP). Defined so the schema is complete, but:
      * never populated by any extractor until a lawful basis is approved;
      * never written to queryable tables (only inside the canonical record);
      * excluded from API responses by default.
    """

    email: str | None = None
    phone: str | None = None


class Investigator(CanonicalModel):
    ordinal: int = Field(ge=0)
    name: str = Field(min_length=1, description="As registered")
    name_key: str = Field(min_length=1, description="Normalised key for matching across trials")
    role: InvestigatorRole = InvestigatorRole.UNKNOWN
    role_raw: str | None = None
    affiliation: str | None = None
    location_ordinal: int | None = Field(default=None, ge=0, description="Location this person is linked to")
    site_id: str | None = None
    orcid: str | None = Field(default=None, pattern=r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$")
    contact: InvestigatorContact | None = None

    @field_validator("site_id")
    @classmethod
    def _site_id_format(cls, value: str | None) -> str | None:
        if value is not None and not SITE_ID_PATTERN.match(value):
            raise ValueError(f"{value!r} is not a valid site_id")
        return value


# ── Per-country status (CTIS Member States Concerned) ──────────────────────
class CountryStatus(CanonicalModel):
    country_iso: str
    status: StatusFacets = Field(default_factory=StatusFacets)
    planned_participants: int | None = Field(default=None, ge=0)
    site_count: int | None = Field(default=None, ge=0)
    decision_date: PartialDate | None = None
    trial_start: PartialDate | None = None
    recruitment_start: PartialDate | None = None
    recruitment_end: PartialDate | None = None
    trial_end: PartialDate | None = None
    early_termination: PartialDate | None = None
    termination: TerminationInfo | None = None  # e.g. CTIS early-termination reason for this country

    @field_validator("country_iso")
    @classmethod
    def _country_iso_format(cls, value: str | None) -> str | None:
        return _check_iso2(value)


# ── Locations ──────────────────────────────────────────────────────────────
class TrialLocation(CanonicalModel):
    """
    One registry location, classified for routing:

    NAMED         → site scoring (+ city tables)    requires name, city, country, site_id
    MASKED        → city tables only                requires city, country; no site_id
    COUNTRY_ONLY  → country "city not specified"    requires country; no city, no site_id
    UNPLACEABLE   → kept on trial, no geography     no country, no site_id, no geo
    """

    ordinal: int = Field(ge=0)
    location_class: LocationClass
    masking_reason: MaskingReason = MaskingReason.NONE

    facility_raw: str | None = None
    facility_normalized: str | None = None
    facility_key: str | None = Field(default=None, description="Site name key (site entity resolution, layer 1)")
    department: str | None = None
    address_line: str | None = None
    postcode: str | None = None

    city_raw: str | None = None
    city_normalized: str | None = None
    country_raw: str | None = None
    country_iso: str | None = None

    status: StatusFacets | None = None
    geo: GeoPoint | None = None
    site_id: str | None = None
    sponsor_label_mismatch: bool = False

    @field_validator("country_iso")
    @classmethod
    def _country_iso_format(cls, value: str | None) -> str | None:
        return _check_iso2(value)

    @field_validator("site_id")
    @classmethod
    def _site_id_format(cls, value: str | None) -> str | None:
        if value is not None and not SITE_ID_PATTERN.match(value):
            raise ValueError(f"{value!r} is not a valid site_id")
        return value

    @model_validator(mode="after")
    def _class_invariants(self) -> TrialLocation:
        cls_ = self.location_class
        if cls_ is LocationClass.NAMED:
            if self.masking_reason is not MaskingReason.NONE:
                raise ValueError("NAMED locations must have masking_reason=NONE")
            missing = [
                name
                for name in ("facility_normalized", "city_normalized", "country_iso", "site_id")
                if getattr(self, name) is None
            ]
            if missing:
                raise ValueError(f"NAMED location missing: {', '.join(missing)}")
        else:
            if self.site_id is not None:
                raise ValueError(f"{cls_} locations must not have a site_id")
            if self.geo is not None and self.geo.precision is GeoPrecision.SITE:
                raise ValueError(f"{cls_} locations must not carry SITE-precision coordinates")

        if cls_ is LocationClass.MASKED:
            if self.masking_reason is MaskingReason.NONE:
                raise ValueError("MASKED locations need a masking_reason")
            if self.city_normalized is None or self.country_iso is None:
                raise ValueError("MASKED locations require city_normalized and country_iso")
        elif cls_ is LocationClass.COUNTRY_ONLY:
            if self.country_iso is None:
                raise ValueError("COUNTRY_ONLY locations require country_iso")
            if self.city_normalized is not None:
                raise ValueError("COUNTRY_ONLY locations must not have a city")
            if self.geo is not None and self.geo.precision is not GeoPrecision.COUNTRY:
                raise ValueError("COUNTRY_ONLY locations may only carry COUNTRY-precision coordinates")
        elif cls_ is LocationClass.UNPLACEABLE:
            if self.country_iso is not None or self.geo is not None:
                raise ValueError("UNPLACEABLE locations must have no country and no coordinates")
        return self

    @property
    def city_key(self) -> str | None:
        """Area key for city-level metrics; country-only maps to 'city not specified'."""
        if self.country_iso is None:
            return None
        return make_city_key(self.country_iso, self.city_normalized)

    @property
    def is_site_candidate(self) -> bool:
        return self.location_class is LocationClass.NAMED

    def location_uid(self, trial_uid: str) -> str:
        return make_location_uid(trial_uid, self.ordinal)


# ── Trial ──────────────────────────────────────────────────────────────────
class TrialRecord(CanonicalModel):
    provenance: Provenance
    canonical_trial_id: str | None = Field(
        default=None, description="Cross-registry group ID set by the linkage layer"
    )
    normalizer_version: str = Field(min_length=1, max_length=32)

    title: str | None = None
    sponsors: list[Sponsor] = Field(default_factory=list)
    status: StatusFacets = Field(default_factory=StatusFacets)
    phases: list[CanonicalPhase] = Field(default_factory=list)
    termination: TerminationInfo | None = None
    is_transition_trial: bool | None = None

    start_date: PartialDate | None = None
    primary_completion_date: PartialDate | None = None
    completion_date: PartialDate | None = None
    enrollment: Enrollment = Field(default_factory=Enrollment)

    conditions: list[ConditionRef] = Field(default_factory=list)
    therapeutic_area_branches: list[str] = Field(
        default_factory=list, description='MeSH tree prefixes, e.g. ["C04"] from CTIS'
    )
    secondary_ids: list[SecondaryId] = Field(default_factory=list)

    locations: list[TrialLocation] = Field(default_factory=list)
    country_statuses: list[CountryStatus] = Field(default_factory=list)
    investigators: list[Investigator] = Field(default_factory=list)  # populated by a later step

    missing_fields: list[MissingField] = Field(default_factory=list)

    # -- field-level normalisation --------------------------------------------
    @field_validator("phases")
    @classmethod
    def _normalise_phases(cls, values: list[CanonicalPhase]) -> list[CanonicalPhase]:
        unique = set(values) or {CanonicalPhase.UNKNOWN}
        if len(unique) > 1 and unique & EXCLUSIVE_PHASES:
            raise ValueError("NOT_APPLICABLE / UNKNOWN cannot be combined with other phases")
        return [p for p in PHASE_ORDER if p in unique]

    @field_validator("therapeutic_area_branches")
    @classmethod
    def _branch_format(cls, values: list[str]) -> list[str]:
        for branch in values:
            if not MESH_TREE_PATTERN.match(branch):
                raise ValueError(f"{branch!r} is not a MeSH tree prefix")
        return sorted(set(values))

    @field_validator("secondary_ids")
    @classmethod
    def _unique_secondary(cls, values: list[SecondaryId]) -> list[SecondaryId]:
        seen: dict[tuple[SecondaryIdType, str], SecondaryId] = {}
        for sid in values:
            seen.setdefault((sid.id_type, sid.value), sid)
        return list(seen.values())

    # -- cross-field invariants -------------------------------------------------
    @model_validator(mode="after")
    def _record_invariants(self) -> TrialRecord:
        if sum(1 for s in self.sponsors if s.is_lead) > 1:
            raise ValueError("at most one lead sponsor is allowed")

        ordinals = [loc.ordinal for loc in self.locations]
        if len(ordinals) != len(set(ordinals)):
            raise ValueError("location ordinals must be unique within a trial")

        countries = [cs.country_iso for cs in self.country_statuses]
        if len(countries) != len(set(countries)):
            raise ValueError("country_statuses must have one entry per country")

        inv_ordinals = [i.ordinal for i in self.investigators]
        if len(inv_ordinals) != len(set(inv_ordinals)):
            raise ValueError("investigator ordinals must be unique within a trial")
        known_locations = {loc.ordinal for loc in self.locations}
        for inv in self.investigators:
            if inv.location_ordinal is not None and inv.location_ordinal not in known_locations:
                raise ValueError(f"investigator {inv.ordinal} refers to unknown location {inv.location_ordinal}")

        missing_paths = [m.field for m in self.missing_fields]
        if len(missing_paths) != len(set(missing_paths)):
            raise ValueError("each field may be listed in missing_fields only once")

        if self.termination is not None and self.status.end_reason not in (
            EndReason.TERMINATED_EARLY,
            EndReason.WITHDRAWN,
            EndReason.UNKNOWN,
        ):
            raise ValueError("termination info is only valid for terminated/withdrawn trials")
        return self

    # -- convenience accessors --------------------------------------------------
    @property
    def trial_uid(self) -> str:
        return self.provenance.trial_uid

    @property
    def registry(self) -> Registry:
        return self.provenance.registry

    @property
    def registry_id(self) -> str:
        return self.provenance.registry_id

    @property
    def lead_sponsor(self) -> Sponsor | None:
        return next((s for s in self.sponsors if s.is_lead), self.sponsors[0] if self.sponsors else None)

    def _registry_or_secondary(self, registry: Registry, id_type: SecondaryIdType) -> str | None:
        if self.registry is registry:
            return self.registry_id
        return next((s.value for s in self.secondary_ids if s.id_type is id_type), None)

    @property
    def nct_id(self) -> str | None:
        """Compatibility field for legacy UI code: the NCT number if known."""
        return self._registry_or_secondary(Registry.CTGOV, SecondaryIdType.NCT)

    @property
    def eu_ct_number(self) -> str | None:
        return self._registry_or_secondary(Registry.CTIS, SecondaryIdType.EU_CT)

    @property
    def named_locations(self) -> list[TrialLocation]:
        return [loc for loc in self.locations if loc.is_site_candidate]

    @property
    def area_keys(self) -> set[str]:
        """Distinct city keys this trial touches (unit-of-count rule: one per trial per city)."""
        return {key for loc in self.locations if (key := loc.city_key) is not None}

    @property
    def disease_conditions(self) -> list[ConditionRef]:
        return [c for c in self.conditions if c.is_disease]
