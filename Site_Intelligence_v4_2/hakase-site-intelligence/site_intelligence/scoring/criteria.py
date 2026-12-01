"""
Criteria C1-C5, built from aggregation rollups over canonical trials and sites.

PATCHED 2026-10-28.  Three defects fixed against the shipped version:

  F4  Prior fitted on WEIGHTED pseudo-counts — LATENT, fires only in DECAY mode.
      ``fit_beta_prior`` removed the binomial sampling variance with
      ``pooled * (1 - pooled) / totals``, which is valid only when ``totals`` are integer
      Bernoulli counts.  Under the DEFAULT window (``TimeWindowMode.HARD``) weights are
      exactly 1.0 or 0.0, so the shipped code is fed integers and behaves correctly.
      Under ``TimeWindowMode.DECAY`` weights are ``2^(-age/half_life)`` in (0, 1]; the
      fractional totals inflate the estimated sampling variance above the observed
      between-site variance, drive ``between <= 0``, and silently take the branch that
      clamps prior strength to its maximum, 200.
        Measured on a real 3,069-site pool (US, breast-cancer indication, CT.gov 2021+):
          HARD  (integer counts)     -> Beta(14.36,   2.81), strength  17.2   correct
          DECAY (weighted, 5y ramp)  -> Beta(172.99, 27.01), strength 200.0   clamped
        At strength 200 the C3 posterior is ~98% prior for a site with four ended trials:
        the criterion collapses to a 0.030-wide band (0.855-0.885).  Anyone who selects a
        DECAY window today silently loses C3 with no error and no warning.
      Fix: fit the prior by Beta-Binomial marginal likelihood on INTEGER ended-trial
      counts (``ended_counts``), which is mode-independent; keep the WEIGHTED counts for
      the posterior update, where recency discounting is intended.  Strength is reported
      and the clamp is surfaced on ``BetaPrior.clamped``, never silent.

  F5  C3 re-ranked against the wrong reference.  ``completion_table`` converted sampled
      completion rates to percentiles against the pool's POSTERIOR MEANS.  Posterior
      means are shrunk and narrow; posterior draws are wide, so draws land outside the
      reference range and the percentile saturates.  Measured: 94.6% of C3 draws landed
      at the rails (<= 0.02 or >= 0.98) as shipped, and still 55.0% after F4 alone.
      C3 was therefore a near-Bernoulli noise source: it barely moved the shortlist
      (9 of 10 sites unchanged) while destroying the expected-rank column.
      Measured in BOTH window modes, so this is the defect that actually bites today:
          HARD  (default) -> 55.0% of C3 draws at the rails
          DECAY           -> 94.6%
      Fix: C3 is already a probability on a natural [0, 1] cardinal scale.  It enters
      the matrix as the rate itself and is sampled as the rate itself.  No rank
      transform, no reference distribution, no saturation (measured: 0.0%).

  F6  Effective ranges were invisible.  With heavy ties a mid-rank percentile cannot
      reach 1.0 (measured attainable maxima on the same pool: C4 0.955, C5 0.860 against
      1.000 for C1/C2), so a uniform Dirichlet weight prior is NOT a uniform prior over
      criterion influence.  ``CriteriaMatrix.effective_ranges`` now reports the attained
      span of every column so the API can surface it and the UI can stop implying that
      0.20 weight means 20% influence.

Criteria
  C1 alignment     indication trials in the window          higher is better  (only with an indication)
  C2 volume        all trials in the window                  higher is better
  C3 completion    Beta-Binomial completion record            higher is better   UNCERTAIN: re-drawn per SMAA draw
  C4 competition   recruiting indication trials in the city,  lower is better
                   excluding the site's own
  C5 load          trials recruiting at the site now          lower is better

Normalisation: C1, C2, C4, C5 use mid-rank percentile within the candidate pool.
``NormalisationMode.LOG_MINMAX`` is available and preserves the cardinal spacing that
rank transforms discard (trial counts are heavy-tailed: Gini 0.62 across CT.gov site
entities).  It is NOT the default — switching it changes recommendations and must be
validated by a point-in-time backtest first.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum

import numpy as np

from ..aggregation.rollups import ATTRIBUTABLE_TERMINATIONS, CityRollup, SiteRollup
from ..models.enums import CriterionDirection, CriterionId, EndReason

try:                                                        # optional: better ppf and optimiser
    from scipy.optimize import minimize_scalar as _minimize_scalar
    from scipy.special import betaln as _betaln
    from scipy.stats import beta as _beta_dist
    _HAVE_SCIPY = True
except ImportError:                                          # pragma: no cover - numpy/math fallback
    _HAVE_SCIPY = False

MIN_SITES_FOR_PRIOR = 5
WEAK_PRIOR_STRENGTH = 2.0
PRIOR_STRENGTH_LIMITS = (0.5, 200.0)
QUANTILE_LEVELS = 128
POSTERIOR_SAMPLES = 4096          # fallback path only; scipy uses the exact ppf


class NormalisationMode(str, Enum):
    MID_RANK_PERCENTILE = "mid_rank_percentile"    # shipped behaviour (default)
    LOG_MINMAX = "log_minmax"                      # preserves cardinal spacing; needs a backtest


LABELS = {
    CriterionId.C1_ALIGNMENT: "alignment",
    CriterionId.C2_VOLUME: "volume",
    CriterionId.C3_COMPLETION: "completion",
    CriterionId.C4_CITY_COMPETITION: "competition",
    CriterionId.C5_SITE_LOAD: "load",
}
DIRECTIONS = {
    CriterionId.C1_ALIGNMENT: CriterionDirection.HIGHER_IS_BETTER,
    CriterionId.C2_VOLUME: CriterionDirection.HIGHER_IS_BETTER,
    CriterionId.C3_COMPLETION: CriterionDirection.HIGHER_IS_BETTER,
    CriterionId.C4_CITY_COMPETITION: CriterionDirection.LOWER_IS_BETTER,
    CriterionId.C5_SITE_LOAD: CriterionDirection.LOWER_IS_BETTER,
}
UNITS = {
    CriterionId.C1_ALIGNMENT: "indication trials in window",
    CriterionId.C2_VOLUME: "trials in window",
    CriterionId.C3_COMPLETION: "completion probability",
    CriterionId.C4_CITY_COMPETITION: "competing recruiting trials in city",
    CriterionId.C5_SITE_LOAD: "trials recruiting at site",
}
# C3 is already a probability; it must NOT be rank-transformed (see F5).
CARDINAL_CRITERIA = frozenset({CriterionId.C3_COMPLETION})


@dataclass(frozen=True)
class BetaPrior:
    alpha: float
    beta: float
    source: str
    clamped: bool = False          # strength hit PRIOR_STRENGTH_LIMITS — surfaced, never silent

    @property
    def mean(self) -> float:
        return self.alpha / (self.alpha + self.beta)

    @property
    def strength(self) -> float:
        return self.alpha + self.beta


@dataclass
class CriteriaMatrix:
    sites: list[SiteRollup]
    criteria: list[CriterionId]
    raw: np.ndarray
    normalised: np.ndarray
    completion_alpha: np.ndarray
    completion_beta: np.ndarray
    completion_n: np.ndarray          # WEIGHTED ended trials (posterior evidence)
    completion_n_int: np.ndarray      # INTEGER ended trials (prior fit, display, confidence)
    prior: BetaPrior
    effective_ranges: dict[CriterionId, tuple[float, float]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def column(self, criterion: CriterionId) -> int:
        return self.criteria.index(criterion)


def percentile(values: np.ndarray) -> np.ndarray:
    """Mid-rank percentile in [0, 1]: (number below + half the number equal) / n."""
    values = np.asarray(values, dtype=float)
    n = len(values)
    if n == 0:
        return values
    order = np.sort(values)
    below = np.searchsorted(order, values, side="left")
    equal = np.searchsorted(order, values, side="right") - below
    return (below + 0.5 * equal) / n


def log_minmax(values: np.ndarray) -> np.ndarray:
    """log1p then min-max to [0, 1]; keeps cardinal spacing for heavy-tailed counts."""
    values = np.log1p(np.clip(np.asarray(values, dtype=float), 0.0, None))
    lo, hi = float(values.min()), float(values.max())
    return np.zeros_like(values) + 0.5 if hi <= lo else (values - lo) / (hi - lo)


def _lgamma(x: np.ndarray) -> np.ndarray:
    return np.vectorize(math.lgamma, otypes=[float])(x)


def _log_beta(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    if _HAVE_SCIPY:
        return _betaln(a, b)
    return _lgamma(a) + _lgamma(b) - _lgamma(a + b)


def fit_beta_prior(successes: np.ndarray, failures: np.ndarray) -> BetaPrior:
    """
    Empirical-Bayes Beta prior by Beta-Binomial MARGINAL LIKELIHOOD.

    ``successes`` / ``failures`` MUST be integer trial counts (see F4).  Passing
    window-weighted sums produces a meaningless variance decomposition and, in the
    shipped method-of-moments version, silently maximised the prior strength.
    """
    successes = np.asarray(successes, dtype=float)
    failures = np.asarray(failures, dtype=float)
    if np.any((successes % 1 != 0) | (failures % 1 != 0)):
        raise ValueError("fit_beta_prior needs INTEGER ended-trial counts, not window-weighted sums")
    totals = successes + failures
    if totals.sum() <= 0:
        return BetaPrior(1.0, 1.0, "uniform (no data)")
    pooled = float(successes.sum() / totals.sum())
    pooled = min(max(pooled, 1e-3), 1 - 1e-3)
    observed = totals >= 1
    if observed.sum() < MIN_SITES_FOR_PRIOR:
        return BetaPrior(pooled * WEAK_PRIOR_STRENGTH, (1 - pooled) * WEAK_PRIOR_STRENGTH,
                         "weak (too few sites to fit)")

    k, n = successes[observed], totals[observed]
    lo, hi = PRIOR_STRENGTH_LIMITS

    def nll(log_strength: float) -> float:
        s = math.exp(log_strength)
        a, b = pooled * s, (1 - pooled) * s
        return float(-(_log_beta(k + a, n - k + b) - _log_beta(a, b)).sum())

    if _HAVE_SCIPY:
        found = _minimize_scalar(nll, bounds=(math.log(lo), math.log(hi)), method="bounded")
        best = float(math.exp(found.x))
    else:                                                    # golden-section on log strength
        grid = np.exp(np.linspace(math.log(lo), math.log(hi), 96))
        best = float(grid[int(np.argmin([nll(math.log(s)) for s in grid]))])
    clamped = bool(best >= hi * 0.999 or best <= lo * 1.001)
    if clamped:                      # report the limit exactly; the optimiser stops just inside it
        best = hi if best >= hi * 0.999 else lo
    source = "marginal likelihood (Beta-Binomial)"
    if clamped:
        source += " — STRENGTH AT THE LIMIT, the pool does not identify a prior"
    return BetaPrior(pooled * best, (1 - pooled) * best, source, clamped=clamped)


def ended_counts(sites: list[SiteRollup]) -> tuple[np.ndarray, np.ndarray]:
    """
    Integer completed / site-attributable-terminated counts per site, for the prior fit.

    Uses ``SiteRollup.completed_n`` / ``attributable_terminations_n`` when the rollup
    patch is deployed; otherwise derives them from the trial evidence so this module can
    land first.  Only in-window evidence (weight > 0) counts, matching the weighted sums.
    """
    completed = np.zeros(len(sites))
    terminated = np.zeros(len(sites))
    for i, site in enumerate(sites):
        if hasattr(site, "completed_n"):
            completed[i] = float(site.completed_n)
            terminated[i] = float(site.attributable_terminations_n)
            continue
        for e in site.evidence:
            if e.weight <= 0:
                continue
            if e.outcome == EndReason.COMPLETED.value:
                completed[i] += 1
            elif e.outcome == EndReason.TERMINATED_EARLY.value:
                category = e.termination_category or "NOT_STATED"
                if category in ATTRIBUTABLE_TERMINATIONS:
                    terminated[i] += 1
    return completed, terminated


def build_criteria(
    sites: list[SiteRollup], cities: dict[str, CityRollup], *, with_indication: bool,
    mode: NormalisationMode = NormalisationMode.MID_RANK_PERCENTILE,
) -> CriteriaMatrix:
    if not sites:
        raise ValueError("no candidate sites")
    criteria = ([CriterionId.C1_ALIGNMENT] if with_indication else []) + [
        CriterionId.C2_VOLUME, CriterionId.C3_COMPLETION,
        CriterionId.C4_CITY_COMPETITION, CriterionId.C5_SITE_LOAD,
    ]
    succ_int, fail_int = ended_counts(sites)                       # prior: integer counts  (F4)
    prior = fit_beta_prior(succ_int, fail_int)
    succ_w = np.array([s.completed for s in sites], dtype=float)   # posterior: weighted evidence
    fail_w = np.array([s.attributable_terminations for s in sites], dtype=float)
    post_a, post_b = prior.alpha + succ_w, prior.beta + fail_w

    columns: dict[CriterionId, np.ndarray] = {
        CriterionId.C1_ALIGNMENT: np.array([s.aligned_volume for s in sites], dtype=float),
        CriterionId.C2_VOLUME: np.array([s.volume for s in sites], dtype=float),
        CriterionId.C3_COMPLETION: post_a / (post_a + post_b),
        CriterionId.C4_CITY_COMPETITION: np.array(
            [_competition(s, cities, with_indication) for s in sites], dtype=float),
        CriterionId.C5_SITE_LOAD: np.array([float(s.recruiting_now) for s in sites], dtype=float),
    }
    scale = percentile if mode is NormalisationMode.MID_RANK_PERCENTILE else log_minmax

    def normalise(c: CriterionId) -> np.ndarray:
        values = columns[c]
        if c in CARDINAL_CRITERIA:                                  # C3 is already in [0, 1]  (F5)
            return np.clip(values, 0.0, 1.0)
        scaled = scale(values)
        return scaled if DIRECTIONS[c] is CriterionDirection.HIGHER_IS_BETTER else 1.0 - scaled

    raw = np.column_stack([columns[c] for c in criteria])
    normalised = np.column_stack([normalise(c) for c in criteria])
    ranges = {c: (float(normalised[:, j].min()), float(normalised[:, j].max()))
              for j, c in enumerate(criteria)}

    notes = [f"completion prior Beta({prior.alpha:.2f}, {prior.beta:.2f}) — {prior.source}, "
             f"strength {prior.strength:.1f}, pool mean {prior.mean:.0%}"]
    if prior.clamped:
        notes.append("completion prior strength hit its limit — treat C3 differences as uninformative")
    narrow = [LABELS[c] for c, (lo, hi) in ranges.items() if hi - lo < 0.9]
    if narrow:
        notes.append("criteria whose attained range is under 0.9, so a uniform weight gives them less "
                     f"influence than it appears: {', '.join(narrow)}")
    return CriteriaMatrix(sites=sites, criteria=criteria, raw=raw, normalised=normalised,
                          completion_alpha=post_a, completion_beta=post_b,
                          completion_n=succ_w + fail_w, completion_n_int=succ_int + fail_int,
                          prior=prior, effective_ranges=ranges, notes=notes)


@dataclass(frozen=True)
class CompletionTable:
    """Per-site posterior quantiles of the completion rate, on the criterion's own scale."""

    rates: np.ndarray          # (QUANTILE_LEVELS x n) completion-rate quantiles, in [0, 1]

    def interval(self, site: int, low: float = 0.1, high: float = 0.9) -> tuple[float, float]:
        q = self.rates.shape[0]
        return (float(self.rates[min(int(low * q), q - 1), site]),
                float(self.rates[min(int(high * q), q - 1), site]))


