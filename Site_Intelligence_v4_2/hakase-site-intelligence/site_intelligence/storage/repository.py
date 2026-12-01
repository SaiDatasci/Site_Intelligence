"""
Storage interface.

Everything above the storage layer (ingestion, aggregation, API) depends on
``TrialRepository`` only, so the SQLite backend can later be replaced by
Postgres without touching callers.
"""
from __future__ import annotations

import hashlib
import json
import zlib
from abc import ABC, abstractmethod
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from ..models.enums import Registry, SecondaryIdType
from ..models.trial_record import TrialRecord


# ── Value types ────────────────────────────────────────────────────────────
class UpsertOutcome(StrEnum):
    NEW = "NEW"
    UPDATED = "UPDATED"
    UNCHANGED = "UNCHANGED"  # same content; only retrieved_at refreshed


class RunStatus(StrEnum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class RecruitingSource(StrEnum):
    """Where an area row's recruiting status came from (most specific first)."""

    LOCATION = "LOCATION"
    COUNTRY = "COUNTRY"   # CTIS per-Member-State status
    TRIAL = "TRIAL"


@dataclass(frozen=True, slots=True)
class RawPayload:
    """
    A registry payload exactly as fetched. ``payload_hash`` is computed over
    canonical JSON (sorted keys, no whitespace), so re-fetching identical
    content is detected regardless of key order.
    """

    registry: Registry
    registry_id: str
    canonical_json: bytes
    payload_hash: str
    fetched_at: datetime
    source_url: str
    channel: str
    adapter_version: str

    @classmethod
    def from_json(
        cls,
        payload: Any,
        *,
        registry: Registry,
        registry_id: str,
        source_url: str,
        channel: str,
        adapter_version: str,
        fetched_at: datetime | None = None,
    ) -> RawPayload:
        data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return cls(
            registry=registry,
            registry_id=registry_id,
            canonical_json=data,
            payload_hash=hashlib.sha256(data).hexdigest(),
            fetched_at=fetched_at or datetime.now(UTC),
            source_url=source_url,
            channel=channel,
            adapter_version=adapter_version,
        )

    def compressed(self) -> bytes:
        return zlib.compress(self.canonical_json, level=6)

    @staticmethod
    def decompress(blob: bytes) -> Any:
        return json.loads(zlib.decompress(blob))


@dataclass
class BatchResult:
    new: int = 0
    updated: int = 0
    unchanged: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)  # (trial_uid, error)
    outcomes: dict[str, UpsertOutcome] = field(default_factory=dict)  # per trial_uid

    def add(self, outcome: UpsertOutcome, trial_uid: str | None = None) -> None:
        if trial_uid is not None:
            self.outcomes[trial_uid] = outcome
        if outcome is UpsertOutcome.NEW:
            self.new += 1
        elif outcome is UpsertOutcome.UPDATED:
            self.updated += 1
        else:
            self.unchanged += 1

    @property
    def total(self) -> int:
        return self.new + self.updated + self.unchanged + len(self.failed)


@dataclass(frozen=True, slots=True)
class AreaTrialRow:
    """One trial in one city — the unit every city metric counts."""

    city_key: str
    trial_uid: str
    country_iso: str
    named_location_count: int
    masked_location_count: int
    country_only_location_count: int
    recruiting_now: str
    recruiting_source: str
    lifecycle: str
    phases: tuple[str, ...]
    start_date: str | None
    start_precision: str | None
    lead_sponsor_key: str | None
    lead_sponsor_name: str | None
    lead_sponsor_class: str | None


@dataclass(frozen=True, slots=True)
class TrialFactRow:
    trial_uid: str
    canonical_trial_id: str | None
    registry: str
    recruiting_now: str
    lifecycle: str
    end_reason: str
    phases: tuple[str, ...]
    termination_category: str | None
    start_date: str | None
    start_precision: str | None
    primary_completion_date: str | None
    primary_completion_precision: str | None
    completion_date: str | None
    completion_precision: str | None
    lead_sponsor_key: str | None
    lead_sponsor_name: str | None
    lead_sponsor_class: str | None
    registry_last_updated: str | None
    therapeutic_area_branches: tuple[str, ...] = ()   # CTIS therapeutic areas as MeSH tree prefixes


