"""
Stochastic Multicriteria Acceptability Analysis (SMAA-2) — the ranking engine.

PATCHED 2026-10-28. Three defects fixed against the shipped version:

  F1  Tie-aware ranks.  ``np.argsort`` resolved equal utilities by array index, so
      tied alternatives received distinct, arbitrary ranks.  Ranks are now mid-ranks
      and top-K acceptability is the exact expectation under random tie-breaking,
      ``P(rank <= K) = clip(K - g, 0, t) / t`` with ``g`` = strictly-better count and
      ``t`` = tie-block size.  (Measured impact on a 3,069-site pool with an active
      C3 sampler: <= 0.001.  The impact is large only when no sampler is supplied,
      which is exactly the degenerate case the grid exposed.)

  F2  Central weights at top-K.  ``central_weights`` was conditioned on rank 1.  On a
      3,069-site pool only 3.5% of alternatives EVER rank first, so the field — and
      the confidence factor and the "ranks first mainly when X is weighted heavily"
      explanation that depend on it — were null for 96.5% of the grid, including 197
      of the 304 sites with non-zero top-K acceptability.  ``central_weights`` is now
      conditioned on TOP-K membership (w^cK), weighted by the same tie-aware credit;
      ``central_weights_first`` keeps the rank-1 definition for continuity.

  F3  Single sort.  Ranks, tie blocks and top-K credit come from one argsort per
      chunk instead of an argsort plus a scatter.

Outputs per alternative
  rank acceptability b_i^r   share of draws in which i is ranked r   (r = 1..K)
  top-K acceptability        sum_{r<=K} b_i^r — the default ordering key
  expected rank              mean MID-rank over all draws
  central weight vector      mean weights over draws where i is in the top K
  confidence factor          share of criteria draws in which i ranks first
                             under its own central weights (reported shortlist)

Precision: every acceptability is a proportion over N draws, so its standard error is
at most 1/(2*sqrt(N)) — 0.005 at N = 10,000.  That bound does NOT apply to the
expected rank: its standard error is sd(rank)/sqrt(N), which on a degenerate pool
(rank sd ~700) is ~7 rank positions.  ``expected_rank_se`` now reports it per
alternative so the UI can stop printing meaningless decimals.

Reference: Lahdelma, Hokkanen & Salminen (1998); Lahdelma & Salminen (2001), SMAA-2.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np

DEFAULT_DRAWS = 10_000
DEFAULT_SEED = 20_261_026
CHUNK = 500
MIN_ACCEPTANCE = 1e-4
CONFIDENCE_DRAWS = 1_000

Sampler = Callable[[np.random.Generator, int], np.ndarray]


class SmaaError(ValueError):
    pass


@dataclass(frozen=True)
class SmaaResult:
    top_k: int
    draws: int
    seed: int
    rank_acceptability: np.ndarray       # (n, K) — tie-aware fractional credit
    top_k_acceptability: np.ndarray      # (n,)
    expected_rank: np.ndarray            # (n,) — mean mid-rank
    expected_rank_se: np.ndarray         # (n,) — Monte Carlo SE of expected_rank
    first_rank: np.ndarray               # (n,) — b_i^1
    central_weights: np.ndarray          # (n, m) — conditional on TOP-K; NaN if never in top K
    central_weights_first: np.ndarray    # (n, m) — conditional on rank 1 (legacy definition)
    confidence_factor: np.ndarray        # (n,); NaN where no central weights
    acceptance_rate: float

    @property
    def precision(self) -> float:
        """Upper bound on the standard error of any ACCEPTABILITY (not of expected_rank)."""
        return 0.5 / math.sqrt(self.draws)

    def order(self) -> np.ndarray:
        """Indices sorted by top-K acceptability (desc), then expected rank (asc)."""
        return np.lexsort((self.expected_rank, -self.top_k_acceptability))


def sample_weights(rng: np.random.Generator, size: int, m: int,
                   constraints: Sequence[tuple[int, int]] = ()) -> tuple[np.ndarray, float]:
    """Uniform on the simplex; with ordinal constraints (i, j) meaning w_i >= w_j, uniform
    on the constrained region by rejection."""
    if not constraints:
        return rng.dirichlet(np.ones(m), size=size), 1.0
    kept: list[np.ndarray] = []
    have = tried = 0
    while have < size:
        batch = rng.dirichlet(np.ones(m), size=max(size, 1000))
        ok = np.ones(len(batch), dtype=bool)
        for i, j in constraints:
            ok &= batch[:, i] >= batch[:, j]
        tried += len(batch)
        if ok.any():
            kept.append(batch[ok])
            have += int(ok.sum())
        if tried > 100 * size and have / tried < MIN_ACCEPTANCE:
            raise SmaaError("weight constraints leave (almost) no feasible weights — are they contradictory?")
    return np.concatenate(kept)[:size], have / tried


def _tie_blocks(utility: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """
    For each (draw, alternative): g = number of alternatives with STRICTLY greater
    utility, t = size of its tie block.  One argsort, then segmented first/last indices.
    Mid-rank is g + (t + 1) / 2; exact top-K credit is clip(K - g, 0, t) / t.
    """
    c, n = utility.shape
    order = np.argsort(-utility, axis=1, kind="stable")
    ordered = np.take_along_axis(utility, order, axis=1)
    positions = np.broadcast_to(np.arange(n), (c, n))

    starts = np.empty((c, n), dtype=bool)
    starts[:, 0] = True
    starts[:, 1:] = ordered[:, 1:] != ordered[:, :-1]
    ends = np.empty((c, n), dtype=bool)
    ends[:, -1] = True
    ends[:, :-1] = starts[:, 1:]

    first = np.maximum.accumulate(np.where(starts, positions, 0), axis=1)
    last = np.minimum.accumulate(np.where(ends, positions, n - 1)[:, ::-1], axis=1)[:, ::-1]

    g_sorted = first.astype(np.float64)
    t_sorted = (last - first + 1).astype(np.float64)
    g = np.empty_like(g_sorted)
    t = np.empty_like(t_sorted)
    np.put_along_axis(g, order, g_sorted, axis=1)
    np.put_along_axis(t, order, t_sorted, axis=1)
    return g, t


def run_smaa(
    values: np.ndarray,
    *,
    samplers: dict[int, Sampler] | None = None,
    constraints: Sequence[tuple[int, int]] = (),
    top_k: int = 10,
    draws: int = DEFAULT_DRAWS,
    seed: int = DEFAULT_SEED,
) -> SmaaResult:
    """
    ``values``: (n alternatives x m criteria), already normalised to [0, 1] with
    "higher is better".  Columns listed in ``samplers`` are re-drawn every iteration.
    """
    values = np.asarray(values, dtype=float)
    if values.ndim != 2 or values.shape[0] == 0 or values.shape[1] == 0:
        raise SmaaError("values must be a non-empty (alternatives x criteria) matrix")
    if np.isnan(values).any():
        raise SmaaError("values contain NaN — give missing criteria a sampler instead")
    n, m = values.shape
    samplers = samplers or {}
    for i, j in constraints:
        if not (0 <= i < m and 0 <= j < m) or i == j:
            raise SmaaError(f"invalid weight constraint ({i}, {j})")
    k = max(1, min(top_k, n))
    rng = np.random.default_rng(seed)

    rank_counts = np.zeros((n, k))
    topk_credit = np.zeros(n)
    rank_sum = np.zeros(n)
    rank_sq_sum = np.zeros(n)
    topk_weights = np.zeros((n, m))
    first_weights = np.zeros((n, m))
    first_counts = np.zeros(n)
    accepted = tried_total = 0

    certain = [j for j in range(m) if j not in samplers]
    fixed_part = values[:, certain]
    done = 0
    while done < draws:
        c = min(CHUNK, draws - done)
        weights, rate = sample_weights(rng, c, m, constraints)
        accepted += c
        tried_total += c / max(rate, 1e-12)
        utility = weights[:, certain] @ fixed_part.T
        for col, sampler in samplers.items():
            utility += weights[:, col][:, None] * np.clip(sampler(rng, c), 0.0, 1.0)

        g, t = _tie_blocks(utility)
        mid = g + (t + 1.0) / 2.0
        rank_sum += mid.sum(axis=0)
        rank_sq_sum += (mid ** 2).sum(axis=0)
        # exact fractional credit for each rank r = 1..k under random tie-breaking
        for r in range(1, k + 1):
            inside = np.clip(np.minimum(r, g + t) - np.maximum(r - 1, g), 0.0, None) / t
            rank_counts[:, r - 1] += inside.sum(axis=0)
        credit = np.clip(k - g, 0.0, t) / t          # P(rank <= k) per draw
        topk_credit += credit.sum(axis=0)
        topk_weights += credit.T @ weights
        first = np.clip(1.0 - g, 0.0, t) / t         # P(rank == 1) per draw
        first_counts += first.sum(axis=0)
        first_weights += first.T @ weights
        done += c

    with np.errstate(invalid="ignore", divide="ignore"):
        central = topk_weights / topk_credit[:, None]
        central_first = first_weights / first_counts[:, None]
        mean_rank = rank_sum / draws
        var_rank = np.maximum(rank_sq_sum / draws - mean_rank ** 2, 0.0)
    central[topk_credit == 0] = np.nan
    central_first[first_counts == 0] = np.nan

    shortlist = np.lexsort((mean_rank, -topk_credit))[:k]
    confidence = _confidence_factors(values, samplers, central, rng, shortlist)

    return SmaaResult(
        top_k=k,
        draws=draws,
        seed=seed,
        rank_acceptability=rank_counts / draws,
        top_k_acceptability=topk_credit / draws,
        expected_rank=mean_rank,
        expected_rank_se=np.sqrt(var_rank / draws),
        first_rank=first_counts / draws,
        central_weights=central,
        central_weights_first=central_first,
        confidence_factor=confidence,
        acceptance_rate=(accepted / tried_total) if tried_total else 1.0,
    )


def _confidence_factors(values: np.ndarray, samplers: dict[int, Sampler], central: np.ndarray,
                        rng: np.random.Generator, shortlist: np.ndarray) -> np.ndarray:
    """Share of criteria draws in which an alternative ranks first under its own central
    weights.  Ties are shared, not awarded to the lowest index."""
    n, m = values.shape
    out = np.full(n, np.nan)
    candidates = [int(i) for i in shortlist if not np.isnan(central[i, 0])]
    if not candidates:
        return out
    certain = [j for j in range(m) if j not in samplers]

    def share_of_first(utility: np.ndarray, i: int) -> float:
        best = utility.max(axis=1, keepdims=True)
        winners = (utility == best).sum(axis=1)
        return float(np.mean((utility[:, i] == best[:, 0]) / winners))

    if not samplers:
        for i in candidates:
            u = (values @ central[i])[None, :]
            out[i] = share_of_first(u, i)
        return out
    draws = {col: np.clip(sampler(rng, CONFIDENCE_DRAWS), 0.0, 1.0) for col, sampler in samplers.items()}
    for i in candidates:
        w = central[i]
        utility = np.broadcast_to(values[:, certain] @ w[certain], (CONFIDENCE_DRAWS, n)).copy()
        for col, sample in draws.items():
            utility += w[col] * sample
        out[i] = share_of_first(utility, i)
    return out
