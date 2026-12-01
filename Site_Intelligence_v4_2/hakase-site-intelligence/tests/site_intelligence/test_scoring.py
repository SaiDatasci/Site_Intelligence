"""Step 8 — SMAA scoring: engine properties, criteria, empirical-Bayes completion, ranking service, contracts."""
from __future__ import annotations

import json

import numpy as np
import pytest
from test_ctgov import CTGOV_DIR, FakeTransport  # noqa: E402
from test_ctis import CTIS_DIR, FakeCtisTransport  # noqa: E402

from site_intelligence.acquisition import CtgovClient
from site_intelligence.acquisition.ctis_client import CtisClient
from site_intelligence.aggregation.rollups import CityRollup, SiteRollup, TrialEvidence
from site_intelligence.cli import main as dispatch
from site_intelligence.delivery import SiteResult
from site_intelligence.ingestion import IngestionPipeline
from site_intelligence.models import ConfidenceLevel, CriterionId, TimeWindow
from site_intelligence.normalization.terminology import MeshIndex, MeshMatcher, iter_descriptors
from site_intelligence.registries.ctgov import CtgovAdapter
from site_intelligence.registries.ctis import CtisAdapter
from site_intelligence.scoring import (
    RankRequest,
    SmaaError,
    build_criteria,
    fit_beta_prior,
    percentile,
    rank_sites,
    run_smaa,
    sample_weights,
)
from site_intelligence.scoring.contracts import to_site_results
from site_intelligence.storage import SqliteTrialRepository

ANCHOR_WINDOW = TimeWindow(anchor_date=__import__("datetime").date(2026, 10, 26))


# ── engine ─────────────────────────────────────────────────────────────────
class TestSmaaEngine:
    def test_dominant_alternative_always_first(self):
        r = run_smaa(np.array([[0.9, 0.9], [0.5, 0.5], [0.1, 0.1]]), top_k=1, draws=3000)
        assert r.first_rank.tolist() == [1.0, 0.0, 0.0]
        assert r.expected_rank.tolist() == [1.0, 2.0, 3.0]

    def test_symmetric_trade_off_and_central_weights(self):
        r = run_smaa(np.array([[1.0, 0.0], [0.0, 1.0]]), top_k=1, draws=20000)
        assert abs(r.first_rank[0] - 0.5) < 4 * r.precision
        # E[w0 | w0 > w1] for uniform weights on the 2-simplex is 0.75
        assert np.allclose(r.central_weights[0], [0.75, 0.25], atol=0.01)

    def test_preference_constraint_shifts_acceptability(self):
        r = run_smaa(np.array([[1.0, 0.0], [0.0, 1.0]]), top_k=1, draws=5000, constraints=[(0, 1)])
        assert r.first_rank[0] == 1.0 and 0.4 < r.acceptance_rate < 0.6

    def test_reproducible_and_precision(self):
        x = np.random.default_rng(3).random((40, 4))
        a, b = run_smaa(x, draws=2000, seed=9), run_smaa(x, draws=2000, seed=9)
        assert np.array_equal(a.top_k_acceptability, b.top_k_acceptability)
        assert a.precision == pytest.approx(0.5 / np.sqrt(2000))
        assert np.allclose(a.rank_acceptability.sum(axis=0), 1.0)  # every rank is held by someone each draw

    def test_uncertainty_is_unbiased(self):
        sampler = {0: lambda rng, d: np.column_stack([np.full(d, 0.5), rng.random(d)])}
        r = run_smaa(np.array([[0.5], [0.5]]), samplers=sampler, top_k=1, draws=20000)
        assert abs(r.first_rank[0] - 0.5) < 4 * r.precision

    def test_order_uses_top_k_then_expected_rank(self):
        r = run_smaa(np.array([[0.2, 0.2], [0.9, 0.8], [0.8, 0.9]]), top_k=2, draws=2000)
        assert set(r.order()[:2].tolist()) == {1, 2} and r.order()[2] == 0

    @pytest.mark.parametrize(("values", "kwargs"), [
        (np.empty((0, 2)), {}),
        (np.array([[np.nan, 1.0]]), {}),
        (np.array([[1.0, 0.0]]), {"constraints": [(0, 0)]}),
        (np.array([[1.0, 0.0]]), {"constraints": [(0, 5)]}),
    ])
    def test_invalid_inputs(self, values, kwargs):
        with pytest.raises(SmaaError):
            run_smaa(values, draws=100, **kwargs)

    def test_feasible_constraints_sample_the_right_share(self):
        weights, rate = sample_weights(np.random.default_rng(0), 2000, 3, constraints=[(0, 1), (1, 2)])
        assert np.all(weights[:, 0] >= weights[:, 1]) and np.all(weights[:, 1] >= weights[:, 2])
        assert rate == pytest.approx(1 / 6, abs=0.02)  # one of the 3! orderings

    def test_contradictory_constraints_are_detected(self):
        """w0 ≥ w1 and w1 ≥ w0 leave only a zero-volume line: a clear error, not an endless loop."""
        with pytest.raises(SmaaError, match="contradictory"):
            sample_weights(np.random.default_rng(0), 50, 3, constraints=[(0, 1), (1, 0)])


