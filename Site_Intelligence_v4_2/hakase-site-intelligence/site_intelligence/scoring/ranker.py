"""
Ranking service (Step 8): aggregation → candidate pool → criteria → SMAA → ranked sites.

Hard constraints (the candidate pool): named canonical sites in the requested countries
with at least ``min_aligned`` indication trials in the window (any trial in the window
when no indication is given). Masked locations are never candidates.

Default ordering: top-K acceptability (K = the shortlist size the user asks for), then
expected rank. No fixed weights are used: SMAA samples all of them (optionally narrowed
by ordinal preferences such as "alignment ≥ volume").
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ..aggregation.rollups import SiteRollup
from ..aggregation.service import AggregationRequest, AggregationResult, Aggregator
from ..models.enums import ConfidenceLevel, CriterionDirection, CriterionId
from ..models.time_window import TimeWindow
from ..storage.repository import TrialRepository
from .criteria import (
    DIRECTIONS,
    LABELS,
    CompletionTable,
    CriteriaMatrix,
    build_criteria,
    completion_sampler,
    completion_table,
)
from .smaa import DEFAULT_DRAWS, DEFAULT_SEED, SmaaResult, run_smaa

STRONG, WEAK = 0.8, 0.2       # percentile bands used only for the explanation text


@dataclass(frozen=True)
class RankRequest:
    countries: tuple[str, ...] = ()
    window: TimeWindow = field(default_factory=TimeWindow)
    tree_prefixes: tuple[str, ...] = ()
    mesh_uis: frozenset[str] = frozenset()
    shortlist_size: int = 10                                   # K — chosen by the user
    preferences: tuple[tuple[CriterionId, CriterionId], ...] = ()   # (more important, less important)
    min_aligned: int = 1
    draws: int = DEFAULT_DRAWS
    seed: int = DEFAULT_SEED
    exclude_non_disease: bool = False
    phases: tuple[str, ...] = ()

    @property
    def has_indication(self) -> bool:
        return bool(self.tree_prefixes or self.mesh_uis)


@dataclass(frozen=True)
class CriterionScore:
    criterion: CriterionId
    raw: float
    percentile: float                 # normalised, higher = better
    interval: tuple[float, float] | None = None   # C3: 80% credible interval of the completion rate


@dataclass
class RankedSite:
    position: int
    site: SiteRollup
    scores: dict[CriterionId, CriterionScore]
    top_k_acceptability: float
    expected_rank: float
    first_rank_acceptability: float
    rank_acceptability: list[float]
    central_weights: dict[CriterionId, float] | None
    confidence_factor: float | None
    confidence: ConfidenceLevel
    aligned_trials: int
    ended_trials: float
    explanation: list[str]


@dataclass
class RankingResult:
    request: RankRequest
    aggregation: AggregationResult
    criteria: list[CriterionId]
    pool_size: int
    sites: list[RankedSite]
    smaa: SmaaResult | None
    notes: list[str]

    def describe(self) -> str:
        if self.smaa is None:
            return "no candidate sites"
        return (f"{self.pool_size:,} candidate sites · criteria: {', '.join(LABELS[c] for c in self.criteria)} · "
                f"SMAA {self.smaa.draws:,} draws (seed {self.smaa.seed}, ±{self.smaa.precision:.3f} precision) · "
                f"K = {self.smaa.top_k}")


def rank_sites(repository: TrialRepository, request: RankRequest) -> RankingResult:
    aggregation = Aggregator(repository).build(AggregationRequest(
        countries=request.countries, window=request.window, tree_prefixes=request.tree_prefixes,
        mesh_uis=request.mesh_uis, exclude_non_disease=request.exclude_non_disease, phases=request.phases))
    pool = [s for s in aggregation.sites.values() if _eligible(s, request)]
    pool.sort(key=lambda s: s.site_id)  # deterministic order → reproducible draws
    if not pool:
        return RankingResult(request, aggregation, [], 0, [], None,
                             ["no site meets the candidate criteria (try --min-aligned 0 or a wider window)"])

    matrix = build_criteria(pool, aggregation.cities, with_indication=request.has_indication)
    constraints = [(matrix.column(a), matrix.column(b)) for a, b in request.preferences
                   if a in matrix.criteria and b in matrix.criteria]
    table = completion_table(matrix, seed=request.seed + 1)
    smaa = run_smaa(matrix.normalised,
                    samplers={matrix.column(CriterionId.C3_COMPLETION): completion_sampler(table)},
                    constraints=constraints, top_k=request.shortlist_size, draws=request.draws, seed=request.seed)
    ranked = [_ranked_site(position, int(i), matrix, smaa, table, request)
              for position, i in enumerate(smaa.order(), start=1)]
    notes = list(matrix.notes)
    if constraints:
        notes.append(f"weight preferences: {', '.join(f'{LABELS[a]} ≥ {LABELS[b]}' for a, b in request.preferences)}"
                     f" (acceptance {smaa.acceptance_rate:.0%})")
    if not aggregation.snapshot_is_current:
        notes.append("'recruiting now' (competition, load) is today's registry status, not as of the anchor date")
    return RankingResult(request, aggregation, matrix.criteria, len(pool), ranked, smaa, notes)


def _eligible(site: SiteRollup, request: RankRequest) -> bool:
    if request.has_indication:
        aligned = sum(1 for e in site.evidence if e.aligned and e.weight > 0)
        return aligned >= max(1, request.min_aligned) or (request.min_aligned == 0 and site.volume > 0)
    return site.volume > 0


def _ranked_site(position: int, i: int, matrix: CriteriaMatrix, smaa: SmaaResult, table: CompletionTable,
                 request: RankRequest) -> RankedSite:
    site = matrix.sites[i]
    scores = {
        c: CriterionScore(c, float(matrix.raw[i, j]), float(matrix.normalised[i, j]),
                          table.interval(i) if c is CriterionId.C3_COMPLETION else None)
        for j, c in enumerate(matrix.criteria)
    }
    central = None
    if not np.isnan(smaa.central_weights[i, 0]):
        central = {c: float(smaa.central_weights[i, j]) for j, c in enumerate(matrix.criteria)}
    aligned = sum(1 for e in site.evidence if e.aligned and e.weight > 0)
    ended = float(matrix.completion_n[i])
    confidence_factor = None if np.isnan(smaa.confidence_factor[i]) else float(smaa.confidence_factor[i])
    return RankedSite(
        position=position, site=site, scores=scores,
        top_k_acceptability=float(smaa.top_k_acceptability[i]), expected_rank=float(smaa.expected_rank[i]),
        first_rank_acceptability=float(smaa.first_rank[i]),
        rank_acceptability=[float(v) for v in smaa.rank_acceptability[i]],
        central_weights=central, confidence_factor=confidence_factor,
        confidence=_confidence(aligned if request.has_indication else site.trials_all_time, ended),
        aligned_trials=aligned, ended_trials=ended,
        explanation=_explain(scores, central, site, ended),
    )


def _confidence(evidence_trials: int, ended: float) -> ConfidenceLevel:
    """Display rule: how much registry evidence stands behind the site's criteria."""
    if evidence_trials >= 5 and ended >= 3:
        return ConfidenceLevel.HIGH
    if evidence_trials >= 2 or ended >= 1:
        return ConfidenceLevel.MEDIUM
    return ConfidenceLevel.LOW


def _explain(scores: dict[CriterionId, CriterionScore], central: dict[CriterionId, float] | None,
             site: SiteRollup, ended: float) -> list[str]:
    lines: list[str] = []
    strong = [c for c, s in scores.items() if s.percentile >= STRONG]
    weak = [c for c, s in scores.items() if s.percentile <= WEAK]
    for c in strong:
        lines.append(f"strong {LABELS[c]}" + _detail(c, scores[c]))
    for c in weak:
        word = "high" if DIRECTIONS[c] is CriterionDirection.LOWER_IS_BETTER else "low"
        lines.append(f"{word} {LABELS[c]}" + _detail(c, scores[c]))
    if ended < 1:
        lines.append("no ended trials yet — completion record is the pool prior (wide uncertainty)")
    if central:
        favoured = max(central, key=central.get)
        lines.append(f"ranks first mainly when {LABELS[favoured]} is weighted heavily")
    return lines


def _detail(criterion: CriterionId, score: CriterionScore) -> str:
    if criterion is CriterionId.C3_COMPLETION and score.interval:
        lo, hi = score.interval
        return f" ({score.raw:.0%}, 80% interval {lo:.0%}–{hi:.0%})"
    return f" ({score.raw:g})"
