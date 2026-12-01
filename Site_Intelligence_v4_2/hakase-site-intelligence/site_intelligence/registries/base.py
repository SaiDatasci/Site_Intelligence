"""
Adapter interface.

An adapter combines, for ONE registry of record:
  * acquisition   fetch raw JSON (API pages, single records, or saved files)
  * extraction    raw JSON → SourceRecord (raw text only, no interpretation)
  * vocabulary    the registry's status / phase / enrollment / sponsor-class codes

Interpretation (mapping, classification, MeSH) happens once, in the shared
normaliser, driven by the adapter's vocabulary.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ..models.enums import (
    CanonicalPhase,
    EndReason,
    EnrollmentType,
    Lifecycle,
    RecruitingNow,
    Registry,
    SponsorClass,
)
from ..models.source_record import SourceRecord
from ..storage.repository import RawPayload

StatusTriple = tuple[RecruitingNow, Lifecycle, EndReason]


@dataclass(frozen=True)
class AdapterCapabilities:
    """What a registry publishes. Scoring treats anything not published as UNKNOWN, never as zero."""

    publishes_site_names: bool
    publishes_location_status: bool
    publishes_country_status: bool
    publishes_enrollment_type: bool
    publishes_secondary_ids: bool
    publishes_coordinates: bool
    coordinate_precision: str          # "SITE" | "CITY" | "NONE"
    supports_incremental_fetch: bool
    has_documented_api: bool
    languages: tuple[str, ...] = ("en",)
    publishes_primary_completion: bool = True  # CTIS has no primary-completion concept


@dataclass(frozen=True)
class RegistryVocabulary:
    """Registry codes → canonical values. Keys are compared upper-cased and stripped."""

    status: Mapping[str, StatusTriple]
    phase: Mapping[str, CanonicalPhase | tuple[CanonicalPhase, ...]]  # CTIS codes integrated phases
    enrollment_type: Mapping[str, EnrollmentType]
    sponsor_class: Mapping[str, SponsorClass]
    observational_study_types: frozenset[str] = field(default_factory=frozenset)

    @staticmethod
    def key(raw: str | None) -> str:
        return (raw or "").strip().upper()


class RegistryAdapter(ABC):
    registry: Registry
    channel: str
    adapter_version: str
    capabilities: AdapterCapabilities
    vocabulary: RegistryVocabulary

    @abstractmethod
    def fetch_one(self, registry_id: str) -> RawPayload: ...

    @abstractmethod
    def fetch_updates(self, since: date | None, **query: Any) -> Iterator[RawPayload]:
        """Records changed since ``since`` (inclusive); everything matching ``query`` if None."""

    @abstractmethod
    def extract(self, payload: Mapping[str, Any], raw: RawPayload) -> SourceRecord:
        """Pure: raw JSON → SourceRecord. No network, no interpretation."""

    @abstractmethod
    def last_updated(self, payload: Mapping[str, Any]) -> str | None:
        """Registry's last-update date for a record (ISO), used to advance the watermark."""
