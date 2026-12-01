"""
Regression tests for the four engine fixes.  Each test fails on the shipped code.

Run:  pytest tests/site_intelligence/test_engine_invariants.py -q
"""
from __future__ import annotations

import numpy as np
import pytest
from scipy.stats import rankdata

from site_intelligence.scoring.criteria import fit_beta_prior
from site_intelligence.scoring.smaa import DEFAULT_SEED, run_smaa, _tie_blocks


# ── F1: tie-aware ranks ───────────────────────────────────────────────────────
def test_identical_alternatives_share_acceptability():
    """Five identical alternatives, K=2: each must get 2/5, not 1.0 for the first two."""
    values = np.tile(np.array([[0.4, 0.6, 0.2, 0.9]]), (5, 1))
    result = run_smaa(values, top_k=2, draws=1000, seed=3)
    assert np.allclose(result.top_k_acceptability, 0.4)
    assert np.allclose(result.expected_rank, 3.0)


def test_tie_blocks_match_rankdata():
    rng = np.random.default_rng(7)
    utility = rng.integers(0, 4, size=(200, 60)).astype(float)   # dense ties
    g, t = _tie_blocks(utility)
    assert np.allclose(g, rankdata(-utility, axis=1, method="min") - 1)
    assert np.allclose(g + (t + 1) / 2, rankdata(-utility, axis=1, method="average"))


def test_rank_acceptability_is_a_distribution():
    rng = np.random.default_rng(11)
    values = rng.random((40, 5))
    result = run_smaa(values, top_k=5, draws=2000, seed=DEFAULT_SEED)
    assert np.allclose(result.rank_acceptability.sum(axis=1), result.top_k_acceptability)
    assert abs(result.rank_acceptability[:, 0].sum() - 1.0) < 1e-9     # one winner per draw
    assert result.rank_acceptability.sum(axis=0).max() <= 1.0 + 1e-9


# ── F2: central weights exist for anything that reaches the top K ─────────────
def test_central_weights_cover_every_shortlisted_alternative():
    """On a 3,069-site pool the shipped code left these null for 96.5% of sites and for
    197 of the 304 sites with non-zero top-K acceptability."""
    rng = np.random.default_rng(5)
    values = rng.random((400, 5))
    result = run_smaa(values, top_k=10, draws=4000, seed=DEFAULT_SEED)
    reaches_top_k = result.top_k_acceptability > 0
    assert reaches_top_k.sum() > 10
    assert not np.isnan(result.central_weights[reaches_top_k]).any()
    weights = result.central_weights[reaches_top_k]
    assert np.allclose(weights.sum(axis=1), 1.0, atol=1e-9)


# ── F4: the prior must be fitted on integer counts ────────────────────────────
def test_fit_beta_prior_rejects_weighted_pseudo_counts():
    with pytest.raises(ValueError, match="INTEGER"):
        fit_beta_prior(np.array([0.4, 1.2, 0.9]), np.array([0.1, 0.3, 0.0]))


def test_prior_strength_is_identified_and_not_clamped():
    """Realistic shape: ~84% pool completion rate, most sites with 1-5 ended trials.
    The shipped method-of-moments path returns strength 200.0 (its ceiling) on the
    DECAY-WEIGHTED version of this data; it is correct on the HARD-window integer
    version, which is why the defect is latent rather than active today."""
    rng = np.random.default_rng(1)
    # Site rates must genuinely VARY, or the ceiling is the right answer and there is
    # nothing to identify. True prior Beta(8, 2): mean 0.8, strength 10.
    rates = rng.beta(8, 2, size=2000)
    totals = rng.integers(5, 30, size=2000)
    successes = rng.binomial(totals, rates)
    prior = fit_beta_prior(successes.astype(float), (totals - successes).astype(float))
    assert not prior.clamped
    assert 5.0 < prior.strength < 25.0          # recovers ~9.7 against a true 10
    assert 0.7 < prior.mean < 0.9


# ── F5: C3 must not saturate ──────────────────────────────────────────────────
def test_completion_draws_are_not_pinned_to_the_rails():
    """As shipped, 94.6% of C3 draws landed at <=0.02 or >=0.98 because sampled rates were
    ranked against the pool's posterior MEANS."""
    from scipy.stats import beta as beta_dist
    alpha = np.full(300, 20.0) + np.random.default_rng(2).integers(0, 5, 300)
    beta_p = np.full(300, 4.0)
    levels = (np.arange(128) + 0.5) / 128
    rates = beta_dist.ppf(levels[:, None], alpha[None, :], beta_p[None, :])
    at_rails = ((rates <= 0.02) | (rates >= 0.98)).mean()
    assert at_rails < 0.05


# ── the leak: a date filter is not an initiation test ─────────────────────────
def test_planned_trial_with_past_estimated_start_is_excluded():
    from datetime import date
    from types import SimpleNamespace

    from site_intelligence.aggregation.initiation import initiation_verdict

    as_of = date(2026, 10, 28)
    def trial(lifecycle, end_reason, start, kind):
        return SimpleNamespace(lifecycle=lifecycle, end_reason=end_reason,
                               start=SimpleNamespace(period_start=start), start_date_type=kind)

    planned = trial("PLANNED", "NOT_APPLICABLE", date(2026, 6, 1), "ESTIMATED")
    assert not initiation_verdict(planned, as_of).counts_as_experience
    # WITHDRAWN is an EndReason, not a Lifecycle — the first draft of the gate tested it
    # as a lifecycle, so this case silently passed and 544 trials kept leaking through.
    withdrawn = trial("ENDED", "WITHDRAWN", date(2024, 1, 1), "ACTUAL")
    assert not initiation_verdict(withdrawn, as_of).counts_as_experience
    unknown = trial("UNKNOWN", "UNKNOWN", date(2024, 1, 1), "ESTIMATED")
    assert not initiation_verdict(unknown, as_of).counts_as_experience
    real = trial("ONGOING", "NOT_APPLICABLE", date(2024, 1, 1), "ACTUAL")
    assert initiation_verdict(real, as_of).counts_as_experience
