from __future__ import annotations

import pytest
from pydantic import ValidationError

from site_intelligence.models import (
    CanonicalPhase,
    ConditionRef,
    CountryStatus,
    EndReason,
    GeoPoint,
    GeoPrecision,
    GeoSource,
    Lifecycle,
    LocationClass,
    MaskingReason,
    MeshMatchTier,
    MissingField,
    MissingReason,
    RecruitingNow,
    StatusFacets,
    TerminationCategory,
    TerminationInfo,
    TrialLocation,
)


# ── Status facets ──────────────────────────────────────────────────────────
class TestStatusFacets:
    @pytest.mark.parametrize(
        "facets",
        [
            dict(),  # all unknown (lossy source)
            dict(recruiting_now="NO"),  # e.g. "Not recruiting" with nothing else known
            dict(recruiting_now="YES", lifecycle="ONGOING", end_reason="NOT_APPLICABLE"),
            dict(recruiting_now="NO", lifecycle="ENDED", end_reason="COMPLETED"),
            dict(recruiting_now="NO", lifecycle="ENDED", end_reason="UNKNOWN"),
            dict(recruiting_now="NO", lifecycle="HALTED", end_reason="NOT_APPLICABLE"),
            dict(recruiting_now="NO", lifecycle="PLANNED"),
        ],
    )
    def test_valid_combinations(self, facets):
        StatusFacets(**facets)

    @pytest.mark.parametrize(
        "facets",
        [
            dict(recruiting_now="YES", lifecycle="ENDED", end_reason="COMPLETED"),
            dict(recruiting_now="YES", lifecycle="UNKNOWN"),
            dict(lifecycle="ONGOING", end_reason="COMPLETED"),
            dict(lifecycle="UNKNOWN", end_reason="TERMINATED_EARLY"),
            dict(lifecycle="ENDED", end_reason="NOT_APPLICABLE"),
        ],
    )
    def test_contradictions_rejected(self, facets):
        with pytest.raises(ValidationError):
            StatusFacets(**facets)


# ── Conditions ─────────────────────────────────────────────────────────────
class TestConditionRef:
    def test_descriptor_tier_requires_mesh_ui(self):
        with pytest.raises(ValidationError):
            ConditionRef(raw_text="Ovarian Neoplasms", match_tier=MeshMatchTier.EXACT_TERM)
        ref = ConditionRef(
            raw_text="Ovarian Neoplasms",
            match_tier=MeshMatchTier.EXACT_TERM,
            mesh_ui="D010051",
            mesh_label="Ovarian Neoplasms",
            mesh_tree_numbers=["C04.588.322.455", "C04.588.322.455"],
        )
        assert ref.mesh_tree_numbers == ["C04.588.322.455"]

    def test_branch_only(self):
        ConditionRef(raw_text="HER2 cancers", match_tier=MeshMatchTier.BRANCH_ONLY, mesh_tree_numbers=["C04"])
        with pytest.raises(ValidationError):
            ConditionRef(raw_text="x", match_tier=MeshMatchTier.BRANCH_ONLY)

    def test_non_disease_carries_no_mesh(self):
        ref = ConditionRef(raw_text="NA - healthy volunteers", match_tier=MeshMatchTier.NON_DISEASE)
        assert not ref.is_disease
        with pytest.raises(ValidationError):
            ConditionRef(raw_text="x", match_tier=MeshMatchTier.NON_DISEASE, mesh_tree_numbers=["C04"])

    def test_bad_identifiers(self):
        with pytest.raises(ValidationError):
            ConditionRef(raw_text="x", match_tier=MeshMatchTier.EXACT_TERM, mesh_ui="10036696")
        with pytest.raises(ValidationError):
            ConditionRef(raw_text="x", match_tier=MeshMatchTier.BRANCH_ONLY, mesh_tree_numbers=["Neoplasms"])


# ── Locations ──────────────────────────────────────────────────────────────
class TestTrialLocation:
    def test_masked_valid_and_routed_to_city(self, masked_location):
        assert masked_location.city_key == "DE|munich"
        assert not masked_location.is_site_candidate
        assert masked_location.location_uid("CTGOV:NCT00561392") == "CTGOV:NCT00561392#7"

    def test_masked_cannot_have_site_id_or_site_geo(self, masked_location):
        data = masked_location.model_dump()
        with pytest.raises(ValidationError):
            TrialLocation(**{**data, "site_id": "site_0123456789abcdef"})
        site_geo = GeoPoint(lat=48.1, lon=11.6, precision=GeoPrecision.SITE, source=GeoSource.REGISTRY)
        with pytest.raises(ValidationError):
            TrialLocation(**{**data, "geo": site_geo})

    def test_masked_needs_reason_and_city(self):
        with pytest.raises(ValidationError):
            TrialLocation(ordinal=0, location_class=LocationClass.MASKED, city_normalized="munich", country_iso="DE")
        with pytest.raises(ValidationError):
            TrialLocation(
                ordinal=0,
                location_class=LocationClass.MASKED,
                masking_reason=MaskingReason.EMPTY_NAME,
                country_iso="DE",
            )

    def test_named_requires_full_identity(self):
        with pytest.raises(ValidationError):
            TrialLocation(
                ordinal=0,
                location_class=LocationClass.NAMED,
                facility_normalized="uz leuven",
                city_normalized="leuven",
                country_iso="BE",
            )  # no site_id

    def test_country_only(self):
        loc = TrialLocation(
            ordinal=0,
            location_class=LocationClass.COUNTRY_ONLY,
            masking_reason=MaskingReason.NOT_PROVIDED_BY_REGISTRY,
            country_raw="China",
            country_iso="cn",
        )
        assert loc.country_iso == "CN"
        assert loc.city_key == "CN|__unspecified__"
        with pytest.raises(ValidationError):
            TrialLocation(**{**loc.model_dump(), "city_normalized": "beijing"})

    def test_unplaceable(self):
        loc = TrialLocation(
            ordinal=0, location_class=LocationClass.UNPLACEABLE, masking_reason=MaskingReason.EMPTY_NAME
        )
        assert loc.city_key is None
        with pytest.raises(ValidationError):
            TrialLocation(ordinal=0, location_class=LocationClass.UNPLACEABLE, country_iso="DE",
                          masking_reason=MaskingReason.EMPTY_NAME)