# ── criteria ───────────────────────────────────────────────────────────────
def test_percentile_mid_rank_ties():
    assert percentile(np.array([1.0, 2.0, 2.0, 3.0])).tolist() == [0.125, 0.5, 0.5, 0.875]


class TestBetaPrior:
    def test_no_data_is_uniform(self):
        prior = fit_beta_prior(np.zeros(5), np.zeros(5))
        assert (prior.alpha, prior.beta, prior.source) == (1.0, 1.0, "uniform (no data)")

    def test_thin_data_gives_weak_prior_on_pooled_rate(self):
        prior = fit_beta_prior(np.array([3.0, 1.0]), np.array([1.0, 0.0]))
        assert prior.source == "weak (too few sites to fit)" and prior.alpha + prior.beta == pytest.approx(2.0)
        assert prior.mean == pytest.approx(0.8)

    def test_homogeneous_sites_give_a_strong_prior(self):
        """Every site at the same true rate: no between-site spread, so the pool rate is trusted strongly."""
        rng = np.random.default_rng(4)
        n = rng.integers(5, 30, size=500)
        s = rng.binomial(n, 0.7).astype(float)
        prior = fit_beta_prior(s, n - s)
        # zero spread, or only noise-level spread: either way the prior reaches its maximum strength
        # v4: estimator is the Beta-Binomial marginal likelihood; homogeneous data still
        # saturates the strength ceiling, and the clamp is now surfaced explicitly.
        assert prior.clamped and prior.alpha + prior.beta == pytest.approx(200)
        assert prior.mean == pytest.approx(0.7, abs=0.02)

    def test_completion_table_matches_the_posterior(self):
        from site_intelligence.scoring.criteria import completion_table
        sites = [site("site_" + "1" * 16, aligned=1, volume=1, done=40, term=5),
                 site("site_" + "2" * 16, aligned=1, volume=1, done=1, term=0)]
        m = build_criteria(sites, {}, with_indication=True)
        table = completion_table(m, seed=1)
        assert table.rates.shape == (128, 2)
        mean = m.completion_alpha / (m.completion_alpha + m.completion_beta)
        assert np.allclose(table.rates.mean(axis=0), mean, atol=0.02)
        lo, hi = table.interval(0)
        assert lo < mean[0] < hi
        assert (table.interval(1)[1] - table.interval(1)[0]) > (hi - lo)  # 1 of 1 is far less certain than 40 of 45

    def test_method_of_moments_recovers_the_true_prior(self):
        """Sites' true rates ~ Beta(8, 2) (mean 0.8, strength 10); outcomes drawn binomially, as in reality."""
        rng = np.random.default_rng(2)
        rates = rng.beta(8, 2, size=2000)
        n = rng.integers(5, 30, size=2000)
        s = rng.binomial(n, rates).astype(float)
        prior = fit_beta_prior(s, n - s)
        assert prior.source.startswith("marginal likelihood") and not prior.clamped
        assert prior.mean == pytest.approx(0.8, abs=0.01)
        assert prior.alpha + prior.beta == pytest.approx(10, rel=0.2)


def site(sid, *, aligned=0.0, volume=0.0, done=0.0, term=0.0, recruiting=0, aligned_recruiting=0, city="ES|x"):
    s = SiteRollup(site_id=sid, name=sid, city_key=city, country_iso="ES", volume=volume, aligned_volume=aligned,
                   completed=done, attributable_terminations=term, recruiting_now=recruiting,
                   aligned_recruiting_now=aligned_recruiting)
    s.evidence = [TrialEvidence(f"{sid}-{i}", 1.0, True, "NO", "COMPLETED", None) for i in range(int(aligned))]
    return s


class TestCriteria:
    def test_columns_directions_and_own_trials_excluded_from_competition(self):
        sites = [site("site_" + "1" * 16, aligned=10, volume=12, done=8, term=1, recruiting=6, aligned_recruiting=4),
                 site("site_" + "2" * 16, aligned=2, volume=3, recruiting=0)]
        cities = {"ES|x": CityRollup(city_key="ES|x", country_iso="ES", competing_now=5, recruiting_now=8)}
        m = build_criteria(sites, cities, with_indication=True)
        assert m.criteria[0] is CriterionId.C1_ALIGNMENT
        competition = m.raw[:, m.column(CriterionId.C4_CITY_COMPETITION)]
        assert competition.tolist() == [1.0, 5.0]  # site 1 is not competing with its own 4 trials
        load = m.normalised[:, m.column(CriterionId.C5_SITE_LOAD)]
        assert load[1] > load[0]  # lower load scores higher
        assert m.completion_n.tolist() == [9.0, 0.0]

    def test_no_indication_drops_alignment(self):
        m = build_criteria([site("site_" + "1" * 16, volume=1)], {}, with_indication=False)
        assert CriterionId.C1_ALIGNMENT not in m.criteria and len(m.criteria) == 4


