"""
Shared fixtures for the site_intelligence test suite.

The CTIS fixture mirrors the public record of EU CT 2024-516010-38-00
(Vir Biotechnology, Phase I first-in-human, HER2-expressing cancers) as
compiled during design review: transition trial with EudraCT and NCT
cross-registrations, three Member States, and the same organisation
listed in two different cities.
"""
from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

# Make the backend root importable regardless of how pytest is invoked.
BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from site_intelligence.models import (  # noqa: E402
    CanonicalPhase,
    ClassSource,
    ConditionRef,
    CountryStatus,
    DatePrecision,
    EndReason,
    Enrollment,
    EnrollmentType,
    GeoPoint,
    GeoPrecision,
    GeoSource,
    Lifecycle,
    LocationClass,
    MaskingReason,
    MeshMatchTier,
    MissingField,
    MissingReason,
    PartialDate,
    Provenance,
    RecruitingNow,
    Registry,
    SecondaryId,
    SecondaryIdType,
    Sponsor,
    SponsorClass,
    StatusFacets,
    TrialLocation,
    TrialRecord,
    make_city_key,
    make_provisional_site_id,
)

HASH = "a" * 64
RETRIEVED = datetime(2026, 10, 20, 9, 30, tzinfo=UTC)


def recruiting() -> StatusFacets:
    return StatusFacets(
        raw="Ongoing, recruiting",
        recruiting_now=RecruitingNow.YES,
        lifecycle=Lifecycle.ONGOING,
        end_reason=EndReason.NOT_APPLICABLE,
    )


def named_location(ordinal: int, org: str, address: str, city: str, iso: str, **extra) -> TrialLocation:
    city_key = make_city_key(iso, city)
    return TrialLocation(
        ordinal=ordinal,
        location_class=LocationClass.NAMED,
        facility_raw=org,
        facility_normalized=org.casefold(),
        address_line=address,
        city_raw=city,
        city_normalized=city.casefold(),
        country_iso=iso,
        site_id=make_provisional_site_id(org, address, city_key),
        **extra,
    )


@pytest.fixture
def ctis_provenance() -> Provenance:
    return Provenance(
        registry=Registry.CTIS,
        registry_id="2024-516010-38-00",
        channel="ctis_public_api",
        source_url="https://euclinicaltrials.eu/ctis-public-api/retrieve/2024-516010-38-00",
        retrieved_at=RETRIEVED,
        adapter_version="0.1.0",
        raw_payload_hash=HASH,
    )


