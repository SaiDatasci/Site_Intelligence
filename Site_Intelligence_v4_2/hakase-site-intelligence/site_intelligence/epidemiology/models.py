"""Domain models for the staged prevalence layer. No I/O."""
from __future__ import annotations

from datetime import datetime

from pydantic import Field, field_validator

from ..models.base import CanonicalModel


class PrevalenceSource(CanonicalModel):
    """One publisher release. `licence` is recorded because it gates deployment:
    IHME GBD is free for non-commercial use only and WHO ICD-11 is CC BY-ND."""

    source_id: str = Field(min_length=1)          # WHO_GHE_2021 | IHME_GBD_2021 | EUROSTAT_HLTH
    source_name: str = Field(min_length=1)
    release_vintage: str = Field(min_length=1)
    licence: str = Field(min_length=1)
    source_url: str = Field(min_length=1)
    retrieved_at: datetime


class CauseMapping(CanonicalModel):
    """
    MeSH descriptor → one source's cause vocabulary.

    Keyed by (mesh_ui, source_id) because the three sources do not share a vocabulary:
    GHE cause codes, GBD integer cause_ids and Eurostat ICD-10 groupings are disjoint.
    `match_tier` is mandatory — most mappings are BROADER or NARROWER, not EXACT, and a
    panel that hides that is asserting a precision the crosswalk does not have.
    """

    mesh_ui: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    cause_code: str = Field(min_length=1)
    icd11_code: str | None = None
    match_tier: str = Field(default="MANUAL")
    decided_by: str | None = None
    decided_at: datetime | None = None

    @field_validator("match_tier")
    @classmethod
    def _tier(cls, value: str) -> str:
        allowed = {"EXACT", "BROADER", "NARROWER", "MANUAL"}
        if value not in allowed:
            raise ValueError(f"match_tier must be one of {sorted(allowed)}")
        return value


class PrevalenceEstimate(CanonicalModel):
    """
    One country-year-stratum figure from one source.

    `value` is in `metric` units; `prevalence_pct` is the convenience column the
    choropleth reads and is None when the metric is not a percentage. Bounds are the
    publisher's uncertainty interval and are carried through to the UI — a GBD point
    estimate without its interval is false precision.
    """

    source_id: str = Field(min_length=1)
    mesh_ui: str = Field(min_length=1)
    country_iso: str = Field(min_length=2, max_length=2)
    year: int = Field(ge=1900, le=2100)
    sex: str = Field(default="BOTH")
    age_group: str = Field(default="ALL_AGES")
    metric: str = Field(default="PERCENT")
    value: float
    prevalence_pct: float | None = Field(default=None, ge=0, le=100)
    lower_bound: float | None = None
    upper_bound: float | None = None

    @field_validator("country_iso")
    @classmethod
    def _iso(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("metric")
    @classmethod
    def _metric(cls, value: str) -> str:
        allowed = {"PERCENT", "RATE_PER_100K", "NUMBER"}
        if value not in allowed:
            raise ValueError(f"metric must be one of {sorted(allowed)}")
        return value
