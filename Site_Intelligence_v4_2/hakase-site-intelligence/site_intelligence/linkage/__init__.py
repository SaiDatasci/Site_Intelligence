"""Linkage: entity resolution (sites). Cross-registry trial linkage lives in the storage layer."""
from .site_resolution import (
    MergeCandidate,
    ResolutionOutcome,
    SiteNode,
    distinguishing_words,
    resolve_and_store,
    resolve_sites,
)

__all__ = ["MergeCandidate", "ResolutionOutcome", "SiteNode", "distinguishing_words", "resolve_and_store",
           "resolve_sites"]
