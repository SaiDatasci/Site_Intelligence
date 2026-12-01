from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from site_intelligence.models import (
    CITY_NOT_SPECIFIED,
    DatePrecision,
    GeoPoint,
    GeoPrecision,
    GeoSource,
    IdentifierError,
    PartialDate,
    Provenance,
    Registry,
    SecondaryIdType,
    classify_secondary_id,
    is_valid_trial_uid,
    make_city_key,
    make_location_uid,
    make_provisional_site_id,
    make_trial_uid,
    parse_trial_uid,
)


# ── Trial UIDs ─────────────────────────────────────────────────────────────
class TestTrialUid:
    def test_round_trip_ctgov(self):
        uid = make_trial_uid(Registry.CTGOV, " nct05356741 ")
        assert uid == "CTGOV:NCT05356741"
        assert parse_trial_uid(uid) == (Registry.CTGOV, "NCT05356741")

    def test_round_trip_ctis(self):
        uid = make_trial_uid(Registry.CTIS, "2024-516010-38-00")
        assert parse_trial_uid(uid) == (Registry.CTIS, "2024-516010-38-00")

    @pytest.mark.parametrize(
        "bad",
        ["NCT05356741", "CTGOV:NCT123", "CTIS:2021-004731-91", "XYZ:NCT05356741", "CTGOV:nct05356741"],
    )
    def test_invalid(self, bad):
        assert not is_valid_trial_uid(bad)
        with pytest.raises(IdentifierError):
            parse_trial_uid(bad)

    def test_eudract_is_not_a_ctis_id(self):
        with pytest.raises(IdentifierError):
            make_trial_uid(Registry.CTIS, "2021-004731-91")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" nct05356741", (SecondaryIdType.NCT, "NCT05356741")),
        ("2024-516010-38-00", (SecondaryIdType.EU_CT, "2024-516010-38-00")),
        ("2021-004731-91", (SecondaryIdType.EUDRACT, "2021-004731-91")),
        ("VIR-5818-V101", (SecondaryIdType.OTHER, "VIR-5818-V101")),
    ],
)
def test_classify_secondary_id(raw, expected):
    assert classify_secondary_id(raw) == expected


# ── City keys, site IDs, location UIDs ─────────────────────────────────────
class TestKeys:
    def test_city_key_canonicalises(self):
        assert make_city_key("es", "  Madrid ") == "ES|madrid"
        assert make_city_key("DE", "MÜNCHEN") == "DE|münchen"

    def test_city_not_specified(self):
        assert make_city_key("CN", None) == f"CN|{CITY_NOT_SPECIFIED}"
        assert make_city_key("CN", "   ") == f"CN|{CITY_NOT_SPECIFIED}"

    def test_city_key_rejects_bad_country_and_separator(self):
        with pytest.raises(IdentifierError):
            make_city_key("ESP", "Madrid")
        with pytest.raises(IdentifierError):
            make_city_key("ES", "Mad|rid")

    def test_site_id_deterministic_and_city_sensitive(self):
        pamplona = make_provisional_site_id("Clinica Universidad De Navarra", "Pio XII", "ES|pamplona")
        again = make_provisional_site_id("clinica universidad de navarra", "PIO XII", "ES|pamplona")
        madrid = make_provisional_site_id("Clinica Universidad De Navarra", "Pio XII", "ES|madrid")
        assert pamplona == again
        assert pamplona != madrid
        assert pamplona.startswith("site_") and len(pamplona) == 21

    def test_site_id_requires_organisation(self):
        with pytest.raises(IdentifierError):
            make_provisional_site_id("  ", None, "ES|madrid")

    def test_location_uid(self):
        assert make_location_uid("CTIS:2024-516010-38-00", 3) == "CTIS:2024-516010-38-00#3"
        with pytest.raises(IdentifierError):
            make_location_uid("CTIS:2024-516010-38-00", -1)


# ── PartialDate ────────────────────────────────────────────────────────────
class TestPartialDate:
    def test_month_normalised_to_period_start(self):
        pd = PartialDate(value=date(2021, 3, 17), precision=DatePrecision.MONTH, raw="2021-03")
        assert pd.value == date(2021, 3, 1)
        assert pd.period_end == date(2021, 3, 31)
        assert pd.iso() == "2021-03"

    def test_year_normalised(self):
        pd = PartialDate(value="2020-06-30", precision="YEAR")
        assert pd.value == date(2020, 1, 1) and pd.period_end == date(2020, 12, 31)
        assert pd.iso() == "2020"

    def test_leap_february(self):
        assert PartialDate(value=date(2024, 2, 9), precision=DatePrecision.MONTH).period_end == date(2024, 2, 29)

    def test_day(self):
        pd = PartialDate(value=date(2022, 4, 25), precision=DatePrecision.DAY)
        assert pd.period_start == pd.period_end == date(2022, 4, 25)

    def test_malformed_is_validation_error(self):
        with pytest.raises(ValidationError):
            PartialDate(value="2021-13-40", precision="DAY")
        with pytest.raises(ValidationError):
            PartialDate(value="2021-03-01", precision="WEEK")

    def test_frozen(self):
        pd = PartialDate(value=date(2021, 3, 1), precision=DatePrecision.MONTH)
        with pytest.raises(ValidationError):
            pd.value = date(2022, 1, 1)


# ── GeoPoint ───────────────────────────────────────────────────────────────
def test_geopoint_bounds_and_geojson_order():
    point = GeoPoint(lat=29.76328, lon=-95.36327, precision=GeoPrecision.SITE, source=GeoSource.REGISTRY)
    assert point.geojson_coordinates() == (-95.36327, 29.76328)
    with pytest.raises(ValidationError):
        GeoPoint(lat=95, lon=0, precision=GeoPrecision.CITY, source=GeoSource.GAZETTEER)


# ── Provenance ─────────────────────────────────────────────────────────────
class TestProvenance:
    BASE = dict(
        registry=Registry.CTGOV,
        registry_id="NCT05356741",
        channel="ctgov_api_v2",
        source_url="https://clinicaltrials.gov/api/v2/studies/NCT05356741",
        adapter_version="0.1.0",
        raw_payload_hash="B" * 64,
    )

    def test_valid_and_utc_normalised(self):
        prov = Provenance(retrieved_at=datetime(2026, 10, 20, 12, tzinfo=UTC), **self.BASE)
        assert prov.trial_uid == "CTGOV:NCT05356741"
        assert prov.raw_payload_hash == "b" * 64

    def test_naive_timestamp_rejected(self):
        with pytest.raises(ValidationError):
            Provenance(retrieved_at=datetime(2026, 10, 20, 12), **self.BASE)

    def test_non_canonical_id_rejected(self):
        with pytest.raises(ValidationError):
            Provenance(
                retrieved_at=datetime(2026, 10, 20, tzinfo=UTC),
                **{**self.BASE, "registry_id": "nct05356741"},
            )

    def test_bad_hash_rejected(self):
        with pytest.raises(ValidationError):
            Provenance(
                retrieved_at=datetime(2026, 10, 20, tzinfo=UTC),
                **{**self.BASE, "raw_payload_hash": "xyz"},
            )
