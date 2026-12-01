"""
Scoring (Step 8): SMAA ranking of canonical sites over criteria C1–C5.

    result = rank_sites(repo, RankRequest(countries=("ES",), mesh_uis=frozenset({"D000544"}), …))
"""
from .criteria import BetaPrior, CriteriaMatrix, build_criteria, fit_beta_prior, percentile
from .ranker import CriterionScore, RankedSite, RankingResult, RankRequest, rank_sites
from .smaa import DEFAULT_DRAWS, DEFAULT_SEED, SmaaError, SmaaResult, run_smaa, sample_weights

__all__ = [
    "BetaPrior", "CriteriaMatrix", "build_criteria", "fit_beta_prior", "percentile", "CriterionScore",
    "RankedSite", "RankingResult", "RankRequest", "rank_sites", "DEFAULT_DRAWS", "DEFAULT_SEED", "SmaaError",
    "SmaaResult", "run_smaa", "sample_weights",
]
