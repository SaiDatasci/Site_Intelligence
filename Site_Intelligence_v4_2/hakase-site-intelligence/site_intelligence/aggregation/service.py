"""
Aggregation service: one call turns a geographic scope + time window (+ optional
indication) into site and city rollups over canonical trials.

The time window is applied here, at read time — nothing stored depends on it.
"Recruiting now" is the CURRENT registry status: for an anchor date in the past
(back-testing) it is not the status as of that date; ``snapshot_is_current``
in the result says so explicitly.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from ..models.time_window import TimeWindow
from ..storage.repository import TrialRepository
from .facts import CanonicalTrial, build_canonical_trials
from .rollups import CityRollup, SiteRollup, build_city_rollups, build_site_rollups


@dataclass(frozen=True)
class AggregationRequest:
    countries: tuple[str, ...] = ()                 # ISO alpha-2; empty = everything stored
    window: TimeWindow = field(default_factory=TimeWindow)
    tree_prefixes: tuple[str, ...] = ()             # indication: MeSH tree numbers (descendants match)
    mesh_uis: frozenset[str] = frozenset()          # indication: exact descriptor / SCR UIs
    exclude_non_disease: bool = False               # drop healthy-volunteer / BE trials
    phases: tuple[str, ...] = ()                    # keep only trials with one of these phases (empty = all)

    @property
    def has_indication(self) -> bool:
        return bool(self.tree_prefixes or self.mesh_uis)


@dataclass
class AggregationResult:
    request: AggregationRequest
    trials: dict[str, CanonicalTrial]
    sites: dict[str, SiteRollup]
    cities: dict[str, CityRollup]
    registrations: int
    snapshot_is_current: bool

    def describe(self) -> str:
        multi = sum(1 for t in self.trials.values() if len(t.registries) > 1)
        return (f"{self.registrations:,} registrations → {len(self.trials):,} canonical trials "
                f"({multi:,} in more than one registry) · {len(self.sites):,} named sites · "
                f"{len(self.cities):,} areas · window: {self.request.window.describe()}")


class Aggregator:
    def __init__(self, repository: TrialRepository) -> None:
        self.repo = repository

    def build(self, request: AggregationRequest) -> AggregationResult:
        inputs = self.repo.aggregation_inputs(request.countries or None)
        trials, uid_to_canonical = build_canonical_trials(inputs.trials, inputs.conditions)
        if request.exclude_non_disease:
            trials = {cid: t for cid, t in trials.items() if not t.non_disease}
        if request.phases:
            wanted = set(request.phases)
            trials = {cid: t for cid, t in trials.items() if wanted & set(t.phases)}
        uid_to_canonical = {uid: cid for uid, cid in uid_to_canonical.items() if cid in trials}
        kwargs = dict(tree_prefixes=request.tree_prefixes, mesh_uis=request.mesh_uis)
        sites = build_site_rollups(inputs.site_links, inputs.country_statuses, trials, uid_to_canonical,
                                   request.window, **kwargs)
        cities = build_city_rollups(inputs.areas, inputs.site_links, trials, uid_to_canonical,
                                    request.window, **kwargs)
        today = datetime.now(UTC).date()
        return AggregationResult(request=request, trials=trials, sites=sites, cities=cities,
                                 registrations=len(inputs.trials),
                                 snapshot_is_current=request.window.anchor_date >= today)
