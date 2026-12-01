"""Map ranking results onto the public API contracts defined in Step 1 (delivery.contracts)."""
from __future__ import annotations

from ..delivery.contracts import CriterionValue, SiteResult, SmaaSummary
from ..models.enums import CriterionId, HardConstraintStatus, ValueStatus
from .criteria import DIRECTIONS, UNITS
from .ranker import RankedSite, RankingResult


def to_site_result(ranked: RankedSite, top_k: int) -> SiteResult:
    criteria = []
    for criterion, score in ranked.scores.items():
        uncertain = criterion is CriterionId.C3_COMPLETION
        status = ValueStatus.ESTIMATED if uncertain and ranked.ended_trials < 1 else ValueStatus.OBSERVED
        criteria.append(CriterionValue(
            criterion_id=criterion,
            direction=DIRECTIONS[criterion],
            value=round(score.percentile, 4),
            status=status,
            interval_low=round(score.interval[0], 4) if score.interval else None,
            interval_high=round(score.interval[1], 4) if score.interval else None,
            raw_value=round(score.raw, 4),
            raw_unit=UNITS[criterion],
        ))
    central = None
    if ranked.central_weights:
        total = sum(ranked.central_weights.values())
        central = {c: w / total for c, w in ranked.central_weights.items()}
    return SiteResult(
        site_id=ranked.site.site_id,
        name=ranked.site.name,
        city=ranked.site.city_key.split("|", 1)[1],
        country_iso=ranked.site.country_iso,
        hard_constraint_status=HardConstraintStatus.PASS,
        criteria=criteria,
        smaa=SmaaSummary(
            top_k=top_k,
            top_k_acceptability=round(ranked.top_k_acceptability, 6),
            expected_rank=max(1.0, round(ranked.expected_rank, 4)),
            rank_acceptability=[round(v, 6) for v in ranked.rank_acceptability],
            central_weights=central,
            confidence_factor=None if ranked.confidence_factor is None else round(ranked.confidence_factor, 4),
        ),
        confidence=ranked.confidence,
        flags=ranked.explanation,
        evidence=[],
        evidence_total=ranked.site.trials_all_time,
        indication_trials=ranked.aligned_trials,
        general_volume=sum(1 for e in ranked.site.evidence if e.weight > 0),
    )


def to_site_results(result: RankingResult, limit: int | None = None) -> list[SiteResult]:
    top_k = result.smaa.top_k if result.smaa else max(1, result.request.shortlist_size)
    return [to_site_result(s, top_k) for s in result.sites[:limit]]
