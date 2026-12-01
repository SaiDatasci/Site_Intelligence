from __future__ import annotations

import ast
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from site_intelligence.delivery import (
    ApiGeoPoint,
    ApiTimeWindow,
    AreaResult,
    AreaSummary,
    CriterionValue,
    GeoJsonPoint,
    MapFeatureProperties,
    RecommendRequest,
    SiteResult,
    SmaaSummary,
    registry_url,
    secondary_id_url,
    to_trial_detail,
    to_trial_ref,
)
from site_intelligence.models import (
    ConfidenceLevel,
    CriterionDirection,
    CriterionId,
    GeoPoint,
    GeoPrecision,
    GeoSource,
    HardConstraintStatus,
    IdentifierError,
    Registry,
    SecondaryIdType,
    TimeWindowMode,
    ValueStatus,
)

PACKAGE_ROOT = Path(__file__).resolve().parents[2] / "site_intelligence"


# ── Boundary rule ──────────────────────────────────────────────────────────
def test_package_never_imports_legacy_api():
    offenders = []
    for path in PACKAGE_ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level and node.level > 0:
                    depth = len(path.relative_to(PACKAGE_ROOT).parts) - 1
                    if node.level > depth + 1:
                        offenders.append(f"{path}: relative import escapes package")
                    continue
                names = [node.module or ""]
            else:
                continue
            offenders += [f"{path}: {n}" for n in names if n == "api" or n.startswith(("api.", "modules", "temp"))]
    assert not offenders, offenders


def test_models_do_not_depend_on_delivery():
    for path in (PACKAGE_ROOT / "models").rglob("*.py"):
        assert "delivery" not in path.read_text(encoding="utf-8"), f"{path} imports delivery"


# ── Links ──────────────────────────────────────────────────────────────────
class TestLinks:
    def test_registry_urls(self):
        assert registry_url(Registry.CTGOV, "nct05356741") == "https://clinicaltrials.gov/study/NCT05356741"
        assert (
            registry_url(Registry.CTIS, "2024-516010-38-00")
            == "https://euclinicaltrials.eu/ctis-public/view/2024-516010-38-00"
        )

    def test_invalid_id_raises(self):
        with pytest.raises(IdentifierError):
            registry_url(Registry.CTGOV, "2024-516010-38-00")

    def test_secondary_urls(self):
        assert secondary_id_url(SecondaryIdType.NCT, "NCT05356741").endswith("/study/NCT05356741")
        assert "clinicaltrialsregister.eu" in secondary_id_url(SecondaryIdType.EUDRACT, "2021-004731-91")
        assert secondary_id_url(SecondaryIdType.SPONSOR_PROTOCOL, "VIR-5818-V101") is None
        assert secondary_id_url(SecondaryIdType.NCT, "not-an-nct") is None


# ── Serializers ────────────────────────────────────────────────────────────
class TestSerializers:
    def test_trial_ref(self, ctis_trial):
        ref = to_trial_ref(ctis_trial)
        assert ref.url == "https://euclinicaltrials.eu/ctis-public/view/2024-516010-38-00"
        assert ref.nct_id == "NCT05356741"
        types = {link.id_type for link in ref.linked_registrations}
        assert types == {"NCT", "EUDRACT"}
        dumped = ref.model_dump(mode="json", by_alias=True)
        assert dumped["trialUid"] == "CTIS:2024-516010-38-00"
        assert dumped["startDate"] == {"value": "2022-04-25", "precision": "DAY"}
        assert dumped["linkedRegistrations"][0]["url"].startswith("https://")

    def test_trial_detail(self, ctis_trial):
        detail = to_trial_detail(ctis_trial)
        assert detail.location_summary.named == 4
        assert detail.location_summary.masked == 0
        assert [cs.country_iso for cs in detail.country_statuses] == ["FR", "PT", "ES"]
        assert detail.country_statuses[0].recruitment_start.value == "2022-11-07"
        assert detail.missing_fields[0].reason.value == "NOT_NOTIFIED"