# ── ranking service on the real fixtures ───────────────────────────────────
@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    repo = SqliteTrialRepository(tmp_path_factory.mktemp("rank") / "si.sqlite3")
    matcher = MeshMatcher(MeshIndex.build(iter_descriptors(CTGOV_DIR.parent / "desc_sample.xml"), mesh_version="2026"))
    ctgov = CtgovAdapter(CtgovClient(FakeTransport()))
    IngestionPipeline(repo, ctgov, matcher=matcher).run(ctgov.from_files(CTGOV_DIR))
    ctis = CtisAdapter(CtisClient(FakeCtisTransport()))
    IngestionPipeline(repo, ctis, matcher=matcher).run(ctis.from_files(CTIS_DIR))
    return repo


class TestRanker:
    def test_rank_spain_oncology(self, repo):
        result = rank_sites(repo, RankRequest(countries=("ES",), window=ANCHOR_WINDOW, tree_prefixes=("C04",),
                                              shortlist_size=3, draws=3000))
        assert result.pool_size == len(result.sites) > 3
        acceptabilities = [s.top_k_acceptability for s in result.sites]
        assert acceptabilities == sorted(acceptabilities, reverse=True)
        assert sum(acceptabilities) == pytest.approx(3.0)  # K slots filled in every draw
        assert all(s.site.country_iso == "ES" for s in result.sites)
        assert all(s.aligned_trials >= 1 for s in result.sites)  # hard constraint: indication experience
        assert "uniform (no data)" in result.notes[0]  # no ended oncology trials in the fixture

    def test_preferences_and_reproducibility(self, repo):
        base = RankRequest(countries=("ES",), window=ANCHOR_WINDOW, tree_prefixes=("C04",), shortlist_size=3,
                           draws=2000)
        a, b = rank_sites(repo, base), rank_sites(repo, base)
        assert [s.site.site_id for s in a.sites] == [s.site.site_id for s in b.sites]
        pref = rank_sites(repo, RankRequest(**{**base.__dict__,
                                               "preferences": ((CriterionId.C5_SITE_LOAD, CriterionId.C1_ALIGNMENT),)}))
        assert any("load ≥ alignment" in n for n in pref.notes)

    def test_empty_pool(self, repo):
        result = rank_sites(repo, RankRequest(countries=("JP",), window=ANCHOR_WINDOW, tree_prefixes=("C04",)))
        assert result.sites == [] and result.smaa is None and "no site" in result.notes[0]

    def test_contract_output_validates(self, repo):
        result = rank_sites(repo, RankRequest(countries=("ES",), window=ANCHOR_WINDOW, tree_prefixes=("C04",),
                                              shortlist_size=3, draws=1000))
        results = to_site_results(result, 5)
        assert len(results) == 5 and all(isinstance(r, SiteResult) for r in results)
        first = results[0].model_dump(mode="json", by_alias=True)
        assert first["smaa"]["topK"] == 3 and len(first["smaa"]["rankAcceptability"]) == 3
        completion = next(c for c in first["criteria"] if c["criterionId"] == "C3_COMPLETION")
        assert completion["status"] == "ESTIMATED" and completion["intervalLow"] < completion["intervalHigh"]
        if first["smaa"]["centralWeights"]:
            assert sum(first["smaa"]["centralWeights"].values()) == pytest.approx(1.0)

    def test_confidence_levels(self):
        from site_intelligence.scoring.ranker import _confidence
        assert _confidence(6, 4) is ConfidenceLevel.HIGH
        assert _confidence(2, 0) is ConfidenceLevel.MEDIUM
        assert _confidence(1, 0) is ConfidenceLevel.LOW


class TestRankCli:
    def test_rank_command_and_json(self, repo, tmp_path, capsys):
        out = tmp_path / "r.json"
        assert dispatch(["rank", "--db", str(repo.path), "--tree", "C04", "--country", "ES", "--shortlist", "3",
                         "--draws", "1000", "--anchor", "2026-10-26", "--json", str(out)]) == 0
        printed = capsys.readouterr().out
        assert "P(top3)" in printed and "candidate sites" in printed
        assert len(json.loads(out.read_text())["sites"]) == 3

    def test_bad_preference_is_a_clean_error(self, repo, capsys):
        assert dispatch(["rank", "--db", str(repo.path), "--tree", "C04", "--prefer", "speed>volume"]) == 2
        assert "alignment>volume" in capsys.readouterr().err
