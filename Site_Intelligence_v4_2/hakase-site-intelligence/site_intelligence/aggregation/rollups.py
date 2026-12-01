"""
Site and city rollups — the inputs to scoring.

Unit of count: DISTINCT CANONICAL TRIALS. A trial registered in two registries,
or listing three locations in one city, counts once per site and once per city.
Every volume is window-weighted (Σ w(t)); "recruiting now" figures are a
snapshot of current registry status and are NOT weighted.

Evidence at a site, most specific first:
  location's own status → the trial's status in that country (CTIS) → the trial's status

Completion record (input to the C3 Beta-Binomial estimate in scoring):
  COMPLETED                                        → counts for the site
  TERMINATED_EARLY: recruitment / other / not stated → counts against the site
  TERMINATED_EARLY: business / safety / efficacy   → reported, not attributable to the site
  WITHDRAWN                                        → reported, never started
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from ..models.enums import EndReason, RecruitingNow, TerminationCategory
from ..models.identifiers import CITY_KEY_SEPARATOR, CITY_NOT_SPECIFIED
from ..models.time_window import TimeWindow
from ..normalization.site_names import clean_display_name
from ..storage.repository import AreaTrialRow, CountryStatusRow, SiteLinkRow
from .facts import CanonicalTrial

# PATCHED (F7): OTHER and NOT_STATED removed. Measured on 2,297 terminated industry
# interventional trials (CT.gov, 2021+): 826 were charged to sites, of which the OTHER
# bucket held 480 and 204 of those named a sponsor/programme cause. Absence of a stated
# reason is not evidence against a site. Charged terminations fall 826 -> 331 (-60%).
ATTRIBUTABLE_TERMINATIONS = frozenset({TerminationCategory.RECRUITMENT.value})
_ENDED_REASONS = {EndReason.COMPLETED.value, EndReason.TERMINATED_EARLY.value, EndReason.WITHDRAWN.value}
_KNOWN = {RecruitingNow.YES.value, RecruitingNow.NO.value}


@dataclass(frozen=True)
class TrialEvidence:
    canonical_id: str
    weight: float
    aligned: bool
    recruiting_now: str      # at this site / in this city
    outcome: str             # end reason at this site's country (or trial)
    termination_category: str | None


@dataclass
class SiteRollup:
    site_id: str
    name: str
    city_key: str
    country_iso: str
    volume: float = 0.0                       # Σ w over distinct canonical trials
    aligned_volume: float = 0.0               # same, indication-matching trials only
    trials_all_time: int = 0                  # distinct canonical trials ever linked (unweighted)
    completed: float = 0.0                    # weighted, for the POSTERIOR update
    attributable_terminations: float = 0.0
    completed_n: int = 0                      # PATCHED (F4): integer counts, for the PRIOR fit.
    attributable_terminations_n: int = 0      # Fitting a Beta prior on weighted pseudo-counts
                                              # breaks the binomial variance decomposition and
                                              # silently clamps prior strength to its maximum.
    non_attributable_terminations: float = 0.0
    withdrawn: float = 0.0
    recruiting_now: int = 0                   # current load (snapshot, unweighted)
    aligned_recruiting_now: int = 0
    last_start: str | None = None             # most recent trial start (ISO, at its precision)
    phase_volume: dict[str, float] = field(default_factory=dict)
    sponsor_class_volume: dict[str, float] = field(default_factory=dict)
    registries: set[str] = field(default_factory=set)
    variants: set[str] = field(default_factory=set)   # site records merged into this canonical site
    evidence: list[TrialEvidence] = field(default_factory=list)

    @property
    def ended_attributable(self) -> float:
        """Denominator of the completion record: completed + attributable terminations."""
        return self.completed + self.attributable_terminations


@dataclass
class SponsorPresence:
    key: str
    name: str | None
    sponsor_class: str | None
    volume: float = 0.0
    trials: int = 0


@dataclass
class CityRollup:
    city_key: str
    country_iso: str
    volume: float = 0.0
    aligned_volume: float = 0.0
    trials_all_time: int = 0
    recruiting_now: int = 0                   # distinct canonical trials recruiting in the city (snapshot)
    competing_now: int = 0                    # recruiting AND indication-matching
    named_site_count: int = 0
    masked_location_count: int = 0
    phase_volume: dict[str, float] = field(default_factory=dict)
    sponsors: dict[str, SponsorPresence] = field(default_factory=dict)
    evidence: list[TrialEvidence] = field(default_factory=list)

    @property
    def city_name(self) -> str | None:
        city = self.city_key.split(CITY_KEY_SEPARATOR, 1)[1]
        return None if city == CITY_NOT_SPECIFIED else city


def _combine_recruiting(values: Iterable[str]) -> str:
    seen = set(values)
    if RecruitingNow.YES.value in seen:
        return RecruitingNow.YES.value
    if RecruitingNow.NO.value in seen:
        return RecruitingNow.NO.value
    return RecruitingNow.UNKNOWN.value


def _add(target: dict[str, float], key: str | None, amount: float) -> None:
    if key and amount:
        target[key] = target.get(key, 0.0) + amount


def build_site_rollups(
    links: Iterable[SiteLinkRow],
    country_statuses: Iterable[CountryStatusRow],
    trials: dict[str, CanonicalTrial],
    uid_to_canonical: dict[str, str],
    window: TimeWindow,
    *,
    tree_prefixes: tuple[str, ...] = (),
    mesh_uis: frozenset[str] = frozenset(),
) -> dict[str, SiteRollup]:
    by_country = {(c.trial_uid, c.country_iso): c for c in country_statuses}
    links_by_site: dict[str, list[SiteLinkRow]] = defaultdict(list)
    for link in links:
        links_by_site[link.site_id].append(link)

    sites: dict[str, SiteRollup] = {}
    for site_id, site_links in links_by_site.items():
        first = site_links[0]
        rollup = SiteRollup(site_id=site_id, name=clean_display_name(first.display_name), city_key=first.city_key,
                            country_iso=first.country_iso)
        per_trial: dict[str, list[SiteLinkRow]] = defaultdict(list)
        for link in site_links:
            rollup.variants.add(link.variant_site_id or link.site_id)
            if (cid := uid_to_canonical.get(link.trial_uid)) is not None:
                per_trial[cid].append(link)

        for cid, regs in per_trial.items():
            trial = trials[cid]
            recruiting, outcome, category = _site_evidence(trial, regs, by_country)
            weight = trial.weight(window)
            aligned = bool(tree_prefixes or mesh_uis) and trial.matches(tree_prefixes, mesh_uis)
            rollup.trials_all_time += 1
            rollup.registries |= trial.registries
            rollup.evidence.append(TrialEvidence(cid, weight, aligned, recruiting, outcome, category))
            if recruiting == RecruitingNow.YES.value:
                rollup.recruiting_now += 1
                rollup.aligned_recruiting_now += aligned
            if weight <= 0:
                continue
            rollup.volume += weight
            rollup.aligned_volume += weight if aligned else 0.0
            for phase in trial.phases:
                _add(rollup.phase_volume, phase, weight)
            _add(rollup.sponsor_class_volume, trial.lead_sponsor_class, weight)
            if outcome == EndReason.COMPLETED.value:
                rollup.completed += weight
                rollup.completed_n += 1
            elif outcome == EndReason.TERMINATED_EARLY.value:
                if (category or TerminationCategory.NOT_STATED.value) in ATTRIBUTABLE_TERMINATIONS:
                    rollup.attributable_terminations += weight
                    rollup.attributable_terminations_n += 1
                else:
                    rollup.non_attributable_terminations += weight
            elif outcome == EndReason.WITHDRAWN.value:
                rollup.withdrawn += weight
            if trial.start is not None and (rollup.last_start is None or trial.start.iso() > rollup.last_start):
                rollup.last_start = trial.start.iso()
        sites[site_id] = rollup
    return sites


def _site_evidence(
    trial: CanonicalTrial,
    regs: list[SiteLinkRow],
    by_country: dict[tuple[str, str], CountryStatusRow],
) -> tuple[str, str, str | None]:
    """(recruiting at this site, outcome in this site's country, termination category)."""
    recruiting_values: list[str] = []
    outcome, category = None, None
    for link in regs:
        country = by_country.get((link.trial_uid, link.country_iso))
        if link.location_recruiting in _KNOWN:
            recruiting_values.append(link.location_recruiting)
        elif country is not None and country.recruiting_now in _KNOWN:
            recruiting_values.append(country.recruiting_now)
        if country is not None and country.end_reason in _ENDED_REASONS and outcome is None:
            outcome, category = country.end_reason, country.termination_category
    if not recruiting_values:
        recruiting_values.append(trial.recruiting_now)
    if outcome is None:
        outcome, category = trial.end_reason, trial.termination_category
    return _combine_recruiting(recruiting_values), outcome, category


def build_city_rollups(
    areas: Iterable[AreaTrialRow],
    links: Iterable[SiteLinkRow],
    trials: dict[str, CanonicalTrial],
    uid_to_canonical: dict[str, str],
    window: TimeWindow,
    *,
    tree_prefixes: tuple[str, ...] = (),
    mesh_uis: frozenset[str] = frozenset(),
) -> dict[str, CityRollup]:
    sites_per_city: dict[str, set[str]] = defaultdict(set)
    for link in links:
        sites_per_city[link.city_key].add(link.site_id)

    rows_by_city: dict[str, dict[str, list[AreaTrialRow]]] = defaultdict(lambda: defaultdict(list))
    for row in areas:
        if (cid := uid_to_canonical.get(row.trial_uid)) is not None:
            rows_by_city[row.city_key][cid].append(row)

    cities: dict[str, CityRollup] = {}
    for city_key, per_trial in rows_by_city.items():
        first_row = next(iter(per_trial.values()))[0]
        rollup = CityRollup(city_key=city_key, country_iso=first_row.country_iso,
                            named_site_count=len(sites_per_city.get(city_key, ())))
        for cid, rows in per_trial.items():
            trial = trials[cid]
            weight = trial.weight(window)
            aligned = bool(tree_prefixes or mesh_uis) and trial.matches(tree_prefixes, mesh_uis)
            recruiting = _combine_recruiting(r.recruiting_now for r in rows)
            rollup.trials_all_time += 1
            rollup.masked_location_count += max(r.masked_location_count for r in rows)  # once per canonical trial
            rollup.evidence.append(TrialEvidence(cid, weight, aligned, recruiting, trial.end_reason,
                                                 trial.termination_category))
            if recruiting == RecruitingNow.YES.value:
                rollup.recruiting_now += 1
                rollup.competing_now += aligned
            if weight <= 0:
                continue
            rollup.volume += weight
            rollup.aligned_volume += weight if aligned else 0.0
            for phase in trial.phases:
                _add(rollup.phase_volume, phase, weight)
            key = trial.lead_sponsor_key or "unknown sponsor"
            presence = rollup.sponsors.setdefault(
                key, SponsorPresence(key=key, name=trial.lead_sponsor_name, sponsor_class=trial.lead_sponsor_class))
            presence.volume += weight
            presence.trials += 1
        cities[city_key] = rollup
    return cities


__all__ = [
    "ATTRIBUTABLE_TERMINATIONS", "CityRollup", "SiteRollup", "SponsorPresence", "TrialEvidence",
    "build_city_rollups", "build_site_rollups",
]