def completion_table(matrix: CriteriaMatrix, seed: int) -> CompletionTable:
    """
    Inverse-CDF table of each site's Beta posterior.  No pool percentile is applied (F5):
    the completion rate is the criterion value, so SMAA draws are directly comparable to
    the point estimates in ``matrix.normalised``.
    """
    levels = (np.arange(QUANTILE_LEVELS) + 0.5) / QUANTILE_LEVELS
    if _HAVE_SCIPY:
        rates = _beta_dist.ppf(levels[:, None], matrix.completion_alpha[None, :],
                               matrix.completion_beta[None, :])
    else:                                                    # pragma: no cover
        rng = np.random.default_rng(seed)
        samples = np.sort(rng.beta(matrix.completion_alpha, matrix.completion_beta,
                                   size=(POSTERIOR_SAMPLES, len(matrix.sites))), axis=0)
        rates = samples[(levels * POSTERIOR_SAMPLES).astype(int)]
    return CompletionTable(rates=np.clip(rates, 0.0, 1.0))


def completion_sampler(table: CompletionTable):
    """SMAA sampler for C3: a random posterior quantile per site and draw, as a RATE."""
    levels, n = table.rates.shape
    columns = np.arange(n)

    def sample(rng: np.random.Generator, draws: int) -> np.ndarray:
        return table.rates[rng.integers(0, levels, size=(draws, n)), columns]

    return sample


def _competition(site: SiteRollup, cities: dict[str, CityRollup], with_indication: bool) -> float:
    city = cities.get(site.city_key)
    if city is None:
        return 0.0
    if with_indication:
        return float(max(0, city.competing_now - site.aligned_recruiting_now))
    return float(max(0, city.recruiting_now - site.recruiting_now))
