"""Tests for the staged prevalence layer: readers, repository round-trip, query and route.

The behaviours pinned here are the ones that make an epidemiology figure safe to put in
front of a feasibility lead: a descriptor with no crosswalk entry must say so rather than
read as zero prevalence, a country with no estimate must be absent rather than zero, the
licence and the match tier must travel with the number, and two sources must be reported
side by side rather than averaged.
"""
from __future__ import annotations

import dataclasses
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from site_intelligence.api import create_app
from site_intelligence.config import ApiSettings, load_settings
from site_intelligence.epidemiology.loader import (
    load_cause_map, load_estimates, load_source, read_eurostat, read_ihme_gbd, read_who_ghe,
)
from site_intelligence.epidemiology.models import CauseMapping, PrevalenceEstimate, PrevalenceSource
from site_intelligence.epidemiology.query import prevalence_for
from site_intelligence.storage import SqliteTrialRepository

AD = "D000544"            # Alzheimer Disease — mapped in the fixture
UNMAPPED = "D060825"      # Cognitive Dysfunction — deliberately has no cause mapping
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)

WHO = PrevalenceSource(source_id="WHO_GHE_T", source_name="WHO Global Health Estimates",
                       release_vintage="2021", licence="CC BY-4.0",
                       source_url="https://www.who.int/data/gho", retrieved_at=NOW)
IHME = PrevalenceSource(source_id="IHME_GBD_T", source_name="IHME GBD",
                        release_vintage="2021", licence="IHME free-of-charge non-commercial",
                        source_url="https://ghdx.healthdata.org", retrieved_at=NOW)


def estimate(source_id: str, iso: str, year: int, pct: float, **kw) -> PrevalenceEstimate:
    return PrevalenceEstimate(source_id=source_id, mesh_ui=kw.pop("mesh_ui", AD), country_iso=iso,
                              year=year, metric="PERCENT", value=pct, prevalence_pct=pct, **kw)


@pytest.fixture()
def repo(tmp_path) -> SqliteTrialRepository:
    """Two sources, one mapped descriptor, two vintages, one requested country missing."""
    repo = SqliteTrialRepository(tmp_path / "epi.sqlite3")
    for source in (WHO, IHME):
        load_source(repo, source)
    load_cause_map(repo, [
        CauseMapping(mesh_ui=AD, source_id="WHO_GHE_T", cause_code="GHE_0940",
                     match_tier="BROADER", decided_by="test"),
        CauseMapping(mesh_ui=AD, source_id="IHME_GBD_T", cause_code="543",
                     match_tier="BROADER", decided_by="test"),
    ])
    load_estimates(repo, [
        estimate("WHO_GHE_T", "ES", 2019, 1.10, lower_bound=0.9, upper_bound=1.3),
        estimate("WHO_GHE_T", "ES", 2021, 1.18, lower_bound=1.0, upper_bound=1.4),
        estimate("WHO_GHE_T", "US", 2021, 1.34, lower_bound=1.1, upper_bound=1.6),
        estimate("IHME_GBD_T", "ES", 2021, 1.27, lower_bound=1.05, upper_bound=1.52),
    ])
    return repo


def block(repo, source_id: str, *countries: str, **kw):
    answer = prevalence_for(repo, AD, countries or ("ES",), **kw)
    return next(b for b in answer.blocks if b.source.source_id == source_id)


# ---------------------------------------------------------------- query semantics

def test_unmapped_descriptor_returns_a_note_and_never_a_zero(repo) -> None:
    answer = prevalence_for(repo, UNMAPPED, ("ES",))
    assert answer.blocks == []
    assert answer.is_empty
    assert any("not zero" in note for note in answer.notes), answer.notes


def test_country_without_an_estimate_is_absent_not_zero(repo) -> None:
    answer = prevalence_for(repo, AD, ("ES", "DE"))
    who = next(b for b in answer.blocks if b.source.source_id == "WHO_GHE_T")
    assert [e.country_iso for e in who.estimates] == ["ES"]
    assert any("DE" in note for note in answer.notes), answer.notes


def test_latest_vintage_wins_when_no_year_is_requested(repo) -> None:
    assert [(e.year, e.value) for e in block(repo, "WHO_GHE_T").estimates] == [(2021, 1.18)]


def test_an_explicit_year_selects_that_vintage(repo) -> None:
    assert [(e.year, e.value) for e in block(repo, "WHO_GHE_T", "ES", year=2019).estimates] \
        == [(2019, 1.10)]


def test_sources_are_reported_side_by_side_never_averaged(repo) -> None:
    """WHO 1.18 and IHME 1.27 for the same country-year disagree; the gap is the signal."""
    answer = prevalence_for(repo, AD, ("ES",))
    assert {b.source.source_id: b.estimates[0].value for b in answer.blocks} \
        == {"WHO_GHE_T": 1.18, "IHME_GBD_T": 1.27}


def test_licence_and_match_tier_travel_with_every_block(repo) -> None:
    answer = prevalence_for(repo, AD, ("ES",))
    assert all(b.source.licence and b.mapping.match_tier == "BROADER" for b in answer.blocks)
    assert all(any(f"broader than {AD}" in n for n in answer.notes) for _ in answer.blocks)