# ── Requests ───────────────────────────────────────────────────────────────
class TestRecommendRequest:
    def test_camel_case_input_and_normalisation(self):
        req = RecommendRequest.model_validate(
            {
                "conditionText": "Alzheimer's disease",
                "meshUis": ["D000544", "D000544"],
                "countries": ["de", "DE", "fr"],
                "phases": ["PHASE2", "PHASE2"],
                "shortlistSize": 10,
            }
        )
        assert req.countries == ["DE", "FR"]
        assert req.mesh_uis == ["D000544"]
        assert req.phases == ["PHASE2"]

    def test_shortlist_size_is_required(self):
        with pytest.raises(ValidationError):
            RecommendRequest.model_validate({"conditionText": "x"})

    def test_unknown_fields_rejected(self):
        with pytest.raises(ValidationError):
            RecommendRequest.model_validate({"conditionText": "x", "shortlistSize": 5, "dropoutRate": 0.1})

    def test_bad_country(self):
        with pytest.raises(ValidationError):
            RecommendRequest(condition_text="x", shortlist_size=5, countries=["Germany"])

    def test_cyclic_weight_constraints_rejected(self):
        with pytest.raises(ValidationError):
            RecommendRequest(
                condition_text="x",
                shortlist_size=5,
                weight_constraints=[
                    {"moreImportant": "C1_ALIGNMENT", "lessImportant": "C2_VOLUME"},
                    {"moreImportant": "C2_VOLUME", "lessImportant": "C3_COMPLETION"},
                    {"moreImportant": "C3_COMPLETION", "lessImportant": "C1_ALIGNMENT"},
                ],
            )

    def test_time_window_mirror(self):
        api_window = ApiTimeWindow(mode=TimeWindowMode.DECAY, half_life_years=3, length_years=None)
        domain = api_window.to_domain()
        assert domain.mode is TimeWindowMode.DECAY
        assert domain.anchor_date == datetime.now(UTC).date()
        with pytest.raises(ValidationError):
            ApiTimeWindow(mode=TimeWindowMode.DECAY)  # half-life missing
        anchored = ApiTimeWindow(anchor_date=date(2024, 1, 1))
        assert ApiTimeWindow.from_domain(anchored.to_domain()) == anchored


# ── Scoring outputs ────────────────────────────────────────────────────────
def criterion(cid=CriterionId.C1_ALIGNMENT, **kw):
    base = dict(criterion_id=cid, direction=CriterionDirection.HIGHER_IS_BETTER, value=0.8,
                status=ValueStatus.OBSERVED)
    return CriterionValue(**{**base, **kw})


def smaa(**kw):
    base = dict(top_k=10, top_k_acceptability=0.72, expected_rank=4.3, rank_acceptability=[0.2, 0.3, 0.1])
    return SmaaSummary(**{**base, **kw})


class TestScoringContracts:
    def test_missing_value_rules(self):
        criterion(value=None, status=ValueStatus.MISSING)
        with pytest.raises(ValidationError):
            criterion(value=None, status=ValueStatus.OBSERVED)
        with pytest.raises(ValidationError):
            criterion(value=0.4, status=ValueStatus.MISSING)
        with pytest.raises(ValidationError):
            criterion(interval_low=0.6, interval_high=0.4)

    def test_smaa_probabilities(self):
        smaa(central_weights={CriterionId.C1_ALIGNMENT: 0.6, CriterionId.C2_VOLUME: 0.4})
        with pytest.raises(ValidationError):
            smaa(rank_acceptability=[0.7, 0.6])
        with pytest.raises(ValidationError):
            smaa(central_weights={CriterionId.C1_ALIGNMENT: 0.6})

    def test_site_result_invariants_and_json_shape(self):
        site = SiteResult(
            site_id="site_0123456789abcdef",
            name="UZ Leuven",
            city="Leuven",
            country_iso="be",
            hard_constraint_status=HardConstraintStatus.PASS,
            criteria=[criterion(), criterion(CriterionId.C4_CITY_COMPETITION,
                                             direction=CriterionDirection.LOWER_IS_BETTER, value=0.3)],
            smaa=smaa(),
            confidence=ConfidenceLevel.MEDIUM,
            evidence_total=0,
        )
        dumped = site.model_dump(mode="json", by_alias=True)
        assert dumped["countryIso"] == "BE"
        assert dumped["smaa"]["topKAcceptability"] == 0.72
        with pytest.raises(ValidationError):
            SiteResult(**{**site.model_dump(), "criteria": [criterion(), criterion()]})
        with pytest.raises(ValidationError):
            SiteResult(**{**site.model_dump(), "unverified_constraints": ["imaging"]})

    def test_area_centroid_cannot_be_site_precision(self):
        summary = AreaSummary(distinct_trials=14, recruiting_trials=6, competing_trials=3,
                              competing_related_trials=5, named_site_count=4, masked_location_count=9)
        site_geo = ApiGeoPoint(lat=48.1, lon=11.6, precision=GeoPrecision.SITE, source="REGISTRY")
        with pytest.raises(ValidationError):
            AreaResult(city_key="DE|munich", city_name="Munich", country_iso="DE",
                       centroid=site_geo, summary=summary, evidence_total=0)


# ── GeoJSON ────────────────────────────────────────────────────────────────
class TestGeoJson:
    def test_point_uses_lon_lat_order(self):
        geo = GeoPoint(lat=29.76328, lon=-95.36327, precision=GeoPrecision.SITE, source=GeoSource.REGISTRY)
        point = GeoJsonPoint.from_domain(geo)
        assert point.model_dump(mode="json", by_alias=True) == {
            "type": "Point",
            "coordinates": [-95.36327, 29.76328],
        }

    def test_feature_property_rules(self):
        with pytest.raises(ValidationError):
            MapFeatureProperties(kind="area", ref_id="DE|munich", name="Munich", country_iso="DE",
                                 precision=GeoPrecision.SITE)
        with pytest.raises(ValidationError):
            MapFeatureProperties(kind="site", ref_id="site_0123456789abcdef", name="X", country_iso="DE",
                                 precision=GeoPrecision.SITE)  # missing topKAcceptability
