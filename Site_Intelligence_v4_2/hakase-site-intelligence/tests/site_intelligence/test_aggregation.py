"""Step 6 — aggregation over canonical trials (synthetic unit cases + the real CT.gov/CTIS fixtures)."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from test_ctgov import CTGOV_DIR, FakeTransport  # noqa: E402
from test_ctis import CTIS_DIR, FakeCtisTransport  # noqa: E402

from site_intelligence.acquisition import CtgovClient
from site_intelligence.acquisition.ctis_client import CtisClient
from site_intelligence.aggregation import AggregationRequest, Aggregator, build_canonical_trials
from site_intelligence.aggregation.cli import main as report_cli
from site_intelligence.aggregation.rollups import build_site_rollups
from site_intelligence.ingestion import IngestionPipeline
from site_intelligence.ingestion.cli import main as ingest_cli
from site_intelligence.models import TimeBasis, TimeWindow, TimeWindowMode
from site_intelligence.normalization.geography import normalize_city
from site_intelligence.normalization.terminology import MeshIndex, MeshMatcher, iter_descriptors
from site_intelligence.registries.ctgov import CtgovAdapter
from site_intelligence.registries.ctis import CtisAdapter
from site_intelligence.storage import SqliteTrialRepository
from site_intelligence.storage.repository import ConditionRow, CountryStatusRow, SiteLinkRow, TrialFactRow

ANCHOR = date(2026, 10, 23)
WINDOW = TimeWindow(anchor_date=ANCHOR)


def fact(uid, canonical=None, *, registry="CTGOV", recruiting="NO", lifecycle="ENDED", end="COMPLETED",
         term=None, phases=("PHASE2",), start="2023-01-01", updated="2026-01-01", sponsor="acme"):
    return TrialFactRow(
        trial_uid=uid, canonical_trial_id=canonical or uid, registry=registry, recruiting_now=recruiting,
        lifecycle=lifecycle, end_reason=end, phases=tuple(phases), termination_category=term,
        start_date=start, start_precision="DAY" if start else None, primary_completion_date=None,
        primary_completion_precision=None, completion_date=None, completion_precision=None,
        lead_sponsor_key=sponsor, lead_sponsor_name=sponsor.title(), lead_sponsor_class="INDUSTRY",
        registry_last_updated=updated)


def link(site, uid, *, country="ES", city="ES|madrid", recruiting=None):
    return SiteLinkRow(site_id=site, display_name=site, city_key=city, country_iso=country, trial_uid=uid,
                       location_recruiting=recruiting)


# ── canonical trial facts ──────────────────────────────────────────────────
class TestCanonicalFacts:
    def test_merge_rules(self):
        rows = [
            fact("CTGOV:NCT1", "CTGOV:NCT1", recruiting="NO", lifecycle="ONGOING", end="NOT_APPLICABLE",
                 phases=("PHASE1",), start="2022-04-13", updated="2025-01-01"),
            fact("CTIS:2024-500000-00-00", "CTGOV:NCT1", registry="CTIS", recruiting="YES", lifecycle="ONGOING",
                 end="NOT_APPLICABLE", phases=("PHASE1", "PHASE2"), start="2022-04-25", updated="2026-07-16"),
        ]
        conds = [ConditionRow("CTGOV:NCT1", "D009369", "TOKEN_MATCH", ("C04",)),
                 ConditionRow("CTIS:2024-500000-00-00", "D010051", "EXACT_TERM", ("C04.588.322.455",))]
        trials, uid_map = build_canonical_trials(rows, conds)
        trial = trials["CTGOV:NCT1"]
        assert len(trials) == 1 and set(uid_map.values()) == {"CTGOV:NCT1"}
        assert trial.recruiting_now == "YES"            # freshest registration (CTIS, 2026) wins
        assert trial.start.iso() == "2022-04-13"         # earliest start
        assert trial.phases == ("PHASE1", "PHASE2")      # union
        assert trial.registries == {"CTGOV", "CTIS"}
        assert trial.mesh_uis == {"D009369", "D010051"}

    def test_structural_indication_match(self):
        trials, _ = build_canonical_trials(
            [fact("T1")], [ConditionRow("T1", "D010051", "EXACT_TERM", ("C04.588.322.455", "C13.351.500"))])
        t = trials["T1"]
        assert t.matches(("C04",))                       # narrower than the query → match
        assert t.matches(("C04.588.322.455",))           # equal
        assert not t.matches(("C04.588.322.455.100",))   # broader than the query → no match
        assert not t.matches(("C04.5",))                 # partial segment is not a tree prefix
        assert t.matches((), {"D010051"})

    def test_window_bases_and_non_disease(self):
        rows = [fact("old", start="2015-03-01"), fact("new", start="2025-03-01"),
                fact("hv", start="2024-01-01")]
        trials, _ = build_canonical_trials(rows, [ConditionRow("hv", None, "NON_DISEASE", ())])
        assert trials["old"].weight(WINDOW) == 0 and trials["new"].weight(WINDOW) == 1
        assert trials["old"].weight(TimeWindow(anchor_date=ANCHOR, mode=TimeWindowMode.NONE)) == 1
        decay = TimeWindow(anchor_date=ANCHOR, mode=TimeWindowMode.DECAY, half_life_years=2, length_years=None)
        assert 0 < trials["old"].weight(decay) < trials["new"].weight(decay) < 1
        assert trials["hv"].non_disease
        overlap = TimeWindow(anchor_date=ANCHOR, basis=TimeBasis.ACTIVE_OVERLAP)
        assert trials["new"].weight(overlap) == 1


# ── site rollups: attribution and evidence order ───────────────────────────
class TestSiteRollups:
    def test_completion_record_attribution(self):
        rows = [fact("done"), fact("slow", end="TERMINATED_EARLY", term="RECRUITMENT"),
                fact("biz", end="TERMINATED_EARLY", term="BUSINESS_OR_FUNDING"),
                fact("unstated", end="TERMINATED_EARLY", term=None),
                fact("safety", end="TERMINATED_EARLY", term="SAFETY"),
                fact("wd", end="WITHDRAWN"), fact("old", start="2012-01-01")]
        trials, uid_map = build_canonical_trials(rows, [])
        site = build_site_rollups([link("S", r.trial_uid) for r in rows], [], trials, uid_map, WINDOW)["S"]
        # v4: only RECRUITMENT terminations are attributable. "Unstated" is no longer
        # charged to the site (826 -> 331 charged terminations across CT.gov 2021+).
        assert (site.completed, site.attributable_terminations) == (1, 1)          # done; slow only
        assert (site.non_attributable_terminations, site.withdrawn) == (3, 1)      # biz + safety + unstated; wd
        assert site.volume == 6 and site.trials_all_time == 7                      # "old" is outside the window
        assert site.ended_attributable == 2          # 1 completed + 1 recruitment termination

    def test_evidence_order_location_then_country_then_trial(self):
        rows = [fact("A", recruiting="NO", lifecycle="ONGOING", end="NOT_APPLICABLE"),
                fact("B", recruiting="YES", lifecycle="ONGOING", end="NOT_APPLICABLE"),
                fact("C", recruiting="YES", lifecycle="ONGOING", end="NOT_APPLICABLE")]
        trials, uid_map = build_canonical_trials(rows, [])
        countries = [CountryStatusRow("B", "ES", "NO", "TERMINATED_EARLY", "BUSINESS_OR_FUNDING")]
        links = [link("S", "A", recruiting="YES"),     # location says YES → wins over trial NO
                 link("S", "B"),                        # no location status → country (NO, ended) wins
                 link("S", "C")]                        # nothing more specific → trial (YES)
        site = build_site_rollups(links, countries, trials, uid_map, WINDOW)["S"]
        evidence = {e.canonical_id: e for e in site.evidence}
        assert evidence["A"].recruiting_now == "YES"
        assert (evidence["B"].recruiting_now, evidence["B"].outcome) == ("NO", "TERMINATED_EARLY")
        assert site.non_attributable_terminations == 1  # B ended in Spain for business reasons
        assert evidence["C"].recruiting_now == "YES"
        assert site.recruiting_now == 2

    def test_two_registrations_count_once(self):
        rows = [fact("CTGOV:NCT1", "CTGOV:NCT1"), fact("CTIS:2024-500000-00-00", "CTGOV:NCT1", registry="CTIS")]
        trials, uid_map = build_canonical_trials(rows, [])
        links = [link("S", "CTGOV:NCT1"), link("S", "CTIS:2024-500000-00-00")]
        site = build_site_rollups(links, [], trials, uid_map, WINDOW)["S"]
        assert (site.volume, site.trials_all_time, site.completed) == (1, 1, 1)
        assert site.registries == {"CTGOV", "CTIS"}


def test_city_names_fold_accents():
    assert normalize_city("Pozuelo de Alarcón") == normalize_city("Pozuelo De Alarcon") == "pozuelo de alarcon"
    assert normalize_city("München") == "munchen"


# ── on the real fixtures ───────────────────────────────────────────────────
@pytest.fixture(scope="module")
def loaded(tmp_path_factory) -> SqliteTrialRepository:
    repo = SqliteTrialRepository(tmp_path_factory.mktemp("agg") / "si.sqlite3")
    matcher = MeshMatcher(MeshIndex.build(iter_descriptors(CTGOV_DIR.parent / "desc_sample.xml"),
                                          mesh_version="2026"))
    ctgov = CtgovAdapter(CtgovClient(FakeTransport()))
    IngestionPipeline(repo, ctgov, matcher=matcher).run(ctgov.from_files(CTGOV_DIR))
    ctis = CtisAdapter(CtisClient(FakeCtisTransport()))
    IngestionPipeline(repo, ctis, matcher=matcher).run(ctis.from_files(CTIS_DIR))
    return repo


class TestRealFixtures:
    def test_scope_and_canonical_counting(self, loaded):
        result = Aggregator(loaded).build(AggregationRequest(countries=("ES",), window=WINDOW))
        assert (result.registrations, len(result.trials)) == (5, 3)
        navarra = next(s for s in result.sites.values() if s.city_key == "ES|pamplona")
        assert navarra.volume == 2 and navarra.registries == {"CTGOV", "CTIS"}

    def test_one_city_key_across_registries(self, loaded):
        result = Aggregator(loaded).build(AggregationRequest(countries=("ES",), window=WINDOW))
        pozuelo = [k for k in result.cities if k.startswith("ES|pozuelo")]
        assert pozuelo == ["ES|pozuelo de alarcon"]

    def test_country_termination_not_held_against_dutch_site(self, loaded):
        result = Aggregator(loaded).build(AggregationRequest(countries=("NL",), window=WINDOW))
        groningen = next(s for s in result.sites.values() if "Groningen" in s.name)
        assert (groningen.non_attributable_terminations, groningen.attributable_terminations) == (1, 0)

    def test_indication_competition(self, loaded):
        result = Aggregator(loaded).build(AggregationRequest(countries=("ES",), window=WINDOW,
                                                             tree_prefixes=("C04",)))
        madrid = result.cities["ES|madrid"]
        assert (madrid.volume, madrid.aligned_volume, madrid.competing_now) == (3, 2, 2)
        assert {"glaxosmithkline", "novartis", "vir biotechnology"} == set(madrid.sponsors)

    def test_ctis_branch_counts_but_never_for_narrower_queries(self, loaded):
        # Novartis is coded only at branch level in CTIS (C20); C20 matches, a narrower C20 tree does not
        result = Aggregator(loaded).build(AggregationRequest(countries=("NL",), window=WINDOW,
                                                             tree_prefixes=("C20",)))
        assert any(s.aligned_volume for s in result.sites.values())
        narrower = Aggregator(loaded).build(AggregationRequest(countries=("NL",), window=WINDOW,
                                                               tree_prefixes=("C20.111",)))
        novartis = [t for t in narrower.trials.values() if "CTIS:2023-510525-15-00" in t.registrations]
        assert novartis and not novartis[0].matches(("C20.111",))

    def test_past_anchor_flags_snapshot(self, loaded):
        past = TimeWindow(anchor_date=date(2023, 6, 1))
        result = Aggregator(loaded).build(AggregationRequest(countries=("ES",), window=past))
        assert not result.snapshot_is_current
        gsk = next(t for t in result.trials.values() if "CTIS:2024-513860-25-00" in t.registrations)
        assert gsk.weight(past) == 0  # started after the anchor → excluded from history


def test_reprocess_prunes_orphan_sites(tmp_path):
    db = str(tmp_path / "p.sqlite3")
    assert ingest_cli(["--db", db, "files", "--dir", str(CTGOV_DIR), "--no-mesh"]) == 0
    repo = SqliteTrialRepository(db)
    with __import__("sqlite3").connect(db) as conn:
        conn.execute("INSERT INTO site (site_id, display_name, city_normalized, country_iso, city_key, created_at, "
                     "updated_at) VALUES ('site_00000000000000ff', 'Gone', 'x', 'ES', 'ES|x', 'n', 'n')")
    before = repo.stats()["counts"]["site"]
    assert ingest_cli(["--db", db, "reprocess", "--no-mesh"]) == 0
    assert repo.stats()["counts"]["site"] == before - 1


# ── CLIs ───────────────────────────────────────────────────────────────────
class TestReportCli:
    @pytest.fixture
    def db(self, tmp_path) -> str:
        path = str(tmp_path / "r.sqlite3")
        ingest_cli(["--db", path, "files", "--dir", str(CTGOV_DIR), "--no-mesh"])
        ingest_cli(["--db", path, "--registry", "ctis", "files", "--dir", str(CTIS_DIR), "--no-mesh"])
        return path

    def test_reports(self, db, capsys):
        capsys.readouterr()
        assert report_cli(["--db", db, "summary", "--anchor", "2026-10-23"]) == 0
        assert "8 registrations → 6 canonical trials" in capsys.readouterr().out
        assert report_cli(["--db", db, "cities", "--country", "ES", "--tree", "C04", "--anchor", "2026-10-23"]) == 0
        out = capsys.readouterr().out
        assert "ES|madrid" in out and "tree C04" in out
        assert report_cli(["--db", db, "sites", "--country", "es", "--limit", "3", "--sort", "volume"]) == 0
        assert "CTGOV,CTIS" in capsys.readouterr().out

    def test_mesh_without_index_is_clean_error(self, db, capsys, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)  # no data/terminology here
        assert report_cli(["--db", db, "sites", "--mesh", "D000544"]) == 2
        assert "--tree" in capsys.readouterr().err

    def test_issues_default_to_latest_run(self, db, capsys):
        capsys.readouterr()
        assert ingest_cli(["--db", db, "issues"]) == 0
        assert "latest run" in capsys.readouterr().out
        assert ingest_cli(["--db", db, "issues", "--all"]) == 0
        assert "all runs" in capsys.readouterr().out


def test_report_cli_on_missing_db_schema(tmp_path, capsys):
    assert report_cli(["--db", str(Path(tmp_path) / "none.sqlite3"), "summary"]) == 2