@pytest.fixture
def ctis_trial(ctis_provenance: Provenance) -> TrialRecord:
    return TrialRecord(
        provenance=ctis_provenance,
        normalizer_version="0.1.0",
        title=(
            "A Phase 1 First-in-Human Study of the Safety and Effects of VIR-5818 Alone or with "
            "Pembrolizumab in Participants with Advanced or Metastatic HER2-Expressing Cancers"
        ),
        sponsors=[
            Sponsor(
                name="Vir Biotechnology Inc.",
                match_key="vir biotechnology",
                sponsor_class=SponsorClass.INDUSTRY,
                class_source=ClassSource.REGISTRY,
                raw_class="Commercial",
                is_lead=True,
            )
        ],
        status=recruiting(),
        phases=[CanonicalPhase.PHASE1],
        is_transition_trial=True,
        start_date=PartialDate(value=date(2022, 4, 25), precision=DatePrecision.DAY, raw="25 Apr 2022"),
        enrollment=Enrollment(count=645, enrollment_type=EnrollmentType.PLANNED),
        conditions=[
            ConditionRef(
                raw_text="Participants with Locally Advanced or Metastatic HER2-Expressing Cancers",
                match_tier=MeshMatchTier.BRANCH_ONLY,
                mesh_tree_numbers=["C04"],
            )
        ],
        therapeutic_area_branches=["C04"],
        secondary_ids=[
            SecondaryId(id_type=SecondaryIdType.EUDRACT, value="2021-004731-91"),
            SecondaryId(id_type=SecondaryIdType.NCT, value="NCT05356741"),
        ],
        locations=[
            named_location(0, "Institut Gustave Roussy", "114 Rue Edouard Vaillant", "Villejuif", "FR"),
            named_location(1, "Clinica Universidad De Navarra", "Pio XII Etorbidea 36", "Pamplona", "ES"),
            named_location(2, "Clinica Universidad De Navarra", "Calle Marquesado De Santa Marta 1", "Madrid", "ES"),
            named_location(
                3,
                "Instituto Portugues De Oncologia Do Porto Francisco Gentil E.P.E.",
                "Rua Dr. Antonio Bernardino De Almeida",
                "Porto",
                "PT",
                geo=GeoPoint(lat=41.1496, lon=-8.6110, precision=GeoPrecision.CITY, source=GeoSource.GAZETTEER),
            ),
        ],
        country_statuses=[
            CountryStatus(country_iso="FR", status=recruiting(), planned_participants=50, site_count=3,
                          trial_start=PartialDate(value=date(2022, 7, 25), precision=DatePrecision.DAY),
                          recruitment_start=PartialDate(value=date(2022, 11, 7), precision=DatePrecision.DAY)),
            CountryStatus(country_iso="PT", status=recruiting(), planned_participants=40, site_count=1),
            CountryStatus(country_iso="ES", status=recruiting(), planned_participants=150, site_count=7),
        ],
        missing_fields=[
            MissingField(field="completion_date", reason=MissingReason.NOT_NOTIFIED),
        ],
    )


@pytest.fixture
def masked_location() -> TrialLocation:
    return TrialLocation(
        ordinal=7,
        location_class=LocationClass.MASKED,
        masking_reason=MaskingReason.SPONSOR_PLACEHOLDER,
        facility_raw="Novartis Investigative Site",
        city_raw="Munich",
        city_normalized="munich",
        country_iso="DE",
    )


@pytest.fixture()
def repo_with_conditions(tmp_path):
    """
    Two trials, three condition rows: trial 1 is tagged with BOTH a parent and its child.

    That overlap is the point — a group count must union trial ids rather than sum per
    descriptor, or a trial coded at two levels of the same branch is counted twice.
    """
    from site_intelligence.storage.sqlite_repository import SqliteTrialRepository

    repo = SqliteTrialRepository(tmp_path / "counts.sqlite3")
    with repo._connection() as conn:                                      # noqa: SLF001
        columns = ("trial_uid", "registry", "registry_id", "recruiting_now", "lifecycle",
                   "end_reason", "phases", "enrollment_type", "therapeutic_area_branches",
                   "channel", "source_url", "retrieved_at", "adapter_version",
                   "normalizer_version", "raw_payload_hash", "content_hash", "record_json",
                   "first_seen_at", "updated_at")
        for uid in ("CTGOV:NCT00000001", "CTGOV:NCT00000002"):
            conn.execute(
                f"INSERT INTO trial ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' * len(columns))})",
                (uid, "CTGOV", uid.split(":")[1], "UNKNOWN", "UNKNOWN", "UNKNOWN", "[]",
                 "UNKNOWN", "[]", "API", "https://example.org", "2026-01-01T00:00:00Z",
                 "1", "1", "h", "h", "{}", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"))
        rows = [("CTGOV:NCT00000001", 0, "D_PARENT"), ("CTGOV:NCT00000001", 1, "D_CHILD_A"),
                ("CTGOV:NCT00000002", 0, "D_CHILD_A")]
        for uid, ordinal, ui in rows:
            conn.execute(
                "INSERT INTO trial_condition (trial_uid, ordinal, raw_text, match_tier, "
                "mesh_ui, mesh_label, tree_numbers) VALUES (?, ?, ?, 'EXACT', ?, ?, '[]')",
                (uid, ordinal, ui, ui, ui))
    return repo
