"""Read side of the prevalence layer: MeSH key → per-source country burden."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from .models import CauseMapping, PrevalenceEstimate, PrevalenceSource


@dataclass
class SourceBlock:
    """Everything one source says about one indication, with the mapping that got us there."""

    source: PrevalenceSource
    mapping: CauseMapping
    estimates: list[PrevalenceEstimate] = field(default_factory=list)


@dataclass
class PrevalenceAnswer:
    mesh_ui: str
    blocks: list[SourceBlock] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not any(b.estimates for b in self.blocks)


def prevalence_for(repo, mesh_ui: str, countries: Sequence[str] = (), *,
                   year: int | None = None) -> PrevalenceAnswer:
    """
    Resolve ``mesh_ui`` through ``mesh_cause_map`` and return the staged estimates,
    grouped by source.

    An unmapped descriptor is a FIRST-CLASS, EXPECTED answer, not an error: 756 MeSH
    descriptors are in use in this corpus against roughly 370 GBD causes, and common
    indications such as D060825 Cognitive Dysfunction have no epidemiological cause at
    all. The caller gets an empty answer plus a note saying so, and the UI must render
    that rather than a zero.
    """
    wanted = [c.strip().upper() for c in countries if c and c.strip()]
    mappings = repo.cause_mappings(mesh_ui)
    answer = PrevalenceAnswer(mesh_ui=mesh_ui)
    if not mappings:
        answer.notes.append(
            f"No reviewed cause mapping exists for {mesh_ui}. Prevalence is unavailable for this "
            f"indication until one is added to mesh_cause_map — it is not zero."
        )
        return answer

    sources = {s.source_id: s for s in repo.prevalence_sources()}
    for mapping in mappings:
        source = sources.get(mapping.source_id)
        if source is None:                      # mapping outlived its source row
            continue
        estimates = repo.prevalence_estimates(
            mesh_ui=mesh_ui, source_id=mapping.source_id, countries=wanted, year=year)
        if mapping.match_tier in ("BROADER", "NARROWER"):
            answer.notes.append(
                f"{source.source_name}: the mapped cause is {mapping.match_tier.lower()} than "
                f"{mesh_ui}, so the figure is not a like-for-like estimate of this indication."
            )
        answer.blocks.append(SourceBlock(source=source, mapping=mapping, estimates=estimates))

    missing = sorted(set(wanted) - {e.country_iso for b in answer.blocks for e in b.estimates})
    if wanted and missing:
        answer.notes.append(f"No staged estimate for: {', '.join(missing)}.")
    return answer