def test_uncertainty_bounds_are_preserved(repo) -> None:
    held = block(repo, "WHO_GHE_T").estimates[0]
    assert (held.lower_bound, held.upper_bound) == (1.0, 1.4)


def test_reloading_a_vintage_updates_in_place(repo) -> None:
    """Re-running a load must not duplicate the country-year row."""
    load_estimates(repo, [estimate("WHO_GHE_T", "ES", 2021, 1.22)])
    assert [e.value for e in block(repo, "WHO_GHE_T").estimates] == [1.22]


# ---------------------------------------------------------------- readers

ALPHA2 = {"ESP": "ES", "USA": "US"}


def test_who_reader_converts_rate_to_percent_and_skips_unmapped_rows(tmp_path) -> None:
    path = tmp_path / "ghe.csv"
    path.write_text(
        "COUNTRY,GHE_CAUSE_CODE,YEAR,SEX,AGEGROUP,VAL,LOWER,UPPER\n"
        "ESP,GHE_0940,2021,BTSX,ALL,1180.0,1000.0,1400.0\n"
        "ESP,GHE_9999,2021,BTSX,ALL,99.0,,\n"            # cause not in the crosswalk
        "XXX,GHE_0940,2021,BTSX,ALL,99.0,,\n",           # country not in the alpha-2 table
        encoding="utf-8")
    rows = list(read_who_ghe(path, source_id="WHO_GHE_T",
                             mesh_ui_by_cause={"GHE_0940": AD}, alpha2_by_alpha3=ALPHA2))
    assert [(r.country_iso, r.year, r.metric) for r in rows] == [("ES", 2021, "RATE_PER_100K")]
    assert rows[0].value == 1180.0 and rows[0].prevalence_pct == pytest.approx(1.18)


def test_ihme_reader_keeps_the_native_metric(tmp_path) -> None:
    """GBD publishes rate per 100k; labelling that a percent would be a 1000x error."""
    path = tmp_path / "gbd.csv"
    path.write_text(
        "location_code,cause_id,year,sex_name,age_name,metric_name,val,lower,upper\n"
        "ESP,543,2021,Both,All ages,Rate,1270.5,1050.0,1520.0\n"
        "USA,543,2021,Both,All ages,Number,6700000,,\n",
        encoding="utf-8")
    rows = list(read_ihme_gbd(path, source_id="IHME_GBD_T",
                              mesh_ui_by_cause={"543": AD}, alpha2_by_alpha3=ALPHA2))
    rate, count = rows
    assert (rate.metric, rate.value, rate.prevalence_pct) == ("RATE_PER_100K", 1270.5, pytest.approx(1.2705))
    assert (count.metric, count.prevalence_pct) == ("NUMBER", None)  # a headcount is not a percent


def test_eurostat_reader_treats_a_blank_as_missing_but_keeps_a_genuine_zero(tmp_path) -> None:
    path = tmp_path / "eurostat.csv"
    path.write_text(
        "geo,icd10,TIME_PERIOD,OBS_VALUE\n"
        "ES,F01-F03,2021,1.18\n"
        "DE,F01-F03,2021,:\n"          # Eurostat's missing marker
        "FR,F01-F03,2021,0.0\n",       # a real zero must survive
        encoding="utf-8")
    rows = {r.country_iso: r.value for r in read_eurostat(
        path, source_id="EUROSTAT_T", mesh_ui_by_cause={"F01-F03": AD})}
    assert rows == {"ES": 1.18, "FR": 0.0}


# ---------------------------------------------------------------- route

@pytest.fixture()
def client(repo) -> TestClient:
    settings = dataclasses.replace(load_settings(),
                                   api=ApiSettings(allow_anonymous=True, cors_origins=()))
    return TestClient(create_app(settings, repo))


def test_route_returns_a_block_per_source_each_with_its_licence(client: TestClient) -> None:
    response = client.get(f"/v1/epidemiology/{AD}", params={"countries": ["ES", "US"]})
    assert response.status_code == 200
    body = response.json()
    assert {b["source"]["sourceId"] for b in body["blocks"]} == {"WHO_GHE_T", "IHME_GBD_T"}
    assert all(b["source"]["licence"] for b in body["blocks"])
    assert all(c["prevalencePct"] is not None for b in body["blocks"] for c in b["countries"])


def test_route_surfaces_the_unmapped_note_as_a_200_not_an_error(client: TestClient) -> None:
    """An unmapped indication is an expected answer; a 404 would invite a retry loop."""
    response = client.get(f"/v1/epidemiology/{UNMAPPED}")
    assert response.status_code == 200
    body = response.json()
    assert body["blocks"] == [] and any("not zero" in n for n in body["notes"])


@pytest.mark.parametrize("path", [f"/v1/epidemiology/NOTAUI",
                                  f"/v1/epidemiology/{AD}?countries=ESP"])
def test_route_rejects_malformed_identifiers(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 422
