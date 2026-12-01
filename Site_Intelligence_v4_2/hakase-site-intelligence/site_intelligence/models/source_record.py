"""
SourceRecord — the registry-neutral, raw-text intermediate.

Pipeline position::

    channel → reader → extractor ──► SourceRecord ──► normaliser ──► TrialRecord

Every registry extractor (ClinicalTrials.gov, CTIS, …) produces this same
flat shape. It holds *raw strings only*: no cleaning, no mapping, no
inference. That keeps format-specific parsing separate from the single
shared normaliser, and lets stored raw records be re-normalised after a
mapping fix without fetching again.

Fields are optional because registries differ in what they publish.
Licensed vocabularies are deliberately absent: MedDRA fields present in a
CTIS payload stay in the raw store and are never extracted.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import Field

from .base import CanonicalModel
from .enums import Registry


class SourceLocation(CanonicalModel):
    """One location entry exactly as listed by the registry."""

    ordinal: int = Field(ge=0, description="Position in the registry's location list")
    facility_raw: str | None = None
    department_raw: str | None = None       # CTIS lists a department/unit per site
    address_raw: str | None = None
    postcode_raw: str | None = None
    district_raw: str | None = None         # e.g. "Eselsberg" in German CTIS addresses
    city_raw: str | None = None
    state_raw: str | None = None
    country_raw: str | None = None
    status_raw: str | None = None
    latitude_raw: float | None = None       # ClinicalTrials.gov geoPoint, when present
    longitude_raw: float | None = None
    contact_names_raw: list[str] = Field(default_factory=list)


class SourceCountryStatus(CanonicalModel):
    """Per-country (CTIS: per Member State Concerned) status and notifications."""

    country_raw: str
    status_raw: str | None = None
    planned_participants_raw: str | None = None
    site_count_raw: str | None = None
    decision_date_raw: str | None = None
    trial_start_raw: str | None = None
    recruitment_start_raw: str | None = None
    recruitment_end_raw: str | None = None
    trial_end_raw: str | None = None
    early_termination_raw: str | None = None
    early_termination_reason_raw: str | None = None


class SourceInvestigator(CanonicalModel):
    """Raw investigator entry. Contact fields are personal data — see InvestigatorContact."""

    name_raw: str
    role_raw: str | None = None
    affiliation_raw: str | None = None
    location_ordinal: int | None = None
    email_raw: str | None = None
    phone_raw: str | None = None


class SourceSponsor(CanonicalModel):
    name_raw: str
    type_raw: str | None = None             # e.g. CTIS "Commercial" / "Non-commercial", CT.gov class
    is_lead: bool = False


class SourceRecord(CanonicalModel):
    # Identity & provenance inputs
    registry: Registry
    registry_id_raw: str
    channel: str
    source_url: str
    retrieved_at: datetime
    raw_payload_hash: str
    registry_last_updated_raw: str | None = None
    language: str | None = None

    # Descriptive
    title_raw: str | None = None
    sponsors: list[SourceSponsor] = Field(default_factory=list)

    # Status & design
    overall_status_raw: str | None = None
    study_type_raw: str | None = None              # e.g. INTERVENTIONAL / OBSERVATIONAL
    phases_raw: list[str] = Field(default_factory=list)
    termination_reason_raw: str | None = None
    is_transition_trial_raw: str | None = None   # CTIS transitioned from EudraCT

    # Conditions (open vocabularies only)
    condition_texts_raw: list[str] = Field(default_factory=list)
    mesh_terms_raw: list[str] = Field(
        default_factory=list, description="ClinicalTrials.gov derived MeSH term names"
    )
    mesh_ids_raw: list[str] = Field(
        default_factory=list, description="ClinicalTrials.gov derived MeSH descriptor IDs"
    )
    therapeutic_areas_raw: list[str] = Field(
        default_factory=list, description='CTIS, e.g. "Diseases [C] - Neoplasms [C04]"'
    )

    # Dates & size
    start_date_raw: str | None = None
    primary_completion_date_raw: str | None = None
    completion_date_raw: str | None = None
    enrollment_count_raw: str | None = None
    enrollment_type_raw: str | None = None
    completed_participants_raw: str | None = None   # results participant flow, first period
    completed_period_count_raw: str | None = None

    # Cross-registry linkage
    secondary_ids_raw: list[str] = Field(default_factory=list)
    sponsor_protocol_ids_raw: list[str] = Field(default_factory=list)

    # Geography
    countries_raw: list[str] = Field(default_factory=list)
    locations: list[SourceLocation] = Field(default_factory=list)
    country_statuses: list[SourceCountryStatus] = Field(default_factory=list)
    investigators: list[SourceInvestigator] = Field(default_factory=list)  # extractors fill this later