@dataclass(frozen=True, slots=True)
class ConditionRow:
    trial_uid: str
    mesh_ui: str | None
    match_tier: str
    tree_numbers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SiteLinkRow:
    site_id: str                      # CANONICAL site (after site entity resolution)
    display_name: str
    city_key: str
    country_iso: str
    trial_uid: str
    location_recruiting: str | None   # the location's own status, if the registry gives one
    variant_site_id: str = ""         # the site record the location was registered under


@dataclass(frozen=True, slots=True)
class SiteRow:
    site_id: str
    city_key: str
    country_iso: str
    name_key: str
    display_name: str
    links: int
    canonical_site_id: str | None = None
    resolution: str | None = None


@dataclass(frozen=True, slots=True)
class SiteDecisionRow:
    city_key: str
    key_a: str
    key_b: str
    decision: str
    name_a: str | None
    name_b: str | None


@dataclass(frozen=True, slots=True)
class SiteCandidateRow:
    city_key: str
    site_a: str
    site_b: str
    key_a: str
    key_b: str
    shared: str
    reason: str


@dataclass(frozen=True, slots=True)
class CountryStatusRow:
    trial_uid: str
    country_iso: str
    recruiting_now: str
    end_reason: str
    termination_category: str | None


@dataclass
class AggregationInputs:
    """Everything aggregation needs for one geographic scope, loaded in one pass."""

    trials: list[TrialFactRow] = field(default_factory=list)
    conditions: list[ConditionRow] = field(default_factory=list)
    site_links: list[SiteLinkRow] = field(default_factory=list)
    country_statuses: list[CountryStatusRow] = field(default_factory=list)
    areas: list[AreaTrialRow] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class IngestionRun:
    run_id: str
    registry: str
    scope: str
    status: str
    started_at: str
    finished_at: str | None
    watermark_before: str | None
    watermark_after: str | None
    records_fetched: int
    records_new: int
    records_updated: int
    records_unchanged: int
    records_failed: int
    error_summary: str | None


@dataclass
class LinkageResult:
    trials: int = 0
    groups: int = 0                    # canonical trials
    multi_registry_groups: int = 0     # trials registered in more than one registry
    changed: int = 0                   # canonical IDs updated by this pass
    conflicts: list[str] = field(default_factory=list)  # links refused (would merge two trials of one registry)


@dataclass(frozen=True, slots=True)
class QualityIssue:
    registry: Registry
    issue_type: str
    registry_id: str | None = None
    trial_uid: str | None = None
    field: str | None = None
    detail: str | None = None