# ── TrialRecord (real CTIS profile) ────────────────────────────────────────
class TestTrialRecord:
    def test_identity_and_cross_registry_ids(self, ctis_trial):
        assert ctis_trial.trial_uid == "CTIS:2024-516010-38-00"
        assert ctis_trial.eu_ct_number == "2024-516010-38-00"
        assert ctis_trial.nct_id == "NCT05356741"
        assert ctis_trial.lead_sponsor.name == "Vir Biotechnology Inc."

    def test_same_organisation_two_cities_are_two_sites(self, ctis_trial):
        navarra = [loc for loc in ctis_trial.named_locations if "navarra" in loc.facility_normalized]
        assert len(navarra) == 2
        assert navarra[0].site_id != navarra[1].site_id
        assert {loc.city_key for loc in navarra} == {"ES|pamplona", "ES|madrid"}

    def test_area_keys_are_distinct_per_trial(self, ctis_trial):
        assert ctis_trial.area_keys == {"FR|villejuif", "ES|pamplona", "ES|madrid", "PT|porto"}

    def test_phases_sorted_deduplicated_defaulted(self, ctis_trial):
        data = ctis_trial.model_dump()
        rec = type(ctis_trial)(**{**data, "phases": ["PHASE2", "PHASE1", "PHASE2"]})
        assert rec.phases == [CanonicalPhase.PHASE1, CanonicalPhase.PHASE2]
        assert type(ctis_trial)(**{**data, "phases": []}).phases == [CanonicalPhase.UNKNOWN]
        with pytest.raises(ValidationError):
            type(ctis_trial)(**{**data, "phases": ["PHASE1", "NOT_APPLICABLE"]})

    def test_duplicate_ordinals_rejected(self, ctis_trial):
        data = ctis_trial.model_dump()
        data["locations"][1]["ordinal"] = 0
        with pytest.raises(ValidationError):
            type(ctis_trial)(**data)

    def test_duplicate_country_status_rejected(self, ctis_trial):
        data = ctis_trial.model_dump()
        data["country_statuses"].append(CountryStatus(country_iso="FR").model_dump())
        with pytest.raises(ValidationError):
            type(ctis_trial)(**data)

    def test_single_lead_sponsor(self, ctis_trial):
        data = ctis_trial.model_dump()
        data["sponsors"].append({**data["sponsors"][0], "name": "Other", "match_key": "other"})
        with pytest.raises(ValidationError):
            type(ctis_trial)(**data)

    def test_missing_fields_unique(self, ctis_trial):
        data = ctis_trial.model_dump()
        duplicate = MissingField(field="completion_date", reason=MissingReason.NOT_REPORTED)
        data["missing_fields"].append(duplicate.model_dump())
        with pytest.raises(ValidationError):
            type(ctis_trial)(**data)

    def test_termination_only_for_terminated_or_withdrawn(self, ctis_trial):
        data = ctis_trial.model_dump()
        term = TerminationInfo(reason_raw="Sponsor decision", category=TerminationCategory.BUSINESS_OR_FUNDING)
        with pytest.raises(ValidationError):
            type(ctis_trial)(**{**data, "termination": term.model_dump()})
        ended = StatusFacets(recruiting_now=RecruitingNow.NO, lifecycle=Lifecycle.ENDED,
                             end_reason=EndReason.TERMINATED_EARLY)
        rec = type(ctis_trial)(**{**data, "status": ended.model_dump(), "termination": term.model_dump()})
        assert rec.termination.category is TerminationCategory.BUSINESS_OR_FUNDING

    def test_json_round_trip(self, ctis_trial):
        restored = type(ctis_trial).model_validate_json(ctis_trial.model_dump_json())
        assert restored == ctis_trial

    def test_unknown_fields_rejected(self, ctis_trial):
        with pytest.raises(ValidationError):
            type(ctis_trial)(**{**ctis_trial.model_dump(), "meddra_code": "10036696"})