# ── Interface ──────────────────────────────────────────────────────────────
class TrialRepository(ABC):
    # raw layer
    @abstractmethod
    def store_raw(self, raw: RawPayload) -> bool:
        """Store a payload; returns False if this exact content was already stored."""

    @abstractmethod
    def iter_latest_raw(self, registry: Registry) -> Iterator[RawPayload]:
        """Most recent stored payload of every trial of a registry (re-normalise without re-fetching)."""

    @abstractmethod
    def load_raw(self, registry: Registry, registry_id: str) -> Any | None:
        """Most recently fetched payload for a trial (decoded JSON), or None."""

    # canonical layer
    @abstractmethod
    def upsert_trial(self, trial: TrialRecord) -> UpsertOutcome: ...

    @abstractmethod
    def upsert_trials(self, trials: list[TrialRecord]) -> BatchResult:
        """One transaction; a failing trial is rolled back alone and reported."""

    @abstractmethod
    def get_trial(self, trial_uid: str) -> TrialRecord | None: ...

    @abstractmethod
    def get_trials(self, trial_uids: Sequence[str]) -> dict[str, TrialRecord]:
        """Batch fetch (canonical IDs attached); missing UIDs are simply absent from the result."""

    @abstractmethod
    def canonical_trial_count(self) -> int: ...

    @abstractmethod
    def data_version(self) -> str:
        """Changes whenever stored data or review decisions change — the API's cache key."""

    @abstractmethod
    def site_coordinates(self, site_ids: Sequence[str]) -> dict[str, tuple[float, float]]:
        """Canonical site → mean (lat, lon) of its geocoded locations (registry coordinates are city centroids)."""

    @abstractmethod
    def city_coordinates(self, city_keys: Sequence[str]) -> dict[str, tuple[float, float]]: ...

    @abstractmethod
    def condition_trial_counts(self, mesh_uis: Sequence[str]) -> dict[str, int]:
        """Stored trials coded with each MeSH UI."""

    @abstractmethod
    def condition_trial_counts_for_groups(self, groups: dict[str, list[str]]) -> dict[str, int]:
        """Distinct canonical trials per group of MeSH UIs, de-duplicated within the group."""

    @abstractmethod
    def tagged_descriptor_uis(self) -> list[str]:
        """Descriptors that tag at least one stored trial."""

    @abstractmethod
    def trial_uids_for_identifier(self, id_type: SecondaryIdType, value: str) -> list[str]:
        """Trials registered under, or cross-referencing, this identifier."""

    # area layer
    @abstractmethod
    def area_trials(self, *, country_iso: str | None = None, city_key: str | None = None) -> list[AreaTrialRow]: ...

    @abstractmethod
    def aggregation_inputs(self, countries: Sequence[str] | None = None) -> AggregationInputs:
        """Trials touching these ISO countries (all if None) with their conditions, site links,
        per-country statuses and area rows."""

    # operations
    @abstractmethod
    def start_run(self, registry: Registry, scope: str = "") -> IngestionRun:
        """Begin a run; ``scope`` ('' = whole registry) isolates its watermark from other scopes."""

    @abstractmethod
    def finish_run(
        self,
        run_id: str,
        *,
        status: RunStatus,
        watermark_after: str | None = None,
        fetched: int = 0,
        batch: BatchResult | None = None,
        error_summary: str | None = None,
    ) -> IngestionRun: ...

    @abstractmethod
    def last_watermark(self, registry: Registry, scope: str = "") -> str | None:
        """Watermark of the most recent SUCCEEDED run for this scope (failed runs never advance it)."""

    @abstractmethod
    def record_issue(self, issue: QualityIssue, run_id: str | None = None) -> None: ...

    @abstractmethod
    def record_issues(self, issues: list[QualityIssue], run_id: str | None = None) -> None:
        """Bulk insert in one transaction."""

    @abstractmethod
    def known_issue_details(self, issue_type: str) -> set[str]:
        """Details already logged for an issue type (to avoid re-logging persistent findings)."""

    @abstractmethod
    def assign_canonical_ids(self) -> LinkageResult:
        """Group registrations of the same trial (NCT / EU CT / EudraCT links) under one canonical ID."""

    @abstractmethod
    def canonical_group(self, trial_uid: str) -> list[str]: ...

    @abstractmethod
    def site_rows(self, site_ids: Sequence[str] | None = None) -> list[SiteRow]: ...

    @abstractmethod
    def site_group(self, canonical_site_id: str) -> list[SiteRow]:
        """Every site record resolved to this canonical site (including itself)."""

    @abstractmethod
    def trials_at_sites(self, site_ids: Sequence[str]) -> list[str]:
        """Canonical trial IDs with a location at any of these site records, newest start first."""

    @abstractmethod
    def site_decisions(self) -> dict[tuple[str, str, str], str]:
        """(city_key, key_a, key_b) with key_a < key_b → APPROVE | REJECT (keys as stored)."""

    @abstractmethod
    def site_decision_rows(self) -> list[SiteDecisionRow]:
        """Every decision with the raw site names it was made on (for re-keying under new rules)."""

    @abstractmethod
    def save_site_resolution(
        self, canonical: dict[str, str], resolution: dict[str, str], candidates: list[SiteCandidateRow]
    ) -> None: ...

    @abstractmethod
    def record_site_decision(self, city_key: str, key_a: str, key_b: str, decision: str,
                             note: str | None = None, name_a: str | None = None,
                             name_b: str | None = None) -> None: ...

    @abstractmethod
    def site_candidates(self, *, city_key: str | None = None, country_iso: str | None = None
                        ) -> list[SiteCandidateRow]: ...

    @abstractmethod
    def prune_orphan_sites(self) -> int:
        """Delete site rows no location references any more (e.g. after a normaliser change)."""

    @abstractmethod
    def stats(self) -> dict[str, Any]: ...
